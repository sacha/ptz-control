"""Read the joystick and send speed commands until the process is stopped."""

from __future__ import annotations

import logging
import os
import queue
import select
import signal
import threading
import time

from ptz_controller.actions import Dispatcher
from ptz_controller.companion import CompanionClient
from ptz_controller.config import AppConfig
from ptz_controller.joystick import DeviceNotFound, open_joystick
from ptz_controller.outputs import OutputHub, build_outputs
from ptz_controller.speed import AxisShape, SpeedMapper, normalize_axis

logger = logging.getLogger(__name__)


class _AsyncTrigger:
    """Keep Companion HTTP off the stick thread."""

    def __init__(self, client: CompanionClient) -> None:
        self._client = client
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
                self._client.trigger(action_id, endpoint=endpoint)
            except Exception:
                logger.exception("companion request failed action=%s", action_id)


def run(config: AppConfig) -> None:
    stopped = False

    def _stop(signum: int, _frame: object) -> None:
        nonlocal stopped
        logger.info("signal=%s stopping", signum)
        stopped = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    hub = OutputHub(build_outputs(config))
    hub.start()
    if not hub.outputs:
        logger.info("no camera outputs enabled; buttons can still call Companion")
    missing = [
        name
        for name, axis in (
            ("pan", config.joystick.pan),
            ("tilt", config.joystick.tilt),
            ("zoom", config.joystick.zoom),
        )
        if axis.code is None
    ]
    if missing:
        logger.warning(
            "axis codes not set (%s); the stick will not drive cameras until config is updated",
            ", ".join(missing),
        )
    configured = sum(1 for binding in config.buttons if binding.code is not None)
    logger.info(
        "button bindings=%s configured=%s repeat_hz=%s",
        len(config.buttons),
        configured,
        config.joystick.repeat_hz,
    )

    client = CompanionClient(
        config.companion.connections,
        config.companion.actions,
        timeout=config.companion.timeout_seconds,
    )
    dispatcher = Dispatcher(config.buttons, hub, _AsyncTrigger(client))
    mapper = SpeedMapper(
        AxisShape(config.joystick.pan.deadzone, config.joystick.pan.expo),
        AxisShape(config.joystick.tilt.deadzone, config.joystick.tilt.expo),
        AxisShape(config.joystick.zoom.deadzone, config.joystick.zoom.expo),
        config.joystick.repeat_hz,
    )
    try:
        while not stopped:
            try:
                device = open_joystick(config.joystick)
            except DeviceNotFound as exc:
                logger.warning("joystick not ready: %s", exc)
                hub.ensure_started()
                _sleep(2.0, lambda: stopped)
                continue
            try:
                _session(device, config, mapper, dispatcher, hub, lambda: stopped)
            except OSError as exc:
                logger.warning("joystick closed: %s", exc)
                _sleep(1.0, lambda: stopped)
            finally:
                try:
                    device.close()
                except OSError:
                    pass
    finally:
        try:
            hub.stop_motion()
        finally:
            hub.close()


def _session(
    device,
    config: AppConfig,
    mapper: SpeedMapper,
    dispatcher: Dispatcher,
    hub: OutputHub,
    stopped,
) -> None:
    from evdev import ecodes

    os.set_blocking(device.fd, False)
    logger.info("joystick open path=%s name=%s", device.path, device.name)
    watched = {}
    for axis in (config.joystick.pan, config.joystick.tilt, config.joystick.zoom):
        if axis.code is None:
            continue
        try:
            info = device.absinfo(axis.code)
        except OSError as exc:
            logger.error("axis code=%s is not on %s (%s)", axis.code, device.path, exc)
            continue
        watched[axis.code] = (axis, info)
    raw = {code: info.value for code, (_axis, info) in watched.items()}
    last_hold = 0.0
    interval = 1.0 / config.joystick.repeat_hz

    while not stopped():
        timeout = min(0.05, interval)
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
                    dispatcher.handle_key(event.code, event.value, time.monotonic())
        now = time.monotonic()
        hub.ensure_started()
        dispatcher.poll(now)
        if watched:
            pan = _axis_value(config.joystick.pan, raw, watched)
            tilt = _axis_value(config.joystick.tilt, raw, watched)
            zoom = _axis_value(config.joystick.zoom, raw, watched)
            emit = mapper.update(pan, tilt, zoom, now)
            if emit is not None and emit.kind == "move":
                hub.move(emit.pan, emit.tilt, emit.zoom)
                last_hold = now
            elif emit is not None and emit.kind == "stop":
                hub.stop_motion()
                last_hold = now
        if (hub.focus or hub.iris) and hub.axes_idle and (now - last_hold) >= interval:
            hub.refresh()
            last_hold = now


def _axis_value(axis, raw: dict[int, int], watched: dict) -> float:
    if axis.code is None or axis.code not in watched:
        return 0.0
    _configured, info = watched[axis.code]
    return normalize_axis(raw[axis.code], info.min, info.max, axis.invert)


def _sleep(seconds: float, stopped) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not stopped():
        time.sleep(0.1)
