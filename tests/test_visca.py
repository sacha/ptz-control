from ptz_controller.protocols.base import Motion
from ptz_controller.protocols.visca import ViscaSerial, zoom


def test_zoom_bytes():
    assert zoom(1, 1.0, 5) == bytes.fromhex("8101040725ff")
    assert zoom(1, -1.0, 7) == bytes.fromhex("8101040737ff")
    assert zoom(1, 0.0, 7) == bytes.fromhex("8101040700ff")


def test_pan_tilt_drive_and_address():
    camera = ViscaSerial(address=1, writer=(frames := []).append)
    camera.apply(Motion(pan=1, tilt=1))
    # Pan speed 0x18 right (02), tilt speed 0x14 up (01).
    assert frames == [bytes.fromhex("8101060118140201ff")]

    other = ViscaSerial(address=2, writer=(more := []).append)
    other.apply(Motion(), stop_axes=True)
    assert more[0] == bytes.fromhex("8201060101010303ff")


def test_stop_on_release_sends_pan_tilt_stop_and_zoom_stop():
    camera = ViscaSerial(address=1, writer=(frames := []).append)
    camera.apply(Motion(pan=1, zoom=1))
    frames.clear()
    camera.apply(Motion(), stop_axes=True)
    assert frames[0] == bytes.fromhex("8101060101010303ff")
    assert frames[1] == bytes.fromhex("8101040700ff")


def test_releasing_zoom_while_panning_stops_zoom_only_once():
    camera = ViscaSerial(address=1, writer=(frames := []).append, zoom_speed_max=7)
    camera.apply(Motion(pan=1, zoom=1))
    frames.clear()
    camera.apply(Motion(pan=1, zoom=0))
    camera.apply(Motion(pan=1, zoom=0))
    zoom_stops = [frame for frame in frames if frame[1:4] == b"\x01\x04\x07"]
    assert zoom_stops == [bytes.fromhex("8101040700ff")]
    assert frames[0][:4] == bytes.fromhex("81010601")


def test_preset_white_balance_focus_and_menu():
    camera = ViscaSerial(address=1, writer=(frames := []).append)
    camera.preset_recall(1)
    camera.white_balance_auto()
    camera.white_balance_one_push()
    camera.focus_one_push()
    camera.menu(True)
    camera.home()
    assert frames[0] == bytes.fromhex("8101043f0201ff")
    assert frames[1] == bytes.fromhex("8101043500ff")
    assert frames[2] == bytes.fromhex("8101043503ff")
    assert frames[3] == bytes.fromhex("8101041005ff")
    assert frames[4] == bytes.fromhex("8101041801ff")
    assert frames[5] == bytes.fromhex("8101060602ff")
    assert frames[6] == bytes.fromhex("81010604ff")


def test_focus_hold_then_stop():
    camera = ViscaSerial(address=1, writer=(frames := []).append)
    camera.apply(Motion(focus=1))
    camera.apply(Motion(focus=0))
    assert frames[0] == bytes.fromhex("8101040802ff")
    assert frames[1] == bytes.fromhex("8101040800ff")
