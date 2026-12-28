import socket
import threading
import time

import pytest

from ptz_controller.arbiter import Arbiter
from ptz_controller.cameras import CameraBank, build_cameras
from ptz_controller.config import CameraConfig, loads_config, update_axis_center
from ptz_controller.protocols.base import Motion
from ptz_controller.protocols.pelco_d import PelcoD
from ptz_controller.runtime import LiveState
from ptz_controller.station import SerialOwner, StickOutput, run_station_socket
from ptz_controller.station_proto import (
    ActionPacket,
    LeaseView,
    MotionPacket,
    decode,
    encode_action,
    encode_motion,
    encode_poll,
    encode_status,
)

SECRET = "s"


def _move(station, seq, camera, *, active, pan=0.0, tilt=0.0, zoom=0.0):
    return MotionPacket(station, seq, camera, active, pan, tilt, zoom, 0, 0)


def test_motion_frame_bytes_and_roundtrip():
    packet = MotionPacket("a", 1, "cam", True, 0.5, 0.0, 0.0, 0, 0)
    encoded = encode_motion(packet, SECRET)
    assert encoded[:4] == b"PTZ1"
    assert encoded[4] == 2
    assert decode(encoded, SECRET) == packet
    with pytest.raises(ValueError, match="secret"):
        decode(encoded, "other")
    with pytest.raises(ValueError, match="secret"):
        decode(encoded, "")


def test_action_status_and_poll_roundtrip():
    action = ActionPacket("a", 2, "cam", "preset_recall", 4)
    assert decode(encode_action(action, SECRET), SECRET) == action
    status = encode_status("pi-1", [LeaseView("cam", "pi-2", 250)], SECRET)
    decoded = decode(status, SECRET)
    assert decoded.station == "pi-1"
    assert decoded.leases == (LeaseView("cam", "pi-2", 250),)
    poll = encode_poll("pi-1", 0, SECRET)
    assert poll[4] == 2 and poll[5] == 4
    assert decode(poll, SECRET).station == "pi-1"


def test_bad_frames_are_rejected():
    packet = encode_motion(_move("a", 1, "cam", active=True, pan=0.5), SECRET)
    with pytest.raises(ValueError):
        decode(b"NOPE", SECRET)
    with pytest.raises(ValueError):
        decode(packet + b"\x00", SECRET)
    with pytest.raises(ValueError):
        encode_action(ActionPacket("a", 1, "cam", "not_a_real_action", 0), SECRET)
    version_one = bytes.fromhex("50545a310101010161000000010363616d1388000000000000")
    with pytest.raises(ValueError, match="version"):
        decode(version_one, SECRET)


def test_last_active_station_wins_and_a_resting_stick_does_not_cancel():
    arbiter = Arbiter(0.4)
    assert arbiter.decide(_move("a", 1, "cam", active=True, pan=1.0), 0.0)
    assert not arbiter.decide(_move("b", 1, "cam", active=False), 0.1)
    assert arbiter.decide(_move("a", 2, "cam", active=False), 0.2)
    assert not arbiter.decide(_move("b", 2, "cam", active=False), 0.3)
    assert arbiter.decide(_move("b", 3, "cam", active=True, pan=-1.0), 0.35)
    assert arbiter.snapshot(0.35)[0].owner == "b"
    assert arbiter.decide(_move("a", 4, "cam", active=True, pan=1.0), 0.36)
    assert arbiter.snapshot(0.36)[0].owner == "a"


def test_hold_applies_the_stop_then_ignores_a_resting_owner():
    arbiter = Arbiter(0.4)
    assert arbiter.decide(_move("a", 1, "cam", active=True, pan=1.0), 0.0)
    assert arbiter.decide(_move("a", 2, "cam", active=False), 0.39)
    assert arbiter.decide(_move("a", 3, "cam", active=False), 0.41)
    assert not arbiter.decide(_move("b", 1, "cam", active=False), 0.42)
    assert not arbiter.decide(_move("a", 2, "cam", active=True, pan=1.0), 1.0)


def test_owner_stop_is_accepted_after_the_hold_expires():
    arbiter = Arbiter(0.4)
    assert arbiter.decide(_move("a", 1, "cam", active=True, pan=1.0), 0.0)
    assert arbiter.decide(_move("a", 2, "cam", active=True, pan=-1.0), 0.05)
    assert arbiter.decide(_move("a", 3, "cam", active=False), 0.5)
    assert arbiter.snapshot(0.5)[0].owner == "a"
    assert arbiter.snapshot(0.5)[0].hold_ms == 0


def test_idle_packets_do_not_extend_the_hold():
    arbiter = Arbiter(0.4)
    assert arbiter.decide(_move("a", 1, "cam", active=True, pan=1.0), 0.0)
    assert arbiter.decide(_move("a", 2, "cam", active=False), 0.2)
    assert arbiter.decide(_move("a", 3, "cam", active=False), 0.41)
    assert arbiter.snapshot(0.41)[0].hold_ms == 0
    assert not arbiter.decide(_move("b", 1, "cam", active=False), 0.42)


def test_remote_motion_is_written_to_the_serial_camera():
    pelco = PelcoD(address=2, writer=(frames := []).append)
    other = PelcoD(address=1, writer=(other_frames := []).append)
    owner = SerialOwner("pi-1", Arbiter(0.4), CameraBank({"cam2": pelco, "astra": other}))
    packet = decode(encode_motion(_move("pi-2", 1, "cam2", active=True, pan=1.0), SECRET), SECRET)
    assert owner.handle(packet, 0.0)
    assert frames
    assert frames[-1][1] == 2
    assert other_frames == []
    resting = decode(encode_motion(_move("pi-3", 1, "cam2", active=False), SECRET), SECRET)
    assert not owner.handle(resting, 0.1)
    assert len(frames) == 1


def test_udp_owner_replies_with_the_lease_and_writes_serial():
    pelco = PelcoD(address=1, writer=(frames := []).append)
    owner = SerialOwner("pi-1", Arbiter(0.4), CameraBank({"cam": pelco}))
    live = LiveState(_mini(), "/tmp/ptz-does-not-need-to-exist.yaml")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(0.5)
    stopped = False
    thread = threading.Thread(
        target=run_station_socket,
        kwargs={
            "sock": sock,
            "owner": owner,
            "live": live,
            "destination": None,
            "stopped": lambda: stopped,
        },
        daemon=True,
    )
    thread.start()
    try:
        remote = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        remote.settimeout(2)
        remote.sendto(
            encode_motion(_move("pi-2", 7, "cam", active=True, pan=1.0), SECRET),
            sock.getsockname(),
        )
        reply, _addr = remote.recvfrom(2048)
        status = decode(reply, SECRET)
        assert status.leases[0].owner == "pi-2"
        assert status.leases[0].camera == "cam"
        deadline = time.monotonic() + 2
        while not frames and time.monotonic() < deadline:
            time.sleep(0.01)
        assert frames and frames[-1][1] == 1
        assert live.snapshot()["leases"][0]["owner"] == "pi-2"
    finally:
        stopped = True
        sock.close()
        thread.join(timeout=2)


def test_two_pelco_d_cameras_share_one_serial_open(monkeypatch):
    opened = []
    closed = []

    class FakeSerial:
        def __init__(self, port, baud, **_kwargs):
            opened.append((port, baud))

        def write(self, _data):
            return None

        def flush(self):
            return None

        def close(self):
            closed.append(1)

    monkeypatch.setattr("serial.Serial", FakeSerial)
    bank = build_cameras(
        [
            CameraConfig("a", "pelco_d", 1, "", "/dev/ttyUSB0", 2400, 0, 63, 63, 3, 2),
            CameraConfig("b", "pelco_d", 2, "", "/dev/ttyUSB0", 2400, 0, 63, 63, 3, 2),
        ]
    )
    bank.start()
    bank.devices["a"].apply(Motion(1, 0, 0), stop_axes=False)
    bank.devices["b"].apply(Motion(-1, 0, 0), stop_axes=False)
    bank.close()
    assert opened == [("/dev/ttyUSB0", 2400)]
    assert closed == [1]


def test_selecting_another_camera_stops_the_one_that_was_moving():
    text = """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
cameras:
  - {id: astra, protocol: visca_ip, host: 192.0.2.40, port: 52381}
  - {id: cam2, protocol: pelco_d, address: 2, port: /dev/ttyUSB0}
default_camera: astra
"""
    live = LiveState(loads_config(text), "/tmp/unused-ptz.yaml")
    sent = []
    stick = StickOutput(live, sent.append)
    stick.move(1.0, 0.0, 0.0)
    stick.select_camera("cam2")
    assert live.snapshot()["selected_camera"] == "cam2"
    assert sent[0].camera == "astra" and sent[0].active
    assert sent[1].camera == "astra" and sent[1].pan == 0.0 and not sent[1].active


def test_center_edit_keeps_the_rest_of_the_yaml():
    text = (
        "# keep me\njoystick:\n  pan:\n    code: null\n"
        "    deadzone: 0.1\n    expo: 0\n  tilt:\n    code: null\n"
    )
    updated = update_axis_center(text, "pan", 42)
    assert updated.startswith("# keep me\n")
    assert "center: 42" in updated
    assert "tilt:" in updated
    again = update_axis_center(updated, "pan", 7)
    assert "center: 7" in again
    assert "center: 42" not in again


def _mini():
    return loads_config(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
cameras:
  - {id: cam, protocol: pelco_d, address: 1, port: /dev/ttyUSB0}
station:
  id: pi-1
  serial_owner: pi-1
  serial_host: 127.0.0.1
  secret: s
"""
    )
