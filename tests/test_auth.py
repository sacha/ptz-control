import json
import socket
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from ptz_controller.arbiter import Arbiter
from ptz_controller.cameras import CameraBank
from ptz_controller.config import load_config
from ptz_controller.protocols.pelco_d import PelcoD
from ptz_controller.runtime import LiveState
from ptz_controller.station import SerialOwner, run_station_socket
from ptz_controller.station_proto import MotionPacket, encode_motion
from ptz_controller.web import _handler

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "config.example.yaml"
PASSWORD = "change-me-web"
SECRET = "change-me-station"


def _serve(live: LiveState):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(live))
    thread = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.2), daemon=True)
    thread.start()
    return httpd, httpd.server_address[1]


def _open(url: str, password: str | None = None, method: str = "GET", data: bytes | None = None):
    request = urllib.request.Request(url, data=data, method=method)
    if password is not None:
        import base64

        token = base64.b64encode(f"ptz:{password}".encode()).decode("ascii")
        request.add_header("Authorization", f"Basic {token}")
    return urllib.request.build_opener().open(request)


def test_unauthenticated_web_requests_are_rejected(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    opener = urllib.request.build_opener()
    try:
        for target in (
            "/",
            "/app.css",
            "/app.js",
            "/api/state",
            "/api/config",
            "/api/config.json",
            "/api/config/backup",
            "/api/serial",
            "/ws",
        ):
            try:
                opener.open(f"http://127.0.0.1:{port}{target}")
                raise AssertionError(f"{target} was accepted without a password")
            except urllib.error.HTTPError as exc:
                assert exc.code == 401
                assert "Basic" in exc.headers.get("WWW-Authenticate", "")
        put = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config",
            data=path.read_bytes(),
            method="PUT",
        )
        try:
            opener.open(put)
            raise AssertionError("config write was accepted without a password")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
        center = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/center",
            data=json.dumps({"axis": "pan"}).encode(),
            method="POST",
        )
        try:
            opener.open(center)
            raise AssertionError("center write was accepted without a password")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
        limit = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/serial-limit",
            data=json.dumps({"serial_limit": 25}).encode(),
            method="PUT",
        )
        try:
            opener.open(limit)
            raise AssertionError("serial limit write was accepted without a password")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_authenticated_web_requests_are_accepted(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        with _open(f"http://127.0.0.1:{port}/", PASSWORD) as response:
            page = response.read().decode()
            assert response.status == 200
        assert "PTZ controller" in page
        assert "This page requires the configured password." in page
        assert 'id="open-access"' not in page
        with _open(f"http://127.0.0.1:{port}/app.js", PASSWORD) as response:
            assert response.status == 200
        with _open(f"http://127.0.0.1:{port}/api/state", PASSWORD) as response:
            state = json.load(response)
        assert state["selected_camera"] == "astra"
        try:
            _open(f"http://127.0.0.1:{port}/", "wrong-password")
            raise AssertionError("wrong password was accepted")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
    finally:
        httpd.shutdown()
        httpd.server_close()


def _assert_open_access(port: int, path: Path) -> None:
    opener = urllib.request.build_opener()
    with opener.open(f"http://127.0.0.1:{port}/") as response:
        page = response.read().decode()
        assert response.status == 200
    assert "PTZ controller" in page
    assert 'id="open-access"' in page
    assert "No web password is set." in page
    assert "Set <code>web.password</code> in the config to require a password." in page
    assert "No password is set." in page
    for target in (
        "/app.css",
        "/app.js",
        "/api/state",
        "/api/config",
        "/api/config.json",
        "/api/config/backup",
        "/api/serial",
    ):
        with opener.open(f"http://127.0.0.1:{port}{target}") as response:
            assert response.status == 200
    css = opener.open(f"http://127.0.0.1:{port}/app.css").read().decode()
    assert ".open-access" in css
    mapping = json.load(opener.open(f"http://127.0.0.1:{port}/api/config.json"))
    mapping["joystick"]["repeat_hz"] = 12
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/config.json",
        data=json.dumps(mapping).encode(),
        method="PUT",
        headers={"Content-Type": "application/json"},
    )
    with opener.open(request) as response:
        assert response.status == 204
    assert load_config(path).joystick.repeat_hz == 12
    limit = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/serial-limit",
        data=json.dumps({"serial_limit": 25}).encode(),
        method="PUT",
        headers={"Content-Type": "application/json"},
    )
    with opener.open(limit) as response:
        assert response.status == 204
    assert load_config(path).web.serial_limit == 25


def test_missing_password_allows_open_web_access(tmp_path):
    path = tmp_path / "config.yaml"
    text = EXAMPLE.read_text(encoding="utf-8").replace("  password: change-me-web\n", "")
    path.write_text(text, encoding="utf-8")
    live = LiveState(load_config(path), path)
    assert live.get_config().web.password is None
    httpd, port = _serve(live)
    try:
        _assert_open_access(port, path)
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_blank_password_allows_open_web_access(tmp_path):
    path = tmp_path / "config.yaml"
    text = EXAMPLE.read_text(encoding="utf-8").replace(
        "  password: change-me-web\n", '  password: ""\n'
    )
    path.write_text(text, encoding="utf-8")
    live = LiveState(load_config(path), path)
    assert live.get_config().web.password is None
    httpd, port = _serve(live)
    try:
        _assert_open_access(port, path)
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_config_reads_omit_password_and_station_secret(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd, port = _serve(live)
    try:
        yaml_text = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config").read().decode()
        backup = urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config/backup").read().decode()
        mapping = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config.json"))
        for blob in (yaml_text, backup):
            assert "change-me-web" not in blob
            assert "change-me-station" not in blob
            assert "password:" not in blob
            assert "secret:" not in blob
        assert "password" not in mapping.get("web", {})
        assert mapping.get("station") is None or "secret" not in mapping["station"]
        mapping["joystick"]["repeat_hz"] = 11
        mapping["web"]["password"] = ""
        mapping["station"]["secret"] = ""
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/config.json",
            data=json.dumps(mapping).encode(),
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 204
        saved = load_config(path)
        assert saved.joystick.repeat_hz == 11
        assert saved.web.password == PASSWORD
        assert saved.station is not None
        assert saved.station.secret == SECRET
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_station_packets_need_the_matching_secret():
    pelco = PelcoD(address=1, writer=(frames := []).append)
    owner = SerialOwner("pi-1", Arbiter(0.4), CameraBank({"cam": pelco}))
    live = LiveState(
        load_config(EXAMPLE),
        "/tmp/ptz-auth-station.yaml",
    )
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(0.5)
    stopped = False
    thread = threading.Thread(
        target=run_station_socket,
        kwargs={
            "sock": sock,
            "owner": owner,
            "live": live,
            "destination": None,
            "stopped": lambda: stopped,
        },
        daemon=True,
    )
    thread.start()
    remote = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    remote.settimeout(0.4)
    packet = MotionPacket("pi-2", 7, "cam", True, 1.0, 0.0, 0.0, 0, 0)
    try:
        remote.sendto(encode_motion(packet, "wrong-secret"), sock.getsockname())
        try:
            remote.recvfrom(2048)
            raise AssertionError("owner replied to a packet with the wrong secret")
        except TimeoutError:
            pass
        assert frames == []
        remote.sendto(
            bytes.fromhex("50545a310101010161000000010363616d1388000000000000"),
            sock.getsockname(),
        )
        try:
            remote.recvfrom(2048)
            raise AssertionError("owner replied to a version 1 packet")
        except TimeoutError:
            pass
        remote.sendto(encode_motion(packet, SECRET), sock.getsockname())
        reply, _addr = remote.recvfrom(2048)
        assert reply.startswith(b"PTZ1")
        deadline = time.monotonic() + 2
        while not frames and time.monotonic() < deadline:
            time.sleep(0.01)
        assert frames and frames[-1][1] == 1
    finally:
        stopped = True
        sock.close()
        remote.close()
        thread.join(timeout=2)
