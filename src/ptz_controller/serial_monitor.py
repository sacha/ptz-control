"""Record serial bytes without taking the port away from camera control.

Transmitted frames are copied after they are written. Received bytes are read
from the same open port when the kernel has data waiting. Decoding is
best-effort: a Pelco-D frame, a Pelco-P frame, a VISCA packet, or unknown.
"""

from __future__ import annotations

import threading
import time
from collections import deque

_PELCO_D_SYNC = 0xFF
_PELCO_D_LEN = 7
_PELCO_P_STX = 0xA0
_PELCO_P_ETX = 0xAF
_PELCO_P_LEN = 8
_VISCA_MAX = 16


class SerialMonitor:
    def __init__(self, limit: int = 50) -> None:
        self._lock = threading.Lock()
        self._limit = limit
        self._events: deque[dict] = deque(maxlen=limit)
        self._rx: dict[str, bytearray] = {}
        self._on_change = None

    def set_on_change(self, callback) -> None:
        self._on_change = callback

    def _notify(self) -> None:
        callback = self._on_change
        if callback is not None:
            callback()

    @property
    def limit(self) -> int:
        with self._lock:
            return self._limit

    def set_limit(self, limit: int) -> None:
        with self._lock:
            if limit == self._limit:
                return
            kept = list(self._events)[-limit:]
            self._limit = limit
            self._events = deque(kept, maxlen=limit)
        self._notify()

    def note_tx(self, port: str, data: bytes) -> None:
        self._record(port, "tx", data, fresh=True)

    def note_rx(self, port: str, data: bytes) -> None:
        if not data:
            return
        with self._lock:
            buffer = self._rx.setdefault(port, bytearray())
            buffer.extend(data)
            frames = take_frames(buffer)
        for protocol, text, chunk in frames:
            self._append(port, "rx", chunk, protocol, text)

    def snapshot(self) -> list[dict]:
        with self._lock:
            return list(self._events)

    def _record(self, port: str, direction: str, data: bytes, *, fresh: bool) -> None:
        if not data:
            return
        if fresh:
            buffer = bytearray(data)
            frames = take_frames(buffer)
            if buffer:
                frames.append(("unknown", "unknown", bytes(buffer)))
        else:
            frames = take_frames(bytearray(data))
        for protocol, text, chunk in frames:
            self._append(port, direction, chunk, protocol, text)

    def _append(self, port: str, direction: str, data: bytes, protocol: str, text: str) -> None:
        event = {
            "time_ms": int(time.time() * 1000),
            "port": port,
            "direction": direction,
            "hex": " ".join(f"{byte:02x}" for byte in data),
            "protocol": protocol,
            "decoded": text,
        }
        with self._lock:
            self._events.append(event)
        self._notify()


def take_frames(buffer: bytearray) -> list[tuple[str, str, bytes]]:
    """Pull complete frames from the front of buffer. Incomplete data stays."""

    frames: list[tuple[str, str, bytes]] = []
    while buffer:
        if buffer[0] == _PELCO_D_SYNC:
            if len(buffer) < _PELCO_D_LEN:
                break
            chunk = bytes(buffer[:_PELCO_D_LEN])
            if _pelco_d_checksum_ok(chunk):
                del buffer[:_PELCO_D_LEN]
                frames.append(("pelco_d", decode_pelco_d(chunk), chunk))
                continue
            frames.append(("unknown", "unknown", bytes([buffer.pop(0)])))
            continue
        if buffer[0] == _PELCO_P_STX:
            if len(buffer) < _PELCO_P_LEN:
                break
            chunk = bytes(buffer[:_PELCO_P_LEN])
            if _pelco_p_checksum_ok(chunk):
                del buffer[:_PELCO_P_LEN]
                frames.append(("pelco_p", decode_pelco_p(chunk), chunk))
                continue
            frames.append(("unknown", "unknown", bytes([buffer.pop(0)])))
            continue
        if _visca_start(buffer[0]):
            end = buffer.find(_PELCO_D_SYNC)
            if end < 2:
                if len(buffer) >= _VISCA_MAX:
                    chunk = bytes(buffer[:_VISCA_MAX])
                    del buffer[:_VISCA_MAX]
                    frames.append(("unknown", "unknown", chunk))
                    continue
                break
            if end > _VISCA_MAX:
                frames.append(("unknown", "unknown", bytes([buffer.pop(0)])))
                continue
            chunk = bytes(buffer[: end + 1])
            del buffer[: end + 1]
            frames.append(("visca", decode_visca(chunk), chunk))
            continue
        unknown = bytearray()
        while (
            buffer
            and buffer[0] != _PELCO_D_SYNC
            and buffer[0] != _PELCO_P_STX
            and not _visca_start(buffer[0])
        ):
            unknown.append(buffer.pop(0))
            if len(unknown) >= _VISCA_MAX:
                break
        if unknown:
            frames.append(("unknown", "unknown", bytes(unknown)))
    return frames


def classify(data: bytes) -> tuple[str, str]:
    """Name the protocol of one buffer and return a short decode."""

    if _pelco_d_checksum_ok(data):
        return "pelco_d", decode_pelco_d(data)
    if _pelco_p_checksum_ok(data):
        return "pelco_p", decode_pelco_p(data)
    visca_len = 3 <= len(data) <= _VISCA_MAX + 1
    if data and _visca_start(data[0]) and data.endswith(b"\xff") and visca_len:
        return "visca", decode_visca(data)
    return "unknown", "unknown"


def decode_pelco_d(frame: bytes) -> str:
    address, cmd1, cmd2, data1, data2 = frame[1], frame[2], frame[3], frame[4], frame[5]
    if cmd1 == 0 and cmd2 in {0x03, 0x05, 0x07, 0x25, 0x27, 0x2D, 0x33}:
        return _pelco_extended("Pelco-D", address, cmd2, data1, data2)
    parts: list[str] = []
    if cmd2 & 0x02:
        parts.append(f"pan right {data1}")
    if cmd2 & 0x04:
        parts.append(f"pan left {data1}")
    if cmd2 & 0x08:
        parts.append(f"tilt up {data2}")
    if cmd2 & 0x10:
        parts.append(f"tilt down {data2}")
    if cmd2 & 0x20:
        parts.append("zoom tele")
    if cmd2 & 0x40:
        parts.append("zoom wide")
    if cmd2 & 0x80:
        parts.append("focus far")
    if cmd1 & 0x01:
        parts.append("focus near")
    if cmd1 & 0x02:
        parts.append("iris open")
    if cmd1 & 0x04:
        parts.append("iris close")
    if not parts:
        parts.append("stop")
    return f"Pelco-D address {address} " + ", ".join(parts)


def decode_pelco_p(frame: bytes) -> str:
    address = frame[1] + 1
    data1, data2, data3, data4 = frame[2], frame[3], frame[4], frame[5]
    if data1 == 0 and data2 in {0x03, 0x05, 0x07, 0x25, 0x27, 0x2D, 0x33}:
        return _pelco_extended("Pelco-P", address, data2, data3, data4)
    parts: list[str] = []
    if data2 & 0x02:
        parts.append(f"pan right {data3}")
    if data2 & 0x04:
        parts.append(f"pan left {data3}")
    if data2 & 0x08:
        parts.append(f"tilt up {data4}")
    if data2 & 0x10:
        parts.append(f"tilt down {data4}")
    if data2 & 0x20:
        parts.append("zoom tele")
    if data2 & 0x40:
        parts.append("zoom wide")
    if data1 & 0x01:
        parts.append("focus far")
    if data1 & 0x02:
        parts.append("focus near")
    if data1 & 0x04:
        parts.append("iris open")
    if data1 & 0x08:
        parts.append("iris close")
    if not parts:
        parts.append("stop")
    return f"Pelco-P address {address} " + ", ".join(parts)


def decode_visca(frame: bytes) -> str:
    address = frame[0] & 0x0F
    body = frame[1:-1]
    kind = _visca_kind(body)
    return f"VISCA address {address} {kind}"


def _pelco_d_checksum_ok(frame: bytes) -> bool:
    if len(frame) != _PELCO_D_LEN or frame[0] != _PELCO_D_SYNC:
        return False
    return (sum(frame[1:6]) & 0xFF) == frame[6]


def _pelco_p_checksum_ok(frame: bytes) -> bool:
    if len(frame) != _PELCO_P_LEN or frame[0] != _PELCO_P_STX or frame[6] != _PELCO_P_ETX:
        return False
    check = 0
    for byte in frame[:7]:
        check ^= byte
    return check == frame[7]


def _visca_start(byte: int) -> bool:
    return (byte & 0xF0) in {0x80, 0x90} and (byte & 0x0F) <= 8


def _pelco_extended(label: str, address: int, cmd2: int, data1: int, data2: int) -> str:
    if cmd2 == 0x03:
        text = f"set preset {data2}"
    elif cmd2 == 0x05:
        text = f"clear preset {data2}"
    elif cmd2 == 0x07 and data2 == 0x22:
        text = "go to zero pan"
    elif cmd2 == 0x07:
        text = f"go to preset {data2}"
    elif cmd2 == 0x25:
        text = f"set zoom speed {data2}"
    elif cmd2 == 0x27:
        text = f"set focus speed {data2}"
    elif cmd2 == 0x2D:
        text = "auto iris"
    else:
        text = f"auto white balance data {data2}"
    if data1:
        text += f" data1 {data1}"
    return f"{label} address {address} {text}"


def _visca_kind(body: bytes) -> str:
    if body[:3] == bytes((0x01, 0x06, 0x01)) and len(body) >= 7:
        pan_dir = {0x01: "left", 0x02: "right", 0x03: "stop"}.get(body[5], "pan")
        tilt_dir = {0x01: "up", 0x02: "down", 0x03: "stop"}.get(body[6], "tilt")
        return f"pan/tilt {pan_dir} {body[3]} {tilt_dir} {body[4]}"
    if body[:3] == bytes((0x01, 0x06, 0x04)):
        return "home"
    if body[:3] == bytes((0x01, 0x04, 0x07)) and len(body) >= 4:
        return f"zoom {body[3]:02x}"
    if body[:3] == bytes((0x01, 0x04, 0x08)) and len(body) >= 4:
        return f"focus {body[3]:02x}"
    if body[:3] == bytes((0x01, 0x04, 0x0B)) and len(body) >= 4:
        return f"iris {body[3]:02x}"
    if body[:3] == bytes((0x01, 0x04, 0x3F)) and len(body) >= 5:
        action = {0: "reset", 1: "set", 2: "recall"}.get(body[3], "memory")
        return f"memory {action} {body[4]}"
    if body[:3] == bytes((0x01, 0x04, 0x35)):
        return "white balance"
    if body[:3] == bytes((0x01, 0x06, 0x06)):
        return "menu"
    if not body:
        return "ack"
    return "command " + " ".join(f"{byte:02x}" for byte in body)
