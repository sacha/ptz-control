from pathlib import Path

import pytest

from ptz_controller.config import FINE_SPEED, ConfigError, load_config

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "config.example.yaml"


def test_example_config_loads_with_axes_unset():
    config = load_config(EXAMPLE)
    assert config.joystick.pan.code is None
    assert config.joystick.tilt.code is None
    assert config.joystick.zoom.code is None
    assert config.joystick.pan.fine_code is None
    assert config.joystick.tilt.fine_code is None
    assert config.joystick.zoom.fine_code is None
    assert config.joystick.pan.center is None
    assert config.joystick.fine_speed == FINE_SPEED
    assert config.joystick.name_contains == "Side Panel"
    assert [camera.id for camera in config.cameras] == ["astra", "cam2"]
    assert config.cameras[0].protocol == "visca_ip"
    assert config.cameras[0].ip_port == 52381
    assert config.cameras[0].manufacturer == "hollyland"
    assert config.cameras[0].model == "astra_p1"
    assert config.cameras[1].protocol == "pelco_d"
    assert config.cameras[1].manufacturer == "generic"
    assert config.cameras[1].model == "generic"
    assert config.cameras[1].baud == 2400
    assert config.serial_ports[0].port == "/dev/ttyUSB0"
    assert config.serial_ports[0].baud == 2400
    assert config.default_camera == "astra"
    assert config.station is not None
    assert config.station.id == "pi-1"
    assert config.station.serial_owner == "pi-1"
    assert config.station.serial_host == "192.0.2.10"
    assert config.station.serial_port == 47000
    assert config.web.port == 8080
    assert config.web.serial_limit == 50
    assert config.web.password == "change-me-web"
    assert config.station.secret == "change-me-station"
    assert config.companion.actions["example"].page == 1
    assert config.companion.actions["example"].row == 0
    assert config.companion.actions["example"].column == 2
    assert all(binding.code is None for binding in config.buttons)
    selected = [binding for binding in config.buttons if binding.action == "ptz:select_camera"]
    assert any(binding.camera == "astra" for binding in selected)
    assert any(binding.action == "ptz:wb_one_push" for binding in config.buttons)
    assert any(binding.action == "companion:example" for binding in config.buttons)
    save = next(binding for binding in config.buttons if binding.action == "ptz:preset_save")
    assert save.preset is None
    assert save.edge == "hold"
    pan_up = next(binding for binding in config.buttons if binding.action == "ptz:pan_up")
    assert pan_up.step == 0.25
    assert pan_up.edge == "press"
    zoom_down = next(binding for binding in config.buttons if binding.action == "ptz:zoom_down")
    assert zoom_down.step == 0.5
    assert config.macros[0].name == "scene-wide"
    assert [step.camera for step in config.macros[0].steps] == ["astra", "cam2"]
    assert [step.preset for step in config.macros[0].steps] == [7, 3]
    scene = next(binding for binding in config.buttons if binding.action == "macro:scene-wide")
    assert scene.edge == "press"


def test_blank_or_missing_web_password_loads_as_unset(tmp_path):
    path = tmp_path / "config.yaml"
    text = EXAMPLE.read_text(encoding="utf-8")
    path.write_text(text.replace("  password: change-me-web\n", ""), encoding="utf-8")
    assert load_config(path).web.password is None
    blank = text.replace("  password: change-me-web\n", '  password: ""\n')
    path.write_text(blank, encoding="utf-8")
    assert load_config(path).web.password is None
    unset = text.replace("  password: change-me-web\n", "  password: null\n")
    path.write_text(unset, encoding="utf-8")
    assert load_config(path).web.password is None


def test_two_serial_protocols_cannot_share_a_port(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: Side Panel
  repeat_hz: 10
  pan: {code: 0, invert: false, deadzone: 0.1, expo: 0}
  tilt: {code: 1, invert: false, deadzone: 0.1, expo: 0}
  zoom: {code: 2, invert: false, deadzone: 0.1, expo: 0}
cameras:
  - {id: a, protocol: pelco_d, address: 1, port: /dev/ttyUSB0, baud: 2400}
  - {id: b, protocol: visca_serial, address: 1, port: /dev/ttyUSB0, baud: 9600}
buttons: []
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="one protocol per serial port"):
        load_config(path)


def test_two_pelco_d_addresses_can_share_a_port(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
cameras:
  - {id: a, protocol: pelco_d, address: 1, port: /dev/ttyUSB0}
  - {id: b, protocol: pelco_d, address: 2, port: /dev/ttyUSB0}
station:
  id: pi-2
  serial_owner: pi-1
  serial_host: 192.0.2.10
  serial_port: 47000
""",
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.station is not None
    assert config.station.id != config.station.serial_owner
    assert [camera.address for camera in config.cameras] == [1, 2]


def test_preset_save_rejects_a_preset_number(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
buttons:
  - {name: save, code: null, edge: hold, action: ptz:preset_save, preset: 1}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="does not take preset"):
        load_config(path)


def test_step_binding_requires_step_and_rejects_hold(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
buttons:
  - {name: pan, code: 50, edge: press, action: ptz:pan_up}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="requires step"):
        load_config(path)
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
buttons:
  - {name: pan, code: 50, edge: hold, action: ptz:pan_up, step: 0.2}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="one-shot"):
        load_config(path)


def test_step_binding_loads_axis_direction_and_amount(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
buttons:
  - {name: pan, code: 50, edge: press, action: ptz:pan_down, step: 0.4, pulse_ms: 120}
""",
        encoding="utf-8",
    )
    binding = load_config(path).buttons[0]
    assert binding.action == "ptz:pan_down"
    assert binding.step == 0.4
    assert binding.pulse_ms == 120


def test_preset_save_loads_without_a_preset_number(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
buttons:
  - {name: save, code: 40, edge: hold, action: ptz:preset_save}
  - {name: recall, code: 41, edge: press, action: ptz:preset_recall, preset: 1}
""",
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.buttons[0].action == "ptz:preset_save"
    assert config.buttons[0].preset is None
    assert config.buttons[1].preset == 1


def test_tracking_actions_load(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
buttons:
  - {name: track-on, code: null, edge: press, action: ptz:tracking_on}
  - {name: track-off, code: null, edge: press, action: ptz:tracking_off}
""",
        encoding="utf-8",
    )
    config = load_config(path)
    assert [binding.action for binding in config.buttons] == [
        "ptz:tracking_on",
        "ptz:tracking_off",
    ]


def test_unknown_ptz_action_is_rejected(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
buttons:
  - {name: nope, code: null, edge: press, action: ptz:not_a_real_action}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="unknown ptz action"):
        load_config(path)


def test_deadzone_must_be_below_one(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 1, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="deadzone"):
        load_config(path)


def test_legacy_camera_baud_still_loads(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
cameras:
  - {id: a, protocol: pelco_d, address: 1, port: /dev/ttyUSB0, baud: 9600}
  - {id: b, protocol: pelco_d, address: 2, port: /dev/ttyUSB0, baud: 9600}
""",
        encoding="utf-8",
    )
    config = load_config(path)
    assert [camera.baud for camera in config.cameras] == [9600, 9600]
    assert config.serial_ports[0].port == "/dev/ttyUSB0"
    assert config.serial_ports[0].baud == 9600


def test_serial_port_baud_applies_to_cameras_on_that_port(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
serial:
  - {port: /dev/ttyUSB0, baud: 9600}
  - {port: /dev/ttyUSB1, baud: 2400}
cameras:
  - {id: a, protocol: pelco_d, address: 1, port: /dev/ttyUSB0}
  - {id: b, protocol: pelco_d, address: 2, port: /dev/ttyUSB0}
""",
        encoding="utf-8",
    )
    config = load_config(path)
    assert [camera.baud for camera in config.cameras] == [9600, 9600]
    assert [(item.port, item.baud) for item in config.serial_ports] == [
        ("/dev/ttyUSB0", 9600),
        ("/dev/ttyUSB1", 2400),
    ]


def test_camera_baud_must_match_serial_port_baud(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
serial:
  - {port: /dev/ttyUSB0, baud: 2400}
cameras:
  - {id: a, protocol: pelco_d, address: 1, port: /dev/ttyUSB0, baud: 9600}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="does not match"):
        load_config(path)


def test_pelco_p_loads_with_default_baud_and_address_limit(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
cameras:
  - {id: a, protocol: pelco_p, address: 2, port: /dev/ttyUSB0}
""",
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.cameras[0].protocol == "pelco_p"
    assert config.cameras[0].address == 2
    assert config.cameras[0].baud == 4800
    assert config.serial_ports[0].baud == 4800


def test_pelco_p_address_must_be_1_to_32(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
cameras:
  - {id: a, protocol: pelco_p, address: 33, port: /dev/ttyUSB0}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="address"):
        load_config(path)


def test_pelco_d_and_pelco_p_cannot_share_a_port(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
cameras:
  - {id: a, protocol: pelco_d, address: 1, port: /dev/ttyUSB0, baud: 2400}
  - {id: b, protocol: pelco_p, address: 1, port: /dev/ttyUSB0, baud: 2400}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="one protocol per serial port"):
        load_config(path)


def test_serial_limit_defaults_and_rejects_other_values(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
""",
        encoding="utf-8",
    )
    assert load_config(path).web.serial_limit == 50
    for allowed in (10, 25, 50, 100):
        path.write_text(
            f"""
joystick:
  name_contains: panel
  pan: {{code: null, deadzone: 0, expo: 0}}
  tilt: {{code: null, deadzone: 0, expo: 0}}
  zoom: {{code: null, deadzone: 0, expo: 0}}
web:
  serial_limit: {allowed}
""",
            encoding="utf-8",
        )
        assert load_config(path).web.serial_limit == allowed
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
web:
  serial_limit: 20
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="serial_limit"):
        load_config(path)


def test_single_axis_config_still_loads_without_fine_code(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: 0, invert: false, deadzone: 0.1, expo: 0}
  tilt: {code: 1, invert: false, deadzone: 0.1, expo: 0}
  zoom: {code: 2, invert: false, deadzone: 0.1, expo: 0}
""",
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.joystick.pan.code == 0
    assert config.joystick.pan.fine_code is None
    assert config.joystick.tilt.code == 1
    assert config.joystick.zoom.code == 2
    assert config.joystick.fine_speed == FINE_SPEED


def test_fine_speed_loads_a_decimal_multiplier(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  fine_speed: 0.25
  pan: {code: 0, fine_code: 3, deadzone: 0, expo: 0}
  tilt: {code: 1, fine_code: 4, deadzone: 0, expo: 0}
  zoom: {code: 2, fine_code: 5, deadzone: 0, expo: 0}
""",
        encoding="utf-8",
    )
    assert load_config(path).joystick.fine_speed == 0.25
    path.write_text(
        """
joystick:
  name_contains: panel
  fine_speed: 0.75
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
""",
        encoding="utf-8",
    )
    assert load_config(path).joystick.fine_speed == 0.75


def test_repeat_hz_must_be_finite_and_bounded(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  repeat_hz: 10
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
""",
        encoding="utf-8",
    )
    assert load_config(path).joystick.repeat_hz == 10
    path.write_text(
        """
joystick:
  name_contains: panel
  repeat_hz: 100
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
""",
        encoding="utf-8",
    )
    assert load_config(path).joystick.repeat_hz == 100
    for value in ("0", "-1", ".inf", ".nan", "1000", "false"):
        path.write_text(
            f"""
joystick:
  name_contains: panel
  repeat_hz: {value}
  pan: {{code: null, deadzone: 0, expo: 0}}
  tilt: {{code: null, deadzone: 0, expo: 0}}
  zoom: {{code: null, deadzone: 0, expo: 0}}
""",
            encoding="utf-8",
        )
        with pytest.raises(ConfigError, match="repeat_hz"):
            load_config(path)


def test_fine_speed_must_be_positive(tmp_path):
    path = tmp_path / "config.yaml"
    for value in ("0", "-0.5", "false", "fast"):
        path.write_text(
            f"""
joystick:
  name_contains: panel
  fine_speed: {value}
  pan: {{code: null, deadzone: 0, expo: 0}}
  tilt: {{code: null, deadzone: 0, expo: 0}}
  zoom: {{code: null, deadzone: 0, expo: 0}}
""",
            encoding="utf-8",
        )
        with pytest.raises(ConfigError, match="fine_speed"):
            load_config(path)


def test_button_code_accepts_decimal_string_and_evdev_name(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: ABS_X, deadzone: 0, expo: 0}
  tilt: {code: 1, deadzone: 0, expo: 0}
  zoom: {code: 2, deadzone: 0, expo: 0}
buttons:
  - {name: panel-22, code: "709", edge: press, action: ptz:home}
  - {name: south, code: BTN_SOUTH, edge: press, action: ptz:home}
""",
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.joystick.pan.code == 0
    assert config.buttons[0].code == 709
    assert config.buttons[1].code == 304


def test_coarse_and_fine_codes_load_from_integers_and_names(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: ABS_X, fine_code: ABS_RX, deadzone: 0, expo: 0}
  tilt: {code: ABS_Y, fine_code: ABS_RY, deadzone: 0, expo: 0}
  zoom: {code: 2, fine_code: 5, deadzone: 0, expo: 0}
""",
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.joystick.pan.code == 0
    assert config.joystick.pan.fine_code == 3
    assert config.joystick.tilt.code == 1
    assert config.joystick.tilt.fine_code == 4
    assert config.joystick.zoom.code == 2
    assert config.joystick.zoom.fine_code == 5


def test_red_set_can_be_coarse_and_blue_set_can_be_fine(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: ABS_RX, fine_code: ABS_X, deadzone: 0, expo: 0}
  tilt: {code: ABS_RY, fine_code: ABS_Y, deadzone: 0, expo: 0}
  zoom: {code: ABS_RZ, fine_code: ABS_Z, deadzone: 0, expo: 0}
""",
        encoding="utf-8",
    )
    config = load_config(path)
    assert config.joystick.pan.code == 3
    assert config.joystick.pan.fine_code == 0
    assert config.joystick.tilt.code == 4
    assert config.joystick.tilt.fine_code == 1
    assert config.joystick.zoom.code == 5
    assert config.joystick.zoom.fine_code == 2


def test_coarse_and_fine_cannot_share_a_code(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: 0, fine_code: 0, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="fine_code"):
        load_config(path)


def test_axis_codes_cannot_be_reused_across_axes(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: 0, fine_code: 3, deadzone: 0, expo: 0}
  tilt: {code: 1, fine_code: 3, deadzone: 0, expo: 0}
  zoom: {code: 2, fine_code: 5, deadzone: 0, expo: 0}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="reuses evdev code"):
        load_config(path)


def test_generic_pelco_serial_is_not_a_protocol(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
cameras:
  - {id: a, protocol: pelco_serial, address: 1, port: /dev/ttyUSB0}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="pelco_d, pelco_p"):
        load_config(path)
