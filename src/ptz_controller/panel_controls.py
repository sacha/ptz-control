"""Load side-panel control mappings and match the Farm Sim deck by name or USB id."""

from __future__ import annotations

from functools import lru_cache
from importlib.resources import files
from typing import Any

import yaml

PANEL_MAP_NAME = "logitech-g-farm-sim-side-panel.yaml"
PANEL_DEVICE_NAME = "Mad Catz Saitek Side Panel Control Deck"
PANEL_USB_VENDOR = 0x0738
PANEL_USB_PRODUCT = 0x2218


def is_farm_sim_side_panel(
    *,
    name: str | None = None,
    vendor: int | None = None,
    product: int | None = None,
) -> bool:
    """True when the device name or USB id is the Farm Sim side panel.

    A path string is not enough. Callers must pass the name or USB id read
    from the device, or the same identifiers already used for this controller.
    """

    if vendor == PANEL_USB_VENDOR and product == PANEL_USB_PRODUCT:
        return True
    if not name:
        return False
    lowered = name.strip().lower()
    known = PANEL_DEVICE_NAME.lower()
    return lowered == known or known in lowered


@lru_cache(maxsize=1)
def load_panel_mapping() -> dict[str, Any]:
    text = files("ptz_controller").joinpath("data", PANEL_MAP_NAME).read_text(encoding="utf-8")
    raw = yaml.safe_load(text)
    if not isinstance(raw, dict):
        raise ValueError(f"{PANEL_MAP_NAME} must be a mapping")
    return raw


def panel_code_labels() -> dict[str, str]:
    """Map decimal codes and evdev names to the control description."""

    mapping = load_panel_mapping()
    labels: dict[str, str] = {}
    for item in mapping.get("scroll_wheel") or []:
        _store_label(labels, item.get("code"), None, f"Scroll wheel {item.get('control')}")
    for item in mapping.get("stick") or []:
        _store_label(labels, item.get("code"), None, str(item.get("control") or ""))
    for item in mapping.get("buttons") or []:
        label = item.get("label")
        _store_label(labels, item.get("code"), None, f"Button {label}")
    for item in mapping.get("axes") or []:
        indicator = item.get("indicator")
        axis_name = item.get("name")
        control = item.get("control") or "Stick"
        if indicator and axis_name:
            text = f"{control} {axis_name} ({indicator} indicator)"
        else:
            text = str(control)
        _store_label(labels, item.get("code"), axis_name, text)
    return labels


def panel_form_controls() -> dict[str, list[dict[str, Any]]]:
    """Axis and button choices for the config form, named from the mapping file."""

    mapping = load_panel_mapping()
    axes: list[dict[str, Any]] = []
    for item in mapping.get("axes") or []:
        axis_name = item.get("name")
        code = item.get("code")
        indicator = item.get("indicator")
        control = item.get("control") or "Stick"
        if not isinstance(axis_name, str) or not axis_name:
            continue
        if indicator:
            label = f"{control} {axis_name} ({indicator} indicator)"
        else:
            label = str(control)
        axes.append(
            {
                "value": axis_name,
                "code": code if isinstance(code, int) and not isinstance(code, bool) else None,
                "name": axis_name,
                "label": label,
            }
        )
    buttons: list[dict[str, Any]] = []
    for item in mapping.get("scroll_wheel") or []:
        _append_button_choice(buttons, item.get("code"), f"Scroll wheel {item.get('control')}")
    for item in mapping.get("stick") or []:
        _append_button_choice(buttons, item.get("code"), str(item.get("control") or ""))
    for item in mapping.get("buttons") or []:
        label = item.get("label")
        _append_button_choice(buttons, item.get("code"), f"Button {label}")
    return {"axes": axes, "buttons": buttons}


def panel_gui_payload() -> dict[str, Any]:
    mapping = load_panel_mapping()
    right = mapping.get("right_button") or {}
    controls = panel_form_controls()
    return {
        "name": mapping.get("name"),
        "device_name": mapping.get("device_name") or PANEL_DEVICE_NAME,
        "usb_id": f"{PANEL_USB_VENDOR:04x}:{PANEL_USB_PRODUCT:04x}",
        "labels": panel_code_labels(),
        "axes": controls["axes"],
        "buttons": controls["buttons"],
        "right_button": {
            "code": right.get("code"),
            "note": right.get("note"),
            "indicator_blue": list(right.get("indicator_blue") or []),
            "indicator_red": list(right.get("indicator_red") or []),
        },
        "notes": list(mapping.get("notes") or []),
    }


def _append_button_choice(buttons: list[dict[str, Any]], code: object, text: str) -> None:
    if not text or not isinstance(code, int) or isinstance(code, bool):
        return
    buttons.append({"value": str(code), "code": code, "name": None, "label": text})


def _store_label(
    labels: dict[str, str], code: object, name: object, text: str
) -> None:
    if not text:
        return
    if isinstance(code, int) and not isinstance(code, bool):
        labels[str(code)] = text
    if isinstance(name, str) and name:
        labels[name] = text
        labels[name.upper()] = text
