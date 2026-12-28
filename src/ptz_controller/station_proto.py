"""UDP framing for station-to-serial-owner commands.

Version 1. No authentication and no secret. The serial owner binds the
configured UDP port. Every other station sends here. See the README for the
port and the byte layout.

Motion axes are signed 16-bit values in units of 1/10000, so 0.5 is 5000.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from ptz_controller.actions import REMOTE_ACTIONS

MAGIC = b"PTZ1"
VERSION = 1
KIND_MOTION = 1
KIND_ACTION = 2
KIND_STATUS = 3
KIND_POLL = 4
FLAG_ACTIVE = 0x01
SCALE = 10000
MAX_ID = 32


@dataclass(frozen=True)
class MotionPacket:
    station: str
    seq: int
    camera: str
    active: bool
    pan: float
    tilt: float
    zoom: float
    focus: int
    iris: int


@dataclass(frozen=True)
class ActionPacket:
    station: str
    seq: int
    camera: str
    action: str
    arg: int

    @property
    def active(self) -> bool:
        return True


@dataclass(frozen=True)
class LeaseView:
    camera: str
    owner: str
    hold_ms: int


@dataclass(frozen=True)
class StatusPacket:
    station: str
    leases: tuple[LeaseView, ...]


@dataclass(frozen=True)
class PollPacket:
    station: str
    seq: int


def encode_motion(packet: MotionPacket) -> bytes:
    body = struct.pack(
        ">hhhbb",
        _scaled(packet.pan),
        _scaled(packet.tilt),
        _scaled(packet.zoom),
        _lens(packet.focus),
        _lens(packet.iris),
    )
    return _header(KIND_MOTION, packet.active, packet.station, packet.seq, packet.camera) + body


def encode_action(packet: ActionPacket) -> bytes:
    if packet.action not in REMOTE_ACTIONS:
        raise ValueError(f"unknown station action {packet.action}")
    if not -32768 <= packet.arg <= 32767:
        raise ValueError("action argument out of range")
    name = packet.action.encode("utf-8")
    body = bytes((len(name),)) + name + struct.pack(">h", packet.arg)
    return _header(KIND_ACTION, True, packet.station, packet.seq, packet.camera) + body


def encode_status(station: str, leases: list[LeaseView] | tuple[LeaseView, ...]) -> bytes:
    if len(leases) > 255:
        raise ValueError("too many leases")
    parts = [bytes((len(leases),))]
    for lease in leases:
        if not 0 <= lease.hold_ms <= 65535:
            raise ValueError("hold_ms out of range")
        parts.append(_id(lease.camera, "camera"))
        parts.append(_id(lease.owner, "owner") if lease.owner else bytes((0,)))
        parts.append(struct.pack(">H", lease.hold_ms))
    return _header(KIND_STATUS, False, station, 0, "") + b"".join(parts)


def encode_poll(station: str, seq: int) -> bytes:
    return _header(KIND_POLL, False, station, seq, "")


def encode(packet: MotionPacket | ActionPacket) -> bytes:
    if isinstance(packet, MotionPacket):
        return encode_motion(packet)
    if isinstance(packet, ActionPacket):
        return encode_action(packet)
    raise TypeError(f"cannot encode {type(packet).__name__}")


def decode(data: bytes) -> MotionPacket | ActionPacket | StatusPacket | PollPacket:
    if len(data) < 7 or data[:4] != MAGIC:
        raise ValueError("not a PTZ1 packet")
    version = data[4]
    kind = data[5]
    if version != VERSION:
        raise ValueError(f"unsupported station protocol version {version}")
    flags = data[6]
    offset = 7
    station, offset = _take_id(data, offset, "station", empty_ok=False)
    if offset + 4 > len(data):
        raise ValueError("truncated sequence")
    seq = struct.unpack_from(">I", data, offset)[0]
    offset += 4
    camera, offset = _take_id(data, offset, "camera", empty_ok=True)
    active = bool(flags & FLAG_ACTIVE)
    if kind == KIND_MOTION:
        if not camera:
            raise ValueError("motion packet needs a camera")
        if offset + 8 != len(data):
            raise ValueError("truncated motion packet")
        pan, tilt, zoom, focus, iris = struct.unpack_from(">hhhbb", data, offset)
        for axis in (pan, tilt, zoom):
            if not -SCALE <= axis <= SCALE:
                raise ValueError("axis out of range")
        return MotionPacket(
            station,
            seq,
            camera,
            active,
            pan / SCALE,
            tilt / SCALE,
            zoom / SCALE,
            _lens(focus),
            _lens(iris),
        )
    if kind == KIND_ACTION:
        if not camera:
            raise ValueError("action packet needs a camera")
        if offset >= len(data):
            raise ValueError("truncated action name")
        length = data[offset]
        offset += 1
        if length < 1 or offset + length + 2 != len(data):
            raise ValueError("truncated action packet")
        action = data[offset : offset + length].decode("utf-8")
        arg = struct.unpack_from(">h", data, offset + length)[0]
        if action not in REMOTE_ACTIONS:
            raise ValueError(f"unknown station action {action}")
        return ActionPacket(station, seq, camera, action, arg)
    if kind == KIND_STATUS:
        if camera:
            raise ValueError("status packet has no camera in the header")
        if offset >= len(data):
            raise ValueError("truncated status")
        count = data[offset]
        offset += 1
        leases: list[LeaseView] = []
        for _ in range(count):
            name, offset = _take_id(data, offset, "camera", empty_ok=False)
            owner, offset = _take_id(data, offset, "owner", empty_ok=True)
            if offset + 2 > len(data):
                raise ValueError("truncated lease")
            hold_ms = struct.unpack_from(">H", data, offset)[0]
            offset += 2
            leases.append(LeaseView(name, owner, hold_ms))
        if offset != len(data):
            raise ValueError("trailing bytes")
        return StatusPacket(station, tuple(leases))
    if kind == KIND_POLL:
        if camera or offset != len(data):
            raise ValueError("trailing poll bytes")
        return PollPacket(station, seq)
    raise ValueError(f"unknown station packet kind {kind}")


def _header(kind: int, active: bool, station: str, seq: int, camera: str) -> bytes:
    if not 0 <= seq <= 0xFFFFFFFF:
        raise ValueError("sequence out of range")
    flags = FLAG_ACTIVE if active else 0
    return (
        MAGIC
        + bytes((VERSION, kind, flags))
        + _id(station, "station")
        + struct.pack(">I", seq)
        + (_id(camera, "camera") if camera else bytes((0,)))
    )


def _id(text: str, field: str) -> bytes:
    _check_text(text, field, empty_ok=False)
    raw = text.encode("utf-8")
    return bytes((len(raw),)) + raw


def _take_id(data: bytes, offset: int, field: str, *, empty_ok: bool) -> tuple[str, int]:
    if offset >= len(data):
        raise ValueError(f"truncated {field}")
    length = data[offset]
    offset += 1
    if length > MAX_ID or offset + length > len(data):
        raise ValueError(f"bad {field} length")
    if length == 0:
        if empty_ok:
            return "", offset
        raise ValueError(f"empty {field}")
    try:
        text = data[offset : offset + length].decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{field} is not utf-8") from exc
    _check_text(text, field, empty_ok=False)
    return text, offset + length


def _check_text(text: str, field: str, *, empty_ok: bool) -> None:
    raw = text.encode("utf-8")
    if (not text and not empty_ok) or len(raw) > MAX_ID:
        raise ValueError(f"{field} length must be 1..{MAX_ID} bytes")
    if any(ord(char) < 32 for char in text):
        raise ValueError(f"{field} contains a control character")


def _scaled(value: float) -> int:
    scaled = int(round(float(value) * SCALE))
    if not -SCALE <= scaled <= SCALE:
        raise ValueError("axis out of range")
    return scaled


def _lens(value: int) -> int:
    if value > 0:
        return 1
    if value < 0:
        return -1
    return 0
