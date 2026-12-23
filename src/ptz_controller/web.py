"""LAN debug page. No password. Do not forward the port off the local network."""

from __future__ import annotations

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
    load_form_config_mapping,
    save_config_mapping,
    save_config_text,
    update_axis_center,
)
from ptz_controller.joystick import configured_joystick_is_panel, joystick_choices
from ptz_controller.panel_controls import panel_code_labels, panel_gui_payload
from ptz_controller.runtime import LiveState
from ptz_controller.serial_port import serial_port_choices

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
<style>
  body { font-family: sans-serif; margin: 1.25rem; line-height: 1.4; max-width: 64rem; }
  h1 { font-size: 1.3rem; }
  h2 { font-size: 1.1rem; margin-top: 1.4rem; }
  h3 { font-size: 1rem; margin: 0.8rem 0 0.4rem; }
  table { border-collapse: collapse; width: 100%; margin: 0.5rem 0 1rem; }
  th, td { border: 1px solid #ccc; padding: 0.3rem 0.5rem; text-align: left; }
  textarea { width: 100%; min-height: 22rem; font-family: ui-monospace, monospace;
    font-size: 0.85rem; }
  button { margin: 0.25rem 0.4rem 0.25rem 0; }
  label { display: inline-block; margin: 0.2rem 0.8rem 0.2rem 0; }
  input[type="text"], input[type="number"], select { min-width: 8rem; }
  select.code-select { min-width: 16rem; }
  .plain-code { font-family: ui-monospace, monospace; }
  fieldset { border: 1px solid #ccc; margin: 0.6rem 0; padding: 0.6rem 0.8rem; }
  .warn { background: #fff3cd; padding: 0.5rem 0.7rem; }
  .note { color: #333; }
  .row { margin: 0.25rem 0; }
  .card { border: 1px solid #ddd; padding: 0.5rem 0.7rem; margin: 0.5rem 0; }
  .hidden { display: none; }
  nav { margin: 0.6rem 0 0.8rem; }
  nav button.tab { margin: 0 0.4rem 0 0; padding: 0.35rem 0.7rem; }
  nav button.tab.active { font-weight: 700; border-bottom: 2px solid #333; }
  .mono { font-family: ui-monospace, monospace; font-size: 0.85rem; }
  .control-label { color: #333; margin-left: 0.35rem; }
  .binding-toolbar { display: flex; align-items: center; gap: 0.4rem; margin: 0 0 0.35rem; }
  .drag-handle { cursor: grab; min-width: 2.2rem; padding: 0.15rem 0.45rem;
    user-select: none; touch-action: none; }
  .card.dragging { opacity: 0.55; }
  .card.drag-over { border-color: #333; }
</style>
</head>
<body>
<h1>PTZ controller</h1>
<nav>
  <button type="button" class="tab active" data-tab="joystick">Joystick</button>
  <button type="button" class="tab" data-tab="serial">Serial</button>
  <button type="button" class="tab" data-tab="config">Config</button>
</nav>
<p class="note">Local network only. This page has no password.</p>
<p id="role"></p>
<p id="config-error" class="warn" hidden></p>
<p id="restart" class="warn" hidden>Web bind settings changed.
Restart the service to apply them. The file is already saved.</p>
<p>Selected camera: <strong id="camera">—</strong></p>
<div id="tab-joystick" class="tab-panel">
<h2 id="joystick">Joystick</h2>
<p class="note">Live stick and button values from this Pi.
The table updates while you move the controller.</p>
<table>
  <thead><tr><th>Axis</th><th>Set</th><th>Raw</th><th>Fine raw</th>
    <th>Calibrated</th><th>Center</th><th></th></tr></thead>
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
<table>
  <thead><tr><th>Dir</th><th>Port</th><th>Hex</th><th>Protocol</th><th>Decoded</th></tr></thead>
  <tbody id="serial-log"></tbody>
</table>
</div>
<div id="tab-config" class="tab-panel hidden">
<h2 id="config">Config</h2>
<p class="note">Saving writes the same file the service loads,
<code>/etc/ptz-controller/config.yaml</code>, and keeps it across reboot.
The form is the normal editor. YAML comments are kept only when you save from
advanced YAML mode.</p>
<p>
  <label><input type="checkbox" id="advanced"> Advanced: edit YAML</label>
</p>
<div id="form-wrap">
  <form id="config-form"></form>
  <p>
    <button id="save-form" type="button">Save config</button>
    <button id="reload-form" type="button">Reload from disk</button>
  </p>
</div>
<div id="yaml-wrap" class="hidden">
  <p class="note">This is the service YAML. Saving replaces the file after validation.</p>
  <textarea id="yaml" spellcheck="false"></textarea>
  <p>
    <button id="save-yaml" type="button">Save YAML</button>
    <button id="reload-yaml" type="button">Reload from disk</button>
  </p>
</div>
</div>
<p><span id="msg"></span></p>
<script>
const META = __META__;
let state = null;
let config = null;
let serialPorts = [];
let joysticks = [];
let joystickPanel = false;
let renderedAsPanel = false;
let draggedBinding = null;
function cell(text) {
  const td = document.createElement("td");
  td.textContent = text == null ? "" : String(text);
  return td;
}
function setMsg(text) {
  document.getElementById("msg").textContent = text;
}
function field(label, input) {
  const wrap = document.createElement("label");
  wrap.append(label + " ", input);
  return wrap;
}
function applyAttrs(input, attrs) {
  if (!attrs) return;
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "dataset" && value && typeof value === "object") {
      for (const [dataKey, dataValue] of Object.entries(value)) {
        input.dataset[dataKey] = dataValue;
      }
    } else {
      input[key] = value;
    }
  }
}
function textInput(value, attrs) {
  const input = document.createElement("input");
  input.type = "text";
  input.value = value == null ? "" : String(value);
  applyAttrs(input, attrs);
  return input;
}
function numberInput(value, attrs) {
  const input = document.createElement("input");
  input.type = "number";
  input.step = "any";
  if (value != null && value !== "") input.value = String(value);
  applyAttrs(input, attrs);
  return input;
}
function checkbox(checked) {
  const input = document.createElement("input");
  input.type = "checkbox";
  input.checked = !!checked;
  return input;
}
function selectInput(options, value) {
  const select = document.createElement("select");
  for (const option of options) {
    const item = document.createElement("option");
    item.value = option;
    item.textContent = option;
    select.append(item);
  }
  if (value != null) select.value = String(value);
  return select;
}
function serialLimitChoices() {
  return (META.serial_limits || [10, 25, 50, 100]).map(String);
}
function fillSerialLimitSelect(select, value) {
  const current = value == null ? "50" : String(value);
  select.replaceChildren();
  for (const option of serialLimitChoices()) {
    const item = document.createElement("option");
    item.value = option;
    item.textContent = option;
    select.append(item);
  }
  select.value = serialLimitChoices().includes(current) ? current : "50";
}
function showTab(name) {
  const allowed = ["joystick", "serial", "config"];
  const tab = allowed.includes(name) ? name : "joystick";
  for (const item of allowed) {
    document.getElementById("tab-" + item).classList.toggle("hidden", item !== tab);
    document.querySelector('[data-tab="' + item + '"]').classList.toggle("active", item === tab);
  }
  if (location.hash !== "#" + tab) history.replaceState(null, "", "#" + tab);
}
function serialPortChoices(current) {
  const choices = serialPorts.slice();
  const seen = new Set();
  const available = new Set();
  for (const item of choices) {
    seen.add(item.path);
    if (item.available !== false) available.add(item.path);
    if (item.target) {
      seen.add(item.target);
      available.add(item.target);
    }
  }
  if (current && !seen.has(current)) {
    choices.push({
      path: current,
      label: available.has(current) ? current : current + " (unavailable)",
      available: available.has(current)
    });
  } else if (current && !choices.some(item => item.path === current)) {
    choices.push({
      path: current,
      label: available.has(current) ? current : current + " (unavailable)",
      available: available.has(current)
    });
  }
  return choices;
}
function controlLabel(code) {
  if (!joystickPanel || code == null || code === "") return "";
  const labels = (META.panel && META.panel.labels) || {};
  const key = String(code).trim();
  return labels[key] || labels[key.toUpperCase()] || "";
}
function codeWithLabel(code, panel) {
  const show = panel == null ? joystickPanel : panel;
  const labels = (META.panel && META.panel.labels) || {};
  const key = code == null ? "" : String(code).trim();
  const label = show && key ? (labels[key] || labels[key.toUpperCase()] || "") : "";
  if (code == null || code === "") return "";
  return label ? String(code) + " — " + label : String(code);
}
function liveControlLabel(code, panel) {
  if (!panel || code == null || code === "") return "";
  const labels = (META.panel && META.panel.labels) || {};
  const key = String(code).trim();
  return labels[key] || labels[key.toUpperCase()] || "";
}
function selectedJoystickIsPanel(path, nameContains) {
  const current = path || "";
  const needle = String(nameContains || "").trim().toLowerCase();
  const known = String((META.panel && META.panel.device_name) || "").toLowerCase();
  if (current) {
    const match = joysticks.find(item => item.path === current || item.target === current);
    if (match && match.available !== false) return !!match.panel;
    if (match && match.panel) return true;
    return !!needle && !!known && known.includes(needle);
  }
  if (!needle) return false;
  const named = joysticks.filter(item => {
    const name = String(item.name || "").toLowerCase();
    return item.available !== false && name.includes(needle);
  });
  if (named.length) return named.some(item => item.panel);
  return !!known && known.includes(needle);
}
function refreshJoystickPanelFlag() {
  const pathEl = document.getElementById("joy-path");
  const nameEl = document.getElementById("joy-name");
  joystickPanel = selectedJoystickIsPanel(
    pathEl ? pathEl.value : ((config && config.joystick && config.joystick.path) || ""),
    nameEl ? nameEl.value : ((config && config.joystick && config.joystick.name_contains) || "")
  );
}
function attachControlLabel(input) {
  const hint = document.createElement("span");
  hint.className = "control-label";
  hint.dataset.forCode = "1";
  const sync = () => {
    hint.textContent = controlLabel(input.value);
  };
  input.addEventListener("input", sync);
  input.addEventListener("change", sync);
  sync();
  return hint;
}
function panelControls(kind) {
  const panel = META.panel || {};
  return kind === "axis" ? (panel.axes || []) : (panel.buttons || []);
}
function mappedPanelControl(kind, code) {
  if (code == null || code === "") return null;
  const key = String(code).trim();
  if (!key) return null;
  for (const item of panelControls(kind)) {
    if (String(item.value) === key) return item;
    if (item.code != null && String(item.code) === key) return item;
    const name = item.name == null ? "" : String(item.name);
    if (name && (name === key || name.toUpperCase() === key.toUpperCase())) return item;
  }
  return null;
}
function codeControl(value, fieldName, kind) {
  if (!joystickPanel) {
    return textInput(value, {dataset: {field: fieldName}});
  }
  if (value != null && value !== "" && !mappedPanelControl(kind, value)) {
    const plain = document.createElement("span");
    plain.className = "plain-code";
    plain.dataset.field = fieldName;
    plain.dataset.value = String(value);
    plain.textContent = String(value);
    plain.title = "This code is not in the joystick map. Change it in advanced YAML.";
    return plain;
  }
  const select = document.createElement("select");
  select.className = "code-select";
  select.dataset.field = fieldName;
  const empty = document.createElement("option");
  empty.value = "";
  empty.textContent = "";
  select.append(empty);
  const mapped = mappedPanelControl(kind, value);
  for (const item of panelControls(kind)) {
    const option = document.createElement("option");
    option.value = String(item.value);
    option.textContent = item.label;
    select.append(option);
  }
  select.value = mapped ? String(mapped.value) : "";
  return select;
}
function codeFieldText(el) {
  if (!el) return "";
  if (el.tagName === "SPAN") return el.dataset.value || "";
  return el.value;
}
function appendCodeField(parent, label, control) {
  const wrap = field(label, control);
  if (control.tagName === "INPUT") wrap.append(attachControlLabel(control));
  parent.append(wrap);
  return wrap;
}
function joystickChoices(current) {
  const choices = joysticks.slice();
  const seen = new Set();
  const available = new Set();
  for (const item of choices) {
    seen.add(item.path);
    if (item.available !== false) available.add(item.path);
    if (item.target) {
      seen.add(item.target);
      available.add(item.target);
    }
  }
  if (current && !seen.has(current)) {
    choices.push({
      path: current,
      label: current + " (unavailable)",
      available: false,
      panel: false
    });
  } else if (current && !choices.some(item => item.path === current)) {
    choices.push({
      path: current,
      label: available.has(current) ? current : current + " (unavailable)",
      available: available.has(current),
      panel: false
    });
  }
  return choices;
}
function joystickSelect(current) {
  const select = document.createElement("select");
  select.id = "joy-path";
  const empty = document.createElement("option");
  empty.value = "";
  empty.textContent = "Match by name";
  select.append(empty);
  const choices = joystickChoices(current);
  for (const choice of choices) {
    const item = document.createElement("option");
    item.value = choice.path;
    item.textContent = choice.available === false
      ? ((choice.name ? choice.name + " — " : "") + choice.path + " (unavailable)")
      : (choice.label || choice.path);
    select.append(item);
  }
  select.value = current || "";
  return select;
}
function portSelect(current) {
  const select = document.createElement("select");
  select.dataset.field = "port";
  const choices = serialPortChoices(current);
  if (!choices.length) {
    const item = document.createElement("option");
    item.value = current || "/dev/ttyUSB0";
    item.textContent = item.value + " (unavailable)";
    select.append(item);
  }
  for (const choice of choices) {
    const item = document.createElement("option");
    item.value = choice.path;
    item.textContent = choice.available === false
      ? choice.path + " (unavailable)"
      : (choice.label || choice.path);
    select.append(item);
  }
  if (current) select.value = current;
  return select;
}
function ensureSerialPort(mapping, port, baud) {
  mapping.serial = mapping.serial || [];
  if (!mapping.serial.some(item => item.port === port)) {
    mapping.serial.push({port, baud: baud || 2400});
  }
}
function parseCode(text) {
  const trimmed = text.trim();
  if (!trimmed) return null;
  if (/^-?\\d+$/.test(trimmed)) return Number(trimmed);
  return trimmed;
}
function parseOptionalNumber(text) {
  const trimmed = String(text).trim();
  if (!trimmed) return null;
  return Number(trimmed);
}
function parseRequiredNumber(text, fallback) {
  const value = parseOptionalNumber(text);
  return value == null ? fallback : value;
}
function cameraIds() {
  return (config && config.cameras ? config.cameras : []).map(camera => camera.id).filter(Boolean);
}
function companionActionIds() {
  const actions = config && config.companion && config.companion.actions;
  return actions ? Object.keys(actions) : [];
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
  const configError = document.getElementById("config-error");
  if (state.config_error) {
    configError.hidden = false;
    const detail = String(state.config_error).replace(/\.*$/, "");
    configError.textContent = "Config error: " + detail +
      ". PTZ control is off until a valid config is saved. The file on disk is unchanged.";
  } else if (state.control_enabled === false) {
    configError.hidden = false;
    configError.textContent = "PTZ control is off until a valid config is saved.";
  } else {
    configError.hidden = true;
    configError.textContent = "";
  }
  document.getElementById("camera").textContent = state.selected_camera || "none";
  const livePanel = !!(state.joystick && state.joystick.panel);
  const axes = document.getElementById("axes");
  axes.replaceChildren();
  for (const name of ["pan", "tilt", "zoom"]) {
    const axis = state.axes[name];
    const row = document.createElement("tr");
    const axisLabel = livePanel
      ? [liveControlLabel(axis.code, livePanel), liveControlLabel(axis.fine_code, livePanel)]
        .filter(Boolean).join(" / ")
      : "";
    row.append(
      cell(axisLabel ? name + " — " + axisLabel : name),
      cell(axis.fine ? "fine" : "coarse"),
      cell(axis.raw),
      cell(axis.fine_raw),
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
    const td = cell("No button codes set. Null codes stay hidden until you set a code.");
    td.colSpan = 4;
    row.append(td);
    buttons.append(row);
  }
  for (const button of state.buttons) {
    const row = document.createElement("tr");
    row.append(
      cell(button.name),
      cell(codeWithLabel(button.code, livePanel)),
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
function renderSerial(payload) {
  const role = document.getElementById("serial-role");
  if (!payload) return;
  const limitSelect = document.getElementById("serial-limit");
  if (payload.limit != null && document.activeElement !== limitSelect) {
    fillSerialLimitSelect(limitSelect, payload.limit);
  }
  role.textContent = payload.owns_serial
    ? "This Pi opens the serial port. Sent frames are listed even when nothing is received."
    : "This Pi does not open the serial port. Watch the serial owner for the byte log.";
  const body = document.getElementById("serial-log");
  body.replaceChildren();
  const events = payload.events || [];
  if (!events.length) {
    const row = document.createElement("tr");
    const td = cell("No serial traffic yet.");
    td.colSpan = 5;
    row.append(td);
    body.append(row);
    return;
  }
  for (const event of events.slice().reverse()) {
    const row = document.createElement("tr");
    const hex = cell(event.hex);
    hex.className = "mono";
    const decoded = cell(event.protocol === "unknown" ? "unknown" : event.decoded);
    row.append(cell(event.direction), cell(event.port), hex, cell(event.protocol), decoded);
    body.append(row);
  }
}
async function tick() {
  try {
    const response = await fetch("/api/state");
    state = await response.json();
    render();
  } catch (err) {
    setMsg("State unavailable");
  }
  try {
    const response = await fetch("/api/serial");
    if (response.ok) renderSerial(await response.json());
  } catch (err) {
    document.getElementById("serial-role").textContent = "Serial log unavailable";
  }
}
function axisFields(name, axis) {
  const box = document.createElement("fieldset");
  box.dataset.axis = name;
  const legend = document.createElement("legend");
  legend.textContent = name;
  box.append(legend);
  const code = codeControl(axis.code, "code", "axis");
  const fineCode = codeControl(axis.fine_code, "fine_code", "axis");
  const invert = checkbox(axis.invert);
  invert.dataset.field = "invert";
  const center = numberInput(axis.center, {dataset: {field: "center"}});
  const deadzone = numberInput(axis.deadzone, {dataset: {field: "deadzone"}, step: "0.01"});
  const expo = numberInput(axis.expo, {dataset: {field: "expo"}, step: "0.01"});
  appendCodeField(box, "coarse code", code);
  appendCodeField(box, "fine code", fineCode);
  box.append(
    field("invert", invert),
    field("center", center),
    field("deadzone", deadzone),
    field("expo", expo)
  );
  return box;
}
function cameraCard(camera, index) {
  const card = document.createElement("div");
  card.className = "card";
  card.dataset.camera = String(index);
  const protocol = selectInput(["pelco_d", "pelco_p", "visca_serial", "visca_ip"], camera.protocol);
  protocol.dataset.field = "protocol";
  const id = textInput(camera.id, {dataset: {field: "id"}});
  const address = numberInput(camera.address, {dataset: {field: "address"}});
  const host = textInput(camera.host, {dataset: {field: "host"}});
  const serial = camera.protocol !== "visca_ip";
  const port = serial
    ? portSelect(camera.port)
    : numberInput(camera.port, {dataset: {field: "port"}});
  const pan = numberInput(camera.pan_speed_max, {dataset: {field: "pan_speed_max"}});
  const tilt = numberInput(camera.tilt_speed_max, {dataset: {field: "tilt_speed_max"}});
  const zoom = numberInput(camera.zoom_speed_max, {dataset: {field: "zoom_speed_max"}});
  const focus = numberInput(camera.focus_speed, {dataset: {field: "focus_speed"}});
  const pelco = camera.protocol === "pelco_d" || camera.protocol === "pelco_p";
  card.append(
    field("id", id),
    field("protocol", protocol),
    field("address", address),
    field("host", host),
    field(serial ? "serial port" : "UDP port", port),
    field("pan speed max", pan),
    field("tilt speed max", tilt),
    field("zoom speed max", zoom),
    field("focus speed", focus)
  );
  address.parentElement.classList.toggle("hidden", !serial);
  host.parentElement.classList.toggle("hidden", serial);
  focus.parentElement.classList.toggle("hidden", !pelco);
  protocol.addEventListener("change", () => {
    const next = collectForm();
    next.cameras[index].protocol = protocol.value;
    if (protocol.value === "visca_ip") {
      next.cameras[index].host = next.cameras[index].host || "192.0.2.40";
      next.cameras[index].port = 52381;
    } else {
      const fallback = (serialPorts[0] && serialPorts[0].path) || "/dev/ttyUSB0";
      const currentPort = next.cameras[index].port;
      next.cameras[index].port = typeof currentPort === "string" && currentPort.startsWith("/")
        ? currentPort
        : fallback;
      next.cameras[index].address = next.cameras[index].address || 1;
      ensureSerialPort(
        next,
        next.cameras[index].port,
        protocol.value === "pelco_d" ? 2400 : protocol.value === "pelco_p" ? 4800 : 9600
      );
    }
    config = next;
    renderForm();
  });
  const remove = document.createElement("button");
  remove.type = "button";
  remove.textContent = "Remove camera";
  remove.addEventListener("click", () => {
    const next = collectForm();
    next.cameras.splice(index, 1);
    config = next;
    renderForm();
  });
  card.append(remove);
  return card;
}
function connectionCard(name, connection) {
  const card = document.createElement("div");
  card.className = "card";
  card.dataset.connection = name;
  const host = textInput(connection.host, {dataset: {field: "host"}});
  const port = numberInput(connection.port, {dataset: {field: "port"}});
  const scheme = selectInput(["http", "https"], connection.scheme || "http");
  scheme.dataset.field = "scheme";
  const authorization = textInput(connection.authorization, {dataset: {field: "authorization"}});
  card.append(
    document.createTextNode(name),
    field("host", host),
    field("port", port),
    field("scheme", scheme),
    field("authorization", authorization)
  );
  const remove = document.createElement("button");
  remove.type = "button";
  remove.textContent = "Remove connection";
  remove.addEventListener("click", () => {
    const next = collectForm();
    delete next.companion.connections[name];
    config = next;
    renderForm();
  });
  card.append(remove);
  return card;
}
function actionCard(name, action) {
  const card = document.createElement("div");
  card.className = "card";
  card.dataset.companionAction = name;
  const connections = Object.keys((config.companion && config.companion.connections) || {});
  const connection = selectInput(connections.length ? connections : [""], action.connection);
  connection.dataset.field = "connection";
  const page = numberInput(action.page, {dataset: {field: "page"}});
  const row = numberInput(action.row, {dataset: {field: "row"}});
  const column = numberInput(action.column, {dataset: {field: "column"}});
  const endpoint = selectInput(META.endpoints, action.endpoint || "press");
  endpoint.dataset.field = "endpoint";
  card.append(
    document.createTextNode(name),
    field("connection", connection),
    field("page", page),
    field("row", row),
    field("column", column),
    field("endpoint", endpoint)
  );
  const remove = document.createElement("button");
  remove.type = "button";
  remove.textContent = "Remove action";
  remove.addEventListener("click", () => {
    const next = collectForm();
    delete next.companion.actions[name];
    config = next;
    renderForm();
  });
  card.append(remove);
  return card;
}
function buttonCards() {
  return Array.from(document.querySelectorAll("[data-button]"));
}
function reindexButtonCards() {
  buttonCards().forEach((card, index) => {
    card.dataset.button = String(index);
  });
}
function clearBindingDragMarks() {
  for (const card of buttonCards()) {
    card.classList.remove("dragging", "drag-over");
  }
}
function placeDraggedBinding(over, clientY) {
  if (!draggedBinding || !over || over === draggedBinding) return;
  const rect = over.getBoundingClientRect();
  const before = clientY < rect.top + rect.height / 2;
  over.parentElement.insertBefore(draggedBinding, before ? over : over.nextSibling);
  reindexButtonCards();
}
function bindingDropTarget(clientX, clientY) {
  const over = document.elementFromPoint(clientX, clientY);
  return over ? over.closest("[data-button]") : null;
}
function markBindingDropTarget(target) {
  for (const card of buttonCards()) {
    card.classList.toggle("drag-over", card === target && card !== draggedBinding);
  }
}
function finishBindingDrag(clientX, clientY) {
  const target = bindingDropTarget(clientX, clientY);
  if (target) {
    placeDraggedBinding(target, clientY);
  } else if (draggedBinding) {
    const box = draggedBinding.closest("fieldset");
    const over = document.elementFromPoint(clientX, clientY);
    const addButtonEl = box && box.querySelector("[data-add-binding]");
    if (box && addButtonEl && over && box.contains(over)) {
      box.insertBefore(draggedBinding, addButtonEl);
    }
  }
  clearBindingDragMarks();
  draggedBinding = null;
  reindexButtonCards();
}
function wireBindingDrag(card, handle) {
  handle.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    draggedBinding = card;
    card.classList.add("dragging");
    handle.setPointerCapture(event.pointerId);
    const onMove = (moveEvent) => {
      markBindingDropTarget(bindingDropTarget(moveEvent.clientX, moveEvent.clientY));
    };
    const onUp = (upEvent) => {
      handle.removeEventListener("pointermove", onMove);
      handle.removeEventListener("pointerup", onUp);
      handle.removeEventListener("pointercancel", onUp);
      if (handle.hasPointerCapture(event.pointerId)) {
        handle.releasePointerCapture(event.pointerId);
      }
      finishBindingDrag(upEvent.clientX, upEvent.clientY);
    };
    handle.addEventListener("pointermove", onMove);
    handle.addEventListener("pointerup", onUp);
    handle.addEventListener("pointercancel", onUp);
  });
}
function buttonCard(binding, index) {
  const card = document.createElement("div");
  card.className = "card";
  card.dataset.button = String(index);
  const parts = String(binding.action || "ptz:home").split(":");
  const kind = parts[0] === "companion" ? "companion" : "ptz";
  const target = parts[1] || "home";
  const name = textInput(binding.name, {dataset: {field: "name"}});
  const code = codeControl(binding.code, "code", "button");
  const edge = selectInput(["press", "down", "up", "hold"], binding.edge || "press");
  edge.dataset.field = "edge";
  const kindSelect = selectInput(["ptz", "companion"], kind);
  kindSelect.dataset.field = "kind";
  const ptzTarget = selectInput(META.ptz_actions, kind === "ptz" ? target : "home");
  ptzTarget.dataset.field = "ptz_target";
  const companionTarget = selectInput(
    companionActionIds().length ? companionActionIds() : [""],
    kind === "companion" ? target : (companionActionIds()[0] || "")
  );
  companionTarget.dataset.field = "companion_target";
  const camera = selectInput(cameraIds().length ? cameraIds() : [""], binding.camera || "");
  camera.dataset.field = "camera";
  const preset = numberInput(binding.preset, {dataset: {field: "preset"}});
  const pulse = numberInput(binding.pulse_ms, {dataset: {field: "pulse_ms"}});
  const step = numberInput(binding.step, {dataset: {field: "step"}});
  const codeField = field("code", code);
  if (code.tagName === "INPUT") codeField.append(attachControlLabel(code));
  const toolbar = document.createElement("div");
  toolbar.className = "binding-toolbar";
  const handle = document.createElement("button");
  handle.type = "button";
  handle.className = "drag-handle";
  handle.textContent = "Drag";
  handle.title = "Drag to reorder this binding";
  handle.setAttribute("aria-label", "Drag to reorder this binding");
  const remove = document.createElement("button");
  remove.type = "button";
  remove.textContent = "Delete";
  remove.setAttribute("aria-label", "Delete this binding");
  remove.addEventListener("click", () => {
    const next = collectForm();
    const current = buttonCards().indexOf(card);
    if (current >= 0) next.buttons.splice(current, 1);
    config = next;
    renderForm();
  });
  toolbar.append(handle, remove);
  wireBindingDrag(card, handle);
  card.append(
    toolbar,
    field("name", name),
    codeField,
    field("edge", edge),
    field("kind", kindSelect),
    field("PTZ action", ptzTarget),
    field("Companion action", companionTarget),
    field("camera", camera),
    field("preset", preset),
    field("pulse ms", pulse),
    field("step", step)
  );
  function sync() {
    const isCompanion = kindSelect.value === "companion";
    const action = ptzTarget.value;
    const lens = META.lens_actions.includes(action);
    const stepped = META.step_actions.includes(action);
    ptzTarget.parentElement.classList.toggle("hidden", isCompanion);
    companionTarget.parentElement.classList.toggle("hidden", !isCompanion);
    camera.parentElement.classList.toggle("hidden", isCompanion || action !== "select_camera");
    preset.parentElement.classList.toggle(
      "hidden",
      isCompanion || !META.preset_actions.includes(action)
    );
    pulse.parentElement.classList.toggle("hidden", isCompanion || !(lens || stepped));
    step.parentElement.classList.toggle("hidden", isCompanion || !stepped);
  }
  kindSelect.addEventListener("change", sync);
  ptzTarget.addEventListener("change", sync);
  sync();
  return card;
}
function renderForm() {
  if (!config) return;
  const form = document.getElementById("config-form");
  form.replaceChildren();
  const joystick = config.joystick || {};
  joystickPanel = selectedJoystickIsPanel(
    joystick.path || "",
    joystick.name_contains || ""
  );
  renderedAsPanel = joystickPanel;
  const station = config.station;
  const web = config.web || {};
  const companion = config.companion || {connections: {}, actions: {}};

  const joy = document.createElement("fieldset");
  joy.innerHTML = "<legend>Joystick</legend>";
  const nameContains = textInput(joystick.name_contains, {id: "joy-name"});
  const path = joystickSelect(joystick.path);
  const repeat = numberInput(joystick.repeat_hz, {id: "joy-repeat"});
  const joyNote = document.createElement("p");
  joyNote.className = "note";
  joyNote.textContent = "The joystick list shows devices currently plugged into this Pi, "
    + "with the device name. An unplugged configured joystick stays in this list, "
    + "marked unavailable, and is not removed from the config.";
  joy.append(
    joyNote,
    field("name contains", nameContains),
    field("joystick", path),
    field("repeat Hz", repeat)
  );
  const panelNote = document.createElement("p");
  panelNote.className = "note";
  panelNote.id = "panel-controls-note";
  joy.append(panelNote);
  function syncPanelUi() {
    refreshJoystickPanelFlag();
    if (joystickPanel !== renderedAsPanel) {
      const nameEl = document.getElementById("joy-name");
      const keepName = document.activeElement === nameEl;
      const caret = keepName && nameEl ? nameEl.selectionStart : null;
      config = collectForm();
      renderForm();
      if (keepName) {
        const again = document.getElementById("joy-name");
        if (again) {
          again.focus();
          if (caret != null) again.setSelectionRange(caret, caret);
        }
      }
      return;
    }
    const show = joystickPanel;
    panelNote.hidden = !show;
    if (show && META.panel) {
      const right = META.panel.right_button || {};
      panelNote.textContent = (META.panel.name || "Side panel")
        + " axis and button codes are chosen from the mapped control names. "
        + "A code that is not in that map stays as a plain value; change it in advanced YAML. "
        + (right.note || "");
    } else {
      panelNote.textContent = "";
    }
    for (const hint of joy.querySelectorAll(".control-label")) {
      const input = hint.parentElement && hint.parentElement.querySelector("input");
      hint.textContent = input ? controlLabel(input.value) : "";
    }
    const form = document.getElementById("config-form");
    if (form) {
      for (const hint of form.querySelectorAll("[data-button] .control-label")) {
        const input = hint.parentElement && hint.parentElement.querySelector('[data-field="code"]');
        hint.textContent = input ? controlLabel(input.value) : "";
      }
    }
  }
  path.addEventListener("change", syncPanelUi);
  nameContains.addEventListener("input", syncPanelUi);
  refreshJoystickPanelFlag();
  const axisNote = document.createElement("p");
  axisNote.className = "note";
  axisNote.textContent = "Each of pan, tilt, and zoom has a coarse code and a fine code. "
    + "Fine moves more slowly. The right stick button has no code of its own; "
    + "it only toggles the stick between ABS_X/ABS_Y/ABS_Z (blue) and "
    + "ABS_RX/ABS_RY/ABS_RZ (red). Either set can be coarse or fine.";
  joy.append(axisNote);
  for (const name of ["pan", "tilt", "zoom"]) {
    joy.append(axisFields(name, joystick[name] || {}));
  }
  form.append(joy);

  const serialBox = document.createElement("fieldset");
  serialBox.innerHTML = "<legend>Serial ports</legend>";
  const serialNote = document.createElement("p");
  serialNote.className = "note";
  serialNote.textContent = "Baud is set once per port. An unplugged port stays "
    + "in this list, marked unavailable, and can still be edited.";
  serialBox.append(serialNote);
  (config.serial || []).forEach((item, index) => {
    const card = document.createElement("div");
    card.className = "card";
    card.dataset.serial = String(index);
    const port = portSelect(item.port);
    const baud = numberInput(item.baud, {dataset: {field: "baud"}});
    card.append(field("port", port), field("baud", baud));
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "Remove port";
    remove.addEventListener("click", () => {
      const next = collectForm();
      next.serial.splice(index, 1);
      config = next;
      renderForm();
    });
    card.append(remove);
    serialBox.append(card);
  });
  const addPort = document.createElement("button");
  addPort.type = "button";
  addPort.textContent = "Add serial port";
  addPort.addEventListener("click", () => {
    const next = collectForm();
    const fallback = (serialPorts[0] && serialPorts[0].path) || "/dev/ttyUSB0";
    ensureSerialPort(next, fallback, 2400);
    config = next;
    renderForm();
  });
  serialBox.append(addPort);
  form.append(serialBox);

  const cameras = document.createElement("fieldset");
  cameras.innerHTML = "<legend>Cameras and outputs</legend>";
  const defaultCamera = selectInput(
    [""].concat(cameraIds()),
    config.default_camera || ""
  );
  defaultCamera.id = "default-camera";
  cameras.append(field("default camera", defaultCamera));
  (config.cameras || []).forEach((camera, index) => cameras.append(cameraCard(camera, index)));
  const addCamera = document.createElement("button");
  addCamera.type = "button";
  addCamera.textContent = "Add camera";
  addCamera.addEventListener("click", () => {
    const next = collectForm();
    next.cameras.push({
      id: "cam" + (next.cameras.length + 1),
      protocol: "visca_ip",
      host: "192.0.2.40",
      port: 52381
    });
    config = next;
    renderForm();
  });
  cameras.append(addCamera);
  form.append(cameras);

  const stationBox = document.createElement("fieldset");
  stationBox.innerHTML = "<legend>Station and serial owner</legend>";
  const stationOn = checkbox(!!station);
  stationOn.id = "station-enabled";
  stationBox.append(field("multi-station", stationOn));
  const stationFields = document.createElement("div");
  stationFields.id = "station-fields";
  const sid = textInput(station && station.id, {id: "station-id"});
  const owner = textInput(station && station.serial_owner, {id: "station-owner"});
  const host = textInput(station && station.serial_host, {id: "station-host"});
  const sport = numberInput(station && station.serial_port, {id: "station-port"});
  const listen = textInput(station && station.listen_host, {id: "station-listen"});
  const hold = numberInput(station && station.hold_seconds, {id: "station-hold"});
  stationFields.append(
    field("this Pi id", sid),
    field("serial owner", owner),
    field("serial host", host),
    field("serial UDP port", sport),
    field("listen host", listen),
    field("hold seconds", hold)
  );
  stationFields.classList.toggle("hidden", !station);
  stationOn.addEventListener("change", () => {
    stationFields.classList.toggle("hidden", !stationOn.checked);
  });
  stationBox.append(stationFields);
  form.append(stationBox);

  const webBox = document.createElement("fieldset");
  webBox.innerHTML = "<legend>Web</legend>";
  const webOn = checkbox(web.enabled !== false);
  webOn.id = "web-enabled";
  const webHost = textInput(web.host || "0.0.0.0", {id: "web-host"});
  const webPort = numberInput(web.port == null ? 8080 : web.port, {id: "web-port"});
  const serialLimit = document.createElement("select");
  serialLimit.id = "web-serial-limit";
  fillSerialLimitSelect(serialLimit, web.serial_limit);
  webBox.append(
    field("enabled", webOn),
    field("host", webHost),
    field("port", webPort),
    field("serial commands shown", serialLimit)
  );
  form.append(webBox);

  const companionBox = document.createElement("fieldset");
  companionBox.innerHTML = "<legend>Companion</legend>";
  const timeout = numberInput(
    companion.timeout_seconds == null ? 2 : companion.timeout_seconds,
    {id: "companion-timeout"}
  );
  companionBox.append(field("timeout seconds", timeout));
  const connectionsTitle = document.createElement("h3");
  connectionsTitle.textContent = "Connections";
  companionBox.append(connectionsTitle);
  for (const [name, connection] of Object.entries(companion.connections || {})) {
    companionBox.append(connectionCard(name, connection || {}));
  }
  const newConn = textInput("", {id: "new-connection", placeholder: "name"});
  const addConn = document.createElement("button");
  addConn.type = "button";
  addConn.textContent = "Add connection";
  addConn.addEventListener("click", () => {
    const name = newConn.value.trim();
    if (!name) return;
    const next = collectForm();
    next.companion.connections[name] = {host: "127.0.0.1", port: 8000, scheme: "http"};
    config = next;
    renderForm();
  });
  companionBox.append(field("new connection", newConn), addConn);
  const actionsTitle = document.createElement("h3");
  actionsTitle.textContent = "Actions";
  companionBox.append(actionsTitle);
  for (const [name, action] of Object.entries(companion.actions || {})) {
    companionBox.append(actionCard(name, action || {}));
  }
  const newAction = textInput("", {id: "new-action", placeholder: "name"});
  const addAction = document.createElement("button");
  addAction.type = "button";
  addAction.textContent = "Add action";
  addAction.addEventListener("click", () => {
    const name = newAction.value.trim();
    if (!name) return;
    const next = collectForm();
    const first = Object.keys(next.companion.connections)[0] || "";
    next.companion.actions[name] = {
      connection: first, page: 1, row: 0, column: 0, endpoint: "press"
    };
    config = next;
    renderForm();
  });
  companionBox.append(field("new action", newAction), addAction);
  form.append(companionBox);

  const buttonsBox = document.createElement("fieldset");
  buttonsBox.innerHTML = "<legend>Button bindings</legend>";
  const buttonsNote = document.createElement("p");
  buttonsNote.className = "note";
  buttonsNote.textContent = "Drag a binding up or down to change this list. "
    + "The order is only for reading the form. Button behavior follows each code.";
  buttonsBox.append(buttonsNote);
  (config.buttons || []).forEach((binding, index) => {
    buttonsBox.append(buttonCard(binding, index));
  });
  const addButton = document.createElement("button");
  addButton.type = "button";
  addButton.dataset.addBinding = "1";
  addButton.textContent = "Add binding";
  addButton.addEventListener("click", () => {
    const next = collectForm();
    next.buttons.push({
      name: "button-" + (next.buttons.length + 1),
      code: null,
      edge: "press",
      action: "ptz:home"
    });
    config = next;
    renderForm();
  });
  buttonsBox.append(addButton);
  form.append(buttonsBox);
  const pathEl = document.getElementById("joy-path");
  const nameEl = document.getElementById("joy-name");
  if (pathEl && nameEl) {
    pathEl.dispatchEvent(new Event("change"));
  }
}
function collectAxis(box) {
  const code = parseCode(codeFieldText(box.querySelector('[data-field="code"]')));
  const fineCode = parseCode(codeFieldText(box.querySelector('[data-field="fine_code"]')));
  const invert = box.querySelector('[data-field="invert"]').checked;
  const center = parseOptionalNumber(box.querySelector('[data-field="center"]').value);
  const deadzone = parseRequiredNumber(box.querySelector('[data-field="deadzone"]').value, 0.08);
  const expo = parseRequiredNumber(box.querySelector('[data-field="expo"]').value, 0.3);
  const axis = {code, fine_code: fineCode, invert, deadzone, expo};
  if (center != null) axis.center = center;
  else axis.center = null;
  return axis;
}
function collectForm() {
  const joystick = {
    name_contains: document.getElementById("joy-name").value,
    path: document.getElementById("joy-path").value.trim() || null,
    repeat_hz: parseRequiredNumber(document.getElementById("joy-repeat").value, 10),
    pan: collectAxis(document.querySelector('[data-axis="pan"]')),
    tilt: collectAxis(document.querySelector('[data-axis="tilt"]')),
    zoom: collectAxis(document.querySelector('[data-axis="zoom"]'))
  };
  const cameras = [];
  for (const card of document.querySelectorAll("[data-camera]")) {
    const protocol = card.querySelector('[data-field="protocol"]').value;
    const camera = {
      id: card.querySelector('[data-field="id"]').value.trim(),
      protocol,
      pan_speed_max: parseOptionalNumber(
        card.querySelector('[data-field="pan_speed_max"]').value
      ),
      tilt_speed_max: parseOptionalNumber(
        card.querySelector('[data-field="tilt_speed_max"]').value
      ),
      zoom_speed_max: parseOptionalNumber(
        card.querySelector('[data-field="zoom_speed_max"]').value
      )
    };
    if (protocol === "visca_ip") {
      camera.host = card.querySelector('[data-field="host"]').value.trim();
      camera.port = parseRequiredNumber(card.querySelector('[data-field="port"]').value, 52381);
    } else {
      camera.address = parseRequiredNumber(card.querySelector('[data-field="address"]').value, 1);
      camera.port = card.querySelector('[data-field="port"]').value.trim();
      if (protocol === "pelco_d" || protocol === "pelco_p") {
        camera.focus_speed = parseOptionalNumber(
          card.querySelector('[data-field="focus_speed"]').value
        );
      }
    }
    for (const key of ["pan_speed_max", "tilt_speed_max", "zoom_speed_max", "focus_speed"]) {
      if (camera[key] == null) delete camera[key];
    }
    cameras.push(camera);
  }
  const defaultCamera = document.getElementById("default-camera").value;
  const serial = [];
  for (const card of document.querySelectorAll("[data-serial]")) {
    serial.push({
      port: card.querySelector('[data-field="port"]').value,
      baud: parseRequiredNumber(card.querySelector('[data-field="baud"]').value, 2400)
    });
  }
  for (const camera of cameras) {
    if (camera.protocol === "visca_ip" || !camera.port) continue;
    if (!serial.some(item => item.port === camera.port)) {
      serial.push({port: camera.port, baud: 2400});
    }
  }
  const payload = {
    joystick,
    serial,
    cameras,
    default_camera: defaultCamera || null,
    web: {
      enabled: document.getElementById("web-enabled").checked,
      host: document.getElementById("web-host").value.trim(),
      port: parseRequiredNumber(document.getElementById("web-port").value, 8080),
      serial_limit: parseRequiredNumber(
        document.getElementById("web-serial-limit").value, 50
      )
    },
    companion: {
      timeout_seconds: parseRequiredNumber(
        document.getElementById("companion-timeout").value, 2
      ),
      connections: {},
      actions: {}
    },
    buttons: []
  };
  if (document.getElementById("station-enabled").checked) {
    payload.station = {
      id: document.getElementById("station-id").value.trim(),
      serial_owner: document.getElementById("station-owner").value.trim(),
      serial_host: document.getElementById("station-host").value.trim(),
      serial_port: parseRequiredNumber(document.getElementById("station-port").value, 47000),
      listen_host: document.getElementById("station-listen").value.trim() || "0.0.0.0",
      hold_seconds: parseRequiredNumber(document.getElementById("station-hold").value, 0.4)
    };
  } else {
    payload.station = null;
  }
  for (const card of document.querySelectorAll("[data-connection]")) {
    const name = card.dataset.connection;
    const authorization = card.querySelector('[data-field="authorization"]').value.trim();
    payload.companion.connections[name] = {
      host: card.querySelector('[data-field="host"]').value.trim(),
      port: parseRequiredNumber(card.querySelector('[data-field="port"]').value, 8000),
      scheme: card.querySelector('[data-field="scheme"]').value,
      authorization: authorization || null
    };
  }
  for (const card of document.querySelectorAll("[data-companion-action]")) {
    const name = card.dataset.companionAction;
    payload.companion.actions[name] = {
      connection: card.querySelector('[data-field="connection"]').value,
      page: parseRequiredNumber(card.querySelector('[data-field="page"]').value, 1),
      row: parseRequiredNumber(card.querySelector('[data-field="row"]').value, 0),
      column: parseRequiredNumber(card.querySelector('[data-field="column"]').value, 0),
      endpoint: card.querySelector('[data-field="endpoint"]').value
    };
  }
  for (const card of document.querySelectorAll("[data-button]")) {
    const kind = card.querySelector('[data-field="kind"]').value;
    const target = kind === "companion"
      ? card.querySelector('[data-field="companion_target"]').value
      : card.querySelector('[data-field="ptz_target"]').value;
    const binding = {
      name: card.querySelector('[data-field="name"]').value.trim(),
      code: parseCode(codeFieldText(card.querySelector('[data-field="code"]'))),
      edge: card.querySelector('[data-field="edge"]').value,
      action: kind + ":" + target
    };
    if (kind === "ptz" && target === "select_camera") {
      binding.camera = card.querySelector('[data-field="camera"]').value;
    }
    if (kind === "ptz" && META.preset_actions.includes(target)) {
      binding.preset = parseOptionalNumber(card.querySelector('[data-field="preset"]').value);
    }
    if (kind === "ptz" && META.lens_actions.includes(target)) {
      const pulse = parseOptionalNumber(card.querySelector('[data-field="pulse_ms"]').value);
      if (pulse != null) binding.pulse_ms = pulse;
    }
    if (kind === "ptz" && META.step_actions.includes(target)) {
      binding.step = parseOptionalNumber(card.querySelector('[data-field="step"]').value);
      const pulse = parseOptionalNumber(card.querySelector('[data-field="pulse_ms"]').value);
      if (pulse != null) binding.pulse_ms = pulse;
    }
    payload.buttons.push(binding);
  }
  return payload;
}
async function loadSerialPorts() {
  try {
    const response = await fetch("/api/serial-ports");
    serialPorts = response.ok ? await response.json() : [];
  } catch (err) {
    serialPorts = [];
  }
}
async function loadJoysticks() {
  try {
    const response = await fetch("/api/joysticks");
    if (!response.ok) {
      joysticks = [];
      return;
    }
    const payload = await response.json();
    joysticks = payload.choices || [];
    joystickPanel = !!payload.panel;
  } catch (err) {
    joysticks = [];
  }
}
async function loadForm() {
  await loadSerialPorts();
  await loadJoysticks();
  const response = await fetch("/api/config.json");
  if (!response.ok) {
    const detail = (await response.text()).replace(/\.*$/, "");
    setMsg(detail + ". Use advanced YAML mode to repair the file.");
    document.getElementById("advanced").checked = true;
    setAdvanced(true);
    showTab("config");
    return;
  }
  config = await response.json();
  renderForm();
  const web = (config && config.web) || {};
  fillSerialLimitSelect(document.getElementById("serial-limit"), web.serial_limit);
}
async function saveSerialLimit() {
  const limit = Number(document.getElementById("serial-limit").value);
  const response = await fetch("/api/config.json");
  if (!response.ok) {
    setMsg("Could not save serial limit");
    return;
  }
  const mapping = await response.json();
  mapping.web = mapping.web || {};
  mapping.web.serial_limit = limit;
  const saved = await fetch("/api/config.json", {
    method: "PUT",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(mapping)
  });
  setMsg(saved.ok ? "Saved serial limit" : await saved.text());
  if (saved.ok) {
    await loadForm();
    await loadYaml();
    tick();
  }
}
async function loadYaml() {
  const response = await fetch("/api/config");
  document.getElementById("yaml").value = await response.text();
}
async function saveForm() {
  if (!document.getElementById("joy-name")) {
    setMsg("Form is not loaded. Use advanced YAML mode to repair the file.");
    return;
  }
  const payload = collectForm();
  const response = await fetch("/api/config.json", {
    method: "PUT",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(payload)
  });
  setMsg(response.ok ? "Saved" : await response.text());
  if (response.ok) {
    await loadForm();
    await loadYaml();
    tick();
  }
}
async function saveYaml() {
  const response = await fetch("/api/config", {
    method: "PUT",
    body: document.getElementById("yaml").value
  });
  setMsg(response.ok ? "Saved" : await response.text());
  if (response.ok) {
    await loadForm();
    tick();
  }
}
async function setCenter(axis) {
  const response = await fetch("/api/center", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({axis})
  });
  const note = response.ok ? "Saved center for " + axis : await response.text();
  setMsg(note);
  if (response.ok) {
    await loadForm();
    await loadYaml();
    tick();
  }
}
function setAdvanced(on) {
  document.getElementById("form-wrap").classList.toggle("hidden", on);
  document.getElementById("yaml-wrap").classList.toggle("hidden", !on);
}
document.getElementById("advanced").addEventListener("change", event => {
  setAdvanced(event.target.checked);
});
document.getElementById("save-form").addEventListener("click", saveForm);
document.getElementById("reload-form").addEventListener("click", loadForm);
document.getElementById("save-yaml").addEventListener("click", saveYaml);
document.getElementById("reload-yaml").addEventListener("click", loadYaml);
document.getElementById("serial-limit").addEventListener("change", saveSerialLimit);
for (const button of document.querySelectorAll("nav button.tab")) {
  button.addEventListener("click", () => showTab(button.dataset.tab));
}
window.addEventListener("hashchange", () => {
  showTab((location.hash || "#joystick").slice(1));
});
fillSerialLimitSelect(document.getElementById("serial-limit"), 50);
showTab((location.hash || "#joystick").slice(1));
loadForm();
loadYaml();
tick();
setInterval(tick, 250);
</script>
</body>
</html>
"""


def page_html() -> str:
    meta = {
        "ptz_actions": list(PTZ_ACTIONS),
        "lens_actions": list(LENS_ACTIONS),
        "step_actions": list(STEP_ACTIONS),
        "preset_actions": list(PRESET_ACTIONS),
        "endpoints": list(ENDPOINTS),
        "serial_limits": list(SERIAL_LIMITS),
        "panel": panel_gui_payload(),
    }
    return PAGE.replace("__META__", json.dumps(meta))


@lru_cache(maxsize=8)
def static_bytes(name: str) -> bytes:
    return files("ptz_controller").joinpath("static", name).read_bytes()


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


def _apply_saved(live: LiveState, config) -> None:
    live.replace_config(config)
    if live.on_reload is not None:
        live.on_reload(config)


def _handler(live: LiveState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            logger.info("web " + fmt, *args)

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/":
                self._send(200, "text/html; charset=utf-8", page_html())
            elif path in STATIC_FILES:
                name, content_type = STATIC_FILES[path]
                try:
                    body = static_bytes(name)
                except OSError:
                    self._send(404, "text/plain; charset=utf-8", "not found")
                    return
                self._send(200, content_type, body)
            elif path == "/api/state":
                snapshot = live.snapshot()
                current = live.get_config()
                panel = configured_joystick_is_panel(
                    current.joystick.path, current.joystick.name_contains
                )
                snapshot["joystick"] = {
                    "path": current.joystick.path,
                    "name_contains": current.joystick.name_contains,
                    "panel": panel,
                    "labels": panel_code_labels() if panel else {},
                }
                body = json.dumps(snapshot).encode("utf-8")
                self._send(200, "application/json", body)
            elif path == "/api/config":
                try:
                    text = live.path.read_text(encoding="utf-8")
                except OSError as exc:
                    self._send(500, "text/plain; charset=utf-8", str(exc))
                    return
                self._send(200, "text/yaml; charset=utf-8", text)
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
                limit = live.get_config().web.serial_limit
                events = live.serial_monitor.snapshot()[-limit:]
                body = json.dumps(
                    {
                        "owns_serial": live.owns_serial,
                        "limit": limit,
                        "events": events,
                    }
                ).encode("utf-8")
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
            path = urlparse(self.path).path
            if path == "/api/config":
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
