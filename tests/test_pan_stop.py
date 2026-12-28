import json
import os
import pty
import socket
import threading
import time
import urllib.request
from types import SimpleNamespace

from evdev import ecodes
from evdev.device import AbsInfo

from ptz_controller.service import serve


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


def _wait_until(predicate, timeout: float = 5.0, message: str = "condition not met"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except Exception:
            pass
        time.sleep(0.04)
    raise AssertionError(message)


def _state(port: int) -> dict:
    return json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state").read())


def _decoded(port: int) -> list[str]:
    payload = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/serial").read())
    return [event.get("decoded", "") for event in payload["events"]]


def test_pan_reverse_then_center_emits_pelco_stop_on_the_monitor(tmp_path, monkeypatch):
    master, slave = pty.openpty()
    serial_path = os.ttyname(slave)
    os.close(slave)
    web_port = _free_port()
    udp_port = _free_port()
    stick = FakeStick("/dev/input/fake-a", {0: 128, 1: 128, 2: 128})
    monkeypatch.setattr("ptz_controller.service.open_joystick", lambda config: stick)
    path = tmp_path / "config.yaml"
    path.write_text(
        f"""
joystick:
  name_contains: panel
  path: /dev/input/fake-a
  repeat_hz: 2
  pan: {{code: 0, deadzone: 0.08, expo: 0}}
  tilt: {{code: 1, deadzone: 0.08, expo: 0}}
  zoom: {{code: 2, deadzone: 0.10, expo: 0}}
serial:
  - {{port: {serial_path}, baud: 2400}}
cameras:
  - id: cam2
    protocol: pelco_d
    address: 2
    port: {serial_path}
default_camera: cam2
station:
  id: pi-1
  serial_owner: pi-1
  serial_host: 127.0.0.1
  serial_port: {udp_port}
  listen_host: 127.0.0.1
  hold_seconds: 0.2
  secret: change-me-station
web:
  enabled: true
  host: 127.0.0.1
  port: {web_port}
  password: change-me-web
buttons: []
""",
        encoding="utf-8",
    )
    stop = threading.Event()
    thread = threading.Thread(target=serve, args=(str(path), stop), daemon=True)
    thread.start()
    try:
        _wait_until(
            lambda: _state(web_port)["axes"]["pan"]["raw"] == 128,
            message="joystick session did not publish a centered pan axis",
        )
        stick.push_abs(0, 0)
        _wait_until(
            lambda: any("pan left" in item for item in _decoded(web_port)),
            message="pan left was not written to the serial monitor",
        )
        stick.push_abs(0, 255)
        _wait_until(
            lambda: any("pan right" in item for item in _decoded(web_port)),
            message="pan reverse was not written to the serial monitor",
        )
        # Hold the reversed pan until the lease expires, then release. The
        # stick display centers either way; Pelco must still get a stop.
        time.sleep(0.3)
        stick.push_abs(0, 128)
        _wait_until(
            lambda: _state(web_port)["axes"]["pan"]["calibrated"] == 0.0,
            message="web joystick view did not show the stick centered",
        )
        _wait_until(
            lambda: _decoded(web_port) and _decoded(web_port)[-1].endswith(" stop"),
            message="Pelco stop was not emitted on the serial monitor after reverse and center",
        )
        decoded = _decoded(web_port)
        last_pan = max(index for index, item in enumerate(decoded) if "pan " in item)
        last_stop = max(index for index, item in enumerate(decoded) if item.endswith(" stop"))
        assert last_stop > last_pan
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=3)
        os.close(master)
        stick.close()
