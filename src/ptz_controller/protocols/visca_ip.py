"""Sony VISCA over IP.

From the ILME-FR7 VISCA Command List (overview of VISCA over IP): UDP port
52381, an 8-byte big-endian header, then the VISCA payload (1..16 bytes).

  bytes 0-1  payload type
             0x0100 command, 0x0110 inquiry, 0x0111 reply,
             0x0120 device setting, 0x0200 control, 0x0201 control reply
  bytes 2-3  payload length
  bytes 4-7  sequence number

The command-list byte table stores 0x0100 as 0x01, 0x00. The PDF also says
"LSB first"; that note disagrees with the byte table, and the byte table is
what cameras and other controllers use.

The controller sends control command 0x01 (RESET) to set the camera's
sequence number back to 0, then numbers commands from 1. On VISCA over IP the
camera address byte is fixed at 0x81.
"""

from __future__ import annotations

import logging
import socket
import struct
from collections.abc import Callable

from ptz_controller.protocols.base import Motion
from ptz_controller.protocols.visca import ViscaSerial
from ptz_controller.protocols.visca_profiles import GENERIC, ViscaProfile

logger = logging.getLogger(__name__)

PAYLOAD_COMMAND = 0x0100
PAYLOAD_INQUIRY = 0x0110
PAYLOAD_REPLY = 0x0111
PAYLOAD_DEVICE_SETTING = 0x0120
PAYLOAD_CONTROL = 0x0200
PAYLOAD_CONTROL_REPLY = 0x0201
CONTROL_RESET = b"\x01"
DEFAULT_PORT = 52381
SEND_COPIES = 3


def encode_packet(payload: bytes, sequence: int, payload_type: int = PAYLOAD_COMMAND) -> bytes:
    if not 1 <= len(payload) <= 16:
        raise ValueError(f"VISCA over IP payload must be 1..16 bytes, got {len(payload)}")
    if not 0 <= sequence <= 0xFFFFFFFF:
        raise ValueError(f"sequence out of range: {sequence}")
    if not 0 <= payload_type <= 0xFFFF:
        raise ValueError(f"payload type out of range: {payload_type}")
    return struct.pack(">HHI", payload_type, len(payload), sequence) + payload


class ViscaIP(ViscaSerial):
    name = "visca-ip"

    def __init__(
        self,
        host: str,
        port: int = DEFAULT_PORT,
        *,
        socket_factory: Callable[[], socket.socket] | None = None,
        pan_speed_max: int = 0x18,
        tilt_speed_max: int = 0x14,
        zoom_speed_max: int = 7,
        profile: ViscaProfile = GENERIC,
    ) -> None:
        super().__init__(
            address=1,
            writer=self._send_command,
            pan_speed_max=pan_speed_max,
            tilt_speed_max=tilt_speed_max,
            zoom_speed_max=zoom_speed_max,
            profile=profile,
        )
        self.host = host
        self.ip_port = port
        self._socket_factory = socket_factory or _udp_socket
        self._sock: socket.socket | None = None
        self._seq = 1

    @property
    def ready(self) -> bool:
        return self._sock is not None

    def start(self) -> None:
        if self._sock is not None:
            return
        sock = self._socket_factory()
        reset = encode_packet(CONTROL_RESET, 0, PAYLOAD_CONTROL)
        try:
            logger.info("visca-ip reset host=%s port=%s", self.host, self.ip_port)
            self._sendto(sock, reset)
        except Exception:
            sock.close()
            raise
        self._sock = sock
        self._seq = 1

    def close(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    def _send_command(self, payload: bytes) -> None:
        self._send(payload, PAYLOAD_COMMAND)

    def _send(self, payload: bytes, payload_type: int) -> None:
        if self._sock is None:
            raise RuntimeError("VISCA over IP socket is not open")
        sequence = 0 if payload_type == PAYLOAD_CONTROL else self._seq
        packet = encode_packet(payload, sequence, payload_type)
        logger.debug("visca-ip %s", packet.hex())
        try:
            self._sendto(self._sock, packet)
        except OSError:
            self.close()
            raise
        if payload_type != PAYLOAD_CONTROL:
            nxt = self._seq + 1
            if nxt > 0xFFFFFFFF:
                reset = encode_packet(CONTROL_RESET, 0, PAYLOAD_CONTROL)
                self._sendto(self._sock, reset)
                self._seq = 1
            else:
                self._seq = nxt

    def _sendto(self, sock: object, packet: bytes) -> None:
        last_error: OSError | None = None
        sent = False
        for _ in range(SEND_COPIES):
            try:
                sock.sendto(packet, (self.host, self.ip_port))
                sent = True
            except OSError as exc:
                last_error = exc
        if not sent:
            assert last_error is not None
            raise last_error

    def apply(self, motion: Motion, *, stop_axes: bool = False) -> None:
        # ViscaSerial.apply emits through the writer set to _send_command.
        super().apply(motion, stop_axes=stop_axes)


def _udp_socket() -> socket.socket:
    return socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
