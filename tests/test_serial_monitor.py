import threading

from ptz_controller.serial_monitor import SerialMonitor, classify, take_frames
from ptz_controller.serial_port import SerialPool


def test_pelco_and_visca_frames_decode_and_unknown_does_not():
    pelco = bytes.fromhex("ff0a8890200042")
    visca = bytes.fromhex("8101040725ff")
    assert classify(pelco) == ("pelco_d", "Pelco-D address 10 tilt down 0, focus far")
    assert classify(visca)[0] == "visca"
    assert "zoom 25" in classify(visca)[1]
    assert classify(b"hello") == ("unknown", "unknown")


def test_byte_stream_splits_pelco_visca_and_noise():
    data = bytearray(bytes.fromhex("ff0a8890200042") + b"\x00\x01" + bytes.fromhex("8101040725ff"))
    frames = take_frames(data)
    assert [item[0] for item in frames] == ["pelco_d", "unknown", "visca"]
    assert data == bytearray()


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
