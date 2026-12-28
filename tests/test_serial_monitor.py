import logging
import threading
import time

from ptz_controller.cameras import CameraBank
from ptz_controller.serial_monitor import SerialMonitor, classify, take_frames
from ptz_controller.serial_port import SerialPool


def test_pelco_d_pelco_p_and_visca_frames_decode_and_unknown_does_not():
    pelco_d = bytes.fromhex("ff0a8890200042")
    pelco_p = bytes.fromhex("a00000042000af2b")
    visca = bytes.fromhex("8101040725ff")
    assert classify(pelco_d) == ("pelco_d", "Pelco-D address 10 tilt down 0, focus far")
    assert classify(pelco_p) == ("pelco_p", "Pelco-P address 1 pan left 32")
    assert classify(visca)[0] == "visca"
    assert "zoom 25" in classify(visca)[1]
    assert classify(b"hello") == ("unknown", "unknown")
    # 0xA0 is Pelco-P STX, not a VISCA header.
    assert classify(pelco_p)[0] != "visca"
    assert classify(pelco_d)[0] != classify(pelco_p)[0]


def test_byte_stream_splits_pelco_d_pelco_p_visca_and_noise():
    data = bytearray(
        bytes.fromhex("ff0a8890200042")
        + b"\x00\x01"
        + bytes.fromhex("a00000042000af2b")
        + bytes.fromhex("8101040725ff")
    )
    frames = take_frames(data)
    assert [item[0] for item in frames] == ["pelco_d", "unknown", "pelco_p", "visca"]
    assert data == bytearray()


def test_incomplete_pelco_p_waits_for_the_checksum():
    buffer = bytearray(bytes.fromhex("a00000042000af"))
    assert take_frames(buffer) == []
    assert buffer == bytearray(bytes.fromhex("a00000042000af"))
    buffer.extend(bytes.fromhex("2b"))
    frames = take_frames(buffer)
    assert frames[0][0] == "pelco_p"
    assert buffer == bytearray()


def test_incomplete_visca_waits_for_the_terminator():
    buffer = bytearray(bytes.fromhex("81010407"))
    assert take_frames(buffer) == []
    assert buffer == bytearray(bytes.fromhex("81010407"))
    buffer.extend(bytes.fromhex("25ff"))
    frames = take_frames(buffer)
    assert frames[0][0] == "visca"
    assert buffer == bytearray()


def test_pool_records_tx_and_rx_without_a_second_open(monkeypatch):
    written = []
    waiting = bytearray(bytes.fromhex("8101040700ff"))

    class FakeSerial:
        def __init__(self, port, baud, **_kwargs):
            self.port = port
            self.baud = baud

        def write(self, data):
            written.append(bytes(data))
            return len(data)

        def flush(self):
            return None

        def close(self):
            return None

        @property
        def in_waiting(self):
            return len(waiting)

        def read(self, count):
            chunk = bytes(waiting[:count])
            del waiting[:count]
            return chunk

    monkeypatch.setattr("serial.Serial", FakeSerial)
    monitor = SerialMonitor()
    pool = SerialPool(monitor)
    write = pool.acquire("/dev/ttyUSB0", 2400)
    frame = bytes.fromhex("ff0100023f0042")
    write(frame)
    deadline = threading.Event()
    for _ in range(40):
        if any(event["direction"] == "rx" for event in monitor.snapshot()):
            break
        deadline.wait(0.05)
    events = monitor.snapshot()
    assert written == [frame]
    tx = next(event for event in events if event["direction"] == "tx")
    assert tx["protocol"] == "pelco_d"
    assert tx["hex"] == "ff 01 00 02 3f 00 42"
    assert any(event["direction"] == "rx" and event["protocol"] == "visca" for event in events)
    pool.release("/dev/ttyUSB0")


def test_monitor_keeps_only_the_latest_commands_up_to_the_limit():
    monitor = SerialMonitor(limit=10)
    frame = bytes.fromhex("ff010000000001")
    for index in range(12):
        monitor.note_tx("/dev/ttyUSB0", frame)
        monitor.snapshot()[-1]["decoded"] = f"cmd-{index}"
    events = monitor.snapshot()
    assert len(events) == 10
    assert events[0]["decoded"] == "cmd-2"
    assert events[-1]["decoded"] == "cmd-11"
    monitor.set_limit(25)
    assert monitor.limit == 25
    assert len(monitor.snapshot()) == 10
    for index in range(12, 30):
        monitor.note_tx("/dev/ttyUSB0", frame)
        monitor.snapshot()[-1]["decoded"] = f"cmd-{index}"
    events = monitor.snapshot()
    assert len(events) == 25
    assert events[0]["decoded"] == "cmd-5"
    assert events[-1]["decoded"] == "cmd-29"
    monitor.set_limit(10)
    events = monitor.snapshot()
    assert monitor.limit == 10
    assert len(events) == 10
    assert events[0]["decoded"] == "cmd-20"
    assert events[-1]["decoded"] == "cmd-29"


def test_monitor_failure_does_not_block_the_write(monkeypatch):
    written = []

    class FakeSerial:
        def __init__(self, port, baud, **_kwargs):
            return None

        def write(self, data):
            written.append(bytes(data))
            return len(data)

        def flush(self):
            return None

        def close(self):
            return None

    class Boom:
        def note_tx(self, _port, _data):
            raise RuntimeError("monitor down")

        def note_rx(self, _port, _data):
            return None

    monkeypatch.setattr("serial.Serial", FakeSerial)
    pool = SerialPool(Boom())
    write = pool.acquire("/dev/ttyUSB0", 2400)
    frame = bytes.fromhex("ff010000000001")
    write(frame)
    assert written == [frame]
    pool.release("/dev/ttyUSB0")


def test_serial_rx_failure_logs_once(monkeypatch, caplog):
    class FakeSerial:
        def __init__(self, port, baud, **_kwargs):
            return None

        def write(self, data):
            return len(data)

        def flush(self):
            return None

        def close(self):
            return None

        @property
        def in_waiting(self):
            raise OSError(5, "Input/output error")

        def read(self, count):
            raise OSError(5, "Input/output error")

    monkeypatch.setattr("serial.Serial", FakeSerial)
    pool = SerialPool(SerialMonitor())
    with caplog.at_level(logging.ERROR):
        pool.acquire("/dev/ttyUSB0", 2400)
        time.sleep(0.3)
        pool.close()
    assert caplog.text.count("serial monitor rx failed") == 1


def test_camera_retry_failure_logs_once(caplog):
    class Broken:
        ready = False

        def start(self):
            raise RuntimeError("missing serial")

    bank = CameraBank({"cam2": Broken()})
    with caplog.at_level(logging.ERROR):
        bank.ensure_started()
        bank._last_ensure = 0.0
        bank.ensure_started()
        bank._last_ensure = 0.0
        bank.ensure_started()
    assert caplog.text.count("camera retry failed id=cam2") == 1
