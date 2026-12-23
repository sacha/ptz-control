"""Live stick, button, and lease state shared by the service and the web UI."""

from __future__ import annotations

import threading
from pathlib import Path

from ptz_controller.config import AppConfig, owns_serial
from ptz_controller.serial_monitor import SerialMonitor


def initial_camera(config: AppConfig) -> str | None:
    if config.default_camera:
        return config.default_camera
    if config.cameras:
        return config.cameras[0].id
    return None


class LiveState:
    def __init__(
        self,
        config: AppConfig,
        path: str | Path,
        config_error: str | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self.config = config
        self.path = Path(path)
        self.generation = 0
        self.started_station = config.station
        self.started_web = (config.web.enabled, config.web.host, config.web.port)
        self.owns_serial = owns_serial(config)
        self.raw = {"pan": None, "tilt": None, "zoom": None}
        self.fine_raw = {"pan": None, "tilt": None, "zoom": None}
        self.fine_active = False
        self.calibrated = {"pan": 0.0, "tilt": 0.0, "zoom": 0.0}
        self.button_values: dict[int, int] = {}
        self.selected_camera = initial_camera(config)
        self.leases: list[dict] = []
        self.on_reload = None
        self.serial_monitor = SerialMonitor(limit=config.web.serial_limit)
        self.config_error = config_error
        self.control_enabled = config_error is None

    def get_config(self) -> AppConfig:
        with self._lock:
            return self.config

    def station_id(self) -> str:
        config = self.get_config()
        if config.station is None:
            return "local"
        return config.station.id

    def set_axes(
        self,
        raw: dict,
        calibrated: dict,
        fine_raw: dict | None = None,
        fine_active: bool = False,
    ) -> None:
        with self._lock:
            self.raw = dict(raw)
            self.calibrated = dict(calibrated)
            if fine_raw is not None:
                self.fine_raw = dict(fine_raw)
            self.fine_active = fine_active

    def set_button(self, code: int, value: int) -> None:
        with self._lock:
            self.button_values[code] = value

    def set_selected(self, camera_id: str | None) -> None:
        with self._lock:
            self.selected_camera = camera_id

    def set_leases(self, leases: list[dict]) -> None:
        with self._lock:
            self.leases = leases

    def replace_config(self, config: AppConfig) -> None:
        with self._lock:
            self.config = config
            self.generation += 1
            self.config_error = None
            ids = [camera.id for camera in config.cameras]
            if self.selected_camera not in ids:
                self.selected_camera = ids[0] if ids else None
            serial_limit = config.web.serial_limit
        self.serial_monitor.set_limit(serial_limit)

    def mark_control_started(self, config: AppConfig) -> None:
        with self._lock:
            self.owns_serial = owns_serial(config)
            self.started_station = config.station
            self.control_enabled = True
            self.config_error = None

    def restart_required(self) -> bool:
        with self._lock:
            web = (self.config.web.enabled, self.config.web.host, self.config.web.port)
            return web != self.started_web

    def snapshot(self) -> dict:
        with self._lock:
            config = self.config
            station = config.station
            buttons = []
            for binding in config.buttons:
                if binding.code is None:
                    continue
                buttons.append(
                    {
                        "name": binding.name,
                        "code": binding.code,
                        "value": self.button_values.get(binding.code, 0),
                        "action": binding.action,
                    }
                )
            axes = {}
            for name in ("pan", "tilt", "zoom"):
                axis = getattr(config.joystick, name)
                axes[name] = {
                    "code": axis.code,
                    "fine_code": axis.fine_code,
                    "raw": self.raw.get(name),
                    "fine_raw": self.fine_raw.get(name),
                    "calibrated": self.calibrated.get(name, 0.0),
                    "center": axis.center,
                    "deadzone": axis.deadzone,
                    "fine": self.fine_active and axis.fine_code is not None,
                }
            return {
                "station_id": "local" if station is None else station.id,
                "owns_serial": self.owns_serial,
                "serial_owner": None if station is None else station.serial_owner,
                "serial_host": None if station is None else station.serial_host,
                "serial_port": None if station is None else station.serial_port,
                "selected_camera": self.selected_camera,
                "axes": axes,
                "buttons": buttons,
                "leases": list(self.leases),
                "cameras": [camera.id for camera in config.cameras],
                "restart_required": (
                    (config.web.enabled, config.web.host, config.web.port) != self.started_web
                ),
                "config_error": self.config_error,
                "control_enabled": self.control_enabled,
            }
