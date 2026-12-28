"""One USB serial port shared by every camera on that bus.

Two Pelco-D or Pelco-P addresses on one RS-485 adapter must not open the device twice
(the first open is exclusive) and must not interleave bytes of two frames.
"""

from __future__ import annotations

import glob
import logging
import threading
from collections.abc import Callable, Iterable
from pathlib import Path

logger = logging.getLogger(__name__)


def list_serial_ports() -> list[dict[str, str | bool]]:
    """USB serial devices currently present. Prefer stable by-id paths."""

    found: list[dict[str, str | bool]] = []
    seen_paths: set[str] = set()
    seen_targets: set[str] = set()

    def add(path: str, label: str, target: str | None = None) -> None:
        if path in seen_paths:
            return
        seen_paths.add(path)
        item: dict[str, str | bool] = {"path": path, "label": label, "available": True}
        if target:
            item["target"] = target
            seen_targets.add(target)
        found.append(item)

    by_id = Path("/dev/serial/by-id")
    if by_id.is_dir():
        for entry in sorted(by_id.iterdir()):
            try:
                target = str(entry.resolve())
            except OSError:
                target = ""
            label = f"{entry.name} ({target})" if target else entry.name
            add(str(entry), label, target or None)

    for pattern in ("/dev/ttyUSB*", "/dev/ttyACM*", "/dev/ttyAMA*"):
        for path in sorted(glob.glob(pattern)):
            if path in seen_paths or path in seen_targets:
                continue
            add(path, path, path)
    return found


def serial_port_choices(configured: Iterable[str]) -> list[dict[str, str | bool]]:
    """Detected ports, plus configured paths that are currently unplugged."""

    detected = list_serial_ports()
    available: set[str] = set()
    for item in detected:
        available.add(str(item["path"]))
        target = item.get("target")
        if isinstance(target, str) and target:
            available.add(target)
    choices = list(detected)
    seen = set(available)
    for path in configured:
        if not path or path in seen:
            continue
        choices.append(
            {
                "path": path,
                "label": f"{path} (unavailable)",
                "available": False,
            }
        )
        seen.add(path)
    return choices


class SerialPool:
    def __init__(self, monitor: object | None = None) -> None:
        self._lock = threading.Lock()
        self._ports: dict[str, list] = {}
        self._monitor = monitor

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
                stop = threading.Event()
                self._ports[port] = [ser, 1, baud, stop]
                if self._monitor is not None:
                    thread = threading.Thread(
                        target=self._read_loop,
                        args=(port, stop),
                        name=f"serial-rx-{port}",
                        daemon=True,
                    )
                    thread.start()
                logger.info("serial open port=%s baud=%s", port, baud)
            else:
                _ser, refs, open_baud, _stop = current
                if open_baud != baud:
                    raise RuntimeError(f"{port} is already open at {open_baud} baud, not {baud}")
                current[1] = refs + 1

        def write(frame: bytes) -> None:
            with self._lock:
                held = self._ports.get(port)
                if held is None:
                    raise RuntimeError(f"serial port {port} is closed")
                ser, _refs, _baud, stop = held
                try:
                    ser.write(frame)
                    ser.flush()
                except Exception:
                    logger.warning("serial write failed port=%s; will retry", port)
                    self._close_locked(port, ser, stop)
                    raise
            self._note_tx(port, frame)

        return write

    def is_open(self, port: str) -> bool:
        with self._lock:
            return port in self._ports

    def release(self, port: str) -> None:
        with self._lock:
            current = self._ports.get(port)
            if current is None:
                return
            ser, refs, _baud, stop = current
            if refs <= 1:
                self._close_locked(port, ser, stop)
            else:
                current[1] = refs - 1

    def close(self) -> None:
        """Drop every remaining handle so a replacement pool can lock the port."""

        with self._lock:
            for port, current in list(self._ports.items()):
                ser, _refs, _baud, stop = current
                self._close_locked(port, ser, stop)

    def _close_locked(self, port: str, ser: object, stop: threading.Event) -> None:
        stop.set()
        try:
            ser.close()  # type: ignore[attr-defined]
        except Exception:
            logger.exception("serial close failed port=%s", port)
        self._ports.pop(port, None)
        logger.info("serial close port=%s", port)

    def _note_tx(self, port: str, frame: bytes) -> None:
        monitor = self._monitor
        if monitor is None:
            return
        try:
            monitor.note_tx(port, frame)  # type: ignore[attr-defined]
        except Exception:
            logger.exception("serial monitor tx failed port=%s", port)

    def _read_loop(self, port: str, stop: threading.Event) -> None:
        failed = False
        while not stop.wait(1.0 if failed else 0.05):
            try:
                data = self._read_waiting(port)
            except Exception:
                if not failed:
                    logger.exception("serial monitor rx failed port=%s", port)
                    failed = True
                continue
            failed = False
            if not data or self._monitor is None:
                continue
            try:
                self._monitor.note_rx(port, data)  # type: ignore[attr-defined]
            except Exception:
                logger.exception("serial monitor rx record failed port=%s", port)

    def _read_waiting(self, port: str) -> bytes:
        with self._lock:
            held = self._ports.get(port)
            if held is None:
                return b""
            ser = held[0]
            waiting = getattr(ser, "in_waiting", 0) or 0
            if waiting <= 0:
                return b""
            return ser.read(min(int(waiting), 256))
