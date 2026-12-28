"""Read the joystick and send speed commands until the process is stopped."""

from __future__ import annotations

import logging
import math
import os
import queue
import select
import signal
import socket
import threading
import time

from ptz_controller.actions import LENS_DIRECTION, Dispatcher
from ptz_controller.arbiter import Arbiter
from ptz_controller.cameras import build_cameras
from ptz_controller.companion import CompanionClient
from ptz_controller.config import (
    FINE_SPEED,
    AppConfig,
    ConfigError,
    fallback_config,
    load_config,
    owns_serial,
    peek_web_config,
)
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
    station_secret,
)
from ptz_controller.web import start_web

logger = logging.getLogger(__name__)


_COMPANION_STOP = object()


class _AsyncTrigger:
    """Keep Companion HTTP off the stick thread."""

    def __init__(self, client: CompanionClient) -> None:
        self.client = client
        self._queue: queue.Queue[tuple[str, str | None] | object] = queue.Queue(maxsize=32)
        self._held: set[str] = set()
        self._thread = threading.Thread(target=self._run, name="companion", daemon=True)
        self._thread.start()

    def trigger(self, action_id: str, endpoint: str | None = None) -> None:
        item = (action_id, endpoint)
        if endpoint == "up":
            self._held.discard(action_id)
            self._enqueue_up(item)
            return
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            logger.warning("companion queue full; dropped action=%s", action_id)
            return
        if endpoint == "down":
            self._held.add(action_id)

    def close(self) -> None:
        for action_id in list(self._held):
            self.trigger(action_id, endpoint="up")
        try:
            self._queue.put(_COMPANION_STOP, timeout=1.0)
        except queue.Full:
            logger.warning("companion queue did not drain before shutdown")
            return
        self._thread.join(timeout=2.0)

    def _enqueue_up(self, item: tuple[str, str | None]) -> None:
        try:
            self._queue.put_nowait(item)
            return
        except queue.Full:
            pass
        self._drop_one_press()
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            try:
                self._queue.put(item, timeout=1.0)
            except queue.Full:
                logger.error("companion queue full; could not send up action=%s", item[0])

    def _drop_one_press(self) -> None:
        kept: list[tuple[str, str | None] | object] = []
        dropped = False
        while True:
            try:
                current = self._queue.get_nowait()
            except queue.Empty:
                break
            if (
                not dropped
                and isinstance(current, tuple)
                and current[1] != "up"
            ):
                dropped = True
                logger.warning("companion queue full; dropped action=%s to keep up", current[0])
                continue
            kept.append(current)
        for current in kept:
            try:
                self._queue.put_nowait(current)
            except queue.Full:
                break

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is _COMPANION_STOP:
                return
            action_id, endpoint = item
            try:
                self.client.trigger(action_id, endpoint=endpoint)
            except Exception:
                logger.exception("companion request failed action=%s", action_id)


class _Control:
    """Serial, station UDP, and joystick mapping. Idle while the config is invalid."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.owner: SerialOwner | None = None
        self.sock: socket.socket | None = None
        self.udp_thread: threading.Thread | None = None
        self.trigger: _AsyncTrigger | None = None
        self.mapper: SpeedMapper | None = None
        self.started = False
        self.udp_spec: tuple[str, str, int] | None = None


def run(config_path: str) -> None:
    stop = threading.Event()

    def _stop(signum: int, _frame: object) -> None:
        logger.info("signal=%s stopping", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    serve(config_path, stop)


def load_runtime_config(config_path: str) -> tuple[AppConfig, str | None]:
    try:
        return load_config(config_path), None
    except ConfigError as exc:
        logger.error("config invalid; PTZ control is off until it is fixed: %s", exc)
        return fallback_config(peek_web_config(config_path)), str(exc)


def serve(config_path: str, stop: threading.Event) -> None:
    config, config_error = load_runtime_config(config_path)
    live = LiveState(config, config_path, config_error=config_error)
    control = _Control()
    submit_lock = threading.Lock()

    def submit(packet) -> None:
        current = live.get_config()
        with submit_lock:
            with control.lock:
                owner = control.owner
                sock = control.sock
                if owner is not None:
                    owner.handle(packet, time.monotonic())
                    publish_leases(owner, live)
                    return
                if sock is None or current.station is None:
                    return
                try:
                    sock.sendto(
                        encode_command(packet, station_secret(live)),
                        (current.station.serial_host, current.station.serial_port),
                    )
                except OSError as exc:
                    logger.warning("station send failed: %s", exc)
                except ValueError as exc:
                    logger.warning("station packet rejected: %s", exc)

    stick = StickOutput(live, submit)

    def on_reload(new_config: AppConfig) -> None:
        with control.lock:
            if not control.started:
                _start_control(control, live, new_config, stop)
                live.mark_control_started(new_config)
                logger.info("valid config saved; PTZ control started")
                return
            try:
                _reload_control(control, live, new_config, stop)
            except OSError as exc:
                logger.error("config saved but control reload failed: %s", exc)
                return
            if not control.started:
                try:
                    _start_control(control, live, new_config, stop)
                except OSError as exc:
                    logger.error("config saved but control did not restart: %s", exc)
                    return
            live.mark_control_started(new_config)
            logger.info("config saved; running service reloaded")

    live.on_reload = on_reload
    web = None
    if config_error is not None or config.web.enabled:
        try:
            web = start_web(live)
        except OSError as exc:
            logger.error("web UI did not start: %s", exc)

    if config_error is None:
        with control.lock:
            _start_control(control, live, config, stop)
            live.mark_control_started(config)
    else:
        logger.error("waiting for a valid config before PTZ control starts")

    try:
        while not stop.is_set():
            with control.lock:
                started = control.started
                owner = control.owner
                trigger = control.trigger
                mapper = control.mapper
            if not started or trigger is None or mapper is None:
                _retry_control(control, live, stop)
                _sleep(0.2, stop)
                continue
            current = live.get_config()
            try:
                device = open_joystick(current.joystick)
            except (DeviceNotFound, OSError) as exc:
                logger.warning("joystick not ready: %s", exc)
                live.set_joystick(present=False)
                _ensure_cameras(owner)
                _sleep(2.0, stop)
                continue
            _note_joystick_open(live, device)
            try:
                _session(device, live, stick, mapper, trigger, owner, control, stop)
            except OSError as exc:
                logger.warning("joystick closed: %s", exc)
                _sleep(1.0, stop)
            except Exception:
                logger.exception("joystick session failed")
                _sleep(1.0, stop)
            finally:
                live.set_joystick(present=False)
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
        with control.lock:
            owner = control.owner
            sock = control.sock
            udp_thread = control.udp_thread
            trigger = control.trigger
        if owner is not None:
            try:
                with owner.lock:
                    owner.bank.stop_all()
            finally:
                with owner.lock:
                    owner.bank.close()
        if sock is not None:
            sock.close()
        if udp_thread is not None:
            udp_thread.join(timeout=2)
        if trigger is not None:
            trigger.close()
        if web is not None:
            web.shutdown()
            web.server_close()


def _start_control(
    control: _Control,
    live: LiveState,
    config: AppConfig,
    stop: threading.Event,
) -> None:
    if control.started:
        return
    owner: SerialOwner | None = None
    sock: socket.socket | None = None
    if owns_serial(config):
        bank = build_cameras(config.cameras, config.serial_ports, live.serial_monitor)
        bank.start()
        hold = config.station.hold_seconds if config.station is not None else 0.4
        owner = SerialOwner(live.station_id(), Arbiter(hold), bank)
        if config.station is not None:
            try:
                sock = bind_udp(config.station.listen_host, config.station.serial_port)
            except OSError:
                bank.close()
                raise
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

    udp_thread: threading.Thread | None = None
    if sock is not None and config.station is not None:
        destination = None
        if not owns_serial(config):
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

    control.owner = owner
    control.sock = sock
    control.udp_thread = udp_thread
    if control.trigger is None:
        control.trigger = _AsyncTrigger(_client(config))
    else:
        control.trigger.client = _client(config)
    if control.mapper is None:
        control.mapper = _mapper(config)
    control.started = True
    control.udp_spec = _udp_spec(config)


def _ensure_cameras(owner: SerialOwner | None) -> None:
    if owner is None:
        return
    with owner.lock:
        owner.bank.ensure_started()


def _retry_control(
    control: _Control,
    live: LiveState,
    stop: threading.Event,
) -> None:
    if live.config_error is not None:
        return
    config = live.get_config()
    with control.lock:
        if control.started:
            return
        try:
            _start_control(control, live, config, stop)
        except OSError as exc:
            logger.warning("PTZ control is not running: %s", exc)
            return
        live.mark_control_started(config)
        logger.info("PTZ control started")


def _halt_session(dispatcher: Dispatcher, stick: StickOutput, control: _Control) -> None:
    try:
        dispatcher.cancel()
    except Exception:
        logger.exception("cancel on session exit failed")
    try:
        stick.halt()
    except Exception:
        logger.exception("stop on session exit failed")
    with control.lock:
        owner = control.owner
    if owner is None:
        return
    try:
        with owner.lock:
            owner.bank.stop_all()
    except Exception:
        logger.exception("camera stop on session exit failed")


def _sync_held_keys(device, dispatcher: Dispatcher, live: LiveState, config: AppConfig) -> None:
    reader = getattr(device, "active_keys", None)
    if not callable(reader):
        return
    try:
        held = set(reader())
    except OSError as exc:
        logger.warning("could not read joystick keys: %s", exc)
        return
    now = time.monotonic()
    for binding in config.buttons:
        if binding.code is None:
            continue
        down = binding.code in held
        live.set_button(binding.code, 1 if down else 0)
        if binding.target in LENS_DIRECTION and binding.edge == "hold":
            dispatcher.handle_key(binding.code, 1 if down else 0, now)
        elif binding.target == "preset_save":
            dispatcher.handle_key(binding.code, 1 if down else 0, now)


def _udp_spec(config: AppConfig) -> tuple[str, str, int] | None:
    if config.station is None:
        return None
    if owns_serial(config):
        return ("owner", config.station.listen_host, config.station.serial_port)
    return ("remote", config.station.listen_host, 0)


def _reload_control(
    control: _Control,
    live: LiveState,
    config: AppConfig,
    stop: threading.Event,
) -> None:
    role_changed = owns_serial(config) != (control.owner is not None)
    bind_changed = _udp_spec(config) != control.udp_spec
    if role_changed or bind_changed:
        _stop_control_io(control)
        _start_control(control, live, config, stop)
        return
    owner = control.owner
    if owner is None:
        return
    with owner.lock:
        owner.bank.stop_all()
        owner.bank.close()
        owner.bank = build_cameras(config.cameras, config.serial_ports, live.serial_monitor)
        owner.bank.start()
        owner.arbiter.retain(set(owner.bank.devices))
        owner.station_id = "local" if config.station is None else config.station.id
        if config.station is not None:
            owner.arbiter.hold_seconds = config.station.hold_seconds


def _stop_control_io(control: _Control) -> None:
    if control.owner is not None:
        try:
            control.owner.bank.stop_all()
        finally:
            control.owner.bank.close()
        control.owner = None
    if control.sock is not None:
        try:
            control.sock.close()
        except OSError:
            pass
        control.sock = None
    if control.udp_thread is not None:
        control.udp_thread.join(timeout=2)
        control.udp_thread = None
    control.started = False
    control.udp_spec = None


def _session(device, live, stick, mapper, trigger, owner, control, stop) -> None:
    from evdev import ecodes

    os.set_blocking(device.fd, False)
    config = live.get_config()
    logger.info("joystick open path=%s name=%s", device.path, device.name)
    opened = (config.joystick.path, config.joystick.name_contains)
    generation = live.generation
    dispatcher = Dispatcher(config.buttons, stick, trigger, config.macros)
    watched = _watch(device, config)
    raw = _raw_values(watched, {})
    stick_set = _StickSet()
    stick_set.sync(config, raw, watched)
    _sync_held_keys(device, dispatcher, live, config)
    release_until = None
    last_repeat = 0.0

    try:
        while not stop.is_set():
            config = live.get_config()
            with control.lock:
                started = control.started
                owner = control.owner
                if control.trigger is not None:
                    trigger = control.trigger
                if control.mapper is not None:
                    mapper = control.mapper
            if not started:
                return
            if live.generation != generation:
                if (config.joystick.path, config.joystick.name_contains) != opened:
                    return
                generation = live.generation
                trigger.client = _client(config)
                dispatcher.cancel()
                dispatcher = Dispatcher(config.buttons, stick, trigger, config.macros)
                watched = _watch(device, config)
                raw = _raw_values(watched, raw)
                stick_set.sync(config, raw, watched)
                _sync_held_keys(device, dispatcher, live, config)
            timeout = _session_timeout(config.joystick.repeat_hz)
            readable, _, _ = select.select([device.fd], [], [], timeout)
            if readable:
                try:
                    events = list(device.read())
                except BlockingIOError:
                    events = []
                for event in events:
                    if event.type == ecodes.EV_ABS and event.code in raw:
                        raw[event.code] = event.value
                        stick_set.observe(event.code, config)
                    elif event.type == ecodes.EV_KEY:
                        live.set_button(event.code, 0 if event.value == 0 else 1)
                        dispatcher.handle_key(event.code, event.value, time.monotonic())
            now = time.monotonic()
            _ensure_cameras(owner)
            mapper.configure(
                AxisShape(config.joystick.pan.deadzone, config.joystick.pan.expo),
                AxisShape(config.joystick.tilt.deadzone, config.joystick.tilt.expo),
                AxisShape(config.joystick.zoom.deadzone, config.joystick.zoom.expo),
                config.joystick.repeat_hz,
            )
            dispatcher.poll(now)
            interval = 1.0 / config.joystick.repeat_hz
            values = {
                name: _drive_value(
                    getattr(config.joystick, name),
                    raw,
                    watched,
                    stick_set.use_fine,
                    config.joystick.fine_speed,
                )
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
                    * item[3]
                    for name, item in values.items()
                },
                fine_raw={
                    name: _code_raw(getattr(config.joystick, name).fine_code, raw, watched)
                    for name in ("pan", "tilt", "zoom")
                },
                fine_active=stick_set.use_fine,
            )
            if any(item[2] is not None for item in values.values()):
                emit = mapper.update(values["pan"][1], values["tilt"][1], values["zoom"][1], now)
                if emit is not None and emit.kind == "move":
                    stick.move(
                        emit.pan * values["pan"][3],
                        emit.tilt * values["tilt"][3],
                        emit.zoom * values["zoom"][3],
                    )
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
    finally:
        _halt_session(dispatcher, stick, control)


def _watch(device, config: AppConfig) -> dict:
    watched = {}
    for axis in (config.joystick.pan, config.joystick.tilt, config.joystick.zoom):
        for code in (axis.code, axis.fine_code):
            if code is None or code in watched:
                continue
            try:
                watched[code] = device.absinfo(code)
            except OSError as exc:
                logger.error("axis code=%s is not on %s (%s)", code, device.path, exc)
    return watched


def _raw_values(watched: dict, previous: dict[int, int]) -> dict[int, int]:
    raw = {}
    for code, info in watched.items():
        raw[code] = previous[code] if code in previous else info.value
    return raw


def _axis_value(axis, raw: dict[int, int], watched: dict) -> tuple[int | None, float, int | None]:
    return _read_code(getattr(axis, "code", None), axis, raw, watched)


def _code_raw(code: int | None, raw: dict[int, int], watched: dict) -> int | None:
    if code is None or code not in watched:
        return None
    info = watched[code]
    return raw[code] if code in raw else info.value


def _read_code(
    code: int | None, axis, raw: dict[int, int], watched: dict
) -> tuple[int | None, float, int | None]:
    if code is None or code not in watched:
        return None, 0.0, code
    info = watched[code]
    value = raw[code] if code in raw else info.value
    invert = bool(getattr(axis, "invert", False))
    center = getattr(axis, "center", None)
    centered = normalize_axis(value, info.min, info.max, invert, center)
    return value, centered, code


def _drive_value(
    axis,
    raw: dict[int, int],
    watched: dict,
    use_fine: bool,
    fine_speed: float = FINE_SPEED,
) -> tuple[int | None, float, int | None, float]:
    fine_code = getattr(axis, "fine_code", None)
    if use_fine and fine_code is not None:
        value, centered, code = _read_code(fine_code, axis, raw, watched)
        return value, centered, code, fine_speed
    value, centered, code = _read_code(getattr(axis, "code", None), axis, raw, watched)
    return value, centered, code, 1.0


class _StickSet:
    """Track whether the stick is reporting the coarse set or the fine set.

    The right stick button has no evdev code. It only switches the panel between
    ABS_X/ABS_Y/ABS_Z and ABS_RX/ABS_RY/ABS_RZ. Either set may be mapped to
    coarse or fine. The last absolute event on a mapped code selects the set.
    """

    def __init__(self) -> None:
        self.use_fine = False

    def observe(self, code: int, config: AppConfig) -> None:
        coarse, fine = _mapped_sets(config)
        if code in fine and code not in coarse:
            self.use_fine = True
        elif code in coarse:
            self.use_fine = False

    def sync(self, config: AppConfig, raw: dict[int, int], watched: dict) -> None:
        coarse, fine = _mapped_sets(config)
        if not fine:
            self.use_fine = False
            return
        if not coarse:
            self.use_fine = True
            return
        fine_moved = _set_outside_deadzone(config, raw, watched, fine=True)
        coarse_moved = _set_outside_deadzone(config, raw, watched, fine=False)
        if fine_moved and not coarse_moved:
            self.use_fine = True
        elif coarse_moved and not fine_moved:
            self.use_fine = False


def _mapped_sets(config: AppConfig) -> tuple[set[int], set[int]]:
    coarse: set[int] = set()
    fine: set[int] = set()
    for name in ("pan", "tilt", "zoom"):
        axis = getattr(config.joystick, name)
        if axis.code is not None:
            coarse.add(axis.code)
        if axis.fine_code is not None:
            fine.add(axis.fine_code)
    return coarse, fine


def _set_outside_deadzone(
    config: AppConfig, raw: dict[int, int], watched: dict, *, fine: bool
) -> bool:
    for name in ("pan", "tilt", "zoom"):
        axis = getattr(config.joystick, name)
        code = axis.fine_code if fine else axis.code
        _value, centered, present = _read_code(code, axis, raw, watched)
        if present is None:
            continue
        if shape_axis(centered, axis.deadzone, axis.expo) != 0.0:
            return True
    return False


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


def _session_timeout(repeat_hz: float) -> float:
    """Seconds to wait for joystick events before the next control tick.

    The wait is at least 10 ms so a huge or infinite repeat_hz cannot turn
    ``select`` into a busy loop. The normal ceiling stays 50 ms.
    """

    if not math.isfinite(repeat_hz) or repeat_hz <= 0:
        return 0.05
    return min(0.05, max(0.01, 1.0 / repeat_hz))


def _note_joystick_open(live: LiveState, device: object) -> None:
    info = getattr(device, "info", None)
    vendor = getattr(info, "vendor", None)
    product = getattr(info, "product", None)
    name = getattr(device, "name", None)
    live.set_joystick(
        present=True,
        name=name if isinstance(name, str) else None,
        vendor=int(vendor) if isinstance(vendor, int) else None,
        product=int(product) if isinstance(product, int) else None,
    )


def _sleep(seconds: float, stop: threading.Event) -> None:
    stop.wait(seconds)
