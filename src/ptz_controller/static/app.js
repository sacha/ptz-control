const META = window.PTZ_META;
let state = null;
let config = null;
let serialPorts = [];
let joysticks = [];
let joystickPanel = false;
let renderedAsPanel = false;
let draggedBinding = null;
let dragGhost = null;
let dragPlaceholder = null;
let dragOffsetX = 0;
let dragOffsetY = 0;
let dragPointerId = null;
function cell(text) {
  const td = document.createElement("td");
  td.textContent = text == null ? "" : String(text);
  return td;
}
function setMsg(text, isError) {
  const el = document.getElementById("msg");
  el.textContent = text;
  el.classList.toggle("msg-error", !!isError);
}
const HELP = {
  section_config: "This form edits every setting the service loads. Save writes /etc/ptz-controller/config.yaml. Hover or tap a question mark for that field. On a narrow screen, tap the question mark to open the note and tap elsewhere to close it.",
  backup_config: "Downloads the config file currently on disk, including comments. Unsaved form or YAML edits are not included. Keep the downloaded file if you may need to restore this setup later.",
  restore_config: "Uploads a YAML config from this computer, validates it, replaces the file on the Pi, and reloads the running service. The current file is overwritten. An invalid file is rejected and the current config stays in place.",
  advanced: "Opens the raw YAML for the same file. Use this to repair an invalid file, keep comments, or change a code the form shows as a plain value. Saving YAML replaces the file after validation. A later form save rewrites the YAML and drops comments.",
  yaml_editor: "This is the service YAML. Saving validates the text, replaces the file, and reloads joystick, camera, serial, station, and button settings. Comments are kept. Web bind changes still need a restart.",
  save_form: "Validates the form and writes the config file. Joystick, camera, serial, station, Companion, macro, and button changes apply in the running service. A change to web enabled, host, or port is saved and takes effect after a restart.",
  reload_form: "Reloads the form from the file on disk and discards unsaved edits in the form.",
  save_yaml: "Validates this YAML, replaces the config file, and reloads the running service. Comments in the text are kept.",
  reload_yaml: "Reloads the YAML editor from the file on disk and discards unsaved YAML edits.",
  section_joystick: "Chooses which USB joystick this Pi reads. The list shows devices plugged in now, with the device name. An unplugged configured joystick stays in the list, marked unavailable, and is not removed from the config.",
  joy_name: "Case-insensitive substring of the evdev device name. Used when joystick is set to Match by name. Prefer a by-id path if more than one device matches, because event numbers change across boots.",
  joy_path: "Evdev path of the joystick. A chosen path wins over the name match. Match by name uses name contains. A configured path that is unplugged stays selected and is marked unavailable.",
  joy_repeat: "How often, in hertz, to resend pan, tilt, and zoom while the stick is held, and to resend a held iris or focus drive. Must be a positive number. Default 10.",
  joy_fine_speed: "Decimal multiplier for pan, tilt, and zoom fine axes. 0.5 is half of coarse speed at the same deflection. A smaller value is slower; a larger value is faster. Must be a positive number. Default 0.5.",
  section_axes: "Each of pan, tilt, and zoom has a coarse code and a fine code. Fine speed is joystick.fine_speed times coarse at the same deflection. Default 0.5 is half speed. The right stick button has no code of its own; it only toggles the stick between ABS_X/ABS_Y/ABS_Z (blue) and ABS_RX/ABS_RY/ABS_RZ (red). Either set can be coarse or fine.",
  axis_pan: "Pan is left and right. Positive pan is camera right. Set invert if the live value moves the wrong way.",
  axis_tilt: "Tilt is up and down. Positive tilt is camera up. Set invert if the live value moves the wrong way.",
  axis_zoom: "Zoom is the twist axis on the side panel. Positive zoom is tele. Set invert if the live value moves the wrong way.",
  axis_coarse: "Evdev axis used for normal speed. Type a decimal code or a name such as ABS_X. Empty disables the coarse axis. On the Farm Sim side panel, pick the mapped control name. A code must not be reused by another axis.",
  axis_fine: "Evdev axis used for fine motion. Fine speed is the fine-speed multiplier times coarse. Empty disables the fine axis. Fine code must differ from the coarse code on the same axis.",
  axis_invert: "Flips the sign of this axis before deadzone and expo. Use it when deflecting the stick moves the camera the wrong way.",
  axis_center: "Raw evdev value that means stopped. Empty uses the midpoint of the kernel min and max. Set center from raw on the Joystick tab writes the resting value here and leaves the rest of the file in place.",
  axis_deadzone: "Fraction of half the reported range, from 0 up to but not including 1. Applied after the value is shifted so center reads as 0. A resting stick inside the deadzone is stopped. Default 0.08, or 0.10 for zoom.",
  axis_expo: "Curve after the deadzone is scaled out. 0 is linear. 1 is a cubic curve that keeps small deflections slower. Range 0 to 1. Default 0.3, or 0.2 for zoom.",
  section_serial: "USB serial adapters used by Pelco-D, Pelco-P, and VISCA serial cameras. Baud is set once per port. Cameras that share a port use that rate. An unplugged port stays in this list, marked unavailable, and can still be edited. Two protocols cannot share one port.",
  serial_port: "Device path of the USB serial adapter. Prefer a /dev/serial/by-id path when you have one. The dropdown lists adapters plugged into this Pi.",
  serial_baud: "Bits per second for this port. Pelco-D default is 2400. Pelco-P default is 4800. VISCA serial default is 9600. Match the camera. Must be a positive integer.",
  section_cameras: "Cameras this station can select. Put the same list on every Pi. Only the serial owner opens the adapter and sends VISCA-over-IP. A command goes to the camera selected on that station.",
  default_camera: "Camera selected when the service starts. Empty uses the first camera id in the list.",
  camera_id: "Name of this camera, 1 to 32 letters, digits, dot, underscore, or hyphen. Button bindings and default camera use this id. Each id must be unique.",
  camera_manufacturer: "Camera maker. Generic keeps the VISCA commands this controller already sent. Hollyland uses the Astra P1 command list. Pelco-D and Pelco-P frames stay the same. A camera with manufacturer and model unset is treated as Generic.",
  camera_model: "Camera model for the chosen manufacturer. Generic uses the existing VISCA list. Hollyland Astra P1 uses the Hollyland VISCA spreadsheet, including one-click focus, menu confirm and return, and tracking on and off.",
  camera_protocol: "pelco_d, pelco_p, visca_serial, or visca_ip. Serial protocols use address plus a serial port. visca_ip uses host and UDP port. Changing protocol rebuilds the fields that protocol needs.",
  camera_address: "Camera address on the serial bus. Pelco-D is 1 to 255. Pelco-P is 1 to 32; the wire byte is this number minus 1. VISCA serial is 1 to 7.",
  camera_host: "IPv4 address or hostname of a VISCA-over-IP camera. The Hollyland Astra P1 uses this protocol. 192.0.2.40 is a documentation address, not a camera on your LAN.",
  camera_serial_port: "Serial port this camera uses. Baud comes from the Serial ports section. Two addresses of one protocol can share a port. Two protocols cannot.",
  camera_udp_port: "UDP port of a VISCA-over-IP camera. Sony VISCA-over-IP uses 52381. Range 1 to 65535.",
  camera_pan_speed: "Top pan speed sent to the camera. Pelco-D and Pelco-P default 63, range 1 to 64. VISCA default 24, range 1 to 127. Empty keeps the protocol default.",
  camera_tilt_speed: "Top tilt speed sent to the camera. Pelco-D and Pelco-P default 63, range 1 to 63. VISCA default 20, range 1 to 127. Empty keeps the protocol default.",
  camera_zoom_speed: "Top zoom speed sent to the camera. Pelco-D and Pelco-P default 3, range 0 to 3. VISCA default 7, range 0 to 7. Empty keeps the protocol default.",
  camera_focus_speed: "Pelco-D and Pelco-P focus speed, 0 to 3. Default 2. Hidden for VISCA, which has no separate focus-speed field here.",
  section_station: "Several Pis can share the cameras. Each reads its own joystick. One Pi has the USB RS-485 adapter. The others send camera commands to that owner over UDP. Leave multi-station off for a single Pi that owns the adapter and does not listen for other stations.",
  station_enabled: "Turn on when more than one Pi shares the cameras. Off omits the station block: this Pi owns the adapter and does not listen for other stations.",
  station_id: "This Pi's name, 1 to 32 letters, digits, dot, underscore, or hyphen. Copy the same file to every Pi and change only this id.",
  station_owner: "Id of the Pi that has the USB RS-485 adapter. That Pi is the only process that writes serial frames or VISCA-over-IP.",
  station_host: "Address the other Pis use to reach the serial owner. On the owner's own file, use the address the others can route to, so the file can be copied and only id changes.",
  station_port: "UDP port the serial owner binds. Default 47000. Range 1 to 65535. Keep this port on the LAN.",
  station_listen: "Address the owner binds. Default 0.0.0.0. Other Pis bind an ephemeral port on this host for replies.",
  station_hold: "How long a station keeps a camera after its last active packet, in seconds. Default 0.4. Range 0.05 to 30. The hold keeps a resting stick from cancelling the station that is still moving.",
  station_secret: "Shared secret on every station UDP packet. Every Pi in a multi-station setup must use the same value. Leave blank to keep the current secret. The form and config reads do not show the current secret.",
  section_web: "LAN debug page. A blank or omitted password leaves the page open. A configured password is required for every web function. Do not forward this port off the local network. Bind changes are saved immediately and take effect after a restart, because the HTTP server is already bound.",
  web_enabled: "Turns the debug page on or off. Default on. A change is saved now and applies after the service restarts.",
  web_host: "Address the debug page binds. Default 0.0.0.0, which listens on every LAN address. A change needs a restart.",
  web_port: "TCP port of the debug page. Default 8080. Range 1 to 65535. A change needs a restart. Do not forward this port to the internet.",
  web_serial_limit: "How many latest serial commands the Serial tab keeps. Allowed values are 10, 25, 50, or 100. Default 50. Saving applies without a restart.",
  web_password: "Password for every web UI function. Leave blank to keep the current password. The form and config reads do not show the current password. If no password is configured, the web UI stays open and the page recommends setting one.",
  section_companion: "Bitfocus Companion HTTP remote control. A button can press a Companion location. Companion calls run on a side thread so a slow reply does not stall pan and tilt. Companion HTTP stays on the Pi whose button was pressed. Turn on the HTTP API in Companion.",
  companion_timeout: "Seconds to wait for a Companion HTTP reply. Must be a positive number. Default 2.",
  section_connections: "Named Companion servers this Pi can call. An action picks one of these names. The HTTP remote control API has no key of its own.",
  companion_connection_name: "Name of this Companion connection. Actions refer to this name. The name is set when the connection is added.",
  companion_host: "Hostname or address of the Companion server. Default for a new connection is 127.0.0.1.",
  companion_port: "TCP port of the Companion HTTP API. Default 8000. Range 1 to 65535.",
  companion_scheme: "http or https. Use https only when a reverse proxy in front of Companion expects it.",
  companion_authorization: "Optional Authorization header, used only for a reverse proxy. Leave empty for Companion itself. Do not put a password in the file unless that proxy requires this header.",
  companion_new_connection: "Name for a new Companion connection. Add connection creates it with host 127.0.0.1, port 8000, and scheme http.",
  section_actions: "Named Companion button presses. A binding with kind companion runs one of these actions. Page is 1-based. Row and column are 0-based.",
  companion_action_name: "Name of this Companion action. Button bindings use companion plus this name. The name is set when the action is added.",
  companion_action_connection: "Which Companion connection this action calls. The name must match a connection above.",
  companion_page: "Companion page number. Pages are 1-based, so the first page is 1.",
  companion_row: "Companion row on that page. Rows are 0-based, so the first row is 0.",
  companion_column: "Companion column on that page. Columns are 0-based, so the first column is 0.",
  companion_endpoint: "HTTP location endpoint: press, down, up, rotate-left, or rotate-right. A Companion hold binding sends down and then up. Other edges send this endpoint.",
  companion_new_action: "Name for a new Companion action. Add action uses the first connection, page 1, row 0, column 0, and endpoint press.",
  section_macros: "A macro is a named sequence of camera actions. One button can run the whole sequence, such as camera 1 to preset 7, camera 2 to preset 3, and camera 3 to preset 1. Each step names a camera. Existing single-action bindings stay as they are.",
  macro_name: "Name of this macro, 1 to 32 letters, digits, dot, underscore, or hyphen. A button binding uses macro plus this name. Each name must be unique.",
  macro_delete: "Removes this macro from the form. A button that still names it will fail validation until you change that binding.",
  macro_step_camera: "Camera this step sends to. Serial cameras (Pelco-D, Pelco-P, VISCA serial) and VISCA-over-IP cameras both work. The selected camera does not change unless the step is select_camera.",
  macro_step_action: "Existing PTZ action for this step. Preset recall, store, and clear need preset. Lens actions need pulse ms. Pan, tilt, and zoom steps need step. preset_save cannot run inside a macro.",
  macro_step_preset: "Preset number for recall, store, or clear on this step's camera. Pelco-D and Pelco-P use 1 to 255. Generic VISCA uses 0 to 127. Astra P1 uses 0 to 254.",
  macro_step_pulse: "Length of a one-shot drive on this step's camera, in milliseconds. Lens actions require it. Pan, tilt, and zoom steps use 100 when omitted.",
  macro_step_step: "Drive amount for a pan, tilt, or zoom step on this camera. Greater than 0 and at most 1.",
  macro_step_delete: "Removes this step from the macro. A macro must keep at least one step.",
  macro_add_step: "Adds another camera action to this macro. Steps run in this list order.",
  macro_add: "Adds a named macro with one preset-recall step on the first camera.",
  section_buttons: "Each binding maps one joystick button code to a camera action, a Companion action, or a macro. Two bindings cannot use the same code. A null code is a template and is ignored until you set a code. Drag a binding to change this list. The order is only for reading the form. Button behavior follows each code.",
  button_drag: "Drag this handle to move the binding up or down. The order is only for reading the form.",
  button_delete: "Removes this binding from the form. Save config writes the shorter list.",
  button_name: "Label shown on the Joystick tab. It does not change what the button does.",
  button_code: "Evdev button code. Type a decimal code or a name from dump-devices. Empty leaves a template that is skipped. On the Farm Sim side panel, pick the mapped control name. A code that is not in that map stays a plain value and is changed in advanced YAML.",
  button_edge: "When the binding fires. press or down fires on key down. up fires on release. hold fires on down and up. Kernel auto-repeat is ignored. Lens drive needs hold, or press with pulse ms. Step, preset, and select camera cannot use hold.",
  button_kind: "ptz runs a local camera action. companion presses a Companion action defined above. macro runs a named sequence of camera actions.",
  button_ptz: "Camera action for this button. select_camera needs camera. Preset recall, store, and clear need preset. Lens actions need hold or pulse ms. Pan, tilt, and zoom steps need step. preset_save is a modifier: while held, a preset_recall press stores that preset. tracking_on, tracking_off, menu_confirm, and menu_return are sent only when the selected camera's command list includes them.",
  button_companion: "Companion action this button runs. The name must match an action in the Companion section.",
  button_macro: "Macro this button runs. The name must match a macro in the Macros section. The binding is a one-shot: press, down, or up.",
  button_camera: "Camera id this station selects. select_camera changes which camera this station sends to. It does not take the other station's camera by itself.",
  button_preset: "Preset number for recall, store, or clear. Pelco-D and Pelco-P use 1 to 255. Generic VISCA uses 0 to 127. Astra P1 uses 0 to 254. Set it to what the camera expects.",
  button_pulse: "Length of a one-shot drive, in milliseconds. For lens actions with edge press, the stop is sent when the pulse ends. For pan, tilt, and zoom steps, omitted means 100. Hold bindings must not set pulse ms.",
  button_step: "Drive amount for pan_up, pan_down, tilt_up, tilt_down, zoom_up, or zoom_down. Greater than 0 and at most 1. One press drives that axis at this step, then stops. Pan up is right, tilt up is up, zoom up is tele."
};
let openHelpTip = null;
let helpPinned = false;
function helpBubble() {
  return document.getElementById("help-bubble");
}
function fillHelpTip(button) {
  const key = button.dataset.help;
  const text = HELP[key];
  if (!text) return;
  button.dataset.helpText = text;
  if (!button.getAttribute("aria-label")) {
    button.setAttribute("aria-label", "Help");
  }
  button.setAttribute("aria-expanded", "false");
}
function helpButton(key, label) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "help-tip";
  button.dataset.help = key;
  button.textContent = "?";
  button.setAttribute("aria-label", "Help: " + label);
  fillHelpTip(button);
  return button;
}
function placeHelpBubble(button) {
  const bubble = helpBubble();
  if (!bubble || !button) return;
  const pad = 8;
  const rect = button.getBoundingClientRect();
  bubble.hidden = false;
  const width = bubble.offsetWidth;
  const height = bubble.offsetHeight;
  let left = rect.left;
  let top = rect.bottom + 6;
  if (left + width > window.innerWidth - pad) left = window.innerWidth - pad - width;
  if (left < pad) left = pad;
  if (top + height > window.innerHeight - pad) top = rect.top - height - 6;
  if (top < pad) top = pad;
  bubble.style.left = left + "px";
  bubble.style.top = top + "px";
}
function hideHelp() {
  const bubble = helpBubble();
  if (openHelpTip) openHelpTip.setAttribute("aria-expanded", "false");
  openHelpTip = null;
  helpPinned = false;
  if (bubble) {
    bubble.hidden = true;
    bubble.textContent = "";
  }
}
function showHelp(button, pin) {
  const bubble = helpBubble();
  const text = button && (button.dataset.helpText || HELP[button.dataset.help]);
  if (!bubble || !text) return;
  if (openHelpTip && openHelpTip !== button) {
    openHelpTip.setAttribute("aria-expanded", "false");
  }
  openHelpTip = button;
  helpPinned = !!pin;
  button.setAttribute("aria-expanded", "true");
  bubble.textContent = text;
  bubble.hidden = false;
  placeHelpBubble(button);
}
function field(label, input, helpKey) {
  const wrap = document.createElement("label");
  const head = document.createElement("span");
  head.className = "field-head";
  const name = document.createElement("span");
  name.className = "field-name";
  name.textContent = label;
  head.append(name);
  if (helpKey) head.append(helpButton(helpKey, label));
  wrap.append(head, input);
  return wrap;
}
function setLegend(box, title, helpKey) {
  const legend = document.createElement("legend");
  legend.className = "section-legend";
  const name = document.createElement("span");
  name.textContent = title;
  legend.append(name);
  if (helpKey) legend.append(helpButton(helpKey, title));
  box.append(legend);
}
function cardTitle(text, helpKey) {
  const title = document.createElement("div");
  title.className = "card-title";
  const name = document.createElement("span");
  name.textContent = text;
  title.append(name);
  if (helpKey) title.append(helpButton(helpKey, text));
  return title;
}
function heading(tag, text, helpKey) {
  const node = document.createElement(tag);
  node.className = "section-heading";
  const name = document.createElement("span");
  name.textContent = text;
  node.append(name);
  if (helpKey) node.append(helpButton(helpKey, text));
  return node;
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
function labeledSelect(choices, value) {
  const select = document.createElement("select");
  for (const choice of choices) {
    const item = document.createElement("option");
    item.value = choice.id;
    item.textContent = choice.label;
    select.append(item);
  }
  if (value != null) select.value = String(value);
  return select;
}
function manufacturerChoices() {
  return META.camera_manufacturers || [
    {id: "generic", label: "Generic", models: [{id: "generic", label: "Generic"}]}
  ];
}
function modelsForManufacturer(manufacturer) {
  const found = manufacturerChoices().find(item => item.id === manufacturer);
  return (found && found.models) || [{id: "generic", label: "Generic"}];
}
function cameraIdentity(camera) {
  const manufacturer = camera.manufacturer || "generic";
  const models = modelsForManufacturer(manufacturer);
  const model = camera.model || (models[0] && models[0].id) || "generic";
  return {manufacturer, model};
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
  hideHelp();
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
function appendCodeField(parent, label, control, helpKey) {
  const wrap = field(label, control, helpKey);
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
  if (/^-?\d+$/.test(trimmed)) return Number(trimmed);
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
function macroIds() {
  return (config && config.macros ? config.macros : []).map(macro => macro.name).filter(Boolean);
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
  const presence = document.getElementById("joystick-presence");
  if (presence) {
    if (state.joystick && state.joystick.present) {
      const name = state.joystick.name ? ": " + state.joystick.name : "";
      presence.textContent = "Joystick connected" + name + ".";
    } else {
      presence.textContent = "Joystick not connected.";
    }
  }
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
let liveSocket = null;
let liveStarted = false;
function applyLive(payload) {
  if (!payload) return;
  if (payload.state) {
    state = payload.state;
    render();
  }
  if (payload.serial) renderSerial(payload.serial);
}
function openLiveSocket() {
  if (liveSocket && liveSocket.readyState !== WebSocket.CLOSED) return;
  const scheme = location.protocol === "https:" ? "wss://" : "ws://";
  const socket = new WebSocket(scheme + location.host + "/ws");
  liveSocket = socket;
  socket.addEventListener("message", (event) => {
    try {
      applyLive(JSON.parse(event.data));
    } catch (err) {
      setMsg("State unavailable");
    }
  });
  socket.addEventListener("close", () => {
    if (liveSocket === socket) liveSocket = null;
    if (liveStarted) window.setTimeout(openLiveSocket, 1000);
  });
  socket.addEventListener("error", () => {
    setMsg("State unavailable");
    document.getElementById("serial-role").textContent = "Serial log unavailable";
  });
}
function startLive() {
  if (liveStarted) return;
  liveStarted = true;
  openLiveSocket();
}
function axisFields(name, axis) {
  const box = document.createElement("fieldset");
  box.dataset.axis = name;
  const axisHelp = {pan: "axis_pan", tilt: "axis_tilt", zoom: "axis_zoom"};
  setLegend(box, name, axisHelp[name]);
  const code = codeControl(axis.code, "code", "axis");
  const fineCode = codeControl(axis.fine_code, "fine_code", "axis");
  const invert = checkbox(axis.invert);
  invert.dataset.field = "invert";
  const center = numberInput(axis.center, {dataset: {field: "center"}});
  const deadzone = numberInput(axis.deadzone, {dataset: {field: "deadzone"}, step: "0.01"});
  const expo = numberInput(axis.expo, {dataset: {field: "expo"}, step: "0.01"});
  appendCodeField(box, "coarse code", code, "axis_coarse");
  appendCodeField(box, "fine code", fineCode, "axis_fine");
  box.append(
    field("invert", invert, "axis_invert"),
    field("center", center, "axis_center"),
    field("deadzone", deadzone, "axis_deadzone"),
    field("expo", expo, "axis_expo")
  );
  return box;
}
function cameraCard(camera, index) {
  const card = document.createElement("div");
  card.className = "card";
  card.dataset.camera = String(index);
  const protocol = selectInput(["pelco_d", "pelco_p", "visca_serial", "visca_ip"], camera.protocol);
  protocol.dataset.field = "protocol";
  const identity = cameraIdentity(camera);
  const manufacturer = labeledSelect(manufacturerChoices(), identity.manufacturer);
  manufacturer.dataset.field = "manufacturer";
  const model = labeledSelect(modelsForManufacturer(identity.manufacturer), identity.model);
  model.dataset.field = "model";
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
    field("id", id, "camera_id"),
    field("manufacturer", manufacturer, "camera_manufacturer"),
    field("model", model, "camera_model"),
    field("protocol", protocol, "camera_protocol"),
    field("address", address, "camera_address"),
    field("host", host, "camera_host"),
    field(serial ? "serial port" : "UDP port", port, serial ? "camera_serial_port" : "camera_udp_port"),
    field("pan speed max", pan, "camera_pan_speed"),
    field("tilt speed max", tilt, "camera_tilt_speed"),
    field("zoom speed max", zoom, "camera_zoom_speed"),
    field("focus speed", focus, "camera_focus_speed")
  );
  address.parentElement.classList.toggle("hidden", !serial);
  host.parentElement.classList.toggle("hidden", serial);
  focus.parentElement.classList.toggle("hidden", !pelco);
  manufacturer.addEventListener("change", () => {
    const next = collectForm();
    next.cameras[index].manufacturer = manufacturer.value;
    const models = modelsForManufacturer(manufacturer.value);
    next.cameras[index].model = (models[0] && models[0].id) || "generic";
    config = next;
    renderForm();
  });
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
    cardTitle(name, "companion_connection_name"),
    field("host", host, "companion_host"),
    field("port", port, "companion_port"),
    field("scheme", scheme, "companion_scheme"),
    field("authorization", authorization, "companion_authorization")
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
    cardTitle(name, "companion_action_name"),
    field("connection", connection, "companion_action_connection"),
    field("page", page, "companion_page"),
    field("row", row, "companion_row"),
    field("column", column, "companion_column"),
    field("endpoint", endpoint, "companion_endpoint")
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
function moveDragGhost(clientX, clientY) {
  if (!dragGhost) return;
  dragGhost.style.left = (clientX - dragOffsetX) + "px";
  dragGhost.style.top = (clientY - dragOffsetY) + "px";
}
function autoScrollDuringDrag(clientY) {
  const margin = 56;
  if (clientY < margin) window.scrollBy(0, -18);
  else if (clientY > window.innerHeight - margin) window.scrollBy(0, 18);
}
function placeDraggedBinding(over, clientY) {
  if (!draggedBinding || !over || over === draggedBinding) return;
  const rect = over.getBoundingClientRect();
  const before = clientY < rect.top + rect.height / 2;
  over.parentElement.insertBefore(draggedBinding, before ? over : over.nextSibling);
  reindexButtonCards();
}
function visibleBindingCards() {
  return buttonCards().filter((card) => card !== draggedBinding);
}
function moveBindingPlaceholder(clientY) {
  if (!dragPlaceholder || !draggedBinding) return;
  const box = draggedBinding.closest("fieldset");
  if (!box) return;
  const cards = visibleBindingCards();
  for (const card of cards) {
    const rect = card.getBoundingClientRect();
    if (clientY < rect.top + rect.height / 2) {
      box.insertBefore(dragPlaceholder, card);
      return;
    }
  }
  const addButtonEl = box.querySelector("[data-add-binding]");
  box.insertBefore(dragPlaceholder, addButtonEl || null);
}
function bindingDropTarget(clientX, clientY) {
  const cards = visibleBindingCards();
  for (const card of cards) {
    const rect = card.getBoundingClientRect();
    if (clientY < rect.top + rect.height / 2) return card;
  }
  return cards.length ? cards[cards.length - 1] : null;
}
function markBindingDropTarget(target) {
  for (const card of buttonCards()) {
    card.classList.toggle("drag-over", card === target && card !== draggedBinding);
  }
}
function stopBindingDragListeners(onMove, onUp) {
  window.removeEventListener("pointermove", onMove);
  window.removeEventListener("pointerup", onUp);
  window.removeEventListener("pointercancel", onUp);
}
function cleanupBindingDrag() {
  if (dragGhost) dragGhost.remove();
  if (dragPlaceholder) dragPlaceholder.remove();
  if (draggedBinding) {
    draggedBinding.classList.remove("dragging");
    draggedBinding.hidden = false;
  }
  document.body.classList.remove("binding-dragging");
  clearBindingDragMarks();
  dragGhost = null;
  dragPlaceholder = null;
  draggedBinding = null;
  dragPointerId = null;
  reindexButtonCards();
}
function finishBindingDrag() {
  if (draggedBinding && dragPlaceholder && dragPlaceholder.parentElement) {
    dragPlaceholder.parentElement.insertBefore(draggedBinding, dragPlaceholder);
  }
  cleanupBindingDrag();
}
function wireBindingDrag(card, handle) {
  handle.addEventListener("pointerdown", (event) => {
    if (event.button !== 0 || draggedBinding) return;
    event.preventDefault();
    draggedBinding = card;
    dragPointerId = event.pointerId;
    const rect = card.getBoundingClientRect();
    dragOffsetX = event.clientX - rect.left;
    dragOffsetY = event.clientY - rect.top;
    dragPlaceholder = document.createElement("div");
    dragPlaceholder.className = "binding-placeholder";
    dragPlaceholder.style.height = Math.max(rect.height, 48) + "px";
    card.parentElement.insertBefore(dragPlaceholder, card);
    dragGhost = card.cloneNode(true);
    dragGhost.classList.add("binding-ghost");
    dragGhost.classList.remove("dragging");
    dragGhost.removeAttribute("data-button");
    dragGhost.style.width = rect.width + "px";
    document.body.append(dragGhost);
    moveDragGhost(event.clientX, event.clientY);
    card.classList.add("dragging");
    card.hidden = true;
    document.body.classList.add("binding-dragging");
    const onMove = (moveEvent) => {
      if (dragPointerId != null && moveEvent.pointerId !== dragPointerId) return;
      moveDragGhost(moveEvent.clientX, moveEvent.clientY);
      autoScrollDuringDrag(moveEvent.clientY);
      moveBindingPlaceholder(moveEvent.clientY);
      markBindingDropTarget(bindingDropTarget(moveEvent.clientX, moveEvent.clientY));
    };
    const onUp = (upEvent) => {
      if (dragPointerId != null && upEvent.pointerId !== dragPointerId) return;
      stopBindingDragListeners(onMove, onUp);
      moveBindingPlaceholder(upEvent.clientY);
      finishBindingDrag();
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
  });
}
function buttonCard(binding, index) {
  const card = document.createElement("div");
  card.className = "card binding-card";
  card.dataset.button = String(index);
  const parts = String(binding.action || "ptz:home").split(":");
  const kind = parts[0] === "companion" || parts[0] === "macro" ? parts[0] : "ptz";
  const target = parts[1] || "home";
  const name = textInput(binding.name, {dataset: {field: "name"}});
  const code = codeControl(binding.code, "code", "button");
  const edge = selectInput(["press", "down", "up", "hold"], binding.edge || "press");
  edge.dataset.field = "edge";
  const kindSelect = selectInput(["ptz", "companion", "macro"], kind);
  kindSelect.dataset.field = "kind";
  const ptzTarget = selectInput(META.ptz_actions, kind === "ptz" ? target : "home");
  ptzTarget.dataset.field = "ptz_target";
  const companionTarget = selectInput(
    companionActionIds().length ? companionActionIds() : [""],
    kind === "companion" ? target : (companionActionIds()[0] || "")
  );
  companionTarget.dataset.field = "companion_target";
  const macroChoices = macroIds().slice();
  if (kind === "macro" && target && !macroChoices.includes(target)) macroChoices.push(target);
  const macroTarget = selectInput(macroChoices.length ? macroChoices : [""], kind === "macro" ? target : (macroChoices[0] || ""));
  macroTarget.dataset.field = "macro_target";
  const camera = selectInput(cameraIds().length ? cameraIds() : [""], binding.camera || "");
  camera.dataset.field = "camera";
  const preset = numberInput(binding.preset, {dataset: {field: "preset"}});
  const pulse = numberInput(binding.pulse_ms, {dataset: {field: "pulse_ms"}});
  const step = numberInput(binding.step, {dataset: {field: "step"}});
  const codeField = field("code", code, "button_code");
  if (code.tagName === "INPUT") codeField.append(attachControlLabel(code));
  const toolbar = document.createElement("div");
  toolbar.className = "binding-toolbar";
  const handle = document.createElement("button");
  handle.type = "button";
  handle.className = "drag-handle";
  handle.title = "Drag to reorder this binding";
  handle.setAttribute("aria-label", "Drag to reorder this binding");
  const grip = document.createElement("span");
  grip.className = "grip";
  grip.setAttribute("aria-hidden", "true");
  for (let i = 0; i < 6; i += 1) grip.append(document.createElement("span"));
  handle.append(grip);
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
  toolbar.append(handle, helpButton("button_drag", "Drag"), remove, helpButton("button_delete", "Delete"));
  wireBindingDrag(card, handle);
  card.append(
    toolbar,
    field("name", name, "button_name"),
    codeField,
    field("edge", edge, "button_edge"),
    field("kind", kindSelect, "button_kind"),
    field("PTZ action", ptzTarget, "button_ptz"),
    field("Companion action", companionTarget, "button_companion"),
    field("macro", macroTarget, "button_macro"),
    field("camera", camera, "button_camera"),
    field("preset", preset, "button_preset"),
    field("pulse ms", pulse, "button_pulse"),
    field("step", step, "button_step")
  );
  function sync() {
    const isCompanion = kindSelect.value === "companion";
    const isMacro = kindSelect.value === "macro";
    const action = ptzTarget.value;
    const lens = META.lens_actions.includes(action);
    const stepped = META.step_actions.includes(action);
    ptzTarget.parentElement.classList.toggle("hidden", isCompanion || isMacro);
    companionTarget.parentElement.classList.toggle("hidden", !isCompanion);
    macroTarget.parentElement.classList.toggle("hidden", !isMacro);
    camera.parentElement.classList.toggle("hidden", isCompanion || isMacro || action !== "select_camera");
    preset.parentElement.classList.toggle(
      "hidden",
      isCompanion || isMacro || !META.preset_actions.includes(action)
    );
    pulse.parentElement.classList.toggle("hidden", isCompanion || isMacro || !(lens || stepped));
    step.parentElement.classList.toggle("hidden", isCompanion || isMacro || !stepped);
  }
  kindSelect.addEventListener("change", sync);
  ptzTarget.addEventListener("change", sync);
  sync();
  return card;
}
function macroStepActions() {
  return (META.ptz_actions || []).filter((name) => name !== "preset_save");
}
function macroStepCard(step, macroIndex, stepIndex) {
  const card = document.createElement("div");
  card.className = "card macro-step";
  card.dataset.macroStep = String(stepIndex);
  const cameras = cameraIds();
  const cameraChoices = cameras.slice();
  if (step.camera && !cameraChoices.includes(step.camera)) cameraChoices.push(step.camera);
  const camera = selectInput(cameraChoices.length ? cameraChoices : [""], step.camera || cameraChoices[0] || "");
  camera.dataset.field = "camera";
  const parts = String(step.action || "ptz:preset_recall").split(":");
  const actionName = parts[1] || "preset_recall";
  const actions = macroStepActions();
  const action = selectInput(actions.length ? actions : ["preset_recall"], actions.includes(actionName) ? actionName : "preset_recall");
  action.dataset.field = "action";
  const preset = numberInput(step.preset, {dataset: {field: "preset"}});
  const pulse = numberInput(step.pulse_ms, {dataset: {field: "pulse_ms"}});
  const stepAmount = numberInput(step.step, {dataset: {field: "step"}});
  const remove = document.createElement("button");
  remove.type = "button";
  remove.textContent = "Delete step";
  remove.setAttribute("aria-label", "Delete this macro step");
  remove.addEventListener("click", () => {
    const next = collectForm();
    const macro = next.macros[macroIndex];
    if (!macro) return;
    macro.steps.splice(stepIndex, 1);
    config = next;
    renderForm();
  });
  card.append(
    field("camera", camera, "macro_step_camera"),
    field("PTZ action", action, "macro_step_action"),
    field("preset", preset, "macro_step_preset"),
    field("pulse ms", pulse, "macro_step_pulse"),
    field("step", stepAmount, "macro_step_step"),
    remove,
    helpButton("macro_step_delete", "Delete step")
  );
  function sync() {
    const name = action.value;
    const lens = META.lens_actions.includes(name);
    const stepped = META.step_actions.includes(name);
    preset.parentElement.classList.toggle("hidden", !META.preset_actions.includes(name));
    pulse.parentElement.classList.toggle("hidden", !(lens || stepped));
    stepAmount.parentElement.classList.toggle("hidden", !stepped);
  }
  action.addEventListener("change", sync);
  sync();
  return card;
}
function macroCard(macro, index) {
  const card = document.createElement("div");
  card.className = "card macro-card";
  card.dataset.macro = String(index);
  const name = textInput(macro.name, {dataset: {field: "name"}});
  const remove = document.createElement("button");
  remove.type = "button";
  remove.textContent = "Delete macro";
  remove.setAttribute("aria-label", "Delete this macro");
  remove.addEventListener("click", () => {
    const next = collectForm();
    next.macros.splice(index, 1);
    config = next;
    renderForm();
  });
  card.append(
    field("name", name, "macro_name"),
    remove,
    helpButton("macro_delete", "Delete macro")
  );
  (macro.steps || []).forEach((step, stepIndex) => {
    card.append(macroStepCard(step || {}, index, stepIndex));
  });
  const addStep = document.createElement("button");
  addStep.type = "button";
  addStep.textContent = "Add step";
  addStep.addEventListener("click", () => {
    const next = collectForm();
    const current = next.macros[index];
    if (!current) return;
    const first = (next.cameras[0] && next.cameras[0].id) || "";
    current.steps = current.steps || [];
    current.steps.push({camera: first, action: "ptz:preset_recall", preset: 1});
    config = next;
    renderForm();
  });
  card.append(addStep, helpButton("macro_add_step", "Add step"));
  return card;
}
function renderForm() {
  if (!config) return;
  hideHelp();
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
  setLegend(joy, "Joystick", "section_joystick");
  const nameContains = textInput(joystick.name_contains, {id: "joy-name"});
  const path = joystickSelect(joystick.path);
  const repeat = numberInput(joystick.repeat_hz, {id: "joy-repeat"});
  const fineSpeed = numberInput(
    joystick.fine_speed == null ? 0.5 : joystick.fine_speed,
    {id: "joy-fine-speed", step: "0.01"}
  );
  const joyNote = document.createElement("p");
  joyNote.className = "note";
  joyNote.textContent = "The joystick list shows devices currently plugged into this Pi, "
    + "with the device name. An unplugged configured joystick stays in this list, "
    + "marked unavailable, and is not removed from the config.";
  joy.append(
    joyNote,
    field("name contains", nameContains, "joy_name"),
    field("joystick", path, "joy_path"),
    field("repeat Hz", repeat, "joy_repeat"),
    field("fine speed", fineSpeed, "joy_fine_speed")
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
  axisNote.className = "note axis-note";
  axisNote.append(
    "Each of pan, tilt, and zoom has a coarse code and a fine code. "
      + "Fine speed is the fine-speed multiplier times coarse. The right stick button has no code of its own; "
      + "it only toggles the stick between ABS_X/ABS_Y/ABS_Z (blue) and "
      + "ABS_RX/ABS_RY/ABS_RZ (red). Either set can be coarse or fine. ",
    helpButton("section_axes", "Axes")
  );
  joy.append(axisNote);
  for (const name of ["pan", "tilt", "zoom"]) {
    joy.append(axisFields(name, joystick[name] || {}));
  }
  form.append(joy);

  const serialBox = document.createElement("fieldset");
  setLegend(serialBox, "Serial ports", "section_serial");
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
    card.append(field("port", port, "serial_port"), field("baud", baud, "serial_baud"));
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
  setLegend(cameras, "Cameras and outputs", "section_cameras");
  const defaultCamera = selectInput(
    [""].concat(cameraIds()),
    config.default_camera || ""
  );
  defaultCamera.id = "default-camera";
  cameras.append(field("default camera", defaultCamera, "default_camera"));
  (config.cameras || []).forEach((camera, index) => cameras.append(cameraCard(camera, index)));
  const addCamera = document.createElement("button");
  addCamera.type = "button";
  addCamera.textContent = "Add camera";
  addCamera.addEventListener("click", () => {
    const next = collectForm();
    next.cameras.push({
      id: "cam" + (next.cameras.length + 1),
      manufacturer: "generic",
      model: "generic",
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
  setLegend(stationBox, "Station and serial owner", "section_station");
  const stationOn = checkbox(!!station);
  stationOn.id = "station-enabled";
  stationBox.append(field("multi-station", stationOn, "station_enabled"));
  const stationFields = document.createElement("div");
  stationFields.id = "station-fields";
  const sid = textInput(station && station.id, {id: "station-id"});
  const owner = textInput(station && station.serial_owner, {id: "station-owner"});
  const host = textInput(station && station.serial_host, {id: "station-host"});
  const sport = numberInput(station && station.serial_port, {id: "station-port"});
  const listen = textInput(station && station.listen_host, {id: "station-listen"});
  const hold = numberInput(station && station.hold_seconds, {id: "station-hold"});
  const stationSecret = textInput("", {id: "station-secret"});
  stationSecret.type = "password";
  stationSecret.autocomplete = "new-password";
  stationSecret.placeholder = "leave blank to keep current secret";
  stationFields.append(
    field("this Pi id", sid, "station_id"),
    field("serial owner", owner, "station_owner"),
    field("serial host", host, "station_host"),
    field("serial UDP port", sport, "station_port"),
    field("listen host", listen, "station_listen"),
    field("hold seconds", hold, "station_hold"),
    field("station secret", stationSecret, "station_secret")
  );
  stationFields.classList.toggle("hidden", !station);
  stationOn.addEventListener("change", () => {
    stationFields.classList.toggle("hidden", !stationOn.checked);
  });
  stationBox.append(stationFields);
  form.append(stationBox);

  const webBox = document.createElement("fieldset");
  setLegend(webBox, "Web", "section_web");
  const webOn = checkbox(web.enabled !== false);
  webOn.id = "web-enabled";
  const webHost = textInput(web.host || "0.0.0.0", {id: "web-host"});
  const webPort = numberInput(web.port == null ? 8080 : web.port, {id: "web-port"});
  const serialLimit = document.createElement("select");
  serialLimit.id = "web-serial-limit";
  fillSerialLimitSelect(serialLimit, web.serial_limit);
  const webPassword = textInput("", {id: "web-password"});
  webPassword.type = "password";
  webPassword.autocomplete = "new-password";
  webPassword.placeholder = "leave blank to keep current password";
  webBox.append(
    field("enabled", webOn, "web_enabled"),
    field("host", webHost, "web_host"),
    field("port", webPort, "web_port"),
    field("serial commands shown", serialLimit, "web_serial_limit"),
    field("password", webPassword, "web_password")
  );
  form.append(webBox);

  const companionBox = document.createElement("fieldset");
  setLegend(companionBox, "Companion", "section_companion");
  const timeout = numberInput(
    companion.timeout_seconds == null ? 2 : companion.timeout_seconds,
    {id: "companion-timeout"}
  );
  companionBox.append(field("timeout seconds", timeout, "companion_timeout"));
  companionBox.append(heading("h3", "Connections", "section_connections"));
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
  companionBox.append(field("new connection", newConn, "companion_new_connection"), addConn);
  companionBox.append(heading("h3", "Actions", "section_actions"));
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
  companionBox.append(field("new action", newAction, "companion_new_action"), addAction);
  form.append(companionBox);

  const macrosBox = document.createElement("fieldset");
  setLegend(macrosBox, "Macros", "section_macros");
  const macrosNote = document.createElement("p");
  macrosNote.className = "note";
  macrosNote.textContent = "Each macro is a named sequence of camera actions. "
    + "A button with kind macro runs every step, each on the camera named in that step.";
  macrosBox.append(macrosNote);
  (config.macros || []).forEach((macro, index) => {
    macrosBox.append(macroCard(macro || {}, index));
  });
  const addMacro = document.createElement("button");
  addMacro.type = "button";
  addMacro.textContent = "Add macro";
  addMacro.addEventListener("click", () => {
    const next = collectForm();
    next.macros = next.macros || [];
    const first = (next.cameras[0] && next.cameras[0].id) || "";
    next.macros.push({
      name: "macro-" + (next.macros.length + 1),
      steps: [{camera: first, action: "ptz:preset_recall", preset: 1}]
    });
    config = next;
    renderForm();
  });
  macrosBox.append(addMacro, helpButton("macro_add", "Add macro"));
  form.append(macrosBox);

  const buttonsBox = document.createElement("fieldset");
  setLegend(buttonsBox, "Button bindings", "section_buttons");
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
    fine_speed: parseRequiredNumber(document.getElementById("joy-fine-speed").value, 0.5),
    pan: collectAxis(document.querySelector('[data-axis="pan"]')),
    tilt: collectAxis(document.querySelector('[data-axis="tilt"]')),
    zoom: collectAxis(document.querySelector('[data-axis="zoom"]'))
  };
  const cameras = [];
  for (const card of document.querySelectorAll("[data-camera]")) {
    const protocol = card.querySelector('[data-field="protocol"]').value;
    const camera = {
      id: card.querySelector('[data-field="id"]').value.trim(),
      manufacturer: card.querySelector('[data-field="manufacturer"]').value,
      model: card.querySelector('[data-field="model"]').value,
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
      ),
      password: document.getElementById("web-password").value
    },
    companion: {
      timeout_seconds: parseRequiredNumber(
        document.getElementById("companion-timeout").value, 2
      ),
      connections: {},
      actions: {}
    },
    buttons: [],
    macros: []
  };
  if (document.getElementById("station-enabled").checked) {
    payload.station = {
      id: document.getElementById("station-id").value.trim(),
      serial_owner: document.getElementById("station-owner").value.trim(),
      serial_host: document.getElementById("station-host").value.trim(),
      serial_port: parseRequiredNumber(document.getElementById("station-port").value, 47000),
      listen_host: document.getElementById("station-listen").value.trim() || "0.0.0.0",
      hold_seconds: parseRequiredNumber(document.getElementById("station-hold").value, 0.4),
      secret: document.getElementById("station-secret").value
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
  for (const card of document.querySelectorAll("[data-macro]")) {
    const steps = [];
    for (const stepCard of card.querySelectorAll("[data-macro-step]")) {
      const action = stepCard.querySelector('[data-field="action"]').value;
      const step = {
        camera: stepCard.querySelector('[data-field="camera"]').value,
        action: "ptz:" + action
      };
      if (META.preset_actions.includes(action)) {
        step.preset = parseOptionalNumber(stepCard.querySelector('[data-field="preset"]').value);
      }
      if (META.lens_actions.includes(action)) {
        const pulse = parseOptionalNumber(stepCard.querySelector('[data-field="pulse_ms"]').value);
        if (pulse != null) step.pulse_ms = pulse;
      }
      if (META.step_actions.includes(action)) {
        step.step = parseOptionalNumber(stepCard.querySelector('[data-field="step"]').value);
        const pulse = parseOptionalNumber(stepCard.querySelector('[data-field="pulse_ms"]').value);
        if (pulse != null) step.pulse_ms = pulse;
      }
      steps.push(step);
    }
    payload.macros.push({
      name: card.querySelector('[data-field="name"]').value.trim(),
      steps
    });
  }
  for (const card of document.querySelectorAll("[data-button]")) {
    const kind = card.querySelector('[data-field="kind"]').value;
    const target = kind === "companion"
      ? card.querySelector('[data-field="companion_target"]').value
      : kind === "macro"
        ? card.querySelector('[data-field="macro_target"]').value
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
  const saved = await fetch("/api/serial-limit", {
    method: "PUT",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({serial_limit: limit})
  });
  setMsg(saved.ok ? "Saved serial limit" : await saved.text());
  if (saved.ok) {
    await loadForm();
    await loadYaml();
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
  }
}
async function backupConfig() {
  try {
    const response = await fetch("/api/config/backup");
    if (!response.ok) {
      setMsg(await response.text(), true);
      return;
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "ptz-controller-config.yaml";
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    setMsg("Downloaded config backup");
  } catch (err) {
    setMsg("Could not download config backup", true);
  }
}
function chooseRestoreFile() {
  document.getElementById("restore-file").click();
}
async function restoreConfig(file) {
  if (!file) return;
  if (!window.confirm("Replace the current configuration with " + file.name + "?")) {
    return;
  }
  let text;
  try {
    text = await file.text();
  } catch (err) {
    setMsg("Could not read " + file.name, true);
    return;
  }
  try {
    const response = await fetch("/api/config", {
      method: "PUT",
      body: text
    });
    setMsg(response.ok ? "Restored " + file.name : await response.text(), !response.ok);
    if (response.ok) {
      await loadForm();
      await loadYaml();
    }
  } catch (err) {
    setMsg("Could not restore " + file.name, true);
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
  }
}
function setAdvanced(on) {
  hideHelp();
  document.getElementById("form-wrap").classList.toggle("hidden", on);
  document.getElementById("yaml-wrap").classList.toggle("hidden", !on);
}
function wireHelpTips() {
  for (const button of document.querySelectorAll(".help-tip")) fillHelpTip(button);
  document.addEventListener("pointerover", (event) => {
    if (event.pointerType && event.pointerType !== "mouse") return;
    const tip = event.target.closest(".help-tip");
    if (tip) showHelp(tip, false);
  });
  document.addEventListener("pointerout", (event) => {
    if (event.pointerType && event.pointerType !== "mouse") return;
    const tip = event.target.closest(".help-tip");
    if (!tip || helpPinned) return;
    const next = event.relatedTarget && event.relatedTarget.closest
      ? event.relatedTarget.closest(".help-tip")
      : null;
    if (next === tip) return;
    hideHelp();
  });
  document.addEventListener("focusin", (event) => {
    const tip = event.target.closest(".help-tip");
    if (tip) showHelp(tip, false);
  });
  document.addEventListener("focusout", (event) => {
    const tip = event.target.closest(".help-tip");
    if (!tip || helpPinned) return;
    hideHelp();
  });
  document.addEventListener("click", (event) => {
    const tip = event.target.closest(".help-tip");
    if (tip) {
      event.preventDefault();
      event.stopPropagation();
      if (openHelpTip === tip && helpPinned) hideHelp();
      else showHelp(tip, true);
      return;
    }
    hideHelp();
  }, true);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") hideHelp();
  });
  window.addEventListener("resize", () => {
    if (openHelpTip) placeHelpBubble(openHelpTip);
  });
  window.addEventListener("scroll", () => {
    if (openHelpTip) placeHelpBubble(openHelpTip);
  }, true);
}
document.getElementById("advanced").addEventListener("change", event => {
  setAdvanced(event.target.checked);
});
document.getElementById("save-form").addEventListener("click", saveForm);
document.getElementById("reload-form").addEventListener("click", loadForm);
document.getElementById("save-yaml").addEventListener("click", saveYaml);
document.getElementById("reload-yaml").addEventListener("click", loadYaml);
document.getElementById("backup-config").addEventListener("click", backupConfig);
document.getElementById("restore-config").addEventListener("click", chooseRestoreFile);
document.getElementById("restore-file").addEventListener("change", event => {
  const input = event.target;
  const file = input.files && input.files[0];
  input.value = "";
  restoreConfig(file);
});
document.getElementById("serial-limit").addEventListener("change", saveSerialLimit);
for (const button of document.querySelectorAll("nav button.tab")) {
  button.addEventListener("click", () => showTab(button.dataset.tab));
}
window.addEventListener("hashchange", () => {
  showTab((location.hash || "#joystick").slice(1));
});
fillSerialLimitSelect(document.getElementById("serial-limit"), 50);
wireHelpTips();
showTab((location.hash || "#joystick").slice(1));
loadForm();
loadYaml();
startLive();