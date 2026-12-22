from ptz_controller.protocols.base import Motion
from ptz_controller.protocols.pelco_d import PelcoD, build_frame


def test_published_manual_vector():
    # Pelco-D Protocol Manual: receiver 10, camera on, focus far, tilt down.
    frame = build_frame(0x0A, 0x88, 0x90, 0x20, 0x00)
    assert frame == bytes.fromhex("ff0a8890200042")


def test_stop_frame_checksum():
    camera = PelcoD(address=1, writer=(frames := []).append)
    camera.apply(Motion(pan=1), stop_axes=False)
    camera.apply(Motion(), stop_axes=True)
    assert frames[-1] == bytes.fromhex("ff010000000001")


def test_pan_right_full_speed():
    camera = PelcoD(address=1, writer=(frames := []).append, pan_speed_max=0x3F)
    camera.apply(Motion(pan=1))
    # cmd2 bit 1 = right, data1 = 0x3F. Sum 0x01+0x02+0x3F = 0x42.
    assert frames == [bytes.fromhex("ff0100023f0042")]


def test_preset_recall_and_white_balance_auto():
    camera = PelcoD(address=1, writer=(frames := []).append)
    camera.preset_recall(1)
    camera.white_balance_auto()
    assert frames[0] == bytes.fromhex("ff010007000109")
    assert frames[1] == bytes.fromhex("ff010033000135")


def test_zoom_speed_is_sent_when_it_changes_then_not_repeated():
    camera = PelcoD(address=1, writer=(frames := []).append, zoom_speed_max=3)
    camera.apply(Motion(zoom=1))
    camera.apply(Motion(zoom=1))
    assert frames[0] == bytes.fromhex("ff010025000329")
    assert frames[1] == bytes.fromhex("ff010020000021")
    assert frames[2] == bytes.fromhex("ff010020000021")


def test_iris_and_pan_share_one_standard_frame():
    camera = PelcoD(address=1, writer=(frames := []).append, pan_speed_max=0x10)
    camera.apply(Motion(pan=1, iris=1))
    assert frames == [bytes.fromhex("ff010202100015")]


def test_one_push_white_balance_is_not_invented(caplog):
    camera = PelcoD(address=1, writer=(frames := []).append)
    with caplog.at_level("WARNING"):
        camera.white_balance_one_push()
    assert frames == []
    assert "one-push" in caplog.text


def test_focus_speed_then_far_bit():
    camera = PelcoD(address=1, writer=(frames := []).append, focus_speed=2)
    camera.apply(Motion(focus=1))
    camera.apply(Motion(focus=1))
    assert frames[0] == bytes.fromhex("ff01002700022a")
    assert frames[1] == bytes.fromhex("ff010080000081")
    assert frames[2] == bytes.fromhex("ff010080000081")


def test_auto_iris_and_zero_pan_home():
    camera = PelcoD(address=1, writer=(frames := []).append)
    camera.iris_auto()
    camera.home()
    assert frames[0] == bytes.fromhex("ff01002d00002e")
    assert frames[1] == bytes.fromhex("ff01000700222a")
