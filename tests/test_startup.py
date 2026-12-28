import json
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from ptz_controller.service import serve

INVALID_PELCO_SERIAL = """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
serial:
  - {port: /dev/ttyUSB0, baud: 2400}
cameras:
  - {id: cam2, protocol: pelco_serial, address: 2, port: /dev/ttyUSB0}
web:
  enabled: true
  host: 127.0.0.1
  port: PORT
  password: change-me-web
"""

VALID_PELCO_D = """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
serial:
  - {port: /dev/ttyUSB0, baud: 2400}
cameras:
  - {id: cam2, protocol: pelco_d, address: 2, port: /dev/ttyUSB0}
web:
  enabled: true
  host: 127.0.0.1
  port: PORT
  password: change-me-web
"""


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


def _start(path: Path):
    stop = threading.Event()
    thread = threading.Thread(target=serve, args=(str(path), stop), daemon=True)
    thread.start()
    return stop, thread


def test_invalid_pelco_serial_config_still_starts_web(tmp_path):
    port = _free_port()
    path = tmp_path / "config.yaml"
    original = INVALID_PELCO_SERIAL.replace("PORT", str(port))
    path.write_text(original, encoding="utf-8")
    stop, thread = _start(path)
    try:
        page = _wait_for(f"http://127.0.0.1:{port}/").decode()
        assert "PTZ controller" in page
        assert 'id="config-error"' in page
        assert "pelco_serial" in path.read_text(encoding="utf-8")
        state = json.loads(_wait_for(f"http://127.0.0.1:{port}/api/state"))
        assert state["control_enabled"] is False
        assert state["config_error"]
        assert "pelco_d" in state["config_error"]
        yaml_text = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config").read().decode()
        assert "protocol: pelco_serial" in yaml_text
        assert "password" not in yaml_text
        assert "change-me-web" not in yaml_text
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json")
            raise AssertionError("invalid form config was served")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
        assert path.read_text(encoding="utf-8") == original
    finally:
        stop.set()
        thread.join(timeout=3)


def test_invalid_yaml_still_starts_web(tmp_path):
    path = tmp_path / "config.yaml"
    original = "joystick: [\n"
    path.write_text(original, encoding="utf-8")
    stop, thread = _start(path)
    try:
        deadline = time.monotonic() + 5.0
        last_error: Exception | None = None
        denied = False
        while time.monotonic() < deadline:
            try:
                urllib.request.urlopen("http://127.0.0.1:8080/", timeout=0.5)
                raise AssertionError("unreadable config opened the web UI")
            except urllib.error.HTTPError as exc:
                assert exc.code == 403
                denied = True
                break
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                last_error = exc
                time.sleep(0.05)
        assert denied, f"web server did not start: {last_error}"
        assert path.read_text(encoding="utf-8") == original
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=3)


def test_invalid_yaml_with_readable_password_allows_repair(tmp_path):
    path = tmp_path / "config.yaml"
    original = (
        "joystick: [\n"
        "web:\n"
        "  enabled: true\n"
        "  host: 127.0.0.1\n"
        "  port: 8080\n"
        "  password: change-me-web\n"
    )
    path.write_text(original, encoding="utf-8")
    stop, thread = _start(path)
    try:
        page = _wait_for("http://127.0.0.1:8080/").decode()
        assert "PTZ controller" in page
        state = json.loads(_wait_for("http://127.0.0.1:8080/api/state"))
        assert state["control_enabled"] is False
        assert state["config_error"]
        yaml_text = urllib.request.urlopen("http://127.0.0.1:8080/api/config").read().decode()
        assert "password" not in yaml_text
        assert path.read_text(encoding="utf-8") == original
        try:
            urllib.request.build_opener().open("http://127.0.0.1:8080/")
            raise AssertionError("repair page opened without the password")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
    finally:
        stop.set()
        thread.join(timeout=3)


def test_saving_valid_config_starts_control_without_restart(tmp_path):
    port = _free_port()
    path = tmp_path / "config.yaml"
    path.write_text(INVALID_PELCO_SERIAL.replace("PORT", str(port)), encoding="utf-8")
    stop, thread = _start(path)
    try:
        _wait_for(f"http://127.0.0.1:{port}/")
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config",
            data=VALID_PELCO_D.replace("PORT", str(port)).encode(),
            method="PUT",
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 204
        state = json.loads(_wait_for(f"http://127.0.0.1:{port}/api/state"))
        assert state["config_error"] is None
        assert state["control_enabled"] is True
        assert "protocol: pelco_d" in path.read_text(encoding="utf-8")
        assert "pelco_serial" not in path.read_text(encoding="utf-8")
    finally:
        stop.set()
        thread.join(timeout=3)
