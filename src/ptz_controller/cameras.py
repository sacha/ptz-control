"""One protocol instance per configured camera, on the station that owns the outputs."""

from __future__ import annotations

import logging
import threading
import time

from ptz_controller.config import CameraConfig, SerialPortConfig
from ptz_controller.protocols.base import CameraControl, Motion
from ptz_controller.protocols.pelco_d import PelcoD
from ptz_controller.protocols.pelco_p import PelcoP
from ptz_controller.protocols.visca import ViscaSerial
from ptz_controller.protocols.visca_ip import ViscaIP
from ptz_controller.protocols.visca_profiles import visca_profile
from ptz_controller.serial_monitor import SerialMonitor
from ptz_controller.serial_port import SerialPool

logger = logging.getLogger(__name__)


class CameraBank:
    def __init__(self, devices: dict[str, CameraControl], pool: SerialPool | None = None) -> None:
        self.devices = devices
        self.pool = pool
        self._last_ensure = 0.0
        self._lock = threading.Lock()
        self._closed = False
        self._retry_logged: set[str] = set()
        self._pending_actions: dict[str, list[tuple[str, int]]] = {}

    def start(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._start_devices()
        self._flush_pending()

    def ensure_started(self) -> None:
        now = time.monotonic()
        retry = now - self._last_ensure >= 2.0
        if retry:
            with self._lock:
                if self._closed:
                    return
                now = time.monotonic()
                if now - self._last_ensure >= 2.0:
                    self._last_ensure = now
                    for name, device in self.devices.items():
                        if getattr(device, "ready", True):
                            continue
                        try:
                            device.start()
                        except Exception:
                            if name not in self._retry_logged:
                                logger.exception("camera retry failed id=%s", name)
                                self._retry_logged.add(name)
                            continue
                        self._retry_logged.discard(name)
        self._flush_pending()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for name, device in self.devices.items():
                try:
                    device.close()
                except Exception:
                    logger.exception("camera failed to close id=%s", name)
            if self.pool is not None:
                self.pool.close()

    def _start_devices(self) -> None:
        for name, device in self.devices.items():
            try:
                device.start()
            except Exception:
                logger.exception("camera failed to start id=%s", name)

    def stop_all(self) -> None:
        for camera_id in self.devices:
            self.apply_motion(camera_id, 0.0, 0.0, 0.0, 0, 0, stop_axes=True)

    def apply_motion(
        self,
        camera_id: str,
        pan: float,
        tilt: float,
        zoom: float,
        focus: int,
        iris: int,
        *,
        stop_axes: bool,
    ) -> None:
        device = self._ready(camera_id)
        if device is None:
            return
        try:
            device.apply(Motion(pan, tilt, zoom, focus, iris), stop_axes=stop_axes)
        except Exception:
            logger.exception("camera apply failed id=%s", camera_id)

    def apply_action(self, camera_id: str, action: str, arg: int) -> None:
        device = self._ready(camera_id)
        if device is None:
            if camera_id in self.devices:
                with self._lock:
                    queued = self._pending_actions.setdefault(camera_id, [])
                    if len(queued) < 16:
                        queued.append((action, arg))
                        logger.warning(
                            "camera %s is not ready; queued action %s", camera_id, action
                        )
            return
        try:
            _dispatch_action(device, action, arg)
        except Exception:
            logger.exception("camera action failed id=%s action=%s", camera_id, action)

    def _flush_pending(self) -> None:
        with self._lock:
            if self._closed:
                return
            pending = self._pending_actions
            self._pending_actions = {}
        leftover: dict[str, list[tuple[str, int]]] = {}
        for camera_id, actions in pending.items():
            device = self._ready(camera_id)
            if device is None:
                leftover[camera_id] = actions
                continue
            for action, arg in actions:
                try:
                    _dispatch_action(device, action, arg)
                except Exception:
                    logger.exception(
                        "camera action failed id=%s action=%s", camera_id, action
                    )
        if leftover:
            with self._lock:
                for camera_id, actions in leftover.items():
                    queued = self._pending_actions.setdefault(camera_id, [])
                    queued.extend(actions)
                    self._pending_actions[camera_id] = queued[:16]

    def _ready(self, camera_id: str) -> CameraControl | None:
        device = self.devices.get(camera_id)
        if device is None:
            return None
        if not getattr(device, "ready", True):
            return None
        return device


def build_cameras(
    cameras: list[CameraConfig] | tuple[CameraConfig, ...],
    serial_ports: tuple[SerialPortConfig, ...] | list[SerialPortConfig] = (),
    monitor: SerialMonitor | None = None,
) -> CameraBank:
    pool = SerialPool(monitor)
    devices: dict[str, CameraControl] = {}
    baud_for = {item.port: item.baud for item in serial_ports}
    for camera in cameras:
        device: CameraControl
        baud = baud_for.get(camera.serial_port, camera.baud)
        if camera.protocol == "pelco_d":
            device = PelcoD(
                address=camera.address,
                pool=pool,
                port=camera.serial_port,
                baud=baud,
                pan_speed_max=camera.pan_speed_max,
                tilt_speed_max=camera.tilt_speed_max,
                zoom_speed_max=camera.zoom_speed_max,
                focus_speed=camera.focus_speed,
            )
        elif camera.protocol == "pelco_p":
            device = PelcoP(
                address=camera.address,
                pool=pool,
                port=camera.serial_port,
                baud=baud,
                pan_speed_max=camera.pan_speed_max,
                tilt_speed_max=camera.tilt_speed_max,
                zoom_speed_max=camera.zoom_speed_max,
                focus_speed=camera.focus_speed,
            )
        elif camera.protocol == "visca_serial":
            device = ViscaSerial(
                address=camera.address,
                pool=pool,
                port=camera.serial_port,
                baud=baud,
                pan_speed_max=camera.pan_speed_max,
                tilt_speed_max=camera.tilt_speed_max,
                zoom_speed_max=camera.zoom_speed_max,
                profile=visca_profile(camera.manufacturer, camera.model),
            )
        elif camera.protocol == "visca_ip":
            device = ViscaIP(
                host=camera.host,
                port=camera.ip_port,
                pan_speed_max=camera.pan_speed_max,
                tilt_speed_max=camera.tilt_speed_max,
                zoom_speed_max=camera.zoom_speed_max,
                profile=visca_profile(camera.manufacturer, camera.model),
            )
        else:
            raise ValueError(f"unknown protocol {camera.protocol}")
        device.name = camera.id  # type: ignore[attr-defined]
        devices[camera.id] = device
    return CameraBank(devices, pool)


def _dispatch_action(device: CameraControl, action: str, arg: int) -> None:
    if action == "preset_store":
        device.preset_store(arg)
    elif action == "preset_recall":
        device.preset_recall(arg)
    elif action == "preset_clear":
        device.preset_clear(arg)
    elif action == "wb_auto":
        device.white_balance_auto()
    elif action == "wb_one_push":
        device.white_balance_one_push()
    elif action == "focus_auto":
        device.focus_auto()
    elif action == "focus_manual":
        device.focus_manual()
    elif action == "focus_one_push":
        device.focus_one_push()
    elif action == "iris_auto":
        device.iris_auto()
    elif action == "menu_on":
        device.menu(True)
    elif action == "menu_off":
        device.menu(False)
    elif action == "menu_toggle":
        device.menu(None)
    elif action == "menu_confirm":
        device.menu_confirm()
    elif action == "menu_return":
        device.menu_return()
    elif action == "tracking_on":
        device.tracking_on()
    elif action == "tracking_off":
        device.tracking_off()
    elif action == "home":
        device.home()
    else:
        raise ValueError(f"unknown action {action}")
