"""LAN debug page. A configured password is required. A blank password leaves it open."""

from __future__ import annotations

import base64
import hmac
import json
import logging
import threading
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import urlparse

from ptz_controller.actions import DISCRETE_PTZ, LENS_DIRECTION, MODIFIER_PTZ, STEP_DIRECTION
from ptz_controller.companion import ENDPOINTS
from ptz_controller.config import (
    SERIAL_LIMITS,
    ConfigError,
    keep_config_secrets,
    keep_mapping_secrets,
    load_form_config_mapping,
    peek_web_password,
    redact_config_text,
    save_config_mapping,
    save_config_text,
    save_serial_limit,
    update_axis_center,
)
from ptz_controller.joystick import configured_joystick_is_panel, joystick_choices
from ptz_controller.panel_controls import panel_gui_payload
from ptz_controller.protocols.visca_profiles import manufacturer_choices
from ptz_controller.runtime import LiveState
from ptz_controller.serial_port import serial_port_choices
from ptz_controller.ws import WS_PATH, LiveHub, serve_live_socket

logger = logging.getLogger(__name__)

PTZ_ACTIONS = tuple(
    sorted(
        set(LENS_DIRECTION) | set(STEP_DIRECTION) | DISCRETE_PTZ | MODIFIER_PTZ | {"select_camera"}
    )
)
LENS_ACTIONS = tuple(sorted(LENS_DIRECTION))
STEP_ACTIONS = tuple(sorted(STEP_DIRECTION))
PRESET_ACTIONS = ("preset_clear", "preset_recall", "preset_store")
STATIC_FILES = {
    "/favicon.ico": ("favicon.ico", "image/x-icon"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/favicon-32.png": ("favicon-32.png", "image/png"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PTZ controller</title>
<link rel="icon" href="/favicon.ico" sizes="any">
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="icon" href="/favicon-32.png" type="image/png" sizes="32x32">
<link rel="stylesheet" href="/app.css">
</head>
<body>
<header class="app-header">
  <div class="brand">
    <img src="/favicon.svg" alt="" width="34" height="34">
    <div>
      <h1>PTZ controller</h1>
      <p class="note">__ACCESS_NOTE__</p>
    </div>
  </div>
  <nav>
    <button type="button" class="tab active" data-tab="joystick">Joystick</button>
    <button type="button" class="tab" data-tab="serial">Serial</button>
    <button type="button" class="tab" data-tab="config">Config</button>
  </nav>
</header>
__OPEN_ACCESS__
<main class="app-main">
<div class="status-strip">
  <p id="role"></p>
  <p class="camera-chip">Selected camera: <strong id="camera">—</strong></p>
</div>
<p id="config-error" class="warn" hidden></p>
<p id="restart" class="warn" hidden>Web bind settings changed.
Restart the service to apply them. The file is already saved.</p>
<div id="tab-joystick" class="tab-panel">
<h2 id="joystick">Joystick</h2>
<p id="joystick-presence" class="note">Joystick status is not loaded yet.</p>
<p class="note">Live stick and button values from this Pi.
The table updates while you move the controller.</p>
<div class="table-wrap">
<table>
  <thead><tr><th>Axis</th><th>Set</th><th>Raw</th><th>Fine raw</th>
    <th>Calibrated</th><th>Center</th><th></th></tr></thead>
  <tbody id="axes"></tbody>
</table>
</div>
<h2>Buttons</h2>
<div class="table-wrap">
<table>
  <thead><tr><th>Name</th><th>Code</th><th>State</th><th>Action</th></tr></thead>
  <tbody id="buttons"></tbody>
</table>
</div>
<h2>Who owns the output</h2>
<div class="table-wrap">
<table>
  <thead><tr><th>Camera</th><th>Station</th><th>Hold ms</th></tr></thead>
  <tbody id="leases"></tbody>
</table>
</div>
</div>
<div id="tab-serial" class="tab-panel hidden">
<h2 id="serial">Serial</h2>
<p class="note">Bytes on the USB serial port, copied after they are sent and read when
the port has a reply. Camera control keeps the same open port.
Only the latest commands are kept, up to the limit below.</p>
<p>
  <label>Commands shown
    <select id="serial-limit"></select>
  </label>
</p>
<p id="serial-role" class="note"></p>
<div class="table-wrap">
<table>
  <thead><tr><th>Dir</th><th>Port</th><th>Hex</th><th>Protocol</th><th>Decoded</th></tr></thead>
  <tbody id="serial-log"></tbody>
</table>
</div>
</div>
<div id="tab-config" class="tab-panel hidden">
<h2 id="config" class="section-heading">Config
  <button type="button" class="help-tip" data-help="section_config"
    aria-label="Help: Config" aria-expanded="false">?</button>
</h2>
<p class="note">Saving writes the same file the service loads,
<code>/etc/ptz-controller/config.yaml</code>, and keeps it across reboot.
The form is the normal editor. YAML comments are kept only when you save from
advanced YAML mode.</p>
<p class="backup-row">
  <button id="backup-config" type="button">Backup configuration</button>
  <button type="button" class="help-tip" data-help="backup_config"
    aria-label="Help: Backup configuration" aria-expanded="false">?</button>
  <button id="restore-config" type="button">Restore configuration</button>
  <button type="button" class="help-tip" data-help="restore_config"
    aria-label="Help: Restore configuration" aria-expanded="false">?</button>
  <input id="restore-file" type="file" accept=".yaml,.yml,text/yaml,text/plain" hidden>
</p>
<p class="advanced-row">
  <label class="advanced-toggle"><input type="checkbox" id="advanced"> Advanced: edit YAML</label>
  <button type="button" class="help-tip" data-help="advanced"
    aria-label="Help: Advanced YAML" aria-expanded="false">?</button>
</p>
<div id="form-wrap">
  <form id="config-form"></form>
  <p class="form-actions">
    <button id="save-form" type="button">Save config</button>
    <button type="button" class="help-tip" data-help="save_form"
      aria-label="Help: Save config" aria-expanded="false">?</button>
    <button id="reload-form" type="button">Reload from disk</button>
    <button type="button" class="help-tip" data-help="reload_form"
      aria-label="Help: Reload form from disk" aria-expanded="false">?</button>
  </p>
</div>
<div id="yaml-wrap" class="hidden">
  <p class="note yaml-note">This is the service YAML. Saving replaces the file after validation.
    <button type="button" class="help-tip" data-help="yaml_editor"
      aria-label="Help: YAML editor" aria-expanded="false">?</button>
  </p>
  <textarea id="yaml" spellcheck="false"></textarea>
  <p class="form-actions">
    <button id="save-yaml" type="button">Save YAML</button>
    <button type="button" class="help-tip" data-help="save_yaml"
      aria-label="Help: Save YAML" aria-expanded="false">?</button>
    <button id="reload-yaml" type="button">Reload from disk</button>
    <button type="button" class="help-tip" data-help="reload_yaml"
      aria-label="Help: Reload YAML from disk" aria-expanded="false">?</button>
  </p>
</div>
</div>
<p><span id="msg"></span></p>
</main>
<div id="help-bubble" class="help-bubble" role="tooltip" hidden></div>
<script>window.PTZ_META = __META__;</script>
<script src="/app.js"></script>
</body>
</html>
"""


ACCESS_NOTE_PROTECTED = "Local network only. This page requires the configured password."
ACCESS_NOTE_OPEN = "Local network only. No password is set."
OPEN_ACCESS_BANNER = (
    '<p id="open-access" class="open-access" role="alert">'
    "<strong>No web password is set.</strong> "
    "Anyone who can open this page can view the controller, change its configuration, "
    "and use every web function. Set <code>web.password</code> in the config to require "
    "a password.</p>"
)


def page_html(open_access: bool = False) -> str:
    meta = {
        "ptz_actions": list(PTZ_ACTIONS),
        "lens_actions": list(LENS_ACTIONS),
        "step_actions": list(STEP_ACTIONS),
        "preset_actions": list(PRESET_ACTIONS),
        "endpoints": list(ENDPOINTS),
        "serial_limits": list(SERIAL_LIMITS),
        "panel": panel_gui_payload(),
        "camera_manufacturers": manufacturer_choices(),
    }
    note = ACCESS_NOTE_OPEN if open_access else ACCESS_NOTE_PROTECTED
    banner = OPEN_ACCESS_BANNER if open_access else ""
    return (
        PAGE.replace("__META__", json.dumps(meta))
        .replace("__ACCESS_NOTE__", note)
        .replace("__OPEN_ACCESS__", banner)
    )


@lru_cache(maxsize=16)
def static_bytes(name: str) -> bytes:
    return files("ptz_controller").joinpath("static", name).read_bytes()


def start_web(live: LiveState) -> ThreadingHTTPServer:
    config = live.get_config()
    httpd = ThreadingHTTPServer((config.web.host, config.web.port), _handler(live))
    httpd.daemon_threads = True
    httpd.live_hub = getattr(httpd.RequestHandlerClass, "live_hub", None)
    thread = threading.Thread(
        target=lambda: httpd.serve_forever(poll_interval=0.5),
        name="web",
        daemon=True,
    )
    thread.start()
    logger.info("web UI http://%s:%s/", config.web.host, config.web.port)
    return httpd


def _apply_saved(live: LiveState, config) -> None:
    live.replace_config(config)
    if live.on_reload is not None:
        live.on_reload(config)


def _handler(live: LiveState):
    hub = LiveHub(live)

    class Handler(BaseHTTPRequestHandler):
        live_hub = hub

        def log_message(self, fmt: str, *args) -> None:
            # Successful live reads stay off the journal so the SD card is not written.
            path = urlparse(self.path).path
            if path in {"/api/state", "/api/serial", WS_PATH} and args and str(args[1]) in {
                "200",
                "101",
            }:
                return
            logger.info("web " + fmt, *args)

        def do_GET(self) -> None:
            if not self._authorize():
                return
            path = urlparse(self.path).path
            if path == "/":
                open_access = not _current_password(live)
                self._send(200, "text/html; charset=utf-8", page_html(open_access))
            elif path in STATIC_FILES:
                name, content_type = STATIC_FILES[path]
                try:
                    body = static_bytes(name)
                except OSError:
                    self._send(404, "text/plain; charset=utf-8", "not found")
                    return
                self._send(200, content_type, body)
            elif path == WS_PATH:
                serve_live_socket(self, hub)
            elif path == "/api/state":
                snapshot = live.snapshot()
                snapshot["joystick"] = live.joystick_view()
                body = json.dumps(snapshot).encode("utf-8")
                self._send(200, "application/json", body)
            elif path == "/api/config":
                try:
                    text = redact_config_text(live.path.read_text(encoding="utf-8"))
                except OSError as exc:
                    self._send(500, "text/plain; charset=utf-8", str(exc))
                    return
                self._send(200, "text/yaml; charset=utf-8", text)
            elif path == "/api/config/backup":
                try:
                    text = redact_config_text(live.path.read_text(encoding="utf-8"))
                except OSError as exc:
                    self._send(500, "text/plain; charset=utf-8", str(exc))
                    return
                self._send(
                    200,
                    "text/yaml; charset=utf-8",
                    text,
                    download="ptz-controller-config.yaml",
                )
            elif path == "/api/config.json":
                try:
                    mapping = load_form_config_mapping(live.path)
                except ConfigError as exc:
                    self._send(400, "text/plain; charset=utf-8", str(exc))
                    return
                except OSError as exc:
                    self._send(500, "text/plain; charset=utf-8", str(exc))
                    return
                body = json.dumps(mapping).encode("utf-8")
                self._send(200, "application/json", body)
            elif path == "/api/serial":
                body = json.dumps(live.serial_view()).encode("utf-8")
                self._send(200, "application/json", body)
            elif path == "/api/joysticks":
                current = live.get_config()
                body = json.dumps(
                    {
                        "choices": joystick_choices(current.joystick.path),
                        "panel": configured_joystick_is_panel(
                            current.joystick.path, current.joystick.name_contains
                        ),
                    }
                ).encode("utf-8")
                self._send(200, "application/json", body)
            elif path == "/api/serial-ports":
                configured = []
                current = live.get_config()
                for item in current.serial_ports:
                    configured.append(item.port)
                for camera in current.cameras:
                    if camera.serial_port:
                        configured.append(camera.serial_port)
                body = json.dumps(serial_port_choices(configured)).encode("utf-8")
                self._send(200, "application/json", body)
            else:
                self._send(404, "text/plain; charset=utf-8", "not found")

        def do_PUT(self) -> None:
            if not self._authorize():
                return
            path = urlparse(self.path).path
            if path == "/api/config":
                text = self._read(256 * 1024)
                if text is None:
                    return
                try:
                    existing = live.path.read_text(encoding="utf-8")
                    text = keep_config_secrets(text, existing)
                    config = save_config_text(live.path, text)
                except ConfigError as exc:
                    self._send(400, "text/plain; charset=utf-8", str(exc))
                    return
                except OSError as exc:
                    self._send(500, "text/plain; charset=utf-8", str(exc))
                    return
                _apply_saved(live, config)
                self._send(204, "text/plain; charset=utf-8", "")
                return
            if path == "/api/serial-limit":
                raw = self._read(4096)
                if raw is None:
                    return
                try:
                    payload = json.loads(raw)
                    limit = payload["serial_limit"]
                except (json.JSONDecodeError, KeyError, TypeError):
                    self._send(400, "text/plain; charset=utf-8", "expected JSON with serial_limit")
                    return
                try:
                    config = save_serial_limit(live.path, limit)
                except ConfigError as exc:
                    self._send(400, "text/plain; charset=utf-8", str(exc))
                    return
                except OSError as exc:
                    self._send(500, "text/plain; charset=utf-8", str(exc))
                    return
                _apply_saved(live, config)
                self._send(204, "text/plain; charset=utf-8", "")
                return
            if path == "/api/config.json":
                raw = self._read(256 * 1024)
                if raw is None:
                    return
                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError:
                    self._send(400, "text/plain; charset=utf-8", "config JSON is not valid")
                    return
                try:
                    existing = live.path.read_text(encoding="utf-8")
                    payload = keep_mapping_secrets(payload, existing)
                    config = save_config_mapping(live.path, payload)
                except ConfigError as exc:
                    self._send(400, "text/plain; charset=utf-8", str(exc))
                    return
                except OSError as exc:
                    self._send(500, "text/plain; charset=utf-8", str(exc))
                    return
                _apply_saved(live, config)
                self._send(204, "text/plain; charset=utf-8", "")
                return
            self._send(404, "text/plain; charset=utf-8", "not found")

        def do_POST(self) -> None:
            if not self._authorize():
                return
            if urlparse(self.path).path != "/api/center":
                self._send(404, "text/plain; charset=utf-8", "not found")
                return
            raw = self._read(4096)
            if raw is None:
                return
            try:
                payload = json.loads(raw)
                axis = payload["axis"]
            except (json.JSONDecodeError, KeyError, TypeError):
                self._send(400, "text/plain; charset=utf-8", "expected JSON with axis")
                return
            current = live.snapshot()["axes"].get(axis, {}).get("raw")
            if not isinstance(current, int):
                self._send(400, "text/plain; charset=utf-8", f"{axis} has no raw value yet")
                return
            try:
                text = live.path.read_text(encoding="utf-8")
                updated = update_axis_center(text, axis, current)
                config = save_config_text(live.path, updated)
            except ConfigError as exc:
                self._send(400, "text/plain; charset=utf-8", str(exc))
                return
            except OSError as exc:
                self._send(500, "text/plain; charset=utf-8", str(exc))
                return
            _apply_saved(live, config)
            self._send(204, "text/plain; charset=utf-8", "")

        def _authorize(self) -> bool:
            password = _current_password(live)
            if not password:
                return True
            given = _basic_password(self.headers.get("Authorization", ""))
            if given is None or not hmac.compare_digest(
                given.encode("utf-8"), password.encode("utf-8")
            ):
                self._send(
                    401,
                    "text/plain; charset=utf-8",
                    "password required",
                    authenticate=True,
                )
                return False
            return True

        def _read(self, limit: int) -> str | None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send(400, "text/plain; charset=utf-8", "bad length")
                return None
            if length < 0 or length > limit:
                self._send(413, "text/plain; charset=utf-8", "body is too large")
                return None
            try:
                return self.rfile.read(length).decode("utf-8")
            except UnicodeDecodeError:
                self._send(400, "text/plain; charset=utf-8", "body must be UTF-8")
                return None

        def _send(
            self,
            status: int,
            content_type: str,
            body: str | bytes,
            download: str | None = None,
            authenticate: bool = False,
        ) -> None:
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if authenticate:
                self.send_header(
                    "WWW-Authenticate",
                    'Basic realm="PTZ controller", charset="UTF-8"',
                )
            if download:
                self.send_header(
                    "Content-Disposition",
                    f'attachment; filename="{download}"',
                )
            self.end_headers()
            self.wfile.write(data)

    return Handler


def _current_password(live: LiveState) -> str | None:
    if live.config_error is not None:
        return peek_web_password(live.path)
    return live.get_config().web.password


def _basic_password(header: str) -> str | None:
    if not header.startswith("Basic "):
        return None
    try:
        decoded = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    _user, separator, password = decoded.partition(":")
    if not separator:
        return None
    return password
