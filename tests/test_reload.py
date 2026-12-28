import json
import logging
import socket
import threading
import time
import urllib.request
from pathlib import Path

from evdev.device import AbsInfo

from ptz_controller.service import _axis_value, _raw_values, serve
from ptz_controller.station_proto import encode_poll

STATION_SECRET = "change-me-station"


class FakeStick:
    def __init__(self, path: str, values: dict[int, int]) -> None:
        self._rx, self._tx = socket.socketpair()
        self.fd = self._rx.fileno()
        self.path = path
        self.name = "Fake Panel"
        self.values = dict(values)
        self.closed = False

    def absinfo(self, code):
        if code not in self.values:
            raise OSError(22, "Invalid argument")
        return AbsInfo(value=self.values[code], min=0, max=255, fuzz=0, flat=0, resolution=0)

    def read(self):
        return []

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


def _free_udp_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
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


def _config(
    port: int,
    *,
    path: str = "/dev/input/fake-a",
    pan_code: str = "null",
    cameras: str | None = None,
    serial: str | None = None,
    station: str | None = None,
    buttons: str | None = None,
    web_port: int | None = None,
) -> str:
    camera_block = cameras or """
  - id: astra
    protocol: visca_ip
    host: 192.0.2.40
    port: 52381
"""
    serial_block = "" if serial is None else f"serial:\n{serial}\n"
    station_block = "" if station is None else f"station:\n{station}\n"
    button_block = "buttons: []\n" if buttons is None else f"buttons:\n{buttons}\n"
    listen_port = port if web_port is None else web_port
    return f"""
joystick:
  name_contains: panel
  path: {path}
  repeat_hz: 20
  pan: {{code: {pan_code}, deadzone: 0, expo: 0}}
  tilt: {{code: null, deadzone: 0, expo: 0}}
  zoom: {{code: null, deadzone: 0, expo: 0}}
{serial_block}cameras:
{camera_block}
default_camera: astra
{station_block}web:
  enabled: true
  host: 127.0.0.1
  port: {listen_port}
  password: change-me-web
{button_block}"""


def _start(path: Path):
    stop = threading.Event()
    thread = threading.Thread(target=serve, args=(str(path), stop), daemon=True)
    thread.start()
    return stop, thread


def _put_yaml(port: int, text: str) -> None:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/config",
        data=text.encode(),
        method="PUT",
    )
    with urllib.request.urlopen(request) as response:
        assert response.status == 204


def _put_form(port: int, mapping: dict) -> None:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/config.json",
        data=json.dumps(mapping).encode(),
        method="PUT",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request) as response:
        assert response.status == 204


def test_raw_values_follow_newly_watched_axis():
    watched = {0: AbsInfo(value=128, min=0, max=255, fuzz=0, flat=0, resolution=0)}
    raw = _raw_values(watched, {})
    assert raw == {0: 128}
    axis = type("Axis", (), {"code": 0, "invert": False, "center": None})()
    assert _axis_value(axis, raw, watched)[0] == 128
    assert _axis_value(axis, {}, watched)[0] == 128


def test_saving_new_axis_code_does_not_crash_and_publishes_raw(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    port = _free_port()
    stick = FakeStick("/dev/input/fake-a", {0: 200})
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
        state = _state(port)
        assert state["axes"]["pan"]["raw"] is None
        _put_yaml(port, _config(port, pan_code="0"))
        _wait_until(
            lambda: _state(port)["axes"]["pan"]["raw"] == 200,
            message="pan raw did not appear after axis code save",
        )
        assert thread.is_alive()
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        mapping["joystick"]["tilt"]["code"] = 1
        stick.values[1] = 40
        _put_form(port, mapping)
        _wait_until(
            lambda: _state(port)["axes"]["tilt"]["raw"] == 40,
            message="tilt raw did not appear after form save",
        )
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=3)


def test_joystick_path_change_reopens_without_restart(tmp_path, monkeypatch):
    port = _free_port()
    first = FakeStick("/dev/input/fake-a", {0: 11})
    second = FakeStick("/dev/input/fake-b", {0: 22})
    devices = {first.path: first, second.path: second}

    def open_fake(config):
        return devices[config.path]

    monkeypatch.setattr("ptz_controller.service.open_joystick", open_fake)
    path = tmp_path / "config.yaml"
    path.write_text(_config(port, pan_code="0"), encoding="utf-8")
    stop, thread = _start(path)
    try:
        _wait_for(f"http://127.0.0.1:{port}/")
        _wait_until(
            lambda: _state(port)["axes"]["pan"]["raw"] == 11,
            message="first joystick path did not publish pan",
        )
        _put_yaml(port, _config(port, path=second.path, pan_code="0"))
        _wait_until(lambda: first.closed, message="old joystick was not closed")
        _wait_until(
            lambda: _state(port)["axes"]["pan"]["raw"] == 22,
            message="new joystick path did not publish pan",
        )
        assert thread.is_alive()
        assert second.closed is False
    finally:
        stop.set()
        thread.join(timeout=3)


def test_camera_serial_and_button_saves_reload_running_service(tmp_path, monkeypatch):
    port = _free_port()
    stick = FakeStick("/dev/input/fake-a", {0: 128})
    monkeypatch.setattr("ptz_controller.service.open_joystick", lambda config: stick)
    built: list[tuple] = []
    original = __import__("ptz_controller.service", fromlist=["build_cameras"]).build_cameras

    def wrapped(cameras, serial_ports=(), monitor=None):
        built.append((tuple(camera.id for camera in cameras), tuple(serial_ports)))
        return original(cameras, serial_ports, monitor)

    monkeypatch.setattr("ptz_controller.service.build_cameras", wrapped)
    path = tmp_path / "config.yaml"
    cameras = """
  - id: astra
    protocol: visca_ip
    host: 192.0.2.40
    port: 52381
  - id: cam2
    protocol: pelco_d
    address: 2
    port: /dev/ttyUSB0
"""
    serial = "  - {port: /dev/ttyUSB0, baud: 2400}\n"
    path.write_text(
        _config(port, cameras=cameras, serial=serial, pan_code="0"),
        encoding="utf-8",
    )
    stop, thread = _start(path)
    try:
        _wait_for(f"http://127.0.0.1:{port}/api/state")
        _wait_until(lambda: built, message="cameras were not built at start")
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        mapping["serial"][0]["baud"] = 9600
        mapping["cameras"].append(
            {
                "id": "cam3",
                "protocol": "pelco_d",
                "address": 3,
                "port": "/dev/ttyUSB0",
            }
        )
        mapping["buttons"] = [
            {
                "name": "home",
                "code": 288,
                "edge": "press",
                "action": "ptz:home",
            }
        ]
        _put_form(port, mapping)
        state = json.loads(_wait_for(f"http://127.0.0.1:{port}/api/state"))
        assert state["cameras"] == ["astra", "cam2", "cam3"]
        assert state["buttons"][0]["code"] == 288
        assert state["restart_required"] is False
        _wait_until(lambda: len(built) >= 2, message="camera bank was not rebuilt")
        ids, serial_ports = built[-1]
        assert ids == ("astra", "cam2", "cam3")
        assert serial_ports[0].baud == 9600
        yaml_text = path.read_text(encoding="utf-8").replace("baud: 9600", "baud: 4800")
        _put_yaml(port, yaml_text)
        _wait_until(lambda: built[-1][1][0].baud == 4800, message="YAML save did not reload serial")
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=3)


def test_step_button_save_reloads_running_service(tmp_path, monkeypatch):
    port = _free_port()
    stick = FakeStick("/dev/input/fake-a", {0: 128})
    monkeypatch.setattr("ptz_controller.service.open_joystick", lambda config: stick)
    path = tmp_path / "config.yaml"
    path.write_text(_config(port, pan_code="0"), encoding="utf-8")
    stop, thread = _start(path)
    try:
        _wait_for(f"http://127.0.0.1:{port}/api/state")
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        mapping["buttons"] = [
            {
                "name": "nudge-pan",
                "code": 288,
                "edge": "press",
                "action": "ptz:pan_up",
                "step": 0.3,
            }
        ]
        _put_form(port, mapping)
        state = json.loads(_wait_for(f"http://127.0.0.1:{port}/api/state"))
        assert state["buttons"][0]["code"] == 288
        assert state["buttons"][0]["action"] == "ptz:pan_up"
        saved = path.read_text(encoding="utf-8")
        assert "step: 0.3" in saved
        yaml_text = saved.replace("step: 0.3", "step: 0.55")
        _put_yaml(port, yaml_text)
        _wait_until(
            lambda: "step: 0.55" in path.read_text(encoding="utf-8"),
            message="YAML save did not keep the new step",
        )
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=3)


def test_station_settings_reload_without_restart(tmp_path, monkeypatch):
    web_port = _free_port()
    udp_port = _free_udp_port()
    next_udp = _free_udp_port()
    stick = FakeStick("/dev/input/fake-a", {0: 128})
    monkeypatch.setattr("ptz_controller.service.open_joystick", lambda config: stick)
    station = f"""
  id: pi-1
  serial_owner: pi-1
  serial_host: 127.0.0.1
  serial_port: {udp_port}
  listen_host: 127.0.0.1
  hold_seconds: 0.4
  secret: change-me-station
"""
    path = tmp_path / "config.yaml"
    path.write_text(_config(web_port, station=station, pan_code="0"), encoding="utf-8")
    stop, thread = _start(path)
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.settimeout(1.0)
    try:
        _wait_for(f"http://127.0.0.1:{web_port}/api/state")
        probe.sendto(encode_poll("pi-2", 0, STATION_SECRET), ("127.0.0.1", udp_port))
        data, _addr = probe.recvfrom(2048)
        assert data.startswith(b"PTZ1")
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{web_port}/api/config.json"))
        mapping["station"]["id"] = "pi-9"
        mapping["station"]["serial_owner"] = "pi-9"
        mapping["station"]["serial_port"] = next_udp
        mapping["station"]["hold_seconds"] = 1.2
        _put_form(web_port, mapping)
        state = json.loads(_wait_for(f"http://127.0.0.1:{web_port}/api/state"))
        assert state["station_id"] == "pi-9"
        assert state["serial_port"] == next_udp
        assert state["owns_serial"] is True
        assert state["restart_required"] is False
        probe.sendto(encode_poll("pi-2", 0, STATION_SECRET), ("127.0.0.1", next_udp))
        data, _addr = probe.recvfrom(2048)
        assert data.startswith(b"PTZ1")
        probe.settimeout(0.3)
        probe.sendto(encode_poll("pi-2", 0, STATION_SECRET), ("127.0.0.1", udp_port))
        try:
            probe.recvfrom(2048)
            raise AssertionError("old station UDP port still answered")
        except TimeoutError:
            pass
        assert thread.is_alive()
    finally:
        probe.close()
        stop.set()
        thread.join(timeout=3)


def test_web_bind_change_still_requires_restart(tmp_path, monkeypatch):
    port = _free_port()
    stick = FakeStick("/dev/input/fake-a", {0: 128})
    monkeypatch.setattr("ptz_controller.service.open_joystick", lambda config: stick)
    path = tmp_path / "config.yaml"
    path.write_text(_config(port, pan_code="0"), encoding="utf-8")
    stop, thread = _start(path)
    try:
        _wait_for(f"http://127.0.0.1:{port}/")
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        mapping["web"]["port"] = port + 1
        _put_form(port, mapping)
        state = json.loads(_wait_for(f"http://127.0.0.1:{port}/api/state"))
        assert state["restart_required"] is True
        page = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode()
        assert "Web bind settings changed" in page
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=3)
