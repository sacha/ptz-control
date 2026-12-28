"""Pelco-P frames.

Byte layout and the standard command bits are from the Pelco "P" Protocol
(Intercept / Spectra): STX 0xA0, address, data 1, data 2, pan speed, tilt
speed, ETX 0xAF, checksum. Checksum is the XOR of the seven bytes from STX
through ETX. The address is zero-indexed: camera 1 is sent as 0x00.
Direction bits off is the stop.

Standard bits, from that manual:

    data 1: bit 0 focus far, bit 1 focus near, bit 2 iris open, bit 3 iris close
    data 2: bit 1 pan right, bit 2 pan left, bit 3 tilt up, bit 4 tilt down,
            bit 5 zoom tele, bit 6 zoom wide. Bit 0 is 0 for pan/tilt and 1
            for an extended command. Bit 7 is 0.

Extended opcodes used here are from the same manual and from the extended
"P protocol" command table:
  0x03 set preset, 0x05 clear preset, 0x07 go to preset
  0x07 / data 0x22 go to zero pan
  0x25 set zoom speed (data 0..3), 0x27 set focus speed (data 0..3)
  0x2D auto iris (data 0 = auto)
  0x33 auto white balance (data 1 = on, data 2 = off)
Spectra cameras open the menu by going to preset 95. There is no separate
menu opcode in the standard extended set, and no one-push white balance
trigger. Those are not sent.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from ptz_controller.protocols.base import Motion
from ptz_controller.serial_port import SerialPool

logger = logging.getLogger(__name__)

STX = 0xA0
ETX = 0xAF

# Data 1. Focus far is bit 0 here; Pelco-D puts focus far on command 2 bit 7.
FOCUS_FAR = 0x01
FOCUS_NEAR = 0x02
IRIS_OPEN = 0x04
IRIS_CLOSE = 0x08

# Data 2. Bit 0 is 0 for pan/tilt.
PAN_RIGHT = 0x02
PAN_LEFT = 0x04
TILT_UP = 0x08
TILT_DOWN = 0x10
ZOOM_TELE = 0x20
ZOOM_WIDE = 0x40

SET_PRESET = 0x03
CLEAR_PRESET = 0x05
GO_TO_PRESET = 0x07
GO_TO_ZERO_PAN = 0x22
SET_ZOOM_SPEED = 0x25
SET_FOCUS_SPEED = 0x27
AUTO_IRIS = 0x2D
AUTO_WHITE_BALANCE = 0x33
MENU_PRESET = 95


def checksum(
    stx: int, address: int, data1: int, data2: int, data3: int, data4: int, etx: int
) -> int:
    return stx ^ address ^ data1 ^ data2 ^ data3 ^ data4 ^ etx


def wire_address(address: int) -> int:
    """Config address 1..32 becomes the zero-indexed byte on the wire."""

    if not 1 <= address <= 32:
        raise ValueError(f"Pelco-P address out of range: {address}")
    return address - 1


def build_frame(address: int, data1: int, data2: int, data3: int, data4: int) -> bytes:
    wire = wire_address(address)
    body = (
        STX,
        wire,
        data1 & 0xFF,
        data2 & 0xFF,
        data3 & 0xFF,
        data4 & 0xFF,
        ETX,
    )
    check = 0
    for byte in body:
        check ^= byte
    return bytes(body) + bytes((check,))


def _speed(value: float, maximum: int) -> tuple[int, int]:
    """Return (direction, speed). direction is -1, 0, or +1."""

    if value == 0.0 or maximum < 0:
        return 0, 0
    speed = int(round(min(1.0, abs(value)) * maximum))
    speed = max(0, min(maximum, speed))
    return (1 if value > 0 else -1), speed


class PelcoP:
    name = "pelco-p"

    def __init__(
        self,
        address: int,
        writer: Callable[[bytes], None] | None = None,
        *,
        pool: SerialPool | None = None,
        port: str | None = None,
        baud: int = 4800,
        pan_speed_max: int = 0x3F,
        tilt_speed_max: int = 0x3F,
        zoom_speed_max: int = 3,
        focus_speed: int = 2,
    ) -> None:
        if not 1 <= address <= 32:
            raise ValueError("Pelco-P address must be 1..32")
        if not 1 <= pan_speed_max <= 0x40:
            raise ValueError("Pelco-P pan speed max must be 1..64 (0x40 turbo)")
        if not 1 <= tilt_speed_max <= 0x3F:
            raise ValueError("Pelco-P tilt speed max must be 1..63")
        if not 0 <= zoom_speed_max <= 3:
            raise ValueError("Pelco-P zoom speed max must be 0..3")
        if not 0 <= focus_speed <= 3:
            raise ValueError("Pelco-P focus speed must be 0..3")
        self.address = address
        self.port = port
        self.baud = baud
        self.pan_speed_max = pan_speed_max
        self.tilt_speed_max = tilt_speed_max
        self.zoom_speed_max = zoom_speed_max
        self.focus_speed = focus_speed
        self._writer = writer
        self._pool = pool
        self._held = False
        self._serial = None
        self._active = False
        self._zoom_speed: int | None = None
        self._focus_down = False
        self._warned: set[str] = set()

    @property
    def ready(self) -> bool:
        if self._writer is None:
            return False
        if self._held and self._pool is not None and self.port:
            return self._pool.is_open(self.port)
        return True

    def start(self) -> None:
        if self._pool is not None:
            if not self.port:
                raise RuntimeError("Pelco-P has no serial port")
            if self._held and self._pool.is_open(self.port):
                return
            if self._held:
                self._pool.release(self.port)
                self._held = False
                self._writer = None
            self._writer = self._pool.acquire(self.port, self.baud)
            self._held = True
            logger.info(
                "pelco-p open port=%s baud=%s address=%s",
                self.port,
                self.baud,
                self.address,
            )
            return
        if self._writer is not None:
            return
        if not self.port:
            raise RuntimeError("Pelco-P has no serial port")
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
        logger.info("pelco-p open port=%s baud=%s address=%s", self.port, self.baud, self.address)

    def close(self) -> None:
        if self._held and self._pool is not None and self.port:
            self._pool.release(self.port)
            self._writer = None
            self._held = False
            return
        if self._serial is not None:
            try:
                self._serial.close()
            except Exception:
                logger.exception("pelco-p serial close failed port=%s", self.port)
            self._serial = None
            self._writer = None

    def _write_serial(self, frame: bytes) -> None:
        assert self._serial is not None
        self._serial.write(frame)
        self._serial.flush()

    def _drop_after_error(self) -> None:
        logger.warning("pelco-p serial lost port=%s; will retry", self.port)
        try:
            self.close()
        except Exception:
            logger.exception("pelco-p drop failed port=%s", self.port)
            self._writer = None
            self._held = False
            self._serial = None

    def _emit(self, frame: bytes) -> None:
        if self._writer is None:
            raise RuntimeError("Pelco-P output is not started")
        logger.debug("pelco-p %s", frame.hex())
        try:
            self._writer(frame)
        except Exception:
            self._drop_after_error()
            raise

    def _unsupported(self, feature: str) -> None:
        if feature not in self._warned:
            self._warned.add(feature)
            logger.warning("pelco-p has no standard command for %s; not sent", feature)

    def frames_for(self, motion: Motion, *, stop_axes: bool = False) -> list[bytes]:
        pan_dir, pan_speed = _speed(motion.pan, self.pan_speed_max)
        tilt_dir, tilt_speed = _speed(motion.tilt, self.tilt_speed_max)
        zoom_dir, zoom_speed = _speed(motion.zoom, self.zoom_speed_max)

        data1 = 0
        data2 = 0
        if motion.iris > 0:
            data1 |= IRIS_OPEN
        elif motion.iris < 0:
            data1 |= IRIS_CLOSE
        if motion.focus < 0:
            data1 |= FOCUS_NEAR
        elif motion.focus > 0:
            data1 |= FOCUS_FAR
        if pan_dir > 0:
            data2 |= PAN_RIGHT
        elif pan_dir < 0:
            data2 |= PAN_LEFT
        if tilt_dir > 0:
            data2 |= TILT_UP
        elif tilt_dir < 0:
            data2 |= TILT_DOWN
        if zoom_dir > 0:
            data2 |= ZOOM_TELE
        elif zoom_dir < 0:
            data2 |= ZOOM_WIDE

        active = data1 != 0 or data2 != 0
        frames: list[bytes] = []
        if zoom_dir and zoom_speed != self._zoom_speed:
            frames.append(build_frame(self.address, 0x00, SET_ZOOM_SPEED, 0x00, zoom_speed))
        if motion.focus and not self._focus_down:
            frames.append(build_frame(self.address, 0x00, SET_FOCUS_SPEED, 0x00, self.focus_speed))

        if active:
            frames.append(
                build_frame(
                    self.address,
                    data1,
                    data2,
                    pan_speed if pan_dir else 0,
                    tilt_speed if tilt_dir else 0,
                )
            )
        elif self._active or stop_axes:
            frames.append(build_frame(self.address, 0x00, 0x00, 0x00, 0x00))
        return frames

    def apply(self, motion: Motion, *, stop_axes: bool = False) -> None:
        for frame in self.frames_for(motion, stop_axes=stop_axes):
            self._emit(frame)
        self._remember_motion(motion, stop_axes=stop_axes)

    def _remember_motion(self, motion: Motion, *, stop_axes: bool) -> None:
        zoom_dir, zoom_speed = _speed(motion.zoom, self.zoom_speed_max)
        pan_dir, _pan_speed = _speed(motion.pan, self.pan_speed_max)
        tilt_dir, _tilt_speed = _speed(motion.tilt, self.tilt_speed_max)
        active = bool(motion.iris or motion.focus or pan_dir or tilt_dir or zoom_dir)
        if zoom_dir:
            self._zoom_speed = zoom_speed
        else:
            self._zoom_speed = None
        self._focus_down = bool(motion.focus)
        if active:
            self._active = True
        elif self._active or stop_axes:
            self._active = False

    def _extended(self, data2: int, data4: int, data3: int = 0) -> None:
        self._emit(build_frame(self.address, 0x00, data2, data3, data4))

    def _preset(self, opcode: int, preset: int) -> None:
        if not 1 <= preset <= 255:
            raise ValueError(f"Pelco-P preset must be 1..255, got {preset}")
        self._extended(opcode, preset)

    def preset_store(self, preset: int) -> None:
        self._preset(SET_PRESET, preset)

    def preset_recall(self, preset: int) -> None:
        self._preset(GO_TO_PRESET, preset)

    def preset_clear(self, preset: int) -> None:
        self._preset(CLEAR_PRESET, preset)

    def white_balance_auto(self) -> None:
        self._extended(AUTO_WHITE_BALANCE, 0x01)

    def white_balance_one_push(self) -> None:
        self._unsupported("white balance one-push")

    def focus_auto(self) -> None:
        self._unsupported("focus auto")

    def focus_manual(self) -> None:
        self._unsupported("focus manual")

    def focus_one_push(self) -> None:
        self._unsupported("focus one-push")

    def iris_auto(self) -> None:
        self._extended(AUTO_IRIS, 0x00)

    def menu(self, on: bool | None) -> None:
        # SET 95 is how Spectra opens its menu. on/off is not a separate opcode.
        logger.debug("pelco-p menu via preset %s requested_on=%s", MENU_PRESET, on)
        self.preset_recall(MENU_PRESET)

    def menu_confirm(self) -> None:
        self._unsupported("menu confirm")

    def menu_return(self) -> None:
        self._unsupported("menu return")

    def tracking_on(self) -> None:
        self._unsupported("tracking on")

    def tracking_off(self) -> None:
        self._unsupported("tracking off")

    def home(self) -> None:
        self._extended(GO_TO_PRESET, GO_TO_ZERO_PAN)
