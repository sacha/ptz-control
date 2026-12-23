"""Read the joystick and send speed commands until the process is stopped."""

from __future__ import annotations

import logging
import os
import queue
import select
import signal
import socket
import threading
import time

from ptz_controller.actions import Dispatcher
from ptz_controller.arbiter import Arbiter
from ptz_controller.cameras import build_cameras
from ptz_controller.companion import CompanionClient
from ptz_controller.config import AppConfig, owns_serial
from ptz_controller.joystick import DeviceNotFound, open_joystick
from ptz_controller.runtime import LiveState
from ptz_controller.speed import AxisShape, SpeedMapper, normalize_axis, shape_axis
from ptz_controller.station import (
    SerialOwner,
    StickOutput,
    bind_udp,
    encode_command,
    publish_leases,
    run_station_socket,
)
from ptz_controller.web import start_web

logger = logging.getLogger(__name__)


class _AsyncTrigger:
    """Keep Companion HTTP off the stick thread."""

    def __init__(self, client: CompanionClient) -> None:
        self.client = client
        self._queue: queue.Queue[tuple[str, str | None]] = queue.Queue(maxsize=32)
        self._thread = threading.Thread(target=self._run, name="companion", daemon=True)
        self._thread.start()

    def trigger(self, action_id: str, endpoint: str | None = None) -> None:
        try:
            self._queue.put_nowait((action_id, endpoint))
        except queue.Full:
            logger.warning("companion queue full; dropped action=%s", action_id)

    def _run(self) -> None:
        while True:
            action_id, endpoint = self._queue.get()
            try:
                self.client.trigger(action_id, endpoint=endpoint)
            except Exception:
                logger.exception("companion request failed action=%s", action_id)


def run(config: AppConfig, config_path: str) -> None:
    stop = threading.Event()

    def _stop(signum: int, _frame: object) -> None:
        logger.info("signal=%s stopping", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    live = LiveState(config, config_path)
    owner: SerialOwner | None = None
    sock: socket.socket | None = None
    udp_thread: threading.Thread | None = None
    submit_lock = threading.Lock()

    def submit(packet) -> None:
        with submit_lock:
            if owner is not None:
                owner.handle(packet, time.monotonic())
                publish_leases(owner, live)
                return
            if sock is None or config.station is None:
                return
            try:
                sock.sendto(
                    encode_command(packet),
                    (config.station.serial_host, config.station.serial_port),
                )
            except OSError as exc:
                logger.warning("station send failed: %s", exc)

    stick = StickOutput(live, submit)
    if owns_serial(config):
        bank = build_cameras(config.cameras, config.serial_ports, live.serial_monitor)
        bank.start()
        hold = config.station.hold_seconds if config.station is not None else 0.4
        owner = SerialOwner(live.station_id(), Arbiter(hold), bank)
        if config.station is not None:
            sock = bind_udp(config.station.listen_host, config.station.serial_port)
            logger.info(
                "serial owner id=%s listen=%s:%s",
                config.station.id,
                config.station.listen_host,
                config.station.serial_port,
            )
        else:
            logger.info("single station; this Pi opens serial and VISCA-IP itself")
    else:
        assert config.station is not None
        sock = bind_udp(config.station.listen_host, 0)
        logger.info(
            "remote station id=%s sends to %s:%s serial_owner=%s",
            config.station.id,
            config.station.serial_host,
            config.station.serial_port,
            config.station.serial_owner,
        )

    if sock is not None and config.station is not None:
        destination = None
        if not live.owns_serial:
            destination = (config.station.serial_host, config.station.serial_port)
        udp_thread = threading.Thread(
            target=run_station_socket,
            kwargs={
                "sock": sock,
                "owner": owner,
                "live": live,
                "destination": destination,
                "stopped": stop.is_set,
            },
            name="station",
            daemon=True,
        )
        udp_thread.start()

    def on_reload(new_config: AppConfig) -> None:
        if owner is None:
            return
        with owner.lock:
            owner.bank.close()
            owner.bank = build_cameras(
                new_config.cameras, new_config.serial_ports, live.serial_monitor
            )
            owner.bank.start()
            owner.arbiter.retain(set(owner.bank.devices))
            if new_config.station is not None:
                owner.arbiter.hold_seconds = new_config.station.hold_seconds

    live.on_reload = on_reload
    web = None
    if config.web.enabled:
        try:
            web = start_web(live)
        except OSError as exc:
            logger.error("web UI did not start: %s", exc)

    client = _client(config)
    trigger = _AsyncTrigger(client)
    mapper = _mapper(config)
    try:
        while not stop.is_set():
            current = live.get_config()
            try:
                device = open_joystick(current.joystick)
            except DeviceNotFound as exc:
                logger.warning("joystick not ready: %s", exc)
                if owner is not None:
                    owner.bank.ensure_started()
                _sleep(2.0, stop)
                continue
            try:
                _session(device, live, stick, mapper, trigger, owner, stop)
            except OSError as exc:
                logger.warning("joystick closed: %s", exc)
                _sleep(1.0, stop)
            finally:
                try:
                    device.close()
                except OSError:
                    pass
    finally:
        stop.set()
        try:
            stick.stop_motion()
        except Exception:
            logger.exception("stop on shutdown failed")
        if owner is not None:
            try:
                owner.bank.stop_all()
            finally:
                owner.bank.close()
        if sock is not None:
            sock.close()
        if udp_thread is not None:
            udp_thread.join(timeout=2)
        if web is not None:
            web.shutdown()
            web.server_close()


def _session(device, live, stick, mapper, trigger, owner, stop) -> None:
    from evdev import ecodes

    os.set_blocking(device.fd, False)
    config = live.get_config()
    logger.info("joystick open path=%s name=%s", device.path, device.name)
    opened = (config.joystick.path, config.joystick.name_contains)
    generation = live.generation
    dispatcher = Dispatcher(config.buttons, stick, trigger)
    watched = _watch(device, config)
    raw = {code: info.value for code, info in watched.items()}
    release_until = None
    last_repeat = 0.0

    while not stop.is_set():
        config = live.get_config()
        if live.generation != generation:
            if (config.joystick.path, config.joystick.name_contains) != opened:
                return
            generation = live.generation
            trigger.client = _client(config)
            dispatcher = Dispatcher(config.buttons, stick, trigger)
            watched = _watch(device, config)
        timeout = min(0.05, 1.0 / config.joystick.repeat_hz)
        readable, _, _ = select.select([device.fd], [], [], timeout)
        if readable:
            try:
                events = list(device.read())
            except BlockingIOError:
                events = []
            for event in events:
                if event.type == ecodes.EV_ABS and event.code in raw:
                    raw[event.code] = event.value
                elif event.type == ecodes.EV_KEY:
                    live.set_button(event.code, 0 if event.value == 0 else 1)
                    dispatcher.handle_key(event.code, event.value, time.monotonic())
        now = time.monotonic()
        if owner is not None:
            owner.bank.ensure_started()
        mapper.configure(
            AxisShape(config.joystick.pan.deadzone, config.joystick.pan.expo),
            AxisShape(config.joystick.tilt.deadzone, config.joystick.tilt.expo),
            AxisShape(config.joystick.zoom.deadzone, config.joystick.zoom.expo),
            config.joystick.repeat_hz,
        )
        dispatcher.poll(now)
        interval = 1.0 / config.joystick.repeat_hz
        values = {
            name: _axis_value(getattr(config.joystick, name), raw, watched)
            for name in ("pan", "tilt", "zoom")
        }
        live.set_axes(
            {name: item[0] for name, item in values.items()},
            {
                name: shape_axis(
                    item[1],
                    getattr(config.joystick, name).deadzone,
                    getattr(config.joystick, name).expo,
                )
                for name, item in values.items()
            },
        )
        if any(item[2] is not None for item in values.values()):
            emit = mapper.update(values["pan"][1], values["tilt"][1], values["zoom"][1], now)
            if emit is not None and emit.kind == "move":
                stick.move(emit.pan, emit.tilt, emit.zoom)
                release_until = None
                last_repeat = now
            elif emit is not None and emit.kind == "stop":
                stick.stop_motion()
                hold = config.station.hold_seconds if config.station is not None else 0.4
                release_until = now + hold
                last_repeat = now
            elif (
                release_until is not None
                and now < release_until
                and now - last_repeat >= interval
            ):
                stick.repeat_stop()
                last_repeat = now
            elif release_until is not None and now >= release_until:
                release_until = None
        if (stick.focus or stick.iris) and stick.axes_idle and (now - last_repeat) >= interval:
            stick.refresh()
            last_repeat = now
            release_until = None


def _watch(device, config: AppConfig) -> dict:
    watched = {}
    for axis in (config.joystick.pan, config.joystick.tilt, config.joystick.zoom):
        if axis.code is None:
            continue
        try:
            watched[axis.code] = device.absinfo(axis.code)
        except OSError as exc:
            logger.error("axis code=%s is not on %s (%s)", axis.code, device.path, exc)
    return watched


def _axis_value(axis, raw: dict[int, int], watched: dict) -> tuple[int | None, float, int | None]:
    if axis.code is None or axis.code not in watched:
        return None, 0.0, axis.code
    info = watched[axis.code]
    centered = normalize_axis(raw[axis.code], info.min, info.max, axis.invert, axis.center)
    return raw[axis.code], centered, axis.code


def _mapper(config: AppConfig) -> SpeedMapper:
    return SpeedMapper(
        AxisShape(config.joystick.pan.deadzone, config.joystick.pan.expo),
        AxisShape(config.joystick.tilt.deadzone, config.joystick.tilt.expo),
        AxisShape(config.joystick.zoom.deadzone, config.joystick.zoom.expo),
        config.joystick.repeat_hz,
    )


def _client(config: AppConfig) -> CompanionClient:
    return CompanionClient(
        config.companion.connections,
        config.companion.actions,
        timeout=config.companion.timeout_seconds,
    )


def _sleep(seconds: float, stop: threading.Event) -> None:
    stop.wait(seconds)
