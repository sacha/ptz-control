from ptz_controller.protocols.base import Motion
from ptz_controller.protocols.pelco_p import PelcoP, build_frame


def test_published_pan_left_vector():
    # CommFront / Pelco-P: camera 1 pan left, address byte 0x00, XOR checksum.
    frame = build_frame(1, 0x00, 0x04, 0x20, 0x00)
    assert frame == bytes.fromhex("a00000042000af2b")


def test_stop_frame_checksum():
    camera = PelcoP(address=1, writer=(frames := []).append)
    camera.apply(Motion(pan=1), stop_axes=False)
    camera.apply(Motion(), stop_axes=True)
    assert frames[-1] == bytes.fromhex("a00000000000af0f")


def test_pan_right_full_speed():
    camera = PelcoP(address=1, writer=(frames := []).append, pan_speed_max=0x3F)
    camera.apply(Motion(pan=1))
    # data2 bit 1 = right, data3 = 0x3F. XOR A0^02^3F^AF = 32.
    assert frames == [bytes.fromhex("a00000023f00af32")]


def test_preset_recall_and_white_balance_auto():
    camera = PelcoP(address=1, writer=(frames := []).append)
    camera.preset_recall(1)
    camera.white_balance_auto()
    assert frames[0] == bytes.fromhex("a00000070001af09")
    assert frames[1] == bytes.fromhex("a00000330001af3d")


def test_zoom_speed_is_sent_when_it_changes_then_not_repeated():
    camera = PelcoP(address=1, writer=(frames := []).append, zoom_speed_max=3)
    camera.apply(Motion(zoom=1))
    camera.apply(Motion(zoom=1))
    assert frames[0] == bytes.fromhex("a00000250003af29")
    assert frames[1] == bytes.fromhex("a00000200000af2f")
    assert frames[2] == bytes.fromhex("a00000200000af2f")


def test_iris_and_pan_share_one_standard_frame():
    camera = PelcoP(address=1, writer=(frames := []).append, pan_speed_max=0x10)
    camera.apply(Motion(pan=1, iris=1))
    # Pelco-P iris open is data1 bit 2 (0x04), not Pelco-D's bit 1.
    assert frames == [bytes.fromhex("a00004021000af19")]


def test_one_push_white_balance_is_not_invented(caplog):
    camera = PelcoP(address=1, writer=(frames := []).append)
    with caplog.at_level("WARNING"):
        camera.white_balance_one_push()
    assert frames == []
    assert "one-push" in caplog.text


def test_focus_speed_then_far_bit():
    camera = PelcoP(address=1, writer=(frames := []).append, focus_speed=2)
    camera.apply(Motion(focus=1))
    camera.apply(Motion(focus=1))
    # Focus far is data1 bit 0 on Pelco-P, not data2 bit 7 as on Pelco-D.
    assert frames[0] == bytes.fromhex("a00000270002af2a")
    assert frames[1] == bytes.fromhex("a00001000000af0e")
    assert frames[2] == bytes.fromhex("a00001000000af0e")


def test_auto_iris_and_zero_pan_home():
    camera = PelcoP(address=1, writer=(frames := []).append)
    camera.iris_auto()
    camera.home()
    assert frames[0] == bytes.fromhex("a000002d0000af22")
    assert frames[1] == bytes.fromhex("a00000070022af2a")


def test_address_is_zero_indexed():
    camera = PelcoP(address=2, writer=(frames := []).append, pan_speed_max=0x3F)
    camera.apply(Motion(pan=1))
    assert frames == [bytes.fromhex("a00100023f00af33")]
