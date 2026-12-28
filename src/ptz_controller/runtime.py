"""Live stick, button, and lease state shared by the service and the web UI."""

from __future__ import annotations

import threading
from pathlib import Path

from ptz_controller.config import AppConfig, owns_serial
from ptz_controller.joystick import configured_joystick_is_panel
from ptz_controller.panel_controls import is_farm_sim_side_panel, panel_code_labels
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
        self.joystick_present = False
        self.joystick_open_name: str | None = None
        self.joystick_vendor: int | None = None
        self.joystick_product: int | None = None
        self._rev = 0
        self._rev_cond = threading.Condition()
        self.serial_monitor.set_on_change(self.note_change)

    def note_change(self) -> None:
        """Wake websocket publishers after live state or serial traffic changes."""

        with self._rev_cond:
            self._rev += 1
            self._rev_cond.notify_all()

    def revision(self) -> int:
        with self._rev_cond:
            return self._rev

    def wait_revision(self, last: int, timeout: float | None = None) -> int:
        with self._rev_cond:
            if self._rev == last:
                self._rev_cond.wait(timeout)
            return self._rev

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
            next_fine = dict(fine_raw) if fine_raw is not None else self.fine_raw
            changed = (
                self.raw != raw
                or self.calibrated != calibrated
                or self.fine_raw != next_fine
                or self.fine_active != fine_active
            )
            if not changed:
                return
            self.raw = dict(raw)
            self.calibrated = dict(calibrated)
            if fine_raw is not None:
                self.fine_raw = dict(fine_raw)
            self.fine_active = fine_active
        self.note_change()

    def set_button(self, code: int, value: int) -> None:
        with self._lock:
            if self.button_values.get(code) == value:
                return
            self.button_values[code] = value
        self.note_change()

    def set_selected(self, camera_id: str | None) -> None:
        with self._lock:
            if self.selected_camera == camera_id:
                return
            self.selected_camera = camera_id
        self.note_change()

    def set_leases(self, leases: list[dict]) -> None:
        with self._lock:
            if self.leases == leases:
                return
            self.leases = leases
        self.note_change()

    def set_joystick(
        self,
        *,
        present: bool,
        name: str | None = None,
        vendor: int | None = None,
        product: int | None = None,
    ) -> None:
        """Record the joystick the control loop currently has open, or that it is gone."""

        with self._lock:
            next_name = name if present else None
            next_vendor = vendor if present else None
            next_product = product if present else None
            changed = (
                self.joystick_present != present
                or self.joystick_open_name != next_name
                or self.joystick_vendor != next_vendor
                or self.joystick_product != next_product
            )
            if not changed:
                return
            self.joystick_present = present
            self.joystick_open_name = next_name
            self.joystick_vendor = next_vendor
            self.joystick_product = next_product
        self.note_change()

    def joystick_view(self) -> dict:
        """Joystick identity for the debug page, without scanning input devices."""

        with self._lock:
            path = self.config.joystick.path
            name_contains = self.config.joystick.name_contains
            present = self.joystick_present
            name = self.joystick_open_name
            vendor = self.joystick_vendor
            product = self.joystick_product
        if present:
            panel = is_farm_sim_side_panel(name=name, vendor=vendor, product=product)
        else:
            panel = configured_joystick_is_panel(path, name_contains, detected=[])
        return {
            "path": path,
            "name_contains": name_contains,
            "present": present,
            "name": name,
            "panel": panel,
            "labels": panel_code_labels() if panel else {},
        }

    def serial_view(self) -> dict:
        """Serial monitor payload for the debug page, from the in-memory log."""

        with self._lock:
            owns = self.owns_serial
            limit = self.config.web.serial_limit
        events = self.serial_monitor.snapshot()
        if len(events) > limit:
            events = events[-limit:]
        return {
            "owns_serial": owns,
            "limit": limit,
            "events": events,
        }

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
        self.note_change()

    def mark_control_started(self, config: AppConfig) -> None:
        with self._lock:
            self.owns_serial = owns_serial(config)
            self.started_station = config.station
            self.control_enabled = True
            self.config_error = None
        self.note_change()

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
