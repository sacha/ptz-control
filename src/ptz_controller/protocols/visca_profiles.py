"""VISCA command lists selected by camera manufacturer and model.

Generic keeps the classic Sony VISCA payloads the controller already sent.
Hollyland Astra P1 uses the Hollyland spreadsheet
`docs/Visca command list 0714.xlsx` (sheets Control-1 and Control-2).

A command that is not in that camera's list is not sent. Inquiry packets are
listed in the spreadsheet and are not polled.
"""

from __future__ import annotations

from dataclasses import dataclass

GENERIC_MANUFACTURER = "generic"
GENERIC_MODEL = "generic"
HOLLYLAND_MANUFACTURER = "hollyland"
ASTRA_P1_MODEL = "astra_p1"

MANUFACTURERS: dict[str, dict[str, object]] = {
    GENERIC_MANUFACTURER: {
        "label": "Generic",
        "models": {GENERIC_MODEL: "Generic"},
    },
    HOLLYLAND_MANUFACTURER: {
        "label": "Hollyland",
        "models": {ASTRA_P1_MODEL: "Astra P1"},
    },
}


@dataclass(frozen=True)
class ViscaProfile:
    """Payloads after the address byte, without the trailing 0xFF."""

    manufacturer: str
    model: str
    preset_max: int
    pan_tilt_home: bytes
    zoom_stop: bytes
    focus_stop: bytes
    focus_far: bytes
    focus_near: bytes
    focus_auto: bytes
    focus_manual: bytes
    focus_one_push: bytes
    iris_stop: bytes
    iris_open: bytes
    iris_close: bytes
    wb_auto: bytes
    wb_one_push_mode: bytes
    wb_one_push_trigger: bytes
    memory_reset: int
    memory_set: int
    memory_recall: int
    menu_on: bytes
    menu_off: bytes
    menu_toggle: bytes | None
    menu_confirm: bytes | None
    menu_return: bytes | None
    ae_auto: bytes
    tracking_on: bytes | None
    tracking_off: bytes | None


# Classic VISCA command list used by Sony BRC/SRG/EVI cameras and restated in
# the ILME-FR7 VISCA command list. These are the bytes ViscaSerial already sent.
GENERIC = ViscaProfile(
    manufacturer=GENERIC_MANUFACTURER,
    model=GENERIC_MODEL,
    preset_max=127,
    pan_tilt_home=bytes((0x01, 0x06, 0x04)),
    zoom_stop=bytes((0x01, 0x04, 0x07, 0x00)),
    focus_stop=bytes((0x01, 0x04, 0x08, 0x00)),
    focus_far=bytes((0x01, 0x04, 0x08, 0x02)),
    focus_near=bytes((0x01, 0x04, 0x08, 0x03)),
    focus_auto=bytes((0x01, 0x04, 0x38, 0x02)),
    focus_manual=bytes((0x01, 0x04, 0x38, 0x03)),
    focus_one_push=bytes((0x01, 0x04, 0x18, 0x01)),
    iris_stop=bytes((0x01, 0x04, 0x0B, 0x00)),
    iris_open=bytes((0x01, 0x04, 0x0B, 0x02)),
    iris_close=bytes((0x01, 0x04, 0x0B, 0x03)),
    wb_auto=bytes((0x01, 0x04, 0x35, 0x00)),
    wb_one_push_mode=bytes((0x01, 0x04, 0x35, 0x03)),
    wb_one_push_trigger=bytes((0x01, 0x04, 0x10, 0x05)),
    memory_reset=0x00,
    memory_set=0x01,
    memory_recall=0x02,
    menu_on=bytes((0x01, 0x06, 0x06, 0x02)),
    menu_off=bytes((0x01, 0x06, 0x06, 0x03)),
    menu_toggle=None,
    menu_confirm=None,
    menu_return=None,
    ae_auto=bytes((0x01, 0x04, 0x39, 0x00)),
    tracking_on=None,
    tracking_off=None,
)

# Hollyland Astra P1, from Visca command list 0714.xlsx.
# Shared drive commands match Generic. Differences and extras:
#   preset pp 0 to 254 (Control-1 CAM_Memory)
#   one-click focusing 81 01 04 38 04 FF (Control-1 CAM_Focus)
#   menu ON/Off 81 01 06 06 10 FF, Confirm 05, Return 04 (Control-1 SYS_Menu)
#   humanoid tracking on/off 81 0A 11 54 02/03 FF (Control-2; remote F3/F4)
# CAM_Focus 18 01 is not in the spreadsheet and is not sent to an Astra P1.
ASTRA_P1 = ViscaProfile(
    manufacturer=HOLLYLAND_MANUFACTURER,
    model=ASTRA_P1_MODEL,
    preset_max=254,
    pan_tilt_home=bytes((0x01, 0x06, 0x04)),
    zoom_stop=bytes((0x01, 0x04, 0x07, 0x00)),
    focus_stop=bytes((0x01, 0x04, 0x08, 0x00)),
    focus_far=bytes((0x01, 0x04, 0x08, 0x02)),
    focus_near=bytes((0x01, 0x04, 0x08, 0x03)),
    focus_auto=bytes((0x01, 0x04, 0x38, 0x02)),
    focus_manual=bytes((0x01, 0x04, 0x38, 0x03)),
    focus_one_push=bytes((0x01, 0x04, 0x38, 0x04)),
    iris_stop=bytes((0x01, 0x04, 0x0B, 0x00)),
    iris_open=bytes((0x01, 0x04, 0x0B, 0x02)),
    iris_close=bytes((0x01, 0x04, 0x0B, 0x03)),
    wb_auto=bytes((0x01, 0x04, 0x35, 0x00)),
    wb_one_push_mode=bytes((0x01, 0x04, 0x35, 0x03)),
    wb_one_push_trigger=bytes((0x01, 0x04, 0x10, 0x05)),
    memory_reset=0x00,
    memory_set=0x01,
    memory_recall=0x02,
    menu_on=bytes((0x01, 0x06, 0x06, 0x02)),
    menu_off=bytes((0x01, 0x06, 0x06, 0x03)),
    menu_toggle=bytes((0x01, 0x06, 0x06, 0x10)),
    menu_confirm=bytes((0x01, 0x06, 0x06, 0x05)),
    menu_return=bytes((0x01, 0x06, 0x06, 0x04)),
    ae_auto=bytes((0x01, 0x04, 0x39, 0x00)),
    tracking_on=bytes((0x0A, 0x11, 0x54, 0x02)),
    tracking_off=bytes((0x0A, 0x11, 0x54, 0x03)),
)

_PROFILES = {
    (GENERIC_MANUFACTURER, GENERIC_MODEL): GENERIC,
    (HOLLYLAND_MANUFACTURER, ASTRA_P1_MODEL): ASTRA_P1,
}


def resolve_identity(manufacturer: str | None, model: str | None) -> tuple[str, str]:
    """Fill unset manufacturer or model. Both unset means Generic."""

    if not manufacturer and not model:
        return GENERIC_MANUFACTURER, GENERIC_MODEL
    if manufacturer and not model:
        models = MANUFACTURERS.get(manufacturer, {}).get("models")
        if isinstance(models, dict) and len(models) == 1:
            return manufacturer, next(iter(models))
        return manufacturer, model or ""
    if model and not manufacturer:
        for name, info in MANUFACTURERS.items():
            models = info.get("models")
            if isinstance(models, dict) and model in models:
                return name, model
        return manufacturer or "", model
    return manufacturer or "", model or ""


def visca_profile(manufacturer: str | None, model: str | None) -> ViscaProfile:
    key = resolve_identity(manufacturer, model)
    profile = _PROFILES.get(key)
    if profile is None:
        raise ValueError(f"unknown camera manufacturer/model {key[0]!r}/{key[1]!r}")
    return profile


def manufacturer_choices() -> list[dict[str, object]]:
    """Form metadata: manufacturer id, label, and models."""

    choices: list[dict[str, object]] = []
    for manufacturer, info in MANUFACTURERS.items():
        models = info["models"]
        assert isinstance(models, dict)
        choices.append(
            {
                "id": manufacturer,
                "label": info["label"],
                "models": [{"id": model, "label": label} for model, label in models.items()],
            }
        )
    return choices
