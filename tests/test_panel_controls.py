from pathlib import Path

from ptz_controller.joystick import configured_joystick_is_panel, joystick_choices, list_joysticks
from ptz_controller.panel_controls import (
    is_farm_sim_side_panel,
    load_panel_mapping,
    panel_code_labels,
    panel_form_controls,
    panel_gui_payload,
)

PANEL = "Mad Catz Saitek Side Panel Control Deck"
MAP_FILE = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "ptz_controller"
    / "data"
    / "logitech-g-farm-sim-side-panel.yaml"
)


def test_mapping_file_lists_named_controls():
    mapping = load_panel_mapping()
    assert MAP_FILE.is_file()
    assert mapping["device_name"] == PANEL
    labels = panel_code_labels()
    assert labels["712"] == "Scroll wheel Click"
    assert labels["713"] == "Scroll wheel Up"
    assert labels["714"] == "Scroll wheel Down"
    assert labels["715"] == "Red button on the stick"
    assert labels["304"] == "Button 1"
    assert labels["313"] == "Button 10"
    assert labels["314"] == "Button 11"
    assert labels["319"] == "Button 16"
    assert labels["704"] == "Button 17"
    assert labels["708"] == "Button 21"
    assert labels["709"] == "Button 22"
    assert labels["711"] == "Button 24"
    assert labels["ABS_X"] == "Stick ABS_X (blue indicator)"
    assert labels["0"] == "Stick ABS_X (blue indicator)"
    assert labels["ABS_RY"] == "Stick ABS_RY (red indicator)"
    assert mapping["right_button"]["code"] is None
    assert "There is only one scroll wheel." in mapping["notes"]


def test_form_controls_use_mapping_names():
    controls = panel_form_controls()
    axes = {item["value"]: item for item in controls["axes"]}
    buttons = {item["value"]: item for item in controls["buttons"]}
    assert axes["ABS_X"]["label"] == "Stick ABS_X (blue indicator)"
    assert axes["ABS_X"]["code"] == 0
    assert axes["ABS_RY"]["label"] == "Stick ABS_RY (red indicator)"
    assert buttons["304"]["label"] == "Button 1"
    assert buttons["712"]["label"] == "Scroll wheel Click"
    assert buttons["715"]["label"] == "Red button on the stick"
    assert "288" not in buttons
    payload = panel_gui_payload()
    assert payload["axes"] == controls["axes"]
    assert payload["buttons"] == controls["buttons"]


def test_panel_match_uses_name_or_usb_id_not_path():
    assert is_farm_sim_side_panel(name=PANEL)
    assert is_farm_sim_side_panel(vendor=0x0738, product=0x2218)
    assert is_farm_sim_side_panel(name="Other stick", vendor=0x0738, product=0x2218)
    assert not is_farm_sim_side_panel(name="Microsoft X-Box pad", vendor=0x045E, product=0x028E)
    assert not is_farm_sim_side_panel(name="/dev/input/event4")
    assert not is_farm_sim_side_panel()


def test_configured_panel_match_does_not_use_typed_path_alone():
    other = {
        "path": "/dev/input/event4",
        "target": "/dev/input/event4",
        "name": "Microsoft X-Box pad",
        "vendor": 0x045E,
        "product": 0x028E,
        "available": True,
        "panel": False,
    }
    panel = {
        "path": "/dev/input/by-id/usb-Mad_Catz_Saitek_Side_Panel_Control_Deck-event-joystick",
        "target": "/dev/input/event7",
        "name": PANEL,
        "vendor": 0x0738,
        "product": 0x2218,
        "available": True,
        "panel": True,
    }
    assert configured_joystick_is_panel("/dev/input/event4", "Side Panel", [other]) is False
    assert configured_joystick_is_panel("/dev/input/event7", None, [panel]) is True
    assert configured_joystick_is_panel(None, "Side Panel", [panel]) is True
    assert configured_joystick_is_panel("/dev/input/event4", None, []) is False
    assert configured_joystick_is_panel("/dev/input/event4", "Side Panel", []) is True
    assert (
        configured_joystick_is_panel(
            "/dev/input/by-id/usb-Mad_Catz_Saitek_Side_Panel_Control_Deck-event-joystick",
            None,
            [],
        )
        is True
    )


def test_list_joysticks_prefers_by_id_and_shows_name(tmp_path, monkeypatch):
    by_id = tmp_path / "by-id"
    by_id.mkdir()
    link = by_id / "usb-Mad_Catz_Saitek_Side_Panel_Control_Deck-event-joystick"
    target = tmp_path / "event7"
    target.write_text("", encoding="utf-8")
    link.symlink_to(target)
    monkeypatch.setattr("ptz_controller.joystick._input_by_id_root", lambda: by_id)
    monkeypatch.setattr("ptz_controller.joystick._event_nodes", lambda: [str(target)])
    monkeypatch.setattr(
        "ptz_controller.joystick._read_device_info",
        lambda path: {
            "name": PANEL,
            "vendor": 0x0738,
            "product": 0x2218,
            "joystick": True,
        },
    )
    found = list_joysticks()
    assert len(found) == 1
    assert found[0]["path"] == str(link)
    assert found[0]["name"] == PANEL
    assert found[0]["usb_id"] == "0738:2218"
    assert found[0]["panel"] is True
    assert PANEL in str(found[0]["label"])


def test_unplugged_configured_joystick_stays_listed(monkeypatch):
    monkeypatch.setattr("ptz_controller.joystick.list_joysticks", lambda: [])
    missing = "/dev/input/by-id/usb-missing-joystick-event-joystick"
    choices = joystick_choices(missing)
    assert choices[0]["path"] == missing
    assert choices[0]["available"] is False
    assert "unavailable" in str(choices[0]["label"])
