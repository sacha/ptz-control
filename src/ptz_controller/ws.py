"""RFC 6455 helpers and a live-update hub for the debug page.

The debug page opens one websocket. The server pushes state and serial
snapshots when the controller state changes. The client does not ask for
updates.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import struct
import threading
from typing import BinaryIO

from ptz_controller.runtime import LiveState

logger = logging.getLogger(__name__)

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
WS_PATH = "/ws"
_MAX_FRAME = 64 * 1024
_OP_CONT = 0x0
_OP_TEXT = 0x1
_OP_CLOSE = 0x8
_OP_PING = 0x9
_OP_PONG = 0xA


def accept_key(key: str) -> str:
    digest = hashlib.sha1((key.strip() + WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def encode_frame(opcode: int, payload: bytes) -> bytes:
    header = bytearray([0x80 | (opcode & 0x0F)])
    length = len(payload)
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    return bytes(header) + payload


def encode_text(text: str) -> bytes:
    return encode_frame(_OP_TEXT, text.encode("utf-8"))


def read_frame(rfile: BinaryIO) -> tuple[int, bytes] | None:
    """Read one websocket frame. Return None on EOF or a protocol error."""

    header = rfile.read(2)
    if len(header) < 2:
        return None
    first, second = header[0], header[1]
    opcode = first & 0x0F
    masked = bool(second & 0x80)
    length = second & 0x7F
    if length == 126:
        extra = rfile.read(2)
        if len(extra) < 2:
            return None
        length = struct.unpack("!H", extra)[0]
    elif length == 127:
        extra = rfile.read(8)
        if len(extra) < 8:
            return None
        length = struct.unpack("!Q", extra)[0]
    if length > _MAX_FRAME:
        return None
    mask = b""
    if masked:
        mask = rfile.read(4)
        if len(mask) < 4:
            return None
    payload = rfile.read(length) if length else b""
    if len(payload) < length:
        return None
    if masked:
        payload = bytes(byte ^ mask[index % 4] for index, byte in enumerate(payload))
    return opcode, payload


def live_payload(live: LiveState) -> str:
    state = live.snapshot()
    state["joystick"] = live.joystick_view()
    return json.dumps({"type": "live", "state": state, "serial": live.serial_view()})


class LiveClient:
    def __init__(self, wfile: BinaryIO) -> None:
        self._wfile = wfile
        self._lock = threading.Lock()
        self.closed = False

    def send_bytes(self, frame: bytes) -> bool:
        with self._lock:
            if self.closed:
                return False
            try:
                self._wfile.write(frame)
                self._wfile.flush()
                return True
            except OSError:
                self.closed = True
                return False

    def send_text(self, text: str) -> bool:
        return self.send_bytes(encode_text(text))

    def send_pong(self, payload: bytes) -> bool:
        return self.send_bytes(encode_frame(_OP_PONG, payload))

    def send_close(self) -> bool:
        return self.send_bytes(encode_frame(_OP_CLOSE, b""))


class LiveHub:
    """Push the latest live snapshot to every connected debug page."""

    def __init__(self, live: LiveState) -> None:
        self.live = live
        self._lock = threading.Lock()
        self._clients: set[LiveClient] = set()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="web-live", daemon=True)
        self._thread.start()

    def add(self, client: LiveClient) -> None:
        with self._lock:
            self._clients.add(client)
        client.send_text(live_payload(self.live))

    def remove(self, client: LiveClient) -> None:
        client.closed = True
        with self._lock:
            self._clients.discard(client)

    def client_count(self) -> int:
        with self._lock:
            return len(self._clients)

    def stop(self) -> None:
        self._stop.set()
        self.live.note_change()

    def _run(self) -> None:
        last = self.live.revision()
        while not self._stop.is_set():
            current = self.live.wait_revision(last, timeout=0.5)
            if self._stop.is_set():
                break
            if current == last:
                continue
            last = current
            with self._lock:
                clients = list(self._clients)
            if not clients:
                continue
            payload = live_payload(self.live)
            dead: list[LiveClient] = []
            for client in clients:
                if not client.send_text(payload):
                    dead.append(client)
            if dead:
                with self._lock:
                    for client in dead:
                        client.closed = True
                        self._clients.discard(client)


def serve_live_socket(handler, hub: LiveHub) -> None:
    """Finish a websocket handshake and keep the connection until it closes."""

    upgrade = handler.headers.get("Upgrade", "")
    connection = handler.headers.get("Connection", "")
    key = handler.headers.get("Sec-WebSocket-Key", "")
    version = handler.headers.get("Sec-WebSocket-Version", "")
    if (
        upgrade.lower() != "websocket"
        or "upgrade" not in connection.lower()
        or not key
        or version != "13"
    ):
        handler._send(400, "text/plain; charset=utf-8", "expected websocket upgrade")
        return
    handler.protocol_version = "HTTP/1.1"
    handler.send_response(101, "Switching Protocols")
    handler.send_header("Upgrade", "websocket")
    handler.send_header("Connection", "Upgrade")
    handler.send_header("Sec-WebSocket-Accept", accept_key(key))
    handler.end_headers()
    client = LiveClient(handler.wfile)
    hub.add(client)
    try:
        while True:
            frame = read_frame(handler.rfile)
            if frame is None:
                break
            opcode, payload = frame
            if opcode == _OP_CLOSE:
                client.send_close()
                break
            if opcode == _OP_PING:
                if not client.send_pong(payload):
                    break
                continue
            if opcode in {_OP_PONG, _OP_CONT, _OP_TEXT}:
                # The page never asks for updates. Ignore client data frames.
                continue
            break
    finally:
        hub.remove(client)
        handler.close_connection = True
