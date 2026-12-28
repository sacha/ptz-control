import json
import socket
import threading
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest
from evdev import ecodes
from evdev.device import AbsInfo

from ptz_controller.config import AxisConfig, JoystickConfig
from ptz_controller.joystick import DeviceNotFound, _print_device, dump_devices, open_joystick
from ptz_controller.service import _session_timeout, serve

PANEL = "Mad Catz Saitek Side Panel Control Deck"
PANEL_PATH = "/dev/input/event4"


class FakeDevice:
    def __init__(self, abs_caps, key_caps=(288, 289)):
        self.path = PANEL_PATH
        self.name = PANEL
        self.info = SimpleNamespace(vendor=0x0738, product=0x2218, bustype=0x0003, version=0x0111)
        self.fd = 7
        self._abs_caps = list(abs_caps)
        self._key_caps = list(key_caps)
        self.absinfo_calls: list[object] = []
        self.closed = False

    def capabilities(self):
        return {
            ecodes.EV_ABS: list(self._abs_caps),
            ecodes.EV_KEY: list(self._key_caps),
        }

    def absinfo(self, code):
        self.absinfo_calls.append(code)
        if not isinstance(code, int):
            raise TypeError("'tuple' object cannot be interpreted as an integer")
        value = 128 if code == ecodes.ABS_X else 64
        return AbsInfo(value=value, min=0, max=255, fuzz=1, flat=2, resolution=0)

    def close(self):
        self.closed = True

    def read(self):
        return []


def _tuple_caps():
    return [
        (ecodes.ABS_X, AbsInfo(value=128, min=0, max=255, fuzz=1, flat=2, resolution=0)),
        (ecodes.ABS_Y, AbsInfo(value=64, min=0, max=255, fuzz=1, flat=2, resolution=0)),
    ]


def test_print_device_reads_tuple_abs_capabilities(capsys):
    device = FakeDevice(_tuple_caps())
    _print_device(device, {}, ecodes)
    output = capsys.readouterr().out
    assert PANEL in output
    assert "0 ABS_X min=0 max=255 value=128 flat=2 fuzz=1" in output
    assert "1 ABS_Y min=0 max=255 value=64 flat=2 fuzz=1" in output
    assert "288 BTN_JOYSTICK" in output
    assert "289 BTN_THUMB" in output
    assert device.absinfo_calls == []


def test_print_device_reads_integer_abs_capabilities(capsys):
    device = FakeDevice([ecodes.ABS_X, ecodes.ABS_Y])
    _print_device(device, {}, ecodes)
    output = capsys.readouterr().out
    assert "0 ABS_X min=0 max=255 value=128 flat=2 fuzz=1" in output
    assert "1 ABS_Y min=0 max=255 value=64 flat=2 fuzz=1" in output
    assert "288 BTN_JOYSTICK" in output
    assert device.absinfo_calls == [ecodes.ABS_X, ecodes.ABS_Y]


def test_dump_devices_prints_panel_axes_and_buttons(monkeypatch, capsys):
    device = FakeDevice(_tuple_caps())
    monkeypatch.setattr("evdev.list_devices", lambda: [PANEL_PATH])
    monkeypatch.setattr("evdev.InputDevice", lambda path: device)
    monkeypatch.setattr("ptz_controller.joystick.os.set_blocking", lambda fd, blocking: None)

    def stop_follow(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr("ptz_controller.joystick.select.select", stop_follow)
    assert dump_devices() == 0
    output = capsys.readouterr().out
    assert f"--- {PANEL_PATH}" in output
    assert f"name: {PANEL}" in output
    assert "0 ABS_X min=0 max=255 value=128 flat=2 fuzz=1" in output
    assert "1 ABS_Y min=0 max=255 value=64 flat=2 fuzz=1" in output
    assert "288 BTN_JOYSTICK" in output
    assert "live values from 1 device(s)" in output
    assert device.closed is True


def _joystick(path: str | None) -> JoystickConfig:
    axis = AxisConfig(code=None, invert=False, deadzone=0, expo=0)
    return JoystickConfig(
        name_contains="Side Panel",
        path=path,
        repeat_hz=10,
        pan=axis,
        tilt=axis,
        zoom=axis,
    )


def test_open_joystick_rejects_a_directory(tmp_path):
    with pytest.raises(DeviceNotFound, match="directory, not an evdev event node"):
        open_joystick(_joystick(str(tmp_path)))


def test_open_joystick_rejects_a_non_event_node(tmp_path):
    path = tmp_path / "not-an-event"
    path.write_text("nope", encoding="utf-8")
    with pytest.raises(DeviceNotFound, match="not an evdev event node"):
        open_joystick(_joystick(str(path)))


def test_open_joystick_rejects_a_character_device_that_is_not_event():
    with pytest.raises(DeviceNotFound, match="not an evdev event node"):
        open_joystick(_joystick("/dev/null"))


def test_open_joystick_missing_path_is_not_fatal():
    with pytest.raises(DeviceNotFound, match="does not exist"):
        open_joystick(_joystick("/dev/input/event-does-not-exist"))


def test_open_joystick_ioctl_error_becomes_device_not_found(monkeypatch, tmp_path):
    event = tmp_path / "event4"
    event.write_text("", encoding="utf-8")
    monkeypatch.setattr("ptz_controller.joystick._configured_path_error", lambda path: None)

    def boom(path):
        raise OSError(25, "Inappropriate ioctl for device")

    monkeypatch.setattr("evdev.InputDevice", boom)
    with pytest.raises(DeviceNotFound, match="not an evdev event node"):
        open_joystick(_joystick(str(event)))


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
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last_error = exc
            time.sleep(0.05)
    raise AssertionError(f"web server did not start: {last_error}")


def test_session_timeout_stays_at_least_10ms():
    assert _session_timeout(10) == 0.05
    assert _session_timeout(20) == 0.05
    assert _session_timeout(50) == 0.02
    assert _session_timeout(100) == 0.01
    assert _session_timeout(100000) == 0.01
    assert _session_timeout(float("inf")) == 0.05
    assert _session_timeout(float("nan")) == 0.05
    assert _session_timeout(0) == 0.05


def test_wrong_joystick_path_keeps_web_up_and_retries(tmp_path, caplog):
    port = _free_port()
    bad_path = tmp_path / "input-dir"
    bad_path.mkdir()
    config = tmp_path / "config.yaml"
    config.write_text(
        f"""
joystick:
  name_contains: panel
  path: {bad_path}
  pan: {{code: null, deadzone: 0, expo: 0}}
  tilt: {{code: null, deadzone: 0, expo: 0}}
  zoom: {{code: null, deadzone: 0, expo: 0}}
serial:
  - {{port: /dev/ttyUSB0, baud: 2400}}
cameras:
  - {{id: cam2, protocol: pelco_d, address: 2, port: /dev/ttyUSB0}}
web:
  enabled: true
  host: 127.0.0.1
  port: {port}
  password: change-me-web
""",
        encoding="utf-8",
    )
    stop = threading.Event()
    thread = threading.Thread(target=serve, args=(str(config), stop), daemon=True)
    thread.start()
    try:
        page = _wait_for(f"http://127.0.0.1:{port}/").decode()
        assert "PTZ controller" in page
        state = json.loads(_wait_for(f"http://127.0.0.1:{port}/api/state"))
        assert state["control_enabled"] is True
        time.sleep(0.3)
        assert thread.is_alive()
        assert "directory, not an evdev event node" in caplog.text
        assert str(bad_path) in caplog.text
        assert state["joystick"]["present"] is False
    finally:
        stop.set()
        thread.join(timeout=3)
        assert not thread.is_alive()
