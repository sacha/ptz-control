import json
import logging
import socket
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

from evdev import ecodes
from evdev.device import AbsInfo

from ptz_controller.config import FINE_SPEED, AxisConfig, load_config
from ptz_controller.service import _drive_value, _StickSet, serve


class FakeStick:
    def __init__(self, path: str, values: dict[int, int]) -> None:
        self._rx, self._tx = socket.socketpair()
        self.fd = self._rx.fileno()
        self.path = path
        self.name = "Fake Panel"
        self.values = dict(values)
        self.events: list[SimpleNamespace] = []
        self.closed = False
        self._rx.setblocking(False)

    def absinfo(self, code):
        if code not in self.values:
            raise OSError(22, "Invalid argument")
        return AbsInfo(value=self.values[code], min=0, max=255, fuzz=0, flat=0, resolution=0)

    def read(self):
        try:
            self._rx.recv(64)
        except BlockingIOError:
            pass
        events = self.events
        self.events = []
        return events

    def push_abs(self, code: int, value: int) -> None:
        self.values[code] = value
        self.events.append(SimpleNamespace(type=ecodes.EV_ABS, code=code, value=value))
        self._tx.send(b"x")

    def close(self):
        self.closed = True
        self._rx.close()
        self._tx.close()


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _wait_for(url: str, timeout: float = 5.0) -> bytes:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=0.5) as response:
                return response.read()
        except Exception as exc:
            last_error = exc
            time.sleep(0.05)
    raise AssertionError(f"web server did not start: {last_error}")


def _wait_until(predicate, timeout: float = 5.0, message: str = "condition not met"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except Exception:
            pass
        time.sleep(0.05)
    raise AssertionError(message)


def _state(port: int) -> dict:
    return json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state").read())


def _config(port: int, *, pan_code: str = "0", pan_fine: str = "3") -> str:
    return f"""
joystick:
  name_contains: panel
  path: /dev/input/fake-a
  repeat_hz: 20
  pan: {{code: {pan_code}, fine_code: {pan_fine}, deadzone: 0, expo: 0}}
  tilt: {{code: 1, fine_code: 4, deadzone: 0, expo: 0}}
  zoom: {{code: 2, fine_code: 5, deadzone: 0, expo: 0}}
cameras:
  - id: astra
    protocol: visca_ip
    host: 192.0.2.40
    port: 52381
default_camera: astra
web:
  enabled: true
  host: 127.0.0.1
  port: {port}
  password: change-me-web
buttons: []
"""


def _start(path: Path):
    stop = threading.Event()
    thread = threading.Thread(target=serve, args=(str(path), stop), daemon=True)
    thread.start()
    return stop, thread


def _put_form(port: int, mapping: dict) -> None:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/config.json",
        data=json.dumps(mapping).encode(),
        method="PUT",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request) as response:
        assert response.status == 204


def test_fine_drive_is_slower_than_coarse():
    axis = AxisConfig(code=0, invert=False, deadzone=0, expo=0, fine_code=3)
    watched = {
        0: AbsInfo(value=255, min=0, max=255, fuzz=0, flat=0, resolution=0),
        3: AbsInfo(value=255, min=0, max=255, fuzz=0, flat=0, resolution=0),
    }
    raw = {0: 255, 3: 255}
    coarse = _drive_value(axis, raw, watched, use_fine=False)
    fine = _drive_value(axis, raw, watched, use_fine=True)
    slower = _drive_value(axis, raw, watched, use_fine=True, fine_speed=0.25)
    faster = _drive_value(axis, raw, watched, use_fine=True, fine_speed=0.75)
    assert coarse[1] == 1.0
    assert coarse[3] == 1.0
    assert fine[1] == 1.0
    assert fine[3] == FINE_SPEED
    assert fine[1] * fine[3] < coarse[1] * coarse[3]
    assert slower[3] == 0.25
    assert faster[3] == 0.75
    assert slower[1] * slower[3] < fine[1] * fine[3] < faster[1] * faster[3]


def test_stick_set_follows_the_axis_that_reports(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(_config(8080), encoding="utf-8")
    config = load_config(path)
    tracker = _StickSet()
    tracker.observe(0, config)
    assert tracker.use_fine is False
    tracker.observe(3, config)
    assert tracker.use_fine is True
    tracker.observe(1, config)
    assert tracker.use_fine is False
    tracker.observe(5, config)
    assert tracker.use_fine is True


def test_fine_axis_moves_more_slowly_and_hot_reloads(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    port = _free_port()
    stick = FakeStick(
        "/dev/input/fake-a",
        {0: 128, 1: 128, 2: 128, 3: 128, 4: 128, 5: 128},
    )
    monkeypatch.setattr("ptz_controller.service.open_joystick", lambda config: stick)
    path = tmp_path / "config.yaml"
    path.write_text(_config(port, pan_code="null", pan_fine="null"), encoding="utf-8")
    stop, thread = _start(path)
    try:
        _wait_for(f"http://127.0.0.1:{port}/")
        _wait_until(
            lambda: "joystick open" in caplog.text,
            message="joystick session did not start",
        )
        _wait_until(
            lambda: _state(port)["joystick"]["present"] is True,
            message="open joystick was not reported on /api/state",
        )
        assert _state(port)["joystick"]["name"] == "Fake Panel"
        mapping = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json").read())
        mapping["joystick"]["pan"]["code"] = 0
        mapping["joystick"]["pan"]["fine_code"] = 3
        mapping["joystick"]["tilt"]["code"] = 1
        mapping["joystick"]["tilt"]["fine_code"] = 4
        mapping["joystick"]["zoom"]["code"] = 2
        mapping["joystick"]["zoom"]["fine_code"] = 5
        _put_form(port, mapping)
        stick.push_abs(0, 255)
        _wait_until(
            lambda: _state(port)["axes"]["pan"]["raw"] == 255,
            message="coarse pan raw did not appear after save",
        )
        coarse = _state(port)["axes"]["pan"]
        assert coarse["fine"] is False
        assert coarse["calibrated"] == 1.0
        stick.push_abs(0, 128)
        stick.push_abs(3, 255)
        _wait_until(
            lambda: _state(port)["axes"]["pan"]["fine"] is True
            and _state(port)["axes"]["pan"]["fine_raw"] == 255,
            message="fine pan did not become active",
        )
        fine = _state(port)["axes"]["pan"]
        assert fine["calibrated"] == FINE_SPEED
        assert fine["calibrated"] < coarse["calibrated"]
        stick.push_abs(3, 128)
        stick.push_abs(0, 255)
        _wait_until(
            lambda: _state(port)["axes"]["pan"]["fine"] is False
            and _state(port)["axes"]["pan"]["calibrated"] == 1.0,
            message="coarse pan did not resume after the blue set reported",
        )
        assert thread.is_alive()
        saved = load_config(path)
        assert saved.joystick.pan.fine_code == 3
        assert saved.joystick.tilt.fine_code == 4
        assert saved.joystick.zoom.fine_code == 5
        assert saved.joystick.fine_speed == FINE_SPEED
    finally:
        stop.set()
        thread.join(timeout=3)


def test_fine_speed_applies_to_pan_tilt_and_zoom(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    port = _free_port()
    stick = FakeStick(
        "/dev/input/fake-a",
        {0: 128, 1: 128, 2: 128, 3: 128, 4: 128, 5: 128},
    )
    monkeypatch.setattr("ptz_controller.service.open_joystick", lambda config: stick)
    path = tmp_path / "config.yaml"
    path.write_text(_config(port), encoding="utf-8")
    stop, thread = _start(path)
    try:
        _wait_for(f"http://127.0.0.1:{port}/")
        _wait_until(
            lambda: "joystick open" in caplog.text,
            message="joystick session did not start",
        )
        mapping = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json").read())
        mapping["joystick"]["fine_speed"] = 0.25
        _put_form(port, mapping)
        stick.push_abs(3, 255)
        stick.push_abs(4, 255)
        stick.push_abs(5, 255)
        _wait_until(
            lambda: all(
                _state(port)["axes"][name]["fine"] is True
                and _state(port)["axes"][name]["calibrated"] == 0.25
                for name in ("pan", "tilt", "zoom")
            ),
            message="fine pan, tilt, and zoom did not use the configured multiplier",
        )
        mapping["joystick"]["fine_speed"] = 0.75
        _put_form(port, mapping)
        _wait_until(
            lambda: all(
                _state(port)["axes"][name]["calibrated"] == 0.75
                for name in ("pan", "tilt", "zoom")
            ),
            message="fine pan, tilt, and zoom did not follow the reloaded multiplier",
        )
        saved = load_config(path)
        assert saved.joystick.fine_speed == 0.75
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=3)


def test_legacy_single_axis_session_still_publishes_raw(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    port = _free_port()
    stick = FakeStick("/dev/input/fake-a", {0: 200})
    monkeypatch.setattr("ptz_controller.service.open_joystick", lambda config: stick)
    path = tmp_path / "config.yaml"
    path.write_text(
        f"""
joystick:
  name_contains: panel
  path: /dev/input/fake-a
  repeat_hz: 20
  pan: {{code: 0, deadzone: 0, expo: 0}}
  tilt: {{code: null, deadzone: 0, expo: 0}}
  zoom: {{code: null, deadzone: 0, expo: 0}}
cameras:
  - id: astra
    protocol: visca_ip
    host: 192.0.2.40
    port: 52381
web:
  enabled: true
  host: 127.0.0.1
  port: {port}
  password: change-me-web
buttons: []
""",
        encoding="utf-8",
    )
    stop, thread = _start(path)
    try:
        _wait_for(f"http://127.0.0.1:{port}/api/state")
        _wait_until(
            lambda: _state(port)["axes"]["pan"]["raw"] == 200,
            message="legacy pan raw did not publish",
        )
        pan = _state(port)["axes"]["pan"]
        assert pan["fine_code"] is None
        assert pan["fine"] is False
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=3)
