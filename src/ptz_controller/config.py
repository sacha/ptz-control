"""Load and check /etc/ptz-controller/config.yaml."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from ptz_controller.actions import DISCRETE_PTZ, LENS_DIRECTION, ButtonBinding
from ptz_controller.companion import ENDPOINTS, CompanionAction, CompanionConnection

EDGES = {"press", "down", "up", "hold"}


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class AxisConfig:
    code: int | None
    invert: bool
    deadzone: float
    expo: float


@dataclass(frozen=True)
class JoystickConfig:
    name_contains: str
    path: str | None
    repeat_hz: float
    pan: AxisConfig
    tilt: AxisConfig
    zoom: AxisConfig


@dataclass(frozen=True)
class PelcoSerialConfig:
    enabled: bool
    port: str
    baud: int
    address: int
    pan_speed_max: int
    tilt_speed_max: int
    zoom_speed_max: int
    focus_speed: int


@dataclass(frozen=True)
class ViscaSerialConfig:
    enabled: bool
    port: str
    baud: int
    address: int
    pan_speed_max: int
    tilt_speed_max: int
    zoom_speed_max: int


@dataclass(frozen=True)
class ViscaIPConfig:
    enabled: bool
    host: str
    port: int
    pan_speed_max: int
    tilt_speed_max: int
    zoom_speed_max: int


@dataclass(frozen=True)
class OutputsConfig:
    pelco_serial: PelcoSerialConfig
    visca_serial: ViscaSerialConfig
    visca_ip: ViscaIPConfig


@dataclass(frozen=True)
class CompanionConfig:
    timeout_seconds: float
    connections: dict[str, CompanionConnection]
    actions: dict[str, CompanionAction]


@dataclass(frozen=True)
class AppConfig:
    joystick: JoystickConfig
    outputs: OutputsConfig
    companion: CompanionConfig
    buttons: list[ButtonBinding]


def load_config(path: str | Path) -> AppConfig:
    source = Path(path)
    try:
        raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"config not found: {source}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"config is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("config must be a YAML mapping")
    _reject_unknown(raw, {"joystick", "outputs", "companion", "buttons"}, "config")
    if "joystick" not in raw:
        raise ConfigError("config.joystick is required")
    companion = _companion(raw.get("companion") or {})
    return AppConfig(
        joystick=_joystick(raw["joystick"]),
        outputs=_outputs(raw.get("outputs") or {}),
        companion=companion,
        buttons=_buttons(raw.get("buttons") or [], companion),
    )


def _joystick(raw: object) -> JoystickConfig:
    data = _mapping(raw, "joystick")
    _reject_unknown(data, {"name_contains", "path", "repeat_hz", "pan", "tilt", "zoom"}, "joystick")
    repeat = data.get("repeat_hz", 10)
    if isinstance(repeat, bool) or not isinstance(repeat, (int, float)) or repeat <= 0:
        raise ConfigError("joystick.repeat_hz must be a positive number")
    return JoystickConfig(
        name_contains=str(data.get("name_contains") or ""),
        path=_optional_str(data.get("path"), "joystick.path"),
        repeat_hz=float(repeat),
        pan=_axis(data.get("pan"), "joystick.pan"),
        tilt=_axis(data.get("tilt"), "joystick.tilt"),
        zoom=_axis(data.get("zoom"), "joystick.zoom"),
    )


def _axis(raw: object, where: str) -> AxisConfig:
    data = _mapping(raw, where)
    _reject_unknown(data, {"code", "invert", "deadzone", "expo"}, where)
    deadzone = data.get("deadzone", 0.08)
    expo = data.get("expo", 0.3)
    if isinstance(deadzone, bool) or not isinstance(deadzone, (int, float)):
        raise ConfigError(f"{where}.deadzone must be a number")
    if isinstance(expo, bool) or not isinstance(expo, (int, float)):
        raise ConfigError(f"{where}.expo must be a number")
    if not 0.0 <= float(deadzone) < 1.0:
        raise ConfigError(f"{where}.deadzone must be in [0, 1)")
    if not 0.0 <= float(expo) <= 1.0:
        raise ConfigError(f"{where}.expo must be in [0, 1]")
    invert = data.get("invert", False)
    if not isinstance(invert, bool):
        raise ConfigError(f"{where}.invert must be true or false")
    return AxisConfig(
        code=_code(data.get("code"), where),
        invert=invert,
        deadzone=float(deadzone),
        expo=float(expo),
    )


def _outputs(raw: object) -> OutputsConfig:
    data = _mapping(raw, "outputs")
    _reject_unknown(data, {"pelco_serial", "visca_serial", "visca_ip"}, "outputs")
    pelco = _pelco(data.get("pelco_serial"))
    visca = _visca_serial(data.get("visca_serial"))
    ip = _visca_ip(data.get("visca_ip"))
    ports = [
        (name, cfg.port)
        for name, cfg in (("pelco_serial", pelco), ("visca_serial", visca))
        if cfg.enabled
    ]
    if len(ports) == 2 and ports[0][1] == ports[1][1]:
        raise ConfigError(
            f"outputs.{ports[0][0]} and outputs.{ports[1][0]} both use {ports[0][1]}; "
            "enable one protocol per serial port"
        )
    return OutputsConfig(pelco_serial=pelco, visca_serial=visca, visca_ip=ip)


def _pelco(raw: object) -> PelcoSerialConfig:
    if raw is None:
        raw = {"enabled": False}
    data = _mapping(raw, "outputs.pelco_serial")
    _reject_unknown(
        data,
        {
            "enabled",
            "port",
            "baud",
            "address",
            "pan_speed_max",
            "tilt_speed_max",
            "zoom_speed_max",
            "focus_speed",
        },
        "outputs.pelco_serial",
    )
    enabled = _bool(data.get("enabled", False), "outputs.pelco_serial.enabled")
    return PelcoSerialConfig(
        enabled=enabled,
        port=_str(data.get("port", "/dev/ttyUSB0"), "outputs.pelco_serial.port"),
        baud=_int(data.get("baud", 2400), "outputs.pelco_serial.baud", minimum=1),
        address=_int(
            data.get("address", 1),
            "outputs.pelco_serial.address",
            minimum=1,
            maximum=255,
        ),
        pan_speed_max=_int(
            data.get("pan_speed_max", 63),
            "outputs.pelco_serial.pan_speed_max",
            minimum=1,
            maximum=64,
        ),
        tilt_speed_max=_int(
            data.get("tilt_speed_max", 63),
            "outputs.pelco_serial.tilt_speed_max",
            minimum=1,
            maximum=63,
        ),
        zoom_speed_max=_int(
            data.get("zoom_speed_max", 3),
            "outputs.pelco_serial.zoom_speed_max",
            minimum=0,
            maximum=3,
        ),
        focus_speed=_int(
            data.get("focus_speed", 2), "outputs.pelco_serial.focus_speed", minimum=0, maximum=3
        ),
    )


def _visca_serial(raw: object) -> ViscaSerialConfig:
    if raw is None:
        raw = {"enabled": False}
    data = _mapping(raw, "outputs.visca_serial")
    _reject_unknown(
        data,
        {"enabled", "port", "baud", "address", "pan_speed_max", "tilt_speed_max", "zoom_speed_max"},
        "outputs.visca_serial",
    )
    return ViscaSerialConfig(
        enabled=_bool(data.get("enabled", False), "outputs.visca_serial.enabled"),
        port=_str(data.get("port", "/dev/ttyUSB0"), "outputs.visca_serial.port"),
        baud=_int(data.get("baud", 9600), "outputs.visca_serial.baud", minimum=1),
        address=_int(data.get("address", 1), "outputs.visca_serial.address", minimum=1, maximum=7),
        pan_speed_max=_int(
            data.get("pan_speed_max", 24),
            "outputs.visca_serial.pan_speed_max",
            minimum=1,
            maximum=127,
        ),
        tilt_speed_max=_int(
            data.get("tilt_speed_max", 20),
            "outputs.visca_serial.tilt_speed_max",
            minimum=1,
            maximum=127,
        ),
        zoom_speed_max=_int(
            data.get("zoom_speed_max", 7),
            "outputs.visca_serial.zoom_speed_max",
            minimum=0,
            maximum=7,
        ),
    )


def _visca_ip(raw: object) -> ViscaIPConfig:
    if raw is None:
        raw = {"enabled": False}
    data = _mapping(raw, "outputs.visca_ip")
    _reject_unknown(
        data,
        {"enabled", "host", "port", "pan_speed_max", "tilt_speed_max", "zoom_speed_max"},
        "outputs.visca_ip",
    )
    return ViscaIPConfig(
        enabled=_bool(data.get("enabled", False), "outputs.visca_ip.enabled"),
        host=_str(data.get("host", "127.0.0.1"), "outputs.visca_ip.host"),
        port=_int(data.get("port", 52381), "outputs.visca_ip.port", minimum=1, maximum=65535),
        pan_speed_max=_int(
            data.get("pan_speed_max", 24), "outputs.visca_ip.pan_speed_max", minimum=1, maximum=127
        ),
        tilt_speed_max=_int(
            data.get("tilt_speed_max", 20),
            "outputs.visca_ip.tilt_speed_max",
            minimum=1,
            maximum=127,
        ),
        zoom_speed_max=_int(
            data.get("zoom_speed_max", 7), "outputs.visca_ip.zoom_speed_max", minimum=0, maximum=7
        ),
    )


def _companion(raw: object) -> CompanionConfig:
    data = _mapping(raw, "companion")
    _reject_unknown(data, {"timeout_seconds", "connections", "actions"}, "companion")
    timeout = data.get("timeout_seconds", 2)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ConfigError("companion.timeout_seconds must be a positive number")
    connections_raw = data.get("connections") or {}
    actions_raw = data.get("actions") or {}
    if not isinstance(connections_raw, dict) or not isinstance(actions_raw, dict):
        raise ConfigError("companion.connections and companion.actions must be mappings")
    connections = {name: _connection(name, value) for name, value in connections_raw.items()}
    actions = {name: _action(name, value, connections) for name, value in actions_raw.items()}
    return CompanionConfig(timeout_seconds=float(timeout), connections=connections, actions=actions)


def _connection(name: str, raw: object) -> CompanionConnection:
    where = f"companion.connections.{name}"
    data = _mapping(raw, where)
    _reject_unknown(data, {"host", "port", "scheme", "authorization"}, where)
    scheme = str(data.get("scheme", "http"))
    if scheme not in {"http", "https"}:
        raise ConfigError(f"{where}.scheme must be http or https")
    return CompanionConnection(
        host=_str(data.get("host"), f"{where}.host"),
        port=_int(data.get("port", 8000), f"{where}.port", minimum=1, maximum=65535),
        scheme=scheme,
        authorization=_optional_str(data.get("authorization"), f"{where}.authorization"),
    )


def _action(name: str, raw: object, connections: dict[str, CompanionConnection]) -> CompanionAction:
    where = f"companion.actions.{name}"
    data = _mapping(raw, where)
    _reject_unknown(data, {"connection", "page", "row", "column", "endpoint"}, where)
    connection = _str(data.get("connection"), f"{where}.connection")
    if connection not in connections:
        raise ConfigError(f"{where} references unknown connection {connection!r}")
    endpoint = str(data.get("endpoint", "press"))
    if endpoint not in ENDPOINTS:
        raise ConfigError(f"{where}.endpoint must be one of {', '.join(ENDPOINTS)}")
    return CompanionAction(
        connection=connection,
        page=_int(data.get("page"), f"{where}.page", minimum=1),
        row=_int(data.get("row"), f"{where}.row", minimum=0),
        column=_int(data.get("column"), f"{where}.column", minimum=0),
        endpoint=endpoint,
    )


def _buttons(raw: object, companion: CompanionConfig) -> list[ButtonBinding]:
    if not isinstance(raw, list):
        raise ConfigError("buttons must be a list")
    bindings: list[ButtonBinding] = []
    seen: dict[int, str] = {}
    for index, item in enumerate(raw):
        binding = _button(index, item, companion)
        if binding.code is not None:
            other = seen.get(binding.code)
            if other is not None:
                raise ConfigError(
                    f"buttons[{index}] reuses evdev code {binding.code} already used by {other}"
                )
            seen[binding.code] = binding.name
        bindings.append(binding)
    return bindings


def _button(index: int, raw: object, companion: CompanionConfig) -> ButtonBinding:
    where = f"buttons[{index}]"
    data = _mapping(raw, where)
    _reject_unknown(data, {"name", "code", "edge", "action", "preset", "pulse_ms"}, where)
    name = _str(data.get("name"), f"{where}.name")
    edge = _str(data.get("edge"), f"{where}.edge")
    if edge not in EDGES:
        raise ConfigError(f"{where}.edge must be one of {', '.join(sorted(EDGES))}")
    action = _str(data.get("action"), f"{where}.action")
    if action.count(":") != 1:
        raise ConfigError(f"{where}.action must look like companion:<id> or ptz:<name>")
    kind, target = action.split(":", 1)
    preset = data.get("preset")
    pulse = data.get("pulse_ms")
    if preset is not None:
        preset = _int(preset, f"{where}.preset", minimum=0, maximum=255)
    if pulse is not None:
        pulse = _int(pulse, f"{where}.pulse_ms", minimum=1, maximum=5000)
    if kind == "companion":
        if target not in companion.actions:
            raise ConfigError(f"{where} references unknown companion action {target!r}")
        if preset is not None or pulse is not None:
            raise ConfigError(f"{where} companion binding does not take preset or pulse_ms")
    elif kind == "ptz":
        _check_ptz_binding(where, target, edge, preset, pulse)
    else:
        raise ConfigError(f"{where}.action kind must be companion or ptz")
    return ButtonBinding(
        name=name,
        code=_code(data.get("code"), where),
        edge=edge,
        action=action,
        preset=preset,
        pulse_ms=pulse,
    )


def _check_ptz_binding(
    where: str,
    target: str,
    edge: str,
    preset: int | None,
    pulse: int | None,
) -> None:
    if target in LENS_DIRECTION:
        if preset is not None:
            raise ConfigError(f"{where} does not take preset")
        held = edge == "hold"
        pulsed = edge == "press" and pulse is not None
        if not held and not pulsed:
            raise ConfigError(
                f"{where} {target} needs edge: hold, or edge: press with pulse_ms, "
                "so the axis is stopped again"
            )
        if edge == "hold" and pulse is not None:
            raise ConfigError(f"{where} hold bindings must not set pulse_ms")
        return
    if target not in DISCRETE_PTZ:
        known = ", ".join(sorted(set(LENS_DIRECTION) | DISCRETE_PTZ))
        raise ConfigError(f"{where} unknown ptz action {target!r}; known: {known}")
    if edge == "hold":
        raise ConfigError(f"{where} {target} is a one-shot; use edge press, down, or up")
    if pulse is not None:
        raise ConfigError(f"{where} {target} does not take pulse_ms")
    needs_preset = target in {"preset_store", "preset_recall", "preset_clear"}
    if needs_preset and preset is None:
        raise ConfigError(f"{where} {target} requires preset")
    if not needs_preset and preset is not None:
        raise ConfigError(f"{where} {target} does not take preset")


def _code(value: object, where: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ConfigError(f"{where}.code must be an integer, an evdev name, or null")
    if isinstance(value, int):
        if value < 0:
            raise ConfigError(f"{where}.code must be >= 0")
        return value
    if isinstance(value, str):
        return _evdev_name(value, where)
    raise ConfigError(f"{where}.code must be an integer, an evdev name, or null")


def _evdev_name(name: str, where: str) -> int:
    try:
        import evdev.ecodes as ecodes
    except ImportError as exc:
        raise ConfigError(f"{where}.code name {name!r} needs the evdev package") from exc
    if not hasattr(ecodes, name):
        raise ConfigError(f"{where}.code unknown evdev name {name!r}")
    value = getattr(ecodes, name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{where}.code {name!r} is not a single evdev code")
    return value


def _mapping(value: object, where: str) -> dict:
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a mapping")
    return value


def _reject_unknown(data: dict, allowed: set[str], where: str) -> None:
    extra = sorted(set(data) - allowed)
    if extra:
        raise ConfigError(f"{where} has unknown keys: {', '.join(extra)}")


def _bool(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where} must be true or false")
    return value


def _str(value: object, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"{where} must be a non-empty string")
    return value


def _optional_str(value: object, where: str) -> str | None:
    if value is None:
        return None
    return _str(value, where)


def _int(
    value: object,
    where: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{where} must be an integer")
    if minimum is not None and value < minimum:
        raise ConfigError(f"{where} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{where} must be <= {maximum}")
    return value
