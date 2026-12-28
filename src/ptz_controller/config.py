"""Load and check /etc/ptz-controller/config.yaml."""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path

import yaml

from ptz_controller.actions import (
    DISCRETE_PTZ,
    LENS_DIRECTION,
    MODIFIER_PTZ,
    STEP_DIRECTION,
    ButtonBinding,
    Macro,
    MacroStep,
)
from ptz_controller.companion import ENDPOINTS, CompanionAction, CompanionConnection
from ptz_controller.protocols.visca_profiles import MANUFACTURERS, resolve_identity, visca_profile

EDGES = {"press", "down", "up", "hold"}
SERIAL_PROTOCOLS = {"pelco_d", "pelco_p", "visca_serial"}
PELCO_PROTOCOLS = {"pelco_d", "pelco_p"}
SERIAL_LIMITS = (10, 25, 50, 100)
DEFAULT_SERIAL_LIMIT = 50


class ConfigError(Exception):
    pass


# Default fine-stick multiplier. 0.5 is half of coarse at the same deflection.
FINE_SPEED = 0.5
# Upper bound so the joystick session cannot poll with a near-zero select timeout.
MAX_REPEAT_HZ = 100.0


@dataclass(frozen=True)
class AxisConfig:
    code: int | None
    invert: bool
    deadzone: float
    expo: float
    center: int | None = None
    fine_code: int | None = None


@dataclass(frozen=True)
class JoystickConfig:
    name_contains: str
    path: str | None
    repeat_hz: float
    pan: AxisConfig
    tilt: AxisConfig
    zoom: AxisConfig
    fine_speed: float = FINE_SPEED


@dataclass(frozen=True)
class SerialPortConfig:
    port: str
    baud: int


@dataclass(frozen=True)
class CameraConfig:
    id: str
    protocol: str
    address: int
    host: str
    serial_port: str
    baud: int
    ip_port: int
    pan_speed_max: int
    tilt_speed_max: int
    zoom_speed_max: int
    focus_speed: int
    manufacturer: str = "generic"
    model: str = "generic"


@dataclass(frozen=True)
class StationConfig:
    id: str
    serial_owner: str
    serial_host: str
    serial_port: int
    listen_host: str
    hold_seconds: float
    secret: str | None = None


@dataclass(frozen=True)
class WebConfig:
    enabled: bool
    host: str
    port: int
    serial_limit: int = DEFAULT_SERIAL_LIMIT
    password: str | None = None


@dataclass(frozen=True)
class CompanionConfig:
    timeout_seconds: float
    connections: dict[str, CompanionConnection]
    actions: dict[str, CompanionAction]


@dataclass(frozen=True)
class AppConfig:
    joystick: JoystickConfig
    cameras: tuple[CameraConfig, ...]
    default_camera: str | None
    station: StationConfig | None
    web: WebConfig
    companion: CompanionConfig
    buttons: list[ButtonBinding]
    serial_ports: tuple[SerialPortConfig, ...] = ()
    macros: tuple[Macro, ...] = ()


DEFAULT_WEB = WebConfig(
    enabled=True, host="0.0.0.0", port=8080, serial_limit=DEFAULT_SERIAL_LIMIT, password=None
)
MAX_WEB_PASSWORD = 256
MAX_STATION_SECRET = 64

_FALLBACK_YAML = """
joystick:
  name_contains: unconfigured
  path: null
  repeat_hz: 10
  fine_speed: 0.5
  pan: {code: null, invert: false, deadzone: 0.08, expo: 0.3}
  tilt: {code: null, invert: false, deadzone: 0.08, expo: 0.3}
  zoom: {code: null, invert: false, deadzone: 0.10, expo: 0.2}
cameras: []
buttons: []
web:
  enabled: true
  host: 0.0.0.0
  port: 8080
"""


def owns_serial(config: AppConfig) -> bool:
    """True when this Pi opens the USB RS-485 adapter and drives every camera."""

    if config.station is None:
        return True
    return config.station.id == config.station.serial_owner


def load_config(path: str | Path) -> AppConfig:
    source = Path(path)
    try:
        text = source.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"config not found: {source}") from exc
    except OSError as exc:
        raise ConfigError(f"config could not be read: {source}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"config is not valid UTF-8: {source}") from exc
    return loads_config(text)


def fallback_config(web: WebConfig | None = None) -> AppConfig:
    """Safe in-memory config used while the file on disk is invalid."""

    config = loads_config(_FALLBACK_YAML)
    chosen = DEFAULT_WEB if web is None else web
    return replace(
        config,
        web=WebConfig(
            enabled=True,
            host=chosen.host,
            port=chosen.port,
            serial_limit=chosen.serial_limit,
            password=chosen.password,
        ),
    )


def peek_web_config(path: str | Path) -> WebConfig:
    """Read web bind settings without requiring the rest of the file to be valid."""

    source = Path(path)
    password = peek_web_password(source)
    try:
        raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return replace(DEFAULT_WEB, password=password)
    if not isinstance(raw, dict):
        return replace(DEFAULT_WEB, password=password)
    try:
        parsed = _web(raw.get("web"))
    except ConfigError:
        return replace(DEFAULT_WEB, password=password)
    return WebConfig(
        enabled=True,
        host=parsed.host,
        port=parsed.port,
        serial_limit=parsed.serial_limit,
        password=parsed.password if parsed.password is not None else password,
    )


def peek_web_password(path: str | Path) -> str | None:
    """Return web.password when it can be read from the file, even if the rest is invalid."""

    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return peek_web_password_text(text)


def peek_web_password_text(text: str) -> str | None:
    password, _secret = peek_config_secrets(text)
    return password


def peek_config_secrets(text: str) -> tuple[str | None, str | None]:
    """Read web.password and station.secret from YAML text when those keys can be read."""

    password = None
    secret = None
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError:
        raw = None
    if isinstance(raw, dict):
        web = raw.get("web")
        if isinstance(web, dict):
            password = _peek_secret_value(web.get("password"), MAX_WEB_PASSWORD)
        station = raw.get("station")
        if isinstance(station, dict):
            secret = _peek_secret_value(station.get("secret"), MAX_STATION_SECRET)
        if password is not None or secret is not None:
            return password, secret
    return _peek_secrets_from_lines(text)


def _peek_secret_value(value: object, maximum: int) -> str | None:
    if not isinstance(value, str) or value == "":
        return None
    raw = value.encode("utf-8")
    if len(raw) > maximum or any(ord(char) < 32 for char in value):
        return None
    return value


def _peek_secrets_from_lines(text: str) -> tuple[str | None, str | None]:
    password = None
    secret = None
    try:
        lines = text.splitlines()
    except Exception:
        return None, None
    stack: list[tuple[int, str]] = []
    for line in lines:
        try:
            parsed = _yaml_key(line)
        except ConfigError:
            continue
        if parsed is None:
            continue
        indent, key, inline = parsed
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parents = [name for _, name in stack]
        value = _yaml_scalar(line)
        if parents == ["web"] and key == "password" and not inline:
            password = _peek_secret_value(value, MAX_WEB_PASSWORD)
        elif parents == ["station"] and key == "secret" and not inline:
            secret = _peek_secret_value(value, MAX_STATION_SECRET)
        stack.append((indent, key))
    return password, secret


def _yaml_scalar(line: str) -> str | None:
    code = _strip_yaml_comment(line).strip()
    if ":" not in code:
        return None
    value = code.split(":", 1)[1].strip()
    if not value or value in {"null", "~", "Null", "NULL"}:
        return None
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value


def redact_config_mapping(mapping: dict) -> dict:
    """Copy a config mapping without the web password or station secret."""

    redacted = dict(mapping)
    web = redacted.get("web")
    if isinstance(web, dict):
        web = dict(web)
        web.pop("password", None)
        redacted["web"] = web
    station = redacted.get("station")
    if isinstance(station, dict):
        station = dict(station)
        station.pop("secret", None)
        redacted["station"] = station
    return redacted


def redact_config_text(text: str) -> str:
    """Return YAML with web.password and station.secret removed. Comments stay when possible."""

    try:
        lines = text.splitlines(keepends=True)
    except Exception:
        return text
    stack: list[tuple[int, str]] = []
    kept: list[str] = []
    for line in lines:
        try:
            parsed = _yaml_key(line)
        except ConfigError:
            kept.append(line)
            continue
        if parsed is not None:
            indent, key, inline = parsed
            while stack and indent <= stack[-1][0]:
                stack.pop()
            parents = [name for _, name in stack]
            if not inline and (
                (parents == ["web"] and key == "password")
                or (parents == ["station"] and key == "secret")
            ):
                continue
            stack.append((indent, key))
        kept.append(line)
    redacted = "".join(kept)
    password, secret = peek_config_secrets(redacted)
    if password is None and secret is None:
        return redacted
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError:
        return redacted
    if not isinstance(raw, dict):
        return redacted
    return yaml.safe_dump(
        redact_config_mapping(raw),
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
    )


def keep_config_secrets(new_text: str, existing_text: str) -> str:
    """Fill a blank or omitted password or station secret from the file already on disk."""

    new_password, new_secret = peek_config_secrets(new_text)
    old_password, old_secret = peek_config_secrets(existing_text)
    updated = new_text
    if not new_password and old_password:
        updated = _restore_section_secret(
            updated, existing_text, "web", "password", old_password
        )
    if not new_secret and old_secret:
        updated = _restore_section_secret(
            updated, existing_text, "station", "secret", old_secret
        )
    return updated


def _restore_section_secret(
    new_text: str, existing_text: str, section: str, key: str, value: str
) -> str:
    """Put a kept secret back, preferring the line and place it had on disk."""

    cleaned = _drop_blank_section_key(new_text, section, key)
    line, previous = _yaml_section_line(existing_text, section, key)
    if line is None:
        return _upsert_yaml_key(cleaned, section, key, value)
    return _insert_section_line(cleaned, section, line, previous)


def _drop_blank_section_key(text: str, section: str, key: str) -> str:
    lines = text.splitlines(keepends=True)
    stack: list[tuple[int, str]] = []
    kept: list[str] = []
    for line in lines:
        try:
            parsed = _yaml_key(line)
        except ConfigError:
            kept.append(line)
            continue
        if parsed is not None:
            indent, name, inline = parsed
            while stack and indent <= stack[-1][0]:
                stack.pop()
            parents = [item for _, item in stack]
            if parents == [section] and name == key and not inline:
                if _yaml_scalar(line) in {None, ""}:
                    continue
            stack.append((indent, name))
        kept.append(line)
    return "".join(kept)


def _yaml_section_line(text: str, section: str, key: str) -> tuple[str | None, str | None]:
    stack: list[tuple[int, str]] = []
    previous: str | None = None
    found: str | None = None
    found_previous: str | None = None
    in_section = False
    section_indent: int | None = None
    for line in text.splitlines(keepends=True):
        try:
            parsed = _yaml_key(line)
        except ConfigError:
            continue
        if parsed is None:
            continue
        indent, name, inline = parsed
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parents = [item for _, item in stack]
        if not parents and name == section and not inline:
            in_section = True
            section_indent = indent
            previous = None
        elif in_section and section_indent is not None and indent <= section_indent:
            in_section = False
        if in_section and parents == [section] and name == key and not inline:
            found = line if line.endswith("\n") else line + "\n"
            found_previous = previous
        if in_section and parents == [section] and not inline:
            previous = name
        stack.append((indent, name))
    return found, found_previous


def _insert_section_line(text: str, section: str, line: str, previous: str | None) -> str:
    lines = text.splitlines(keepends=True)
    stack: list[tuple[int, str]] = []
    section_header: int | None = None
    after_previous: int | None = None
    last_child: int | None = None
    in_section = False
    section_indent: int | None = None
    for index, current in enumerate(lines):
        try:
            parsed = _yaml_key(current)
        except ConfigError:
            continue
        if parsed is None:
            continue
        indent, name, inline = parsed
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parents = [item for _, item in stack]
        if not parents and name == section and not inline:
            section_header = index
            in_section = True
            section_indent = indent
        elif in_section and section_indent is not None and indent <= section_indent:
            in_section = False
        if in_section and parents == [section] and not inline:
            last_child = index
            if previous is not None and name == previous:
                after_previous = index
        stack.append((indent, name))
    ending = line if line.endswith("\n") else line + "\n"
    if section_header is None:
        prefix = "" if text.endswith("\n") or not text else "\n"
        return f"{text}{prefix}{section}:\n{ending}"
    if after_previous is not None:
        insert_at = after_previous + 1
    elif last_child is not None:
        insert_at = last_child + 1
    else:
        insert_at = section_header + 1
    lines.insert(insert_at, ending)
    return "".join(lines)


def keep_mapping_secrets(mapping: object, existing_text: str) -> object:
    if not isinstance(mapping, dict):
        return mapping
    kept = dict(mapping)
    old_password, old_secret = peek_config_secrets(existing_text)
    web = kept.get("web")
    if isinstance(web, dict):
        web = dict(web)
        password = web.get("password")
        if (password is None or password == "") and old_password:
            web["password"] = old_password
        kept["web"] = web
    elif old_password:
        kept["web"] = {"password": old_password}
    station = kept.get("station")
    if isinstance(station, dict):
        station = dict(station)
        secret = station.get("secret")
        if (secret is None or secret == "") and old_secret:
            station["secret"] = old_secret
        kept["station"] = station
    return kept


def _upsert_yaml_key(text: str, section: str, key: str, value: str) -> str:
    quoted = yaml.safe_dump(value, default_style='"').strip()
    lines = text.splitlines(keepends=True)
    stack: list[tuple[int, str]] = []
    section_header: tuple[int, int] | None = None
    key_index: int | None = None
    for index, line in enumerate(lines):
        try:
            parsed = _yaml_key(line)
        except ConfigError:
            continue
        if parsed is None:
            continue
        indent, name, inline = parsed
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parents = [item for _, item in stack]
        if not parents and name == section:
            if inline:
                raise ConfigError(f"{section} must be a block so {key} can be kept")
            section_header = (index, indent)
        elif parents == [section] and name == key:
            key_index = index
        stack.append((indent, name))
    ending = "\n"
    if key_index is not None:
        ending = _line_ending(lines[key_index]) or "\n"
        indent = len(lines[key_index]) - len(lines[key_index].lstrip(" "))
        lines[key_index] = f"{' ' * indent}{key}: {quoted}{ending}"
        return "".join(lines)
    if section_header is None:
        prefix = "" if text.endswith("\n") or not text else "\n"
        return f"{text}{prefix}{section}:\n  {key}: {quoted}\n"
    header_index, header_indent = section_header
    child_indent = header_indent + 2
    for line in lines[header_index + 1 :]:
        try:
            parsed = _yaml_key(line)
        except ConfigError:
            continue
        if parsed is None:
            continue
        indent, _name, _inline = parsed
        if indent <= header_indent:
            break
        child_indent = indent
        break
    ending = _line_ending(lines[header_index]) or "\n"
    lines.insert(header_index + 1, f"{' ' * child_indent}{key}: {quoted}{ending}")
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    return "".join(lines)


def loads_config(text: str) -> AppConfig:
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"config is not valid YAML: {exc}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("config must be a YAML mapping")
    _reject_unknown(
        raw,
        {
            "joystick",
            "serial",
            "cameras",
            "default_camera",
            "station",
            "web",
            "companion",
            "macros",
            "buttons",
        },
        "config",
    )
    if "joystick" not in raw:
        raise ConfigError("config.joystick is required")
    declared = _serial_ports(raw.get("serial"))
    cameras, serial_ports = _cameras(raw.get("cameras") or [], declared)
    ids = {camera.id for camera in cameras}
    default = raw.get("default_camera")
    if default is not None:
        default = _str(default, "default_camera")
        if default not in ids:
            raise ConfigError(f"default_camera {default!r} is not in cameras")
    companion = _companion(raw.get("companion") or {})
    cameras_by_id = {camera.id: camera for camera in cameras}
    macros = _macros(raw.get("macros") or [], cameras_by_id)
    return AppConfig(
        joystick=_joystick(raw["joystick"]),
        cameras=tuple(cameras),
        default_camera=default,
        station=_station(raw.get("station")),
        web=_web(raw.get("web")),
        companion=companion,
        buttons=_buttons(raw.get("buttons") or [], companion, cameras_by_id, macros),
        serial_ports=serial_ports,
        macros=macros,
    )


def save_config_text(path: str | Path, text: str) -> AppConfig:
    config = loads_config(text)
    target = Path(path)
    payload = text if text.endswith("\n") else text + "\n"
    temporary = target.with_name(target.name + ".tmp")
    mode = 0o660
    uid: int | None = None
    gid: int | None = None
    if target.exists():
        info = target.stat()
        mode = info.st_mode & 0o777
        uid = info.st_uid
        gid = info.st_gid
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(temporary, flags, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
    os.chmod(temporary, mode)
    if uid is not None and gid is not None:
        try:
            os.chown(temporary, uid, gid)
        except OSError:
            pass
    os.replace(temporary, target)
    try:
        dir_fd = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass
    return config


def load_config_mapping(path: str | Path) -> dict:
    """Return the YAML mapping the form editor uses. Validates the same way as load_config."""

    source = Path(path)
    try:
        text = source.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"config not found: {source}") from exc
    return loads_config_mapping(text)


def loads_config_mapping(text: str) -> dict:
    loads_config(text)
    raw = yaml.safe_load(text)
    if not isinstance(raw, dict):
        raise ConfigError("config must be a YAML mapping")
    return raw


def form_config_mapping(text: str) -> dict:
    """YAML mapping shaped for the form: baud lives on serial ports, not cameras."""

    config = loads_config(text)
    raw = yaml.safe_load(text)
    if not isinstance(raw, dict):
        raise ConfigError("config must be a YAML mapping")
    mapping = dict(raw)
    mapping["serial"] = [{"port": item.port, "baud": item.baud} for item in config.serial_ports]
    cameras = []
    for item in mapping.get("cameras") or []:
        if not isinstance(item, dict):
            cameras.append(item)
            continue
        camera = dict(item)
        camera.pop("baud", None)
        manufacturer, model = resolve_identity(
            camera.get("manufacturer"), camera.get("model")
        )
        camera["manufacturer"] = manufacturer
        camera["model"] = model
        cameras.append(camera)
    mapping["cameras"] = cameras
    joystick = dict(mapping.get("joystick") or {})
    for name in ("pan", "tilt", "zoom"):
        axis = dict(joystick.get(name) or {})
        loaded = getattr(config.joystick, name)
        axis.setdefault("code", loaded.code)
        axis.setdefault("fine_code", loaded.fine_code)
        joystick[name] = axis
    joystick.setdefault("fine_speed", config.joystick.fine_speed)
    mapping["joystick"] = joystick
    web = dict(mapping.get("web") or {})
    web.setdefault("enabled", config.web.enabled)
    web.setdefault("host", config.web.host)
    web.setdefault("port", config.web.port)
    web["serial_limit"] = config.web.serial_limit
    mapping["web"] = web
    mapping.setdefault("macros", [])
    return redact_config_mapping(mapping)


def load_form_config_mapping(path: str | Path) -> dict:
    source = Path(path)
    try:
        text = source.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigError(f"config not found: {source}") from exc
    return form_config_mapping(text)


def dump_config_mapping(data: object) -> str:
    if not isinstance(data, dict):
        raise ConfigError("config must be a mapping")
    try:
        text = yaml.safe_dump(
            data,
            sort_keys=False,
            default_flow_style=False,
            allow_unicode=True,
        )
    except yaml.YAMLError as exc:
        raise ConfigError(f"config cannot be written as YAML: {exc}") from exc
    loads_config(text)
    return text


def save_config_mapping(path: str | Path, data: object) -> AppConfig:
    return save_config_text(path, dump_config_mapping(data))


def save_serial_limit(path: str | Path, limit: object) -> AppConfig:
    """Change only web.serial_limit, using the file as it is on disk now."""

    mapping = load_form_config_mapping(path)
    web = dict(mapping.get("web") or {})
    web["serial_limit"] = limit
    mapping["web"] = web
    try:
        existing = Path(path).read_text(encoding="utf-8")
    except OSError:
        existing = ""
    return save_config_mapping(path, keep_mapping_secrets(mapping, existing))


def _joystick(raw: object) -> JoystickConfig:
    data = _mapping(raw, "joystick")
    _reject_unknown(
        data,
        {"name_contains", "path", "repeat_hz", "fine_speed", "pan", "tilt", "zoom"},
        "joystick",
    )
    repeat = data.get("repeat_hz", 10)
    if isinstance(repeat, bool) or not isinstance(repeat, (int, float)):
        raise ConfigError("joystick.repeat_hz must be a positive number")
    repeat_hz = float(repeat)
    if not math.isfinite(repeat_hz) or repeat_hz <= 0 or repeat_hz > MAX_REPEAT_HZ:
        raise ConfigError(
            "joystick.repeat_hz must be a finite number greater than 0 "
            f"and at most {MAX_REPEAT_HZ:g}"
        )
    joystick = JoystickConfig(
        name_contains=str(data.get("name_contains") or ""),
        path=_optional_str(data.get("path"), "joystick.path"),
        repeat_hz=repeat_hz,
        pan=_axis(data.get("pan"), "joystick.pan"),
        tilt=_axis(data.get("tilt"), "joystick.tilt"),
        zoom=_axis(data.get("zoom"), "joystick.zoom"),
        fine_speed=_fine_speed(data.get("fine_speed", FINE_SPEED)),
    )
    _reject_duplicate_axis_codes(joystick)
    return joystick


def _fine_speed(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError("joystick.fine_speed must be a positive number")
    amount = float(value)
    if not math.isfinite(amount) or amount <= 0:
        raise ConfigError("joystick.fine_speed must be a positive number")
    return amount


def _reject_duplicate_axis_codes(joystick: JoystickConfig) -> None:
    seen: dict[int, str] = {}
    for name in ("pan", "tilt", "zoom"):
        axis = getattr(joystick, name)
        for field, code in (("code", axis.code), ("fine_code", axis.fine_code)):
            if code is None:
                continue
            where = f"joystick.{name}.{field}"
            other = seen.get(code)
            if other is not None:
                raise ConfigError(f"{where} reuses evdev code {code} already used by {other}")
            seen[code] = where


def _axis(raw: object, where: str) -> AxisConfig:
    data = _mapping(raw, where)
    _reject_unknown(data, {"code", "fine_code", "invert", "deadzone", "expo", "center"}, where)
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
    center = data.get("center")
    if center is not None:
        center = _int(center, f"{where}.center")
    code = _code(data.get("code"), where)
    fine_code = _code(data.get("fine_code"), where, field="fine_code")
    if code is not None and fine_code is not None and code == fine_code:
        raise ConfigError(f"{where}.fine_code must differ from {where}.code")
    return AxisConfig(
        code=code,
        invert=invert,
        deadzone=float(deadzone),
        expo=float(expo),
        center=center,
        fine_code=fine_code,
    )


def _serial_ports(raw: object) -> list[SerialPortConfig]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ConfigError("serial must be a list of ports")
    ports: list[SerialPortConfig] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        where = f"serial[{index}]"
        data = _mapping(item, where)
        _reject_unknown(data, {"port", "baud"}, where)
        port = _str(data.get("port"), f"{where}.port")
        if port in seen:
            raise ConfigError(f"{where} reuses port {port!r}")
        seen.add(port)
        if "baud" not in data:
            raise ConfigError(f"{where}.baud is required")
        ports.append(
            SerialPortConfig(port=port, baud=_int(data.get("baud"), f"{where}.baud", minimum=1))
        )
    return ports


def _cameras(
    raw: object, declared: list[SerialPortConfig]
) -> tuple[list[CameraConfig], tuple[SerialPortConfig, ...]]:
    if not isinstance(raw, list):
        raise ConfigError("cameras must be a list")
    cameras: list[CameraConfig] = []
    seen_ids: set[str] = set()
    serial: dict[str, tuple[str, int]] = {}
    serial_address: set[tuple[str, str, int]] = set()
    ip_targets: set[tuple[str, int]] = set()
    declared_baud = {item.port: item.baud for item in declared}
    resolved_ports: list[SerialPortConfig] = list(declared)
    known_ports = {item.port for item in declared}
    pending: list[tuple[int, CameraConfig, int | None]] = []
    for index, item in enumerate(raw):
        camera, specified = _camera(index, item)
        if camera.id in seen_ids:
            raise ConfigError(f"cameras[{index}] reuses id {camera.id!r}")
        seen_ids.add(camera.id)
        pending.append((index, camera, specified))
    for index, camera, specified in pending:
        if camera.protocol in SERIAL_PROTOCOLS:
            previous = serial.get(camera.serial_port)
            if previous is not None:
                other_protocol, _other_baud = previous
                if other_protocol != camera.protocol:
                    raise ConfigError(
                        f"cameras[{index}] {camera.protocol} and {other_protocol} both use "
                        f"{camera.serial_port}; one protocol per serial port"
                    )
            baud = _resolve_port_baud(index, camera, specified, declared_baud, serial)
            camera = replace(camera, baud=baud)
            previous = serial.get(camera.serial_port)
            if previous is None:
                serial[camera.serial_port] = (camera.protocol, camera.baud)
                if camera.serial_port not in known_ports:
                    resolved_ports.append(
                        SerialPortConfig(port=camera.serial_port, baud=camera.baud)
                    )
                    known_ports.add(camera.serial_port)
                    declared_baud[camera.serial_port] = camera.baud
            key = (camera.protocol, camera.serial_port, camera.address)
            if key in serial_address:
                raise ConfigError(
                    f"cameras[{index}] duplicates {camera.protocol} address "
                    f"{camera.address} on {camera.serial_port}"
                )
            serial_address.add(key)
        else:
            target = (camera.host, camera.ip_port)
            if target in ip_targets:
                raise ConfigError(
                    f"cameras[{index}] duplicates VISCA-IP {camera.host}:{camera.ip_port}"
                )
            ip_targets.add(target)
        cameras.append(camera)
    return cameras, tuple(resolved_ports)


def _resolve_port_baud(
    index: int,
    camera: CameraConfig,
    specified: int | None,
    declared_baud: dict[str, int],
    serial: dict[str, tuple[str, int]],
) -> int:
    port = camera.serial_port
    configured = declared_baud.get(port)
    previous = serial.get(port)
    if previous is not None:
        configured = previous[1] if configured is None else configured
    if specified is not None and configured is not None and specified != configured:
        raise ConfigError(
            f"cameras[{index}] baud {specified} does not match {port} already set to {configured}"
        )
    if configured is not None:
        return configured
    if specified is not None:
        return specified
    return camera.baud


def _camera(index: int, raw: object) -> tuple[CameraConfig, int | None]:
    where = f"cameras[{index}]"
    data = _mapping(raw, where)
    protocol = _str(data.get("protocol"), f"{where}.protocol")
    if protocol not in SERIAL_PROTOCOLS | {"visca_ip"}:
        raise ConfigError(
            f"{where}.protocol must be pelco_d, pelco_p, visca_serial, or visca_ip"
        )
    camera_id = _station_name(data.get("id"), f"{where}.id")
    specified = None
    if protocol in SERIAL_PROTOCOLS and "baud" in data:
        specified = _int(data.get("baud"), f"{where}.baud", minimum=1)
    if protocol in PELCO_PROTOCOLS:
        allowed = {
            "id",
            "protocol",
            "manufacturer",
            "model",
            "address",
            "port",
            "baud",
            "pan_speed_max",
            "tilt_speed_max",
            "zoom_speed_max",
            "focus_speed",
        }
        _reject_unknown(data, allowed, where)
        address_max = 255 if protocol == "pelco_d" else 32
        default_baud = 2400 if protocol == "pelco_d" else 4800
        manufacturer, model = _camera_identity(data, where)
        return (
            CameraConfig(
                id=camera_id,
                protocol=protocol,
                address=_int(
                    data.get("address", 1), f"{where}.address", minimum=1, maximum=address_max
                ),
                host="",
                serial_port=_str(data.get("port", "/dev/ttyUSB0"), f"{where}.port"),
                baud=default_baud if specified is None else specified,
                ip_port=0,
                pan_speed_max=_int(
                    data.get("pan_speed_max", 63), f"{where}.pan_speed_max", minimum=1, maximum=64
                ),
                tilt_speed_max=_int(
                    data.get("tilt_speed_max", 63), f"{where}.tilt_speed_max", minimum=1, maximum=63
                ),
                zoom_speed_max=_int(
                    data.get("zoom_speed_max", 3), f"{where}.zoom_speed_max", minimum=0, maximum=3
                ),
                focus_speed=_int(
                    data.get("focus_speed", 2), f"{where}.focus_speed", minimum=0, maximum=3
                ),
                manufacturer=manufacturer,
                model=model,
            ),
            specified,
        )
    if protocol == "visca_serial":
        allowed = {
            "id",
            "protocol",
            "manufacturer",
            "model",
            "address",
            "port",
            "baud",
            "pan_speed_max",
            "tilt_speed_max",
            "zoom_speed_max",
        }
        _reject_unknown(data, allowed, where)
        manufacturer, model = _camera_identity(data, where)
        return (
            CameraConfig(
                id=camera_id,
                protocol=protocol,
                address=_int(data.get("address", 1), f"{where}.address", minimum=1, maximum=7),
                host="",
                serial_port=_str(data.get("port", "/dev/ttyUSB0"), f"{where}.port"),
                baud=9600 if specified is None else specified,
                ip_port=0,
                pan_speed_max=_int(
                    data.get("pan_speed_max", 24), f"{where}.pan_speed_max", minimum=1, maximum=127
                ),
                tilt_speed_max=_int(
                    data.get("tilt_speed_max", 20),
                    f"{where}.tilt_speed_max",
                    minimum=1,
                    maximum=127,
                ),
                zoom_speed_max=_int(
                    data.get("zoom_speed_max", 7), f"{where}.zoom_speed_max", minimum=0, maximum=7
                ),
                focus_speed=0,
                manufacturer=manufacturer,
                model=model,
            ),
            specified,
        )
    allowed = {
        "id",
        "protocol",
        "manufacturer",
        "model",
        "host",
        "port",
        "pan_speed_max",
        "tilt_speed_max",
        "zoom_speed_max",
    }
    _reject_unknown(data, allowed, where)
    manufacturer, model = _camera_identity(data, where)
    return (
        CameraConfig(
            id=camera_id,
            protocol=protocol,
            address=1,
            host=_str(data.get("host"), f"{where}.host"),
            serial_port="",
            baud=0,
            ip_port=_int(data.get("port", 52381), f"{where}.port", minimum=1, maximum=65535),
            pan_speed_max=_int(
                data.get("pan_speed_max", 24), f"{where}.pan_speed_max", minimum=1, maximum=127
            ),
            tilt_speed_max=_int(
                data.get("tilt_speed_max", 20), f"{where}.tilt_speed_max", minimum=1, maximum=127
            ),
            zoom_speed_max=_int(
                data.get("zoom_speed_max", 7), f"{where}.zoom_speed_max", minimum=0, maximum=7
            ),
            focus_speed=0,
            manufacturer=manufacturer,
            model=model,
        ),
        None,
    )


def _camera_identity(data: dict, where: str) -> tuple[str, str]:
    manufacturer = data.get("manufacturer")
    model = data.get("model")
    if manufacturer is not None:
        manufacturer = _str(manufacturer, f"{where}.manufacturer")
    if model is not None:
        model = _str(model, f"{where}.model")
    manufacturer, model = resolve_identity(manufacturer, model)
    info = MANUFACTURERS.get(manufacturer)
    if info is None:
        known = ", ".join(MANUFACTURERS)
        raise ConfigError(f"{where}.manufacturer must be one of {known}")
    models = info["models"]
    if not isinstance(models, dict) or model not in models:
        known = ", ".join(models) if isinstance(models, dict) else ""
        raise ConfigError(f"{where}.model must be one of {known} for {manufacturer}")
    return manufacturer, model


def _station(raw: object) -> StationConfig | None:
    if raw is None:
        return None
    data = _mapping(raw, "station")
    _reject_unknown(
        data,
        {
            "id",
            "serial_owner",
            "serial_host",
            "serial_port",
            "listen_host",
            "hold_seconds",
            "secret",
        },
        "station",
    )
    hold = data.get("hold_seconds", 0.4)
    hold_ok = not isinstance(hold, bool) and isinstance(hold, (int, float))
    if not hold_ok or not 0.05 <= float(hold) <= 30:
        raise ConfigError("station.hold_seconds must be a number from 0.05 to 30")
    return StationConfig(
        id=_station_name(data.get("id"), "station.id"),
        serial_owner=_station_name(data.get("serial_owner"), "station.serial_owner"),
        serial_host=_str(data.get("serial_host"), "station.serial_host"),
        serial_port=_int(
            data.get("serial_port", 47000), "station.serial_port", minimum=1, maximum=65535
        ),
        listen_host=_str(data.get("listen_host", "0.0.0.0"), "station.listen_host"),
        hold_seconds=float(hold),
        secret=_optional_secret(data.get("secret"), "station.secret", MAX_STATION_SECRET),
    )


def _web(raw: object) -> WebConfig:
    if raw is None:
        raw = {}
    data = _mapping(raw, "web")
    _reject_unknown(data, {"enabled", "host", "port", "serial_limit", "password"}, "web")
    serial_limit = data.get("serial_limit", DEFAULT_SERIAL_LIMIT)
    if isinstance(serial_limit, bool) or serial_limit not in SERIAL_LIMITS:
        allowed = ", ".join(str(item) for item in SERIAL_LIMITS)
        raise ConfigError(f"web.serial_limit must be one of {allowed}")
    return WebConfig(
        enabled=_bool(data.get("enabled", True), "web.enabled"),
        host=_str(data.get("host", "0.0.0.0"), "web.host"),
        port=_int(data.get("port", 8080), "web.port", minimum=1, maximum=65535),
        serial_limit=serial_limit,
        password=_optional_secret(data.get("password"), "web.password", MAX_WEB_PASSWORD),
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


def _macros(raw: object, cameras: dict[str, CameraConfig]) -> tuple[Macro, ...]:
    if not isinstance(raw, list):
        raise ConfigError("macros must be a list")
    macros: list[Macro] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        macro = _macro(index, item, cameras)
        if macro.name in seen:
            raise ConfigError(f"macros[{index}] reuses name {macro.name!r}")
        seen.add(macro.name)
        macros.append(macro)
    return tuple(macros)


def _macro(index: int, raw: object, cameras: dict[str, CameraConfig]) -> Macro:
    where = f"macros[{index}]"
    data = _mapping(raw, where)
    _reject_unknown(data, {"name", "steps"}, where)
    name = _station_name(data.get("name"), f"{where}.name")
    steps_raw = data.get("steps")
    if not isinstance(steps_raw, list) or not steps_raw:
        raise ConfigError(f"{where}.steps must be a non-empty list")
    steps = tuple(
        _macro_step(where, step_index, item, cameras)
        for step_index, item in enumerate(steps_raw)
    )
    return Macro(name=name, steps=steps)


def _macro_step(
    macro_where: str, index: int, raw: object, cameras: dict[str, CameraConfig]
) -> MacroStep:
    where = f"{macro_where}.steps[{index}]"
    data = _mapping(raw, where)
    _reject_unknown(data, {"camera", "action", "preset", "pulse_ms", "step"}, where)
    camera = _str(data.get("camera"), f"{where}.camera")
    if camera not in cameras:
        raise ConfigError(f"{where} references unknown camera {camera!r}")
    action = _str(data.get("action"), f"{where}.action")
    if action.count(":") != 1:
        raise ConfigError(f"{where}.action must look like ptz:<name>")
    kind, target = action.split(":", 1)
    if kind != "ptz":
        raise ConfigError(f"{where}.action must be a ptz action")
    preset = data.get("preset")
    pulse = data.get("pulse_ms")
    if preset is not None:
        preset = _int(preset, f"{where}.preset", minimum=0, maximum=255)
    if pulse is not None:
        pulse = _int(pulse, f"{where}.pulse_ms", minimum=1, maximum=5000)
    step = data.get("step")
    if step is not None:
        step = _step_amount(step, f"{where}.step")
    _check_macro_step(where, target, preset, pulse, step)
    if preset is not None:
        _check_preset_for_camera(where, preset, cameras[camera])
    return MacroStep(camera=camera, action=action, preset=preset, pulse_ms=pulse, step=step)


def _check_macro_step(
    where: str,
    target: str,
    preset: int | None,
    pulse: int | None,
    step: float | None,
) -> None:
    if target == "select_camera":
        if preset is not None or pulse is not None or step is not None:
            raise ConfigError(f"{where} select_camera does not take preset, pulse_ms, or step")
        return
    if target in MODIFIER_PTZ:
        raise ConfigError(f"{where} {target} cannot run inside a macro")
    if target in LENS_DIRECTION:
        if preset is not None:
            raise ConfigError(f"{where} does not take preset")
        if step is not None:
            raise ConfigError(f"{where} does not take step")
        if pulse is None:
            raise ConfigError(
                f"{where} {target} needs pulse_ms so the axis is stopped again"
            )
        return
    if target in STEP_DIRECTION:
        if preset is not None:
            raise ConfigError(f"{where} {target} does not take preset")
        if step is None:
            raise ConfigError(f"{where} {target} requires step")
        return
    if step is not None:
        raise ConfigError(f"{where} {target} does not take step")
    if target not in DISCRETE_PTZ:
        known = ", ".join(
            sorted(set(LENS_DIRECTION) | set(STEP_DIRECTION) | DISCRETE_PTZ | {"select_camera"})
        )
        raise ConfigError(f"{where} unknown ptz action {target!r}; known: {known}")
    if pulse is not None:
        raise ConfigError(f"{where} {target} does not take pulse_ms")
    needs_preset = target in {"preset_store", "preset_recall", "preset_clear"}
    if needs_preset and preset is None:
        raise ConfigError(f"{where} {target} requires preset")
    if not needs_preset and preset is not None:
        raise ConfigError(f"{where} {target} does not take preset")


def _buttons(
    raw: object,
    companion: CompanionConfig,
    cameras: dict[str, CameraConfig],
    macros: tuple[Macro, ...],
) -> list[ButtonBinding]:
    if not isinstance(raw, list):
        raise ConfigError("buttons must be a list")
    bindings: list[ButtonBinding] = []
    seen: dict[int, str] = {}
    macro_names = {macro.name for macro in macros}
    for index, item in enumerate(raw):
        binding = _button(index, item, companion, cameras, macro_names)
        if binding.code is not None:
            other = seen.get(binding.code)
            if other is not None:
                raise ConfigError(
                    f"buttons[{index}] reuses evdev code {binding.code} already used by {other}"
                )
            seen[binding.code] = binding.name
        bindings.append(binding)
    return bindings


def _button(
    index: int,
    raw: object,
    companion: CompanionConfig,
    cameras: dict[str, CameraConfig],
    macro_names: set[str],
) -> ButtonBinding:
    where = f"buttons[{index}]"
    data = _mapping(raw, where)
    _reject_unknown(
        data, {"name", "code", "edge", "action", "preset", "pulse_ms", "camera", "step"}, where
    )
    name = _str(data.get("name"), f"{where}.name")
    edge = _str(data.get("edge"), f"{where}.edge")
    if edge not in EDGES:
        raise ConfigError(f"{where}.edge must be one of {', '.join(sorted(EDGES))}")
    action = _str(data.get("action"), f"{where}.action")
    if action.count(":") != 1:
        raise ConfigError(
            f"{where}.action must look like companion:<id>, ptz:<name>, or macro:<name>"
        )
    kind, target = action.split(":", 1)
    preset = data.get("preset")
    pulse = data.get("pulse_ms")
    if preset is not None:
        preset = _int(preset, f"{where}.preset", minimum=0, maximum=255)
    if pulse is not None:
        pulse = _int(pulse, f"{where}.pulse_ms", minimum=1, maximum=5000)
    camera = data.get("camera")
    if camera is not None:
        camera = _str(camera, f"{where}.camera")
    step = data.get("step")
    if step is not None:
        step = _step_amount(step, f"{where}.step")
    if kind == "companion":
        if target not in companion.actions:
            raise ConfigError(f"{where} references unknown companion action {target!r}")
        if preset is not None or pulse is not None or camera is not None or step is not None:
            raise ConfigError(
                f"{where} companion binding does not take preset, pulse_ms, camera, or step"
            )
    elif kind == "ptz":
        _check_ptz_binding(where, target, edge, preset, pulse, camera, set(cameras), step)
        if preset is not None:
            for item in cameras.values():
                _check_preset_for_camera(where, preset, item)
    elif kind == "macro":
        if target not in macro_names:
            raise ConfigError(f"{where} references unknown macro {target!r}")
        if edge == "hold":
            raise ConfigError(f"{where} macro is a one-shot; use edge press, down, or up")
        if preset is not None or pulse is not None or camera is not None or step is not None:
            raise ConfigError(
                f"{where} macro binding does not take preset, pulse_ms, camera, or step"
            )
    else:
        raise ConfigError(f"{where}.action kind must be companion, ptz, or macro")
    return ButtonBinding(
        name=name,
        code=_code(data.get("code"), where),
        edge=edge,
        action=action,
        preset=preset,
        pulse_ms=pulse,
        camera=camera,
        step=step,
    )


def _check_ptz_binding(
    where: str,
    target: str,
    edge: str,
    preset: int | None,
    pulse: int | None,
    camera: str | None,
    camera_ids: set[str],
    step: float | None,
) -> None:
    if target == "select_camera":
        if edge == "hold":
            raise ConfigError(f"{where} select_camera is a one-shot; use edge press, down, or up")
        if preset is not None or pulse is not None or step is not None:
            raise ConfigError(f"{where} select_camera does not take preset, pulse_ms, or step")
        if camera is None:
            raise ConfigError(f"{where} select_camera requires camera")
        if camera not in camera_ids:
            raise ConfigError(f"{where} select_camera references unknown camera {camera!r}")
        return
    if camera is not None:
        raise ConfigError(f"{where} does not take camera")
    if target in MODIFIER_PTZ:
        if edge != "hold":
            raise ConfigError(f"{where} {target} needs edge: hold")
        if preset is not None:
            raise ConfigError(f"{where} {target} does not take preset")
        if pulse is not None:
            raise ConfigError(f"{where} {target} does not take pulse_ms")
        if step is not None:
            raise ConfigError(f"{where} {target} does not take step")
        return
    if target in LENS_DIRECTION:
        if preset is not None:
            raise ConfigError(f"{where} does not take preset")
        if step is not None:
            raise ConfigError(f"{where} does not take step")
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
    if target in STEP_DIRECTION:
        if preset is not None:
            raise ConfigError(f"{where} {target} does not take preset")
        if edge == "hold":
            raise ConfigError(f"{where} {target} is a one-shot; use edge press, down, or up")
        if step is None:
            raise ConfigError(f"{where} {target} requires step")
        return
    if step is not None:
        raise ConfigError(f"{where} {target} does not take step")
    if target not in DISCRETE_PTZ:
        known = ", ".join(
            sorted(
                set(LENS_DIRECTION)
                | set(STEP_DIRECTION)
                | DISCRETE_PTZ
                | MODIFIER_PTZ
                | {"select_camera"}
            )
        )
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


_DECIMAL_CODE = re.compile(r"-?\d+")


def _code(value: object, where: str, field: str = "code") -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ConfigError(f"{where}.{field} must be an integer, an evdev name, or null")
    if isinstance(value, int):
        if value < 0:
            raise ConfigError(f"{where}.{field} must be >= 0")
        return value
    if isinstance(value, str):
        if _DECIMAL_CODE.fullmatch(value):
            number = int(value)
            if number < 0:
                raise ConfigError(f"{where}.{field} must be >= 0")
            return number
        return _evdev_name(value, where, field)
    raise ConfigError(f"{where}.{field} must be an integer, an evdev name, or null")


def _evdev_name(name: str, where: str, field: str = "code") -> int:
    try:
        import evdev.ecodes as ecodes
    except ImportError as exc:
        raise ConfigError(f"{where}.{field} name {name!r} needs the evdev package") from exc
    if not hasattr(ecodes, name):
        raise ConfigError(f"{where}.{field} unknown evdev name {name!r}")
    value = getattr(ecodes, name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{where}.{field} {name!r} is not a single evdev code")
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


def _optional_secret(value: object, where: str, maximum: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{where} must be a string")
    if value == "":
        return None
    raw = value.encode("utf-8")
    if len(raw) > maximum:
        raise ConfigError(f"{where} must be at most {maximum} bytes")
    if any(ord(char) < 32 for char in value):
        raise ConfigError(f"{where} contains a control character")
    return value


def _step_amount(value: object, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"{where} must be a number")
    amount = float(value)
    if not 0.0 < amount <= 1.0:
        raise ConfigError(f"{where} must be greater than 0 and at most 1")
    return amount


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


_STATION_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")


def _station_name(value: object, where: str) -> str:
    text = _str(value, where)
    if _STATION_NAME.fullmatch(text) is None:
        raise ConfigError(f"{where} must be 1..32 letters, digits, dot, underscore, or hyphen")
    return text


def _preset_bounds(camera: CameraConfig) -> tuple[int, int]:
    if camera.protocol in PELCO_PROTOCOLS:
        return 1, 255
    profile = visca_profile(camera.manufacturer, camera.model)
    return 0, profile.preset_max


def _check_preset_for_camera(where: str, preset: int, camera: CameraConfig) -> None:
    minimum, maximum = _preset_bounds(camera)
    if not minimum <= preset <= maximum:
        raise ConfigError(
            f"{where}.preset must be {minimum}..{maximum} for camera {camera.id}"
        )


def update_axis_center(text: str, axis: str, center: int) -> str:
    """Set joystick.<axis>.center without rewriting the rest of the file."""

    if axis not in {"pan", "tilt", "zoom"}:
        raise ConfigError(f"unknown axis {axis}")
    if isinstance(center, bool) or not isinstance(center, int):
        raise ConfigError("center must be an integer")
    lines = text.splitlines(keepends=True)
    stack: list[tuple[int, str]] = []
    axis_header: tuple[int, int] | None = None
    center_index: int | None = None
    for index, line in enumerate(lines):
        parsed = _yaml_key(line)
        if parsed is None:
            continue
        indent, key, inline = parsed
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parents = [name for _, name in stack]
        if parents == ["joystick"] and key == axis:
            if inline:
                raise ConfigError(f"joystick.{axis} must be a block so center can be set")
            axis_header = (index, indent)
        elif parents == ["joystick", axis] and key == "center":
            center_index = index
        stack.append((indent, key))
    if axis_header is None:
        raise ConfigError(f"joystick.{axis} is not in the config")
    if center_index is not None:
        ending = _line_ending(lines[center_index])
        indent = len(lines[center_index]) - len(lines[center_index].lstrip(" "))
        lines[center_index] = f"{' ' * indent}center: {center}{ending}"
        return "".join(lines)
    header_index, header_indent = axis_header
    child_indent = header_indent + 2
    for line in lines[header_index + 1 :]:
        parsed = _yaml_key(line)
        if parsed is None:
            continue
        indent, _key, _inline = parsed
        if indent <= header_indent:
            break
        child_indent = indent
        break
    ending = _line_ending(lines[header_index]) or "\n"
    lines.insert(header_index + 1, f"{' ' * child_indent}center: {center}{ending}")
    return "".join(lines)


def _strip_yaml_comment(line: str) -> str:
    """Drop a trailing comment, keeping # that sits inside quotes."""

    in_single = False
    in_double = False
    escaped = False
    for index, char in enumerate(line):
        if in_double:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_double = False
            continue
        if in_single:
            if char == "'":
                in_single = False
            continue
        if char == '"':
            in_double = True
        elif char == "'":
            in_single = True
        elif char == "#":
            return line[:index]
    return line


def _yaml_key(line: str) -> tuple[int, str, bool] | None:
    code = _strip_yaml_comment(line)
    if "\t" in code:
        raise ConfigError("config must be indented with spaces")
    if not code.strip():
        return None
    indent = len(code) - len(code.lstrip(" "))
    body = code.strip()
    if ":" not in body:
        return None
    key, value = body.split(":", 1)
    key = key.strip()
    if not key:
        return None
    return indent, key, "{" in value


def _line_ending(line: str) -> str:
    if line.endswith("\r\n"):
        return "\r\n"
    if line.endswith("\n"):
        return "\n"
    return ""
