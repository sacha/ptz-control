from pathlib import Path

import pytest

from ptz_controller.config import ConfigError, load_config

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "config.example.yaml"


def test_example_config_loads_with_axes_unset_and_outputs_disabled():
    config = load_config(EXAMPLE)
    assert config.joystick.pan.code is None
    assert config.joystick.tilt.code is None
    assert config.joystick.zoom.code is None
    assert config.joystick.name_contains == "Side Panel"
    assert config.outputs.pelco_serial.enabled is False
    assert config.outputs.visca_serial.enabled is False
    assert config.outputs.visca_ip.enabled is False
    assert config.outputs.visca_ip.port == 52381
    assert config.companion.actions["example"].page == 1
    assert config.companion.actions["example"].row == 0
    assert config.companion.actions["example"].column == 2
    assert all(binding.code is None for binding in config.buttons)
    assert any(binding.action == "ptz:wb_one_push" for binding in config.buttons)
    assert any(binding.action == "companion:example" for binding in config.buttons)


def test_two_enabled_serial_protocols_cannot_share_a_port(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: Side Panel
  repeat_hz: 10
  pan: {code: 0, invert: false, deadzone: 0.1, expo: 0}
  tilt: {code: 1, invert: false, deadzone: 0.1, expo: 0}
  zoom: {code: 2, invert: false, deadzone: 0.1, expo: 0}
outputs:
  pelco_serial: {enabled: true, port: /dev/ttyUSB0, baud: 2400, address: 1}
  visca_serial: {enabled: true, port: /dev/ttyUSB0, baud: 9600, address: 1}
buttons: []
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="one protocol per serial port"):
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
