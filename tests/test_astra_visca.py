from pathlib import Path

import pytest

from ptz_controller.cameras import build_cameras
from ptz_controller.config import CameraConfig, ConfigError, form_config_mapping, load_config
from ptz_controller.protocols.visca import ViscaSerial
from ptz_controller.protocols.visca_ip import ViscaIP
from ptz_controller.protocols.visca_profiles import ASTRA_P1, GENERIC, visca_profile

SPREADSHEET = Path(__file__).resolve().parents[1] / "docs" / "Visca command list 0714.xlsx"

JOYSTICK = """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0.08, expo: 0.3}
  tilt: {code: null, deadzone: 0.08, expo: 0.3}
  zoom: {code: null, deadzone: 0.1, expo: 0.2}
"""


def test_hollyland_spreadsheet_is_in_the_repo():
    assert SPREADSHEET.is_file()
    assert SPREADSHEET.stat().st_size > 0


def test_unset_manufacturer_and_model_are_generic(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        JOYSTICK
        + """
cameras:
  - {id: astra, protocol: visca_ip, host: 192.0.2.40, port: 52381}
""",
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.cameras[0].manufacturer == "generic"
    assert config.cameras[0].model == "generic"
    mapping = form_config_mapping(path.read_text(encoding="utf-8"))
    assert mapping["cameras"][0]["manufacturer"] == "generic"
    assert mapping["cameras"][0]["model"] == "generic"


def test_hollyland_astra_p1_loads(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        JOYSTICK
        + """
cameras:
  - id: astra
    manufacturer: hollyland
    model: astra_p1
    protocol: visca_ip
    host: 192.0.2.40
    port: 52381
""",
        encoding="utf-8",
    )
    camera = load_config(path).cameras[0]
    assert camera.manufacturer == "hollyland"
    assert camera.model == "astra_p1"
    assert visca_profile(camera.manufacturer, camera.model) is ASTRA_P1


def test_manufacturer_without_model_uses_the_only_model(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        JOYSTICK
        + """
cameras:
  - {id: astra, manufacturer: hollyland, protocol: visca_ip, host: 192.0.2.40}
""",
        encoding="utf-8",
    )
    camera = load_config(path).cameras[0]
    assert camera.manufacturer == "hollyland"
    assert camera.model == "astra_p1"


def test_unknown_manufacturer_or_mismatched_model_is_rejected(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        JOYSTICK
        + """
cameras:
  - {id: a, manufacturer: sony, model: generic, protocol: visca_ip, host: 192.0.2.40}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="manufacturer"):
        load_config(path)
    path.write_text(
        JOYSTICK
        + """
cameras:
  - {id: a, manufacturer: generic, model: astra_p1, protocol: visca_ip, host: 192.0.2.40}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="model"):
        load_config(path)


def test_generic_keeps_existing_visca_bytes():
    camera = ViscaSerial(address=1, writer=(frames := []).append)
    camera.focus_one_push()
    camera.menu(True)
    camera.menu(None)
    camera.preset_recall(1)
    camera.tracking_on()
    camera.menu_confirm()
    assert frames[0] == bytes.fromhex("8101041801ff")
    assert frames[1] == bytes.fromhex("8101060602ff")
    assert frames[2] == bytes.fromhex("8101060603ff")
    assert frames[3] == bytes.fromhex("8101043f0201ff")
    assert len(frames) == 4
    with pytest.raises(ValueError, match="0..127"):
        camera.preset_recall(200)


def test_astra_p1_sends_spreadsheet_commands_beyond_generic():
    camera = ViscaSerial(address=1, writer=(frames := []).append, profile=ASTRA_P1)
    camera.focus_one_push()
    camera.menu(None)
    camera.menu_confirm()
    camera.menu_return()
    camera.tracking_on()
    camera.tracking_off()
    camera.preset_recall(200)
    camera.home()
    camera.white_balance_one_push()
    assert frames == [
        bytes.fromhex("8101043804ff"),
        bytes.fromhex("8101060610ff"),
        bytes.fromhex("8101060605ff"),
        bytes.fromhex("8101060604ff"),
        bytes.fromhex("810a115402ff"),
        bytes.fromhex("810a115403ff"),
        bytes.fromhex("8101043f02c8ff"),
        bytes.fromhex("81010604ff"),
        bytes.fromhex("8101043503ff"),
        bytes.fromhex("8101041005ff"),
    ]
    with pytest.raises(ValueError, match="0..254"):
        camera.preset_recall(255)


def test_build_cameras_uses_astra_profile_for_hollyland():
    cameras = (
        CameraConfig(
            id="astra",
            protocol="visca_ip",
            address=1,
            host="192.0.2.40",
            serial_port="",
            baud=0,
            ip_port=52381,
            pan_speed_max=24,
            tilt_speed_max=20,
            zoom_speed_max=7,
            focus_speed=0,
            manufacturer="hollyland",
            model="astra_p1",
        ),
        CameraConfig(
            id="legacy",
            protocol="visca_ip",
            address=1,
            host="192.0.2.41",
            serial_port="",
            baud=0,
            ip_port=52381,
            pan_speed_max=24,
            tilt_speed_max=20,
            zoom_speed_max=7,
            focus_speed=0,
        ),
    )
    bank = build_cameras(cameras)
    astra = bank.devices["astra"]
    legacy = bank.devices["legacy"]
    assert isinstance(astra, ViscaIP)
    assert isinstance(legacy, ViscaIP)
    assert astra._session.profile is ASTRA_P1
    assert legacy._session.profile is GENERIC
