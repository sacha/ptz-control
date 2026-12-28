import json
import logging
import os
import pty
import socket
import threading
import time
import urllib.request

from evdev.device import AbsInfo

from ptz_controller.cameras import build_cameras
from ptz_controller.config import CameraConfig, SerialPortConfig
from ptz_controller.serial_monitor import SerialMonitor
from ptz_controller.service import serve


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


def _camera(camera_id: str, address: int, port: str) -> CameraConfig:
    return CameraConfig(
        camera_id,
        "pelco_d",
        address,
        "",
        port,
        2400,
        0,
        63,
        63,
        3,
        2,
    )


def _open_pty() -> tuple[int, str]:
    master, slave = pty.openpty()
    path = os.ttyname(slave)
    os.close(slave)
    return master, path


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


def test_closed_bank_retry_does_not_keep_the_shared_serial_lock():
    master, port = _open_pty()
    monitor = SerialMonitor()
    serial_ports = (SerialPortConfig(port=port, baud=2400),)
    cameras = [_camera("cam2", 2, port), _camera("cam3", 3, port)]
    old = build_cameras(cameras, serial_ports, monitor)
    new = None
    try:
        old.start()
        assert old.devices["cam2"].ready
        assert old.devices["cam3"].ready
        old.close()
        old._last_ensure = 0.0
        old.ensure_started()
        assert not old.devices["cam2"].ready
        assert not old.devices["cam3"].ready
        new = build_cameras(cameras, serial_ports, monitor)
        new.start()
        assert new.devices["cam2"].ready
        assert new.devices["cam3"].ready
        new._last_ensure = 0.0
        new.ensure_started()
        assert new.devices["cam2"].ready
        assert new.devices["cam3"].ready
    finally:
        old.close()
        if new is not None:
            new.close()
        os.close(master)


def test_retry_during_reload_does_not_block_shared_serial_cameras():
    master, port = _open_pty()
    monitor = SerialMonitor()
    serial_ports = (SerialPortConfig(port=port, baud=2400),)
    cameras = [_camera("cam2", 2, port), _camera("cam3", 3, port)]
    old = build_cameras(cameras, serial_ports, monitor)
    current = {"bank": old}
    stop = threading.Event()
    errors: list[BaseException] = []

    def retry() -> None:
        while not stop.is_set():
            bank = current["bank"]
            bank._last_ensure = 0.0
            try:
                bank.ensure_started()
            except BaseException as exc:
                errors.append(exc)
                return

    worker = threading.Thread(target=retry, daemon=True)
    new = None
    try:
        old.start()
        worker.start()
        time.sleep(0.05)
        old.close()
        new = build_cameras(cameras, serial_ports, monitor)
        current["bank"] = new
        new.start()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if new.devices["cam2"].ready and new.devices["cam3"].ready:
                break
            time.sleep(0.02)
        assert new.devices["cam2"].ready
        assert new.devices["cam3"].ready
        assert errors == []
        assert not old.devices["cam2"].ready
        assert not old.devices["cam3"].ready
    finally:
        stop.set()
        worker.join(timeout=1)
        old.close()
        if new is not None:
            new.close()
        os.close(master)


def test_config_save_reloads_cameras_that_share_one_serial_port(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    master, serial_path = _open_pty()
    web_port = _free_port()
    stick = FakeStick("/dev/input/fake-a", {0: 128})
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
serial:
  - {{port: {serial_path}, baud: 2400}}
cameras:
  - id: cam2
    protocol: pelco_d
    address: 2
    port: {serial_path}
  - id: cam3
    protocol: pelco_d
    address: 3
    port: {serial_path}
default_camera: cam2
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
        _wait_for(f"http://127.0.0.1:{web_port}/api/state")
        for baud in (9600, 2400, 4800, 2400, 9600, 2400):
            mapping = json.load(
                urllib.request.urlopen(f"http://127.0.0.1:{web_port}/api/config.json")
            )
            mapping["serial"][0]["baud"] = baud
            request = urllib.request.Request(
                f"http://127.0.0.1:{web_port}/api/config.json",
                data=json.dumps(mapping).encode(),
                method="PUT",
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(request) as response:
                assert response.status == 204
        time.sleep(2.2)
        assert "Could not exclusively lock" not in caplog.text
        assert "camera retry failed" not in caplog.text
        assert "camera failed to start" not in caplog.text
        assert thread.is_alive()
        assert caplog.text.count("serial open") >= 2
    finally:
        stop.set()
        thread.join(timeout=3)
        os.close(master)
