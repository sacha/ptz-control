"""LAN debug page. No password. Do not forward the port off the local network."""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from ptz_controller.config import ConfigError, save_config_text, update_axis_center
from ptz_controller.runtime import LiveState

logger = logging.getLogger(__name__)

PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PTZ controller</title>
<style>
  body { font-family: sans-serif; margin: 1.25rem; line-height: 1.4; max-width: 52rem; }
  h1 { font-size: 1.3rem; }
  table { border-collapse: collapse; width: 100%; margin: 0.5rem 0 1rem; }
  th, td { border: 1px solid #ccc; padding: 0.3rem 0.5rem; text-align: left; }
  textarea { width: 100%; min-height: 22rem; font-family: ui-monospace, monospace;
    font-size: 0.85rem; }
  button { margin: 0.25rem 0.4rem 0.25rem 0; }
  .warn { background: #fff3cd; padding: 0.5rem 0.7rem; }
  .note { color: #333; }
</style>
</head>
<body>
<h1>PTZ controller</h1>
<p class="note">Local network only. This page has no password.</p>
<p id="role"></p>
<p id="restart" class="warn" hidden>Station or web settings changed.
Restart the service to apply them. The file is already saved.</p>
<p>Selected camera: <strong id="camera">—</strong></p>
<h2>Stick</h2>
<table>
  <thead><tr><th>Axis</th><th>Raw</th><th>Calibrated</th><th>Center</th><th></th></tr></thead>
  <tbody id="axes"></tbody>
</table>
<h2>Buttons</h2>
<table>
  <thead><tr><th>Name</th><th>Code</th><th>State</th><th>Action</th></tr></thead>
  <tbody id="buttons"></tbody>
</table>
<h2>Who owns the output</h2>
<table>
  <thead><tr><th>Camera</th><th>Station</th><th>Hold ms</th></tr></thead>
  <tbody id="leases"></tbody>
</table>
<h2>Config</h2>
<p class="note">This is the service YAML. Saving replaces
<code>/etc/ptz-controller/config.yaml</code> and keeps it across reboot.</p>
<textarea id="yaml" spellcheck="false"></textarea>
<p>
  <button id="save" type="button">Save config</button>
  <button id="reload" type="button">Reload from disk</button>
  <span id="msg"></span>
</p>
<script>
let state = null;
function cell(text) {
  const td = document.createElement("td");
  td.textContent = text == null ? "" : String(text);
  return td;
}
function render() {
  if (!state) return;
  const role = document.getElementById("role");
  if (state.owns_serial) {
    const port = state.serial_port == null ? "local only" : "UDP " + state.serial_port;
    role.textContent = "This Pi (" + state.station_id +
      ") owns the serial port and writes camera output. " + port + ".";
  } else {
    role.textContent = "This Pi (" + state.station_id + ") sends camera commands to " +
      state.serial_owner + " at " + state.serial_host + ":" + state.serial_port + ".";
  }
  document.getElementById("restart").hidden = !state.restart_required;
  document.getElementById("camera").textContent = state.selected_camera || "none";
  const axes = document.getElementById("axes");
  axes.replaceChildren();
  for (const name of ["pan", "tilt", "zoom"]) {
    const axis = state.axes[name];
    const row = document.createElement("tr");
    row.append(
      cell(name),
      cell(axis.raw),
      cell(Number(axis.calibrated).toFixed(3)),
      cell(axis.center)
    );
    const action = document.createElement("td");
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "Set center from raw";
    button.addEventListener("click", () => setCenter(name));
    action.append(button);
    row.append(action);
    axes.append(row);
  }
  const buttons = document.getElementById("buttons");
  buttons.replaceChildren();
  if (!state.buttons.length) {
    const row = document.createElement("tr");
    const td = cell("No button codes set. Null codes stay hidden until you edit the YAML.");
    td.colSpan = 4;
    row.append(td);
    buttons.append(row);
  }
  for (const button of state.buttons) {
    const row = document.createElement("tr");
    row.append(
      cell(button.name),
      cell(button.code),
      cell(button.value ? "down" : "up"),
      cell(button.action)
    );
    buttons.append(row);
  }
  const leases = document.getElementById("leases");
  leases.replaceChildren();
  const idle = state.cameras.map(id => ({camera: id, owner: "", hold_ms: ""}));
  const rows = state.leases.length ? state.leases : idle;
  for (const lease of rows) {
    const row = document.createElement("tr");
    row.append(cell(lease.camera), cell(lease.owner || "—"), cell(lease.hold_ms));
    leases.append(row);
  }
}
async function tick() {
  try {
    const response = await fetch("/api/state");
    state = await response.json();
    render();
  } catch (err) {
    document.getElementById("msg").textContent = "State unavailable";
  }
}
async function loadYaml() {
  const response = await fetch("/api/config");
  document.getElementById("yaml").value = await response.text();
}
async function save() {
  const response = await fetch("/api/config", {
    method: "PUT",
    body: document.getElementById("yaml").value
  });
  document.getElementById("msg").textContent = response.ok ? "Saved" : await response.text();
  if (response.ok) tick();
}
async function setCenter(axis) {
  const response = await fetch("/api/center", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({axis})
  });
  const note = response.ok ? "Saved center for " + axis : await response.text();
  document.getElementById("msg").textContent = note;
  if (response.ok) {
    await loadYaml();
    tick();
  }
}
document.getElementById("save").addEventListener("click", save);
document.getElementById("reload").addEventListener("click", loadYaml);
loadYaml();
tick();
setInterval(tick, 250);
</script>
</body>
</html>
"""


def start_web(live: LiveState) -> ThreadingHTTPServer:
    config = live.get_config()
    httpd = ThreadingHTTPServer((config.web.host, config.web.port), _handler(live))
    httpd.daemon_threads = True
    thread = threading.Thread(
        target=lambda: httpd.serve_forever(poll_interval=0.5),
        name="web",
        daemon=True,
    )
    thread.start()
    logger.info("web UI http://%s:%s/", config.web.host, config.web.port)
    return httpd


def _handler(live: LiveState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            logger.info("web " + fmt, *args)

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/":
                self._send(200, "text/html; charset=utf-8", PAGE)
            elif path == "/api/state":
                body = json.dumps(live.snapshot()).encode("utf-8")
                self._send(200, "application/json", body)
            elif path == "/api/config":
                try:
                    text = live.path.read_text(encoding="utf-8")
                except OSError as exc:
                    self._send(500, "text/plain; charset=utf-8", str(exc))
                    return
                self._send(200, "text/yaml; charset=utf-8", text)
            else:
                self._send(404, "text/plain; charset=utf-8", "not found")

        def do_PUT(self) -> None:
            if urlparse(self.path).path != "/api/config":
                self._send(404, "text/plain; charset=utf-8", "not found")
                return
            text = self._read(256 * 1024)
            if text is None:
                return
            try:
                config = save_config_text(live.path, text)
            except ConfigError as exc:
                self._send(400, "text/plain; charset=utf-8", str(exc))
                return
            except OSError as exc:
                self._send(500, "text/plain; charset=utf-8", str(exc))
                return
            live.replace_config(config)
            if live.on_reload is not None:
                live.on_reload(config)
            self._send(204, "text/plain; charset=utf-8", "")

        def do_POST(self) -> None:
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
            live.replace_config(config)
            if live.on_reload is not None:
                live.on_reload(config)
            self._send(204, "text/plain; charset=utf-8", "")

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

        def _send(self, status: int, content_type: str, body: str | bytes) -> None:
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

    return Handler
