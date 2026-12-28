import base64
import json
import os
import socket
import struct
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from ptz_controller.config import load_config
from ptz_controller.runtime import LiveState
from ptz_controller.web import _handler
from ptz_controller.ws import accept_key

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "config.example.yaml"


def _serve(live: LiveState):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(live))
    thread = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.2), daemon=True)
    thread.start()
    return httpd, httpd.server_address[1]


class _WsClient:
    def __init__(self, sock: socket.socket, pending: bytes = b"") -> None:
        self.sock = sock
        self.pending = bytearray(pending)

    def close(self) -> None:
        self.sock.close()

    def recv_exact(self, size: int) -> bytes:
        while len(self.pending) < size:
            piece = self.sock.recv(max(4096, size - len(self.pending)))
            if not piece:
                raise AssertionError("websocket closed while reading")
            self.pending.extend(piece)
        data = bytes(self.pending[:size])
        del self.pending[:size]
        return data


def _read_http_headers(sock: socket.socket) -> tuple[str, bytes]:
    data = bytearray()
    while b"\r\n\r\n" not in data:
        piece = sock.recv(4096)
        if not piece:
            raise AssertionError("websocket handshake closed")
        data.extend(piece)
        if len(data) > 8192:
            raise AssertionError("websocket handshake headers too large")
    header, _, rest = data.partition(b"\r\n\r\n")
    return header.decode("iso-8859-1"), bytes(rest)


def _basic() -> str:
    import base64

    token = base64.b64encode(b"ptz:change-me-web").decode("ascii")
    return token


def _ws_connect(port: int) -> _WsClient:
    sock = socket.create_connection(("127.0.0.1", port), timeout=2)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    request = (
        f"GET /ws HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        f"Upgrade: websocket\r\n"
        f"Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        f"Sec-WebSocket-Version: 13\r\n"
        f"Authorization: Basic {_basic()}\r\n"
        f"\r\n"
    )
    sock.sendall(request.encode("ascii"))
    headers, rest = _read_http_headers(sock)
    assert headers.startswith("HTTP/1.1 101")
    assert f"Sec-WebSocket-Accept: {accept_key(key)}" in headers
    sock.settimeout(2)
    return _WsClient(sock, rest)


def _ws_recv_json(client: _WsClient) -> dict:
    header = client.recv_exact(2)
    opcode = header[0] & 0x0F
    length = header[1] & 0x7F
    assert opcode == 1
    assert header[1] & 0x80 == 0
    if length == 126:
        length = struct.unpack("!H", client.recv_exact(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", client.recv_exact(8))[0]
    payload = client.recv_exact(length)
    return json.loads(payload.decode("utf-8"))


def _live(tmp_path) -> LiveState:
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    return LiveState(load_config(path), path)


def test_debug_page_script_opens_one_websocket_and_does_not_poll(tmp_path):
    live = _live(tmp_path)
    httpd, port = _serve(live)
    try:
        script = urllib.request.urlopen(f"http://127.0.0.1:{port}/app.js").read().decode()
        assert script.count("new WebSocket") == 1
        assert script.count("startLive();") == 1
        assert "function startLive()" in script
        assert "if (liveStarted) return;" in script
        assert 'fetch("/api/state")' not in script
        assert 'fetch("/api/serial")' not in script
        assert "setInterval" not in script
        assert "poll()" not in script
        show_tab = script.split("function showTab(name)", 1)[1].split(
            "function serialPortChoices", 1
        )[0]
        assert "WebSocket" not in show_tab
        assert "startLive" not in show_tab
        assert "/api/state" not in show_tab
        assert "/api/serial" not in show_tab
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_websocket_sends_state_and_serial_without_client_request(tmp_path):
    live = _live(tmp_path)
    live.set_axes({"pan": 400, "tilt": None, "zoom": None}, {"pan": 0.0, "tilt": 0.0, "zoom": 0.0})
    live.serial_monitor.note_tx("/dev/ttyUSB0", bytes.fromhex("ff010000000001"))
    httpd, port = _serve(live)
    sock = None
    try:
        sock = _ws_connect(port)
        payload = _ws_recv_json(sock)
        assert payload["type"] == "live"
        assert payload["state"]["axes"]["pan"]["raw"] == 400
        assert payload["state"]["joystick"]["panel"] is True
        assert payload["state"]["joystick"]["labels"]["304"] == "Button 1"
        assert payload["serial"]["events"]
        assert payload["serial"]["events"][-1]["direction"] == "tx"
        live.set_axes(
            {"pan": 512, "tilt": None, "zoom": None},
            {"pan": 0.2, "tilt": 0.0, "zoom": 0.0},
        )
        updated = _ws_recv_json(sock)
        assert updated["state"]["axes"]["pan"]["raw"] == 512
        live.set_joystick(
            present=True,
            name="Mad Catz Saitek Side Panel Control Deck",
            vendor=0x0738,
            product=0x2218,
        )
        present = _ws_recv_json(sock)
        assert present["state"]["joystick"]["present"] is True
        assert present["state"]["joystick"]["name"] == "Mad Catz Saitek Side Panel Control Deck"
        live.serial_monitor.note_tx("/dev/ttyUSB0", bytes.fromhex("ff010000200021"))
        serial = _ws_recv_json(sock)
        assert len(serial["serial"]["events"]) >= 2
        state = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state"))
        serial_http = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/serial"))
        assert state["axes"]["pan"]["raw"] == 512
        assert serial_http["events"]
    finally:
        if sock is not None:
            sock.close()
        httpd.shutdown()
        httpd.server_close()


def test_two_pages_each_get_one_socket_and_tab_switch_is_client_only(tmp_path):
    live = _live(tmp_path)
    httpd, port = _serve(live)
    first = None
    second = None
    try:
        first = _ws_connect(port)
        second = _ws_connect(port)
        _ws_recv_json(first)
        _ws_recv_json(second)
        hub = httpd.RequestHandlerClass.live_hub
        assert hub.client_count() == 2
        live.set_selected("cam2")
        assert _ws_recv_json(first)["state"]["selected_camera"] == "cam2"
        assert _ws_recv_json(second)["state"]["selected_camera"] == "cam2"
        assert hub.client_count() == 2
    finally:
        if first is not None:
            first.close()
        if second is not None:
            second.close()
        httpd.shutdown()
        httpd.server_close()


def test_websocket_push_does_not_scan_devices(tmp_path, monkeypatch):
    live = _live(tmp_path)

    def boom(*_args, **_kwargs):
        raise AssertionError("live update scanned devices")

    monkeypatch.setattr("ptz_controller.joystick.list_joysticks", boom)
    monkeypatch.setattr("ptz_controller.joystick.joystick_choices", boom)
    monkeypatch.setattr("ptz_controller.web.joystick_choices", boom)
    monkeypatch.setattr("ptz_controller.serial_port.list_serial_ports", boom)
    monkeypatch.setattr("ptz_controller.serial_port.serial_port_choices", boom)
    monkeypatch.setattr("ptz_controller.web.serial_port_choices", boom)
    httpd, port = _serve(live)
    sock = None
    try:
        sock = _ws_connect(port)
        started = time.monotonic()
        payload = _ws_recv_json(sock)
        live.set_axes(
            {"pan": 220, "tilt": None, "zoom": None},
            {"pan": 0.1, "tilt": 0.0, "zoom": 0.0},
        )
        updated = _ws_recv_json(sock)
        elapsed = time.monotonic() - started
        assert payload["state"]["joystick"]["present"] is False
        assert updated["state"]["axes"]["pan"]["raw"] == 220
        assert elapsed < 1.0
    finally:
        if sock is not None:
            sock.close()
        httpd.shutdown()
        httpd.server_close()


def test_plain_get_ws_is_rejected(tmp_path):
    live = _live(tmp_path)
    httpd, port = _serve(live)
    try:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/ws")
            raise AssertionError("plain GET /ws was accepted")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
    finally:
        httpd.shutdown()
        httpd.server_close()
