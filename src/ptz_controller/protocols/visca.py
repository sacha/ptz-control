"""Sony VISCA payloads for serial and, via visca_ip, UDP.

Command bytes follow the classic VISCA command list used by Sony BRC/SRG/EVI
cameras and restated in the ILME-FR7 VISCA command list:

  pan/tilt drive   8x 01 06 01 VV WW 0p 0t FF
  pan/tilt home    8x 01 06 04 FF
  zoom             8x 01 04 07 2p/3p/00 FF   (p = 0..7 variable, 00 stop)
  focus drive      8x 01 04 08 02/03/00 FF
  focus mode       8x 01 04 38 02 auto / 03 manual
  focus one-push   8x 01 04 18 01 FF
  iris             8x 01 04 0B 02 open / 03 close / 00 stop
  white balance    8x 01 04 35 00 auto / 03 one-push mode
  one-push trigger 8x 01 04 10 05 FF
  memory           8x 01 04 3F 00/01/02 pp FF   (reset / set / recall)
  menu             8x 01 06 06 02 on / 03 off
  AE auto          8x 01 04 39 00 FF

Pan direction: 01 left, 02 right, 03 stop.
Tilt direction: 01 up, 02 down, 03 stop.
Sony's published pan speed is 0x01..0x18 and tilt speed 0x01..0x14.
The address nibble is 1..7, so camera 1 is 0x81. Preset pp is sent as given
(0..127). ILME-FR7 stores preset N as byte N-1; set the binding's preset to
the byte the camera expects.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from ptz_controller.protocols.base import Motion
from ptz_controller.serial_port import SerialPool

logger = logging.getLogger(__name__)


def header(address: int) -> int:
    if not 1 <= address <= 7:
        raise ValueError(f"VISCA address must be 1..7, got {address}")
    return 0x80 | address


def _terminated(address: int, body: bytes) -> bytes:
    return bytes((header(address),)) + body + b"\xff"


def pan_tilt(address: int, pan: float, tilt: float, pan_max: int, tilt_max: int) -> bytes:
    pan_dir, pan_speed = _axis(pan, pan_max, positive=0x02, negative=0x01)
    tilt_dir, tilt_speed = _axis(tilt, tilt_max, positive=0x01, negative=0x02)
    return _terminated(
        address,
        bytes((0x01, 0x06, 0x01, pan_speed, tilt_speed, pan_dir, tilt_dir)),
    )


def pan_tilt_stop(address: int) -> bytes:
    return _terminated(address, bytes((0x01, 0x06, 0x01, 0x01, 0x01, 0x03, 0x03)))


def zoom(address: int, value: float, speed_max: int) -> bytes:
    if value == 0.0:
        byte = 0x00
    else:
        speed = int(round(min(1.0, abs(value)) * speed_max))
        speed = max(0, min(speed_max, speed))
        byte = (0x20 if value > 0 else 0x30) | speed
    return _terminated(address, bytes((0x01, 0x04, 0x07, byte)))


def focus_drive(address: int, direction: int) -> bytes:
    # 02 far, 03 near, 00 stop. Standard speed; the panel has no focus axis.
    if direction > 0:
        byte = 0x02
    elif direction < 0:
        byte = 0x03
    else:
        byte = 0x00
    return _terminated(address, bytes((0x01, 0x04, 0x08, byte)))


def iris_drive(address: int, direction: int) -> bytes:
    # 02 open, 03 close, 00 stop.
    if direction > 0:
        byte = 0x02
    elif direction < 0:
        byte = 0x03
    else:
        byte = 0x00
    return _terminated(address, bytes((0x01, 0x04, 0x0B, byte)))


def memory(address: int, opcode: int, preset: int) -> bytes:
    if not 0 <= preset <= 127:
        raise ValueError(f"VISCA preset must be 0..127, got {preset}")
    return _terminated(address, bytes((0x01, 0x04, 0x3F, opcode, preset)))


def _axis(value: float, maximum: int, *, positive: int, negative: int) -> tuple[int, int]:
    if value == 0.0:
        return 0x03, 0x01
    speed = int(round(min(1.0, abs(value)) * maximum))
    speed = max(1, min(maximum, speed))
    return (positive if value > 0 else negative), speed


class ViscaSession:
    """Tracks which stop packets still need to be sent. Transport-agnostic."""

    def __init__(
        self,
        address: int,
        *,
        pan_speed_max: int = 0x18,
        tilt_speed_max: int = 0x14,
        zoom_speed_max: int = 7,
    ) -> None:
        if not 1 <= pan_speed_max <= 127:
            raise ValueError("VISCA pan speed max must be 1..127")
        if not 1 <= tilt_speed_max <= 127:
            raise ValueError("VISCA tilt speed max must be 1..127")
        if not 0 <= zoom_speed_max <= 7:
            raise ValueError("VISCA zoom speed max must be 0..7")
        self.address = address
        self.pan_speed_max = pan_speed_max
        self.tilt_speed_max = tilt_speed_max
        self.zoom_speed_max = zoom_speed_max
        self._axes = False
        self._zoom = False
        self._focus = 0
        self._iris = 0
        self._menu_on = False

    def commands_for(self, motion: Motion, *, stop_axes: bool = False) -> list[bytes]:
        commands: list[bytes] = []
        axes = motion.pan != 0.0 or motion.tilt != 0.0
        if axes:
            commands.append(
                pan_tilt(
                    self.address,
                    motion.pan,
                    motion.tilt,
                    self.pan_speed_max,
                    self.tilt_speed_max,
                )
            )
            self._axes = True
        elif self._axes or stop_axes:
            commands.append(pan_tilt_stop(self.address))
            self._axes = False

        if motion.zoom != 0.0:
            commands.append(zoom(self.address, motion.zoom, self.zoom_speed_max))
            self._zoom = True
        elif self._zoom or stop_axes:
            commands.append(zoom(self.address, 0.0, self.zoom_speed_max))
            self._zoom = False

        if motion.focus != 0:
            commands.append(focus_drive(self.address, motion.focus))
        elif self._focus != 0:
            commands.append(focus_drive(self.address, 0))
        self._focus = motion.focus

        if motion.iris != 0:
            commands.append(iris_drive(self.address, motion.iris))
        elif self._iris != 0:
            commands.append(iris_drive(self.address, 0))
        self._iris = motion.iris
        return commands

    def menu_packet(self, on: bool | None) -> bytes:
        if on is None:
            on = not self._menu_on
        self._menu_on = on
        return _terminated(self.address, bytes((0x01, 0x06, 0x06, 0x02 if on else 0x03)))


class ViscaSerial:
    name = "visca-serial"

    def __init__(
        self,
        address: int = 1,
        writer: Callable[[bytes], None] | None = None,
        *,
        pool: SerialPool | None = None,
        port: str | None = None,
        baud: int = 9600,
        pan_speed_max: int = 0x18,
        tilt_speed_max: int = 0x14,
        zoom_speed_max: int = 7,
    ) -> None:
        self.port = port
        self.baud = baud
        self._writer = writer
        self._pool = pool
        self._held = False
        self._serial = None
        self._session = ViscaSession(
            address,
            pan_speed_max=pan_speed_max,
            tilt_speed_max=tilt_speed_max,
            zoom_speed_max=zoom_speed_max,
        )

    @property
    def ready(self) -> bool:
        return self._writer is not None

    def start(self) -> None:
        if self._held:
            return
        if self._pool is not None:
            if not self.port:
                raise RuntimeError("VISCA serial has no port")
            self._writer = self._pool.acquire(self.port, self.baud)
            self._held = True
            logger.info(
                "visca-serial open port=%s baud=%s address=%s",
                self.port,
                self.baud,
                self._session.address,
            )
            return
        if self._writer is not None:
            return
        if not self.port:
            raise RuntimeError("VISCA serial has no port")
        import serial

        self._serial = serial.Serial(
            self.port,
            self.baud,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=0,
            exclusive=True,
        )
        self._writer = self._write_serial
        logger.info(
            "visca-serial open port=%s baud=%s address=%s",
            self.port,
            self.baud,
            self._session.address,
        )

    def close(self) -> None:
        if self._held and self._pool is not None and self.port:
            self._pool.release(self.port)
            self._writer = None
            self._held = False
            return
        if self._serial is not None:
            self._serial.close()
            self._serial = None

    def _write_serial(self, payload: bytes) -> None:
        assert self._serial is not None
        self._serial.write(payload)
        self._serial.flush()

    def _emit(self, payload: bytes) -> None:
        if self._writer is None:
            raise RuntimeError("VISCA serial output is not started")
        logger.debug("visca-serial %s", payload.hex())
        self._writer(payload)

    def apply(self, motion: Motion, *, stop_axes: bool = False) -> None:
        for payload in self._session.commands_for(motion, stop_axes=stop_axes):
            self._emit(payload)

    def preset_store(self, preset: int) -> None:
        self._emit(memory(self._session.address, 0x01, preset))

    def preset_recall(self, preset: int) -> None:
        self._emit(memory(self._session.address, 0x02, preset))

    def preset_clear(self, preset: int) -> None:
        self._emit(memory(self._session.address, 0x00, preset))

    def white_balance_auto(self) -> None:
        self._emit(_terminated(self._session.address, bytes((0x01, 0x04, 0x35, 0x00))))

    def white_balance_one_push(self) -> None:
        address = self._session.address
        self._emit(_terminated(address, bytes((0x01, 0x04, 0x35, 0x03))))
        self._emit(_terminated(address, bytes((0x01, 0x04, 0x10, 0x05))))

    def focus_auto(self) -> None:
        self._emit(_terminated(self._session.address, bytes((0x01, 0x04, 0x38, 0x02))))

    def focus_manual(self) -> None:
        self._emit(_terminated(self._session.address, bytes((0x01, 0x04, 0x38, 0x03))))

    def focus_one_push(self) -> None:
        self._emit(_terminated(self._session.address, bytes((0x01, 0x04, 0x18, 0x01))))

    def iris_auto(self) -> None:
        # CAM_AE Auto. This is full auto exposure, which is what an RM-IP AE button selects.
        self._emit(_terminated(self._session.address, bytes((0x01, 0x04, 0x39, 0x00))))

    def menu(self, on: bool | None) -> None:
        self._emit(self._session.menu_packet(on))

    def home(self) -> None:
        self._emit(_terminated(self._session.address, bytes((0x01, 0x06, 0x04))))
