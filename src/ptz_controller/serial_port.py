"""One USB serial port shared by every camera on that bus.

Two Pelco-D addresses on one RS-485 adapter must not open the device twice
(the first open is exclusive) and must not interleave bytes of two frames.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

logger = logging.getLogger(__name__)


class SerialPool:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ports: dict[str, list] = {}

    def acquire(self, port: str, baud: int) -> Callable[[bytes], None]:
        with self._lock:
            current = self._ports.get(port)
            if current is None:
                import serial

                ser = serial.Serial(
                    port,
                    baud,
                    bytesize=serial.EIGHTBITS,
                    parity=serial.PARITY_NONE,
                    stopbits=serial.STOPBITS_ONE,
                    timeout=0,
                    exclusive=True,
                )
                self._ports[port] = [ser, 1, baud]
                logger.info("serial open port=%s baud=%s", port, baud)
            else:
                _ser, refs, open_baud = current
                if open_baud != baud:
                    raise RuntimeError(f"{port} is already open at {open_baud} baud, not {baud}")
                current[1] = refs + 1

        def write(frame: bytes) -> None:
            with self._lock:
                held = self._ports.get(port)
                if held is None:
                    raise RuntimeError(f"serial port {port} is closed")
                ser = held[0]
                ser.write(frame)
                ser.flush()

        return write

    def release(self, port: str) -> None:
        with self._lock:
            current = self._ports.get(port)
            if current is None:
                return
            ser, refs, _baud = current
            if refs <= 1:
                ser.close()
                del self._ports[port]
                logger.info("serial close port=%s", port)
            else:
                current[1] = refs - 1
