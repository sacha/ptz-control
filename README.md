# ptz-controller

Headless PTZ controller for a Raspberry Pi. A USB joystick drives the camera selected on that station, and the panel's buttons either run a local camera function or press a button in [Bitfocus Companion](https://companion.free/).

The Pi image is Raspberry Pi OS Lite (64-bit, no desktop). The process is a systemd service. A small web page on the Pi is for configuration and debugging from another computer on the LAN. There is no desktop UI on the Pi.

Several Pis can share the cameras. Each one reads its own joystick. One of them has the USB RS-485 adapter plugged in. The others send camera commands to that Pi over UDP, and it is the only process that writes serial frames or VISCA-over-IP. Last-active station wins for each camera.

## Architecture

```
joystick (evdev) on each Pi
    |  center calibration, deadzone, expo
    |  buttons -> select camera, PTZ action, or Companion
    v
station packet (UDP, or in-process when this Pi owns the dongle)
    v
serial owner: last-active arbiter, per camera
    |  hold so a resting stick does not cancel the station that is moving
    v
the selected camera only
    ----> Pelco-D on the owner's USB serial port
    ----> Pelco-P on that same port, if that camera uses Pelco-P
    ----> VISCA on that same port, if that camera uses VISCA serial
    ----> VISCA over IP (UDP) from the owner
Companion HTTP stays on the Pi whose button was pressed.
```

`CameraControl` in `src/ptz_controller/protocols/base.py` is the extension point. Pelco-D, Pelco-P, and VISCA implement it. Another protocol is a new class with the same methods, built from a `cameras[]` entry. A command goes to the camera the station has selected, not to every camera. Two stations can move two different cameras at the same time. They cannot both move the same camera: the last one to deflect the stick, hold a lens button, or fire a camera action owns that camera.

The stick repeat and the button dispatch do not share a transport. Companion calls run on a side thread so a slow HTTP response does not stall pan and tilt.

## Hardware this was written for

**Joystick.** Logitech G Farm Sim Vehicle Side Panel (the Heavy Equipment side panel, previously Saitek). Logitech's product page describes one loader stick with vertical, horizontal, and twist axes, a mode switch that the game uses to double those axes, and 25 or more buttons:

https://www.logitechg.com/en-gb/shop/p/farm-simulator-side-panel

A 2020 hands-on report of the same panel matches that and adds the details that matter here: the twist is a third axis, the lower-left dial sends a button per detent in each direction, and the four switch-shaped keys are momentary buttons, not maintained switches. https://forum.keyboardmaestro.com/t/logitech-heavy-equipment-side-panel-the-ultimate-customized-usb-input-device/18668

SDL identifies that deck as USB `0738:2218` (`USB_PRODUCT_MADCATZ_SAITEK_SIDE_PANEL_CONTROL_DECK` in `src/joystick/usb_ids.h`). Linux reports the same deck as `Mad Catz Saitek Side Panel Control Deck`. The measured control codes are in `src/ptz_controller/data/logitech-g-farm-sim-side-panel.yaml`. When the connected or configured joystick is that model, identified by the device name or USB id, the config form chooses axis and button codes from dropdowns that show those control names. A configured code that is not in the map stays a plain value; change it in advanced YAML. Other joysticks keep typed code fields. Confirm live values with `--dump-devices`.

The panel has no focus rocker and no iris wheel. Focus and iris are button actions. The dial is two button codes, not an axis. The right stick button has no code of its own. It only toggles the stick between `ABS_X`/`ABS_Y`/`ABS_Z` (blue indicator) and `ABS_RX`/`ABS_RY`/`ABS_RZ` (red indicator). The recorded control names, codes, and how the web UI labels them are in [`docs/controller.md`](docs/controller.md).

**Serial adapter.** The DTECH DT-5119 (Amazon ASIN B076WVFXN8, https://a.co/d/0ajhVoqn) is a USB to RS-422/RS-485 cable with an **FTDI FT232**. Raspberry Pi OS drives that with `ftdi_sio`, so it shows up as `/dev/ttyUSB*` and, stably, as `/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_<serial>-if00-port0`. The config accepts either path. Nothing in the image is tied to one adapter serial number.

## Joystick mapping

The physical controls, their codes, and the web UI labels for this panel are in [`docs/controller.md`](docs/controller.md). Axis and button actions are still chosen in config. The example file leaves those codes `null`.

On the Pi, as a user in the `input` group (the service user `ptz` is):

```bash
ptz-controller --dump-devices
```

That prints each evdev device's name, USB id, axis codes with min/max/value, button codes, serial `by-id` links, and then live values until Ctrl-C. Move one axis, note which code changes, and write that code into `joystick.pan`, `joystick.tilt`, or `joystick.zoom`. Each of those has a coarse `code` and a fine `fine_code`. Fine motion is `joystick.fine_speed` times coarse at the same deflection. Default `0.5` is half speed. The right stick button has no code of its own; it only toggles the stick between `ABS_X`/`ABS_Y`/`ABS_Z` (blue indicator) and `ABS_RX`/`ABS_RY`/`ABS_RZ` (red indicator). Either set can be assigned to coarse or fine. A file that only sets `code` still loads. Do the same for each button. A code may be a decimal integer from that listing or an evdev name such as `ABS_X` once you have seen which name it is.

`name_contains` selects the device by the evdev name. Prefer `path` set to a `/dev/input/by-id/...-event-joystick` link if more than one device matches. Event numbers change across boots. The config form lists joysticks currently plugged in, with the device name, so the path does not have to be typed. A configured joystick that is unplugged stays in the config and in the dropdown, marked unavailable.

While any shaped axis is outside center, speed commands are repeated at `joystick.repeat_hz`. The first return to center sends a stop, and that stop is repeated until `station.hold_seconds` has passed so a lost UDP packet still releases the camera. Sitting still before any move does not send stops. `center` is the raw evdev value that means stopped. When it is `null`, the midpoint of the kernel's min and max is used. `deadzone` is a fraction of half that reported range, applied after the value is shifted so `center` reads as 0. A resting stick inside the deadzone is stopped. `expo` is 0 for linear and 1 for a cubic curve, applied after the deadzone is scaled out. `invert` flips the sign before that. The debug page shows the raw value and the calibrated value that is actually sent. The page opens one websocket and the Pi pushes joystick, serial, and status updates. Switching Joystick, Serial, and Config does not open another socket.

## Run it

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/ptz-controller --config config/config.example.yaml
.venv/bin/pytest
.venv/bin/ruff check src tests
```

Config on the Pi is `/etc/ptz-controller/config.yaml`. After editing it:

```bash
sudo systemctl restart ptz-controller
sudo journalctl -u ptz-controller -f
```

Logs are structured `level= logger= msg=` on stderr, and the journal when systemd sets `JOURNAL_STREAM` (the unit does). Frames are logged at debug (`ptz-controller --verbose`, or a drop-in that adds that flag).

The service user is `ptz`, with supplementary groups `dialout` and `input`. `Restart=on-failure` and `RestartSec=2`. A missing joystick, a path that is a directory or not an evdev event node, or a missing serial device is retried inside the process. An invalid config, including an old `pelco_serial` protocol name, does not stop the process. PTZ control stays off, the file is left unchanged, and the web page stays up so the error can be fixed in the browser. If a password can still be read from that file, the repair page requires it. If no password can be read, the repair page stays open and shows the no-password warning. Saving a valid config starts control in the running process. Later saves from the web form or advanced YAML reload joystick, button, camera, serial, and station settings in that same process. A change to `web` bind settings still needs a restart, and the page says so.

The example lists an Astra P1 at the documentation address `192.0.2.40` (TEST-NET-1) and a Pelco-D camera on `/dev/ttyUSB0`. A first boot therefore does not move a camera on your LAN. Axis and button codes are null. The example file uses placeholder values `change-me-web` and `change-me-station`. Replace both before putting the file on a Pi. It contains no Companion token or adapter serial number.

A blank or missing `web.password` leaves the web UI open, and the page shows a strong warning recommending that a password be set. A configured non-empty password is required for every web function. The station UDP protocol requires `station.secret` on every packet. Keep TCP 8080 and UDP 47000 on the LAN. Do not forward them to the internet. Both listeners stay on `0.0.0.0` unless you change the bind address yourself. There is no TLS, no per-user account, and no VISCA-over-IP camera login.

### Upgrade from a config without a password or station secret

An existing install keeps `/etc/ptz-controller/config.yaml`. A file with no `web.password` leaves the web UI open, and the page recommends setting a password. A multi-station file with no `station.secret` does not leave UDP 47000 open: packets without the matching secret are rejected, so the stations stop sharing cameras until every Pi has the same secret. A single Pi with no `station` block does not listen for other stations and does not need a station secret.

Set the values over SSH, then restart if the service is already running:

```bash
sudo nano /etc/ptz-controller/config.yaml
sudo systemctl restart ptz-controller
```

Set `web.password` if you want the web UI to require a password. For more than one Pi, add the same `station.secret` on every Pi. Then open `http://<pi>:8080/`. When a password is configured, enter it when the browser asks.

## Config reference

See `config/config.example.yaml` for the file the image installs. Top-level keys are `joystick`, `serial`, `cameras`, `default_camera`, `station`, `web`, `companion`, `macros`, and `buttons`. Copy the same file to every Pi and change `station.id`. The Pi whose `station.id` equals `station.serial_owner` is the one with the USB RS-485 adapter. `web.serial_limit` is the Serial-tab display limit.

| Key | Meaning |
| --- | --- |
| `joystick.name_contains` | Case-insensitive substring of the evdev name. |
| `joystick.path` | Evdev path. Wins over the name match. |
| `joystick.repeat_hz` | Repeat rate for held stick motion and held iris/focus. Must be a finite number greater than 0 and at most 100. Default 10. |
| `joystick.fine_speed` | Decimal multiplier for pan, tilt, and zoom fine axes. `0.5` is half of coarse. Must be a positive number. Default `0.5`. A file that omits it still loads. |
| `joystick.pan` / `tilt` / `zoom` | `code` (coarse), `fine_code`, `invert`, `center`, `deadzone`, `expo`. `code: null` disables the coarse axis. `fine_code: null` disables the fine axis. Fine motion uses `joystick.fine_speed`. `center: null` uses the kernel midpoint. A config that only sets `code` still loads. |
| `serial[]` | USB serial `port` and `baud`. Baud is set once per port. Cameras that share the port use that rate. |
| `cameras[]` | `id`, `protocol` (`pelco_d`, `pelco_p`, `visca_serial`, `visca_ip`), and either `address` plus serial `port` or VISCA-IP `host` and `port`. Optional `manufacturer` and `model` choose the VISCA command list: `generic` / `generic` keeps the commands this controller already sent; `hollyland` / `astra_p1` uses `docs/Visca command list 0714.xlsx`. Unset manufacturer and model are treated as Generic. Optional speed limits and, for Pelco-D and Pelco-P, `focus_speed`. Pelco-D addresses are 1..255. Pelco-P addresses are 1..32. Older files may still set `baud` on each serial camera; that still loads if every camera on the port agrees. |
| `default_camera` | Camera selected at startup. Defaults to the first id. |
| `station.id` | This Pi's name, 1..32 of `A-Z a-z 0-9 . _ -`. |
| `station.serial_owner` | Id of the Pi that has the USB RS-485 adapter. |
| `station.serial_host` | Address the other Pis use to reach that owner. |
| `station.serial_port` | UDP port the owner binds. Default 47000. |
| `station.listen_host` | Address the owner binds. Default `0.0.0.0`. Other Pis bind an ephemeral port on this host for replies. |
| `station.hold_seconds` | How long a station keeps a camera after its last active packet. Default 0.4. Range 0.05..30. |
| `station.secret` | Shared secret on every station UDP packet. Every station and the serial owner must use the same value. 1..64 bytes. A multi-station setup without this key rejects station packets. A single Pi with no `station` block does not use it. Config reads and backups omit this key. |
| `web.enabled` / `host` / `port` | Debug page. Default on, `0.0.0.0:8080`. |
| `web.password` | Password for every web UI function. If it is missing or empty, the web UI stays open and the page recommends setting a password. Config reads and backups omit this key. |
| `web.serial_limit` | How many latest serial commands the Serial tab keeps. Allowed: 10, 25, 50, or 100. Default 50. Applies on save. |
| `companion.connections.<name>` | `host`, `port` (default 8000), `scheme`, optional `authorization` header. |
| `companion.actions.<id>` | `connection`, `page`, `row`, `column`, `endpoint` (`press`, `down`, `up`, `rotate-left`, `rotate-right`). |
| `macros[]` | `name` and `steps`. Each step has `camera`, `action` (`ptz:<name>`), and the same `preset`, `pulse_ms`, or `step` that action needs. |
| `buttons[]` | `name`, `code`, `edge`, `action`, and sometimes `preset`, `pulse_ms`, `camera`, or `step`. |

`action` is `companion:<id>`, `ptz:<name>`, or `macro:<name>`. Two bindings cannot use the same code. A null code is a template and is ignored. Two serial protocols cannot use the same port. Two addresses of one protocol can, and they share one open of the dongle. Omit the whole `station` block for a single Pi that owns the adapter and does not listen for other stations.

`edge` is when the binding fires: `press` or `down` on key down, `up` on release, `hold` on down and up. Kernel auto-repeat (value 2) is ignored. A Companion `hold` binding sends `/down` and then `/up`. Other Companion edges send the action's `endpoint`.

PTZ actions:

| Action | Behavior |
| --- | --- |
| `preset_recall`, `preset_store`, `preset_clear` | Require `preset`. Pelco-D and Pelco-P use 1..255. Generic VISCA uses 0..127. Astra P1 uses 0..254. |
| `preset_save` | Modifier only. Needs `edge: hold`. Does not take `preset`. While held, a `preset_recall` press stores that same preset through the existing store path. Press or release of the save button sends no camera command. |
| `wb_auto` | Auto white balance. |
| `wb_one_push` | VISCA only. Pelco-D and Pelco-P have no standard one-push trigger, so nothing is sent. |
| `iris_open`, `iris_close`, `focus_far`, `focus_near` | `edge: hold`, or `edge: press` with `pulse_ms`. Stop is sent on release or when the pulse ends. |
| `pan_up`, `pan_down`, `tilt_up`, `tilt_down`, `zoom_up`, `zoom_down` | One-shot. Require `step` in `(0, 1]`. A press drives that axis at `step` with the existing movement commands, then stops. Optional `pulse_ms` is the drive length; the default is 100. Pan up is right, tilt up is up, zoom up is tele. `edge: hold` is rejected. |
| `iris_auto` | Pelco-D and Pelco-P auto iris, VISCA full auto exposure. |
| `focus_auto`, `focus_manual`, `focus_one_push` | VISCA. Pelco-D and Pelco-P have no standard opcode for these; they are not sent. Generic one-push is `01 04 18 01`. Astra P1 one-click focusing is `01 04 38 04`. |
| `menu_toggle`, `menu_on`, `menu_off` | VISCA menu on/off. Generic toggle flips a local on/off state. Astra P1 toggle is `01 06 06 10`. Pelco-D and Pelco-P recall preset 95 (Spectra SET 95), which does not take on/off. |
| `menu_confirm`, `menu_return` | Astra P1 menu Confirm `01 06 06 05` and Return `01 06 06 04`. Generic VISCA, Pelco-D, and Pelco-P do not send these. |
| `tracking_on`, `tracking_off` | Astra P1 humanoid tracking `0A 11 54 02` on and `0A 11 54 03` off, from the Hollyland spreadsheet (remote F3/F4). Generic VISCA, Pelco-D, and Pelco-P do not send these. |
| `home` | VISCA pan/tilt home. Pelco-D and Pelco-P "go to zero pan" (extended command data `0x22`), which zeros pan only. |
| `select_camera` | Requires `camera: <id>`. Changes which camera this station sends to. It does not take the other station's camera by itself. |

A macro is a named sequence of those PTZ actions. Each step names a camera, so one button can send camera 1 to preset 7, camera 2 to preset 3, and camera 3 to preset 1. The selected camera stays the same unless a step is `select_camera`. Serial cameras and VISCA-over-IP cameras both work. `preset_save` stays a single-button modifier and cannot be a macro step. Lens steps need `pulse_ms`. An unknown camera, action, or macro name is rejected when the file is loaded. Bind a button with `action: macro:<name>`. Existing `ptz:` and `companion:` bindings are unchanged.

These are the RM-IP500-style functions the side panel can actually drive: stick for pan, tilt, and zoom, and buttons for preset, white balance, iris, focus, menu, home, camera select, and pan/tilt/zoom steps. The RM-IP500's iris, focus, and zoom knobs are not on this panel, so iris and focus are buttons.

## Stations and the serial owner

Each Pi reads only its own joystick. Camera commands for every protocol, including VISCA-over-IP, are applied by the serial owner so two sticks cannot write the same camera. A remote station does not open `/dev/ttyUSB*` and does not send VISCA-IP itself.

```yaml
station:
  id: pi-2
  serial_owner: pi-1
  serial_host: 192.168.1.21
  serial_port: 47000
  listen_host: 0.0.0.0
  hold_seconds: 0.4
  secret: change-me-station
```

`pi-1` is the machine with the FTDI adapter. It binds UDP `0.0.0.0:47000`. `pi-2` sends to `192.168.1.21:47000`. Use the same `cameras` list and the same `station.secret` on both. `serial_host` on the owner's own file should be the address the others can route to, so the file can be copied and only `id` changes.

Arbitration is per camera:

- A packet is active when the shaped stick is outside center, a lens button is held, or it is a button action (preset, white balance, menu, home, and the other one-shots).
- The active station becomes the owner and holds the camera for `hold_seconds`.
- Centered packets from that station still apply during the hold, which is how the stop is delivered. They do not extend the hold.
- After the hold, centered packets from the station that still owns the camera still apply, so a late stop lands. A resting stick from any other station is ignored and cannot cancel the station that is still moving.
- Another station's active packet takes the camera immediately.

Selecting a camera is local. The next packet from that station names the new camera id. If the stick was moving, the station sends one stop for the camera it left.

### Station protocol

UDP, IPv4, version 2. Magic `PTZ1`. Every packet carries the shared `station.secret`. A packet with a missing or wrong secret is rejected. Version 1 packets are rejected.

| Offset | Field |
| --- | --- |
| 0 | 4 bytes `PTZ1` |
| 4 | version `2` |
| 5 | kind: `1` motion, `2` action, `3` status, `4` poll |
| 6 | flags: bit 0 set means active |
| 7 | station secret, one length byte then UTF-8 (1..64 bytes) |
| | station id, one length byte then UTF-8 (1..32 bytes) |
| | sequence, uint32 big-endian. Duplicates and older sequence numbers are dropped per station and camera. A station that restarts and begins again at 1 is accepted as a new sequence. |
| | camera id, same length-prefixed form. Empty for status and poll. |

Motion body: pan, tilt, zoom as int16 big-endian in units of 1/10000 (`0.5` is `5000`, range -10000..10000), then focus and iris as int8 `-1`, `0`, or `1`.

Action body: length-prefixed action name (`preset_recall`, `home`, and the other one-shots), then int16 argument (the preset number, or 0).

Status is the owner's reply: a count, then for each camera a length-prefixed id, a length-prefixed owner (0 if none), and uint16 hold milliseconds remaining. A station that does not own the dongle sends a poll about once a second so its debug page can show who owns each camera. Polls do not take a lease.

Example, station `a`, sequence 1, camera `cam`, active, pan `0.5`, secret `s`:

```text
50545a3102010101730161000000010363616d1388000000000000
```

## Web UI

`http://<pi>:8080/` on the LAN. The browser tab uses a PTZ camera favicon. The page loads its stylesheet and script from the Pi, so the LAN UI does not need the internet. The top of the page has **Joystick**, **Serial**, and **Config** tabs. Joystick is the main page: it shows the raw stick value, the calibrated value, button up/down, the selected camera, and which station owns each camera, and it keeps updating while the controller moves. Serial is its own tab. It lists bytes on the USB serial port as hex, with a Pelco-D, Pelco-P, or VISCA decode when the bytes match, and `unknown` when they do not. The Serial tab keeps only the latest commands, up to `web.serial_limit` (10, 25, 50, or 100). That limit is on the Serial tab and in the config form, and saving it applies without a restart. Sent frames are copied after they are written. Replies are read from the same open port when the kernel has data waiting, so monitoring does not open the adapter a second time and does not stop camera control. A Pi that does not own the adapter says so and does not show another station's serial traffic. Configuration is a form for every key the YAML file accepts: joystick name, a dropdown of detected joysticks, repeat rate, and fine speed; pan/tilt/zoom coarse code, fine code, invert, center, deadzone, and expo; serial ports with one baud per port; cameras and outputs; default camera; station id and serial owner; web bind address; Companion connections and actions; macros; and button bindings for camera select, PTZ actions including pan/tilt/zoom steps, Companion, and macros. Each form field and each form section has a question-mark tooltip that explains that setting. Hover or focus the mark on a desktop, or tap it on a narrow screen. The tooltips are part of the page and do not need the internet. Each binding can be dragged up or down by its grip handle to change the form order, and deleted with its Delete button. That order is only for reading the list; a press still follows the binding's code. The serial-port dropdown lists adapters currently plugged into the Pi. A configured port that is unplugged stays in the config and in the dropdown, marked unavailable, and can still be edited. The joystick dropdown does the same for event devices and shows each joystick's name. When that joystick is the Farm Sim side panel, the form uses dropdowns of the mapped control names for axis and button codes, and the live button table still shows those names next to the codes. A code that is not in the map is shown as a plain value and is changed in advanced YAML. Other joysticks keep typed code fields. Save validates the form, writes `/etc/ptz-controller/config.yaml` atomically, and the file survives reboot. **Backup configuration** downloads that file to the browser, including comments. **Restore configuration** uploads a YAML file, validates it, replaces the file on the Pi, and reloads the running service. An invalid upload is rejected and the current file stays in place. **Advanced: edit YAML** keeps the raw editor for the same file. YAML save still keeps comments. A form save rewrites the YAML from the fields, so comments are dropped. **Set center from raw** writes `center:` for that axis and leaves the rest of the file, including comments, in place. If the file on disk is invalid, the page shows the config error, PTZ control stays off, and **Advanced: edit YAML** is the repair path. The service does not rewrite `pelco_serial` to `pelco_d` on its own. Saving a valid config starts control without a reboot. Form and YAML saves reload the running service: joystick path, coarse and fine axis codes, buttons, cameras, serial, and station settings take effect without a manual restart. A change to `web.enabled`, `web.host`, or `web.port` is saved and takes effect on the next restart, because that HTTP server is already bound; the page says so.

A blank or missing `web.password` leaves the whole web UI open: the page, the stylesheet and script, the websocket, and every API, including config read and write, backup and restore, the serial limit, and `/api/center`. The page then shows a full-width red banner under the header: **No web password is set.** Anyone who can open this page can view the controller, change its configuration, and use every web function. Set `web.password` in the config to require a password. A configured non-empty password requires that password for every web function. The server uses HTTP Basic authentication with realm `PTZ controller`. The browser shows its username and password prompt. The username is not checked; enter the configured password. A missing or wrong password then means no access. `GET /api/config`, `GET /api/config.json`, and config backup omit `web.password` and `station.secret`. A blank password or secret on save keeps the value already on disk. If the config file is invalid, the repair page requires the password when that password can still be read from the file. If no password can be read, the repair page stays open and shows the same warning. The service user `ptz` can write the file because the image installs the directory mode `0770` and the file mode `0660`, group `ptz`, and the unit sets `ReadWritePaths=/etc/ptz-controller` under `ProtectSystem=strict`.

## Hollyland Astra P1

The primary camera is the Hollyland Astra P1, configured as `visca_ip` on Sony VISCA-over-IP UDP port 52381. That is the protocol Hollyland's joystick guide calls Sony VISCA. The Astra also speaks VISCA and Pelco-D/P on the serial port; use `visca_serial`, `pelco_d`, or `pelco_p` with the address the camera is set to, and set that port's baud to match the camera.

Set `manufacturer: hollyland` and `model: astra_p1` so VISCA cameras send the Hollyland list. The spreadsheet Hollyland sent is in the repository as `docs/Visca command list 0714.xlsx`. Commands the controller sends to an Astra P1 come from that file. A command that is not in the spreadsheet is not sent. Inquiry rows are not polled.

Astra P1 commands this controller sends that Generic VISCA does not:

- One-click focusing `81 01 04 38 04 FF` (Generic one-push is `81 01 04 18 01 FF`, which is not in the Astra list)
- Menu ON/Off `81 01 06 06 10 FF`, Confirm `81 01 06 06 05 FF`, Return `81 01 06 06 04 FF`
- Humanoid tracking on `81 0A 11 54 02 FF` and off `81 0A 11 54 03 FF` (spreadsheet notes remote F3/F4)
- Preset memory bytes 0..254 (Generic VISCA stays 0..127)

Shared pan/tilt, zoom, focus drive, iris, white balance, AE auto, home, and menu on/off bytes match Generic. Bind `ptz:tracking_on` and `ptz:tracking_off` to drive tracking. Hollyland's FAQ says that while auto-tracking is on, manual pan and tilt are ignored until tracking is turned off.

A camera with manufacturer and model unset is Generic, so older config files keep working.

Sources:

- `docs/Visca command list 0714.xlsx`
- https://download.hollyland.com/User_manual/Astra%20P1/%5BEnglish%5D%20Astra%20P1%20-%20Quick%20Guide.pdf
- https://www.prolight.co.uk/files/9003f2be-ca22-4708-b66c-e29e4a1bb4c1/HL0152_Manual.pdf
- https://download.hollyland.com/User_manual/Astra%20P1/HL%20P1%20PTZ%20Camera%20Joystick%20Controller_QuickGuide_EN.pdf
- https://www.hollyland.com/support/faq/astra-p1/general-13

## Protocols

### Pelco-D

7 bytes: `FF address cmd1 cmd2 pan-speed tilt-speed checksum`. Checksum is the low 8 bits of the sum of the five bytes after `FF`. 8N1. The manual's default rate is 2400.

Standard bits, from the Pelco-D Protocol Manual:

| Bit | Command 1 | Command 2 |
| --- | --- | --- |
| 0 | Focus near | always 0 |
| 1 | Iris open | Pan right |
| 2 | Iris close | Pan left |
| 3 | | Tilt up |
| 4 | | Tilt down |
| 5 | | Zoom tele |
| 6 | | Zoom wide |
| 7 | | Focus far |

Stop clears the direction bits. A speed of 0 with a direction bit still set is "very slow", not a stop, so center sends a frame of zeros. Pan speed is at most `0x3F` (or `0x40` turbo if you set `pan_speed_max: 64`). Tilt speed is at most `0x3F`.

Extended commands that are actually sent, from that manual and Pelco D Protocol 5.0.1 (1 April 2008):

| Function | cmd1 | cmd2 | data1 | data2 |
| --- | --- | --- | --- | --- |
| Set preset | 00 | 03 | 00 | preset |
| Clear preset | 00 | 05 | 00 | preset |
| Go to preset | 00 | 07 | 00 | preset |
| Go to zero pan | 00 | 07 | 00 | 22 |
| Set zoom speed | 00 | 25 | 00 | 0..3 |
| Set focus speed | 00 | 27 | 00 | 0..3 |
| Auto iris | 00 | 2D | 00 | 00 (auto) |
| Auto white balance on | 00 | 33 | 00 | 01 |

Zoom speed is a separate frame, sent when the quantized speed changes, then the standard frame carries the tele/wide bit. The published manual example `FF 0A 88 90 20 00 42` is covered by a unit test. One-push white balance is not in this set and is not invented.

### Pelco-P

8 bytes: `A0 address data1 data2 pan-speed tilt-speed AF checksum`. Checksum is the XOR of the seven bytes from `A0` through `AF`. 8N1. The manual's recommended rate is 4800. The address is zero-indexed: camera 1 is sent as `0x00`. Config `address` is the camera number 1..32.

Standard bits, from the Pelco "P" Protocol:

| Bit | Data 1 | Data 2 |
| --- | --- | --- |
| 0 | Focus far | 0 for pan/tilt, 1 for extended |
| 1 | Focus near | Pan right |
| 2 | Iris open | Pan left |
| 3 | Iris close | Tilt up |
| 4 | | Tilt down |
| 5 | | Zoom tele |
| 6 | | Zoom wide |
| 7 | | 0 |

Focus far is data 1 bit 0. Pelco-D puts focus far on command 2 bit 7. Stop clears the direction bits. Pan speed is at most `0x3F` (or `0x40` turbo if you set `pan_speed_max: 64`). Tilt speed is at most `0x3F`.

Extended commands that are actually sent, from that manual and the extended P-protocol table:

| Function | data1 | data2 | data3 | data4 |
| --- | --- | --- | --- | --- |
| Set preset | 00 | 03 | 00 | preset |
| Clear preset | 00 | 05 | 00 | preset |
| Go to preset | 00 | 07 | 00 | preset |
| Go to zero pan | 00 | 07 | 00 | 22 |
| Set zoom speed | 00 | 25 | 00 | 0..3 |
| Set focus speed | 00 | 27 | 00 | 0..3 |
| Auto iris | 00 | 2D | 00 | 00 (auto) |
| Auto white balance on | 00 | 33 | 00 | 01 |

The published pan-left example `A0 00 00 04 20 00 AF 2B` is covered by a unit test. One-push white balance is not in this set and is not invented. The serial monitor tells Pelco-D (`FF` … sum checksum) apart from Pelco-P (`A0` … `AF` XOR checksum).

### VISCA serial

Packets are `8x ... FF`. Camera 1 is `0x81`. Address 1..7. Default 9600 8N1.

| Function | Payload after the address byte |
| --- | --- |
| Pan/tilt | `01 06 01 VV WW pp tt FF` |
| Pan/tilt stop | `01 06 01 01 01 03 03 FF` |
| Pan/tilt home | `01 06 04 FF` |
| Zoom variable / stop | `01 04 07 2p` tele, `3p` wide, `00` stop, `p` = 0..7 |
| Focus far / near / stop | `01 04 08 02 / 03 / 00 FF` |
| Focus auto / manual | `01 04 38 02 / 03 FF` |
| Focus one-push (Generic) | `01 04 18 01 FF` |
| Focus one-click (Astra P1) | `01 04 38 04 FF` |
| Iris open / close / stop | `01 04 0B 02 / 03 / 00 FF` |
| WB auto / one-push mode | `01 04 35 00 / 03 FF` |
| WB one-push trigger | `01 04 10 05 FF` |
| Memory reset / set / recall | `01 04 3F 00 / 01 / 02 pp FF` |
| Menu on / off | `01 06 06 02 / 03 FF` |
| Menu toggle / confirm / return (Astra P1) | `01 06 06 10 / 05 / 04 FF` |
| Tracking on / off (Astra P1) | `0A 11 54 02 / 03 FF` |
| AE auto (iris auto action) | `01 04 39 00 FF` |

Pan direction `pp` is `01` left, `02` right, `03` stop. Tilt direction `tt` is `01` up, `02` down, `03` stop. Default speed caps are Sony's `0x18` pan and `0x14` tilt. One-push white balance sends the mode packet and then the trigger. Inquiries are not polled. The IP encoder accepts inquiry payload type `0x0110` for a later caller.

The payload after the address byte is chosen by the camera's manufacturer and model. Generic is the table above. Astra P1 uses the Hollyland spreadsheet.

ILME-FR7 stores preset N as byte N-1 (0..63). Classic VISCA often uses `0p` with p = 0..15 and treats 1 as the first user preset. The binding's `preset` is the byte that goes on the wire. Generic VISCA accepts 0..127. Astra P1 accepts 0..254. Set it to what your camera expects.

### VISCA over IP

Sony ILME-FR7 VISCA Command List: UDP port **52381**, 8-byte header, then the same VISCA payload (1..16 bytes).

| Bytes | Contents |
| --- | --- |
| 0-1 | Payload type. Command is `01 00` (`0x0100`). Inquiry is `01 10`. Control is `02 00`. |
| 2-3 | Payload length, big-endian. |
| 4-7 | Sequence number, big-endian. |
| 8.. | VISCA payload. |

The PDF says "LSB first" in one sentence and then shows `0x0100` as bytes `01 00`. The byte table is what this sends. On connect the service sends control command `01` (RESET), which zeros the camera's sequence, then numbers commands from 1. The VISCA address byte is `0x81` even if you wanted another address; Sony fixes it for IP.

## Companion

Implemented API: Companion **5.1 HTTP remote control**, documented at https://companion.free/user-guide/v5.1/remote-control/http-remote-control/

```
POST /api/location/<page>/<row>/<column>/press
POST /api/location/<page>/<row>/<column>/down
POST /api/location/<page>/<row>/<column>/up
```

Example from that page: `POST /api/location/1/0/2/press` is page 1, row 0, column 2. The body is empty.

The deprecated `/press/bank/<page>/<bank>` routes are not called. Companion 5.1 also has a versioned REST API under `/api/v2` with Bearer tokens. The guide says that API is for configuring Companion, is still limited, and does not replace the location press routes yet, so presses go to the HTTP remote control API. Turn on **Settings → Protocols → HTTP API** in Companion. No API key is sent unless you set `authorization` for a proxy.

## Image

The workflow `.github/workflows/image.yml` runs on `workflow_dispatch` and on tags `v*`. It does not run on pull requests, and it does not run again when that tag's GitHub release is published. Pull requests run `.github/workflows/ci.yml` (ruff and pytest) only. Each merge to `main` runs `.github/workflows/archive.yml`, which builds and publishes the application archive without building a disk image.

### Package version

The package version is `project.version` in `pyproject.toml` and `ptz_controller.__version__`. Those two values must match, and both must be a plain `X.Y.Z` version.

A version tag `vX.Y.Z` is a release. The Image workflow refuses to build or publish that release unless the package version is exactly `X.Y.Z`. `ptz-controller --version` on that release reports `X.Y.Z`.

Merge archives, workflow-dispatch builds, and other non-release archives stamp a local version into the package they ship: `X.Y.Z+merge.<sha>` for a merge archive, and `X.Y.Z+dev` for a development build. Those builds must not report the same plain version as a published release.

The image job downloads the published **Raspberry Pi OS Lite 64-bit (Debian 13 / Trixie, 2026-12-18)** image:

`https://downloads.raspberrypi.com/raspios_lite_arm64/images/raspios_lite_arm64-2026-12-18/2026-12-18-raspios-trixie-arm64-lite.img.xz`

SHA256 `f825dceb1d0e3429b920a51cd21fb41a20d806e1f4c13290830c320729cc9ccf`, also checked against the `.sha256` file next to the image. `image/build-image.sh` extends the root partition, chroots with `qemu-aarch64-static`, and installs this package into a venv that uses the image's `python3-evdev`, `python3-serial`, `python3-yaml`, and `python3-systemd`. It enables `ptz-controller.service` and `ptz-firstboot.service`. It does not set a password, an SSH key, or a Companion token. The official Lite cloud-init files stay on the boot partition (`user-data`, `network-config`, `meta-data`), and first-boot resize stays in place. Raspberry Pi Imager 2 writes those cloud-init files when the OS list entry declares `init_format` `cloudinit-rpi`.

Tag builds attach these downloads to the GitHub release:

- `ptz-controller-raspios-trixie-arm64-lite.img.xz` and its `.sha256`, the flashable image
- `ptz-controller.rpi-imager-manifest`, the Raspberry Pi Imager 2 list that declares `init_format` `cloudinit-rpi` and points at that image
- `ptz-controller-app-<tag>.tar.gz` and its `.sha256`, the application archive

Workflow-dispatch builds upload the same files as artifacts (kept 14 days) and do not create a release.

This image build was **not** executed here. CI unit tests were. The first real image build is the GitHub Actions run.

### Install the application archive

The archive is the controller, its service files, and the updater. It is not a disk image. On a Raspberry Pi that already runs Raspberry Pi OS and has network access:

```bash
tar -xzf ptz-controller-app-v0.2.0.tar.gz
cd ptz-controller-app-v0.2.0
sudo ./install.sh
```

`install.sh` installs the Python packages the service needs, creates the `ptz` user if needed, and enables `ptz-controller.service`. It writes `/etc/ptz-controller/config.yaml` from the example only when that file is missing.

### Update without reflashing

The image installs `ptz-update`. On the Pi:

```bash
sudo ptz-update
sudo ptz-update v0.2.0
```

`sudo ptz-update` downloads the application archive from the latest GitHub release of `sacha/ptz-control`. A version tag, with or without the leading `v`, selects that release instead. A named tag such as `merge` is requested as given. The command checks the release SHA256, prints each step, reuses `/opt/ptz-controller` when that virtual environment is still valid, installs the wheel from the archive into a tree beside the live install, and swaps that tree in only after the smoke check. An older archive without a wheel still installs from the source tree. It keeps `/etc/ptz-controller/config.yaml`, skips `systemctl daemon-reload` when the unit files did not change, and restarts `ptz-controller.service` if it was running. A stopped service stays stopped. Ctrl-C restores the previous install.

To install the application from the latest merge to `main`, without waiting for a full image:

```bash
sudo ptz-update merge
```

That command reads the `merge` prerelease, which `.github/workflows/archive.yml` replaces on every merge to `main`. `sudo ptz-update` with no argument still installs the latest versioned release, not the merge build. The merge archive is `ptz-controller-app-merge.tar.gz` and its `.sha256`. It is the same application archive `ptz-update` already installs; it is not a disk image.

A Pi whose installed `ptz-update` still rewrites `merge` to `vmerge` cannot use `sudo ptz-update merge`. Install that merge archive once with the updater inside it:

```bash
cd /tmp
curl -fLO https://github.com/sacha/ptz-control/releases/download/merge/ptz-controller-app-merge.tar.gz
curl -fLO https://github.com/sacha/ptz-control/releases/download/merge/ptz-controller-app-merge.tar.gz.sha256
sha256sum -c ptz-controller-app-merge.tar.gz.sha256
tar -xzf ptz-controller-app-merge.tar.gz
dir=$(find . -maxdepth 1 -type d -name 'ptz-controller-app-merge*' | head -n1)
sudo python3 "$dir/image/ptz-update" --archive /tmp/ptz-controller-app-merge.tar.gz
```

The same archive can also be installed with the updater already on the Pi, because `--archive` does not look up a GitHub tag:

```bash
sudo ptz-update --archive /tmp/ptz-controller-app-merge.tar.gz
```

If the download, checksum, install, smoke check, or restart fails, or the update is interrupted, the previous application and unit files are put back and the service is started again when it had been running. The config file is not replaced. A private repository needs `PTZ_GITHUB_TOKEN` or `GITHUB_TOKEN` in the environment. The updater does not store that token.

A local archive works without GitHub:

```bash
sudo ptz-update --archive ptz-controller-app-v0.2.0.tar.gz

The archive needs its `.sha256` sidecar next to it. `ptz-update --archive` refuses a local archive that has no checksum file.
```

### Flash

Use Raspberry Pi Imager **2**. Imager 2 shows the Customisation tab when the OS list entry declares `init_format`. This image keeps official Trixie Lite cloud-init, so that value is `cloudinit-rpi`. Load the PTZ controller through the Imager manifest below. Opening the `.img.xz` with **Use custom** leaves `init_format` empty, and Imager 2 then skips Customisation. Imager 1.x writes `firstrun.sh`; Trixie applies cloud-init instead.

The manifest is a separate file from the disk image. In this repository it lives at `image/ptz-controller.rpi-imager-manifest` and points at the latest GitHub release image:

`https://github.com/sacha/ptz-control/releases/latest/download/ptz-controller-raspios-trixie-arm64-lite.img.xz`

A tagged image build also writes `ptz-controller.rpi-imager-manifest` next to the `.img.xz`, with that build's sizes and SHA256 hashes, and attaches it to the release. Prefer the release copy when it is there.

Load the manifest in Imager 2, then set Wi-Fi, SSH, username, and password:

1. Install Raspberry Pi Imager 2 from https://www.raspberrypi.com/software/.
2. Download `ptz-controller.rpi-imager-manifest` from the GitHub release, or use `image/ptz-controller.rpi-imager-manifest` from this repository.
3. Open that file. Double-clicking a `.rpi-imager-manifest` file opens it in Imager. You can also choose **App Options** → **Content Repository** → **Edit** → **Use custom file**, select the manifest, then **Apply & Restart**. Or start Imager with `rpi-imager --repo /path/to/ptz-controller.rpi-imager-manifest`.
4. On **Device**, choose the Pi model.
5. On **OS**, choose **PTZ Controller (Raspberry Pi OS Lite, 64-bit)**. Imager downloads the release image named in the manifest.
6. On **Storage**, choose the SD card.
7. On **Customisation**, set:
   - **User**: username and password
   - **Wi-Fi**: SSID and password, unless the Pi will use Ethernet
   - **Remote access**: enable SSH, with password or a public key
8. Write the card and wait for verification.

The stock `pi` account on this image is locked, so Imager requires a username and password before it writes.

If you already have the `.img.xz` on disk, write a local manifest that points at that file, then open the new manifest the same way:

```bash
python3 image/write-imager-manifest.py ptz-controller-raspios-trixie-arm64-lite.img.xz --local -o ptz-controller.rpi-imager-manifest
```

That command fills in the image size and SHA256. A v0.1.0 image built from an earlier commit still keeps the official cloud-init boot files, so a local manifest is enough to customise it. Rebuilding that image is unnecessary for Imager.

`dd` writes the image and leaves first-boot setup to the official Lite hooks. Apply Imager settings by writing the card through the manifest above.

```bash
xzcat ptz-controller-raspios-trixie-arm64-lite.img.xz | sudo dd of=/dev/sdX bs=4M status=progress conv=fsync
```

Replace `/dev/sdX` with the card. Confirm the device before you run it.

### Config before first boot

After the card is written, mount the FAT boot volume (often labeled `bootfs`) and copy your YAML to `ptz-controller.yaml` on that volume. On first boot, `ptz-firstboot` installs it to `/etc/ptz-controller/config.yaml` (mode `0660`, group `ptz`) and renames the boot file to `ptz-controller.yaml.installed` so a later edit of `/etc` is kept. You can also edit `/etc/ptz-controller/config.yaml` over SSH, from the debug page form or advanced YAML mode, or by restarting the service after a manual edit. Do not commit real addresses, proxy credentials, the web password, or the station secret. Set `web.password` to require a password on the debug page. A blank or omitted password leaves the page open and shows the no-password warning. For more than one Pi, set the same `station.secret` on every Pi.

The image is 64-bit Lite: Pi 3, 4, 5, and Zero 2 W. It is not a 32-bit image.

## What still needs the real panel and cameras

- Which mapped control is pan, tilt, twist, coarse and fine, and which action each labeled button should run. The measured codes and web UI labels are in [`docs/controller.md`](docs/controller.md) and `src/ptz_controller/data/logitech-g-farm-sim-side-panel.yaml`. The right stick button itself has no code; confirm which set is blue and which is red with `--dump-devices`.
- The sign of each axis (`invert`) and the resting raw value (`center`), if the stick does not sit on the kernel midpoint. The debug page can write `center` once the stick is plugged in and the axis code is set.
- The FTDI adapter's `by-id` path, which Pi it is plugged into (`station.serial_owner` and `serial_host`), and the baud and address each camera is actually set to.
- Whether a given camera honors Pelco-D or Pelco-P zoom speed `0x25`, VISCA speed caps, and FR7's preset numbering.
- Companion reachability from the Pi (HTTP API enabled, page/row/column).
- Confirm on a real Astra P1 that the Hollyland spreadsheet commands, including tracking on/off, behave as the camera expects, and that manual pan and tilt are ignored while tracking is on.
- The image build itself. The workflow is in the repo and was not executed in this environment.
- A real `ptz-update` on a Pi against a published release. The updater's checksum, config, and rollback paths are covered by unit tests.

## Tests

```bash
pytest
```

Unit tests cover the package-version rule (matching `pyproject.toml` and `ptz_controller.__version__`, refusing a release archive whose package version does not match the tag, and stamping merge and development archives with a non-release version), Pelco-D frame bytes (including the manual's worked example), Pelco-P frame bytes (including the published pan-left vector), VISCA serial frames, Generic versus Hollyland Astra P1 command lists, unset manufacturer and model loading as Generic, VISCA-over-IP header layout and sequence numbers, button dispatch with fake outputs and a fake HTTP opener, pan/tilt/zoom step buttons on every protocol, the speed mapper's stop-on-center behavior, center calibration, station packet bytes and the shared station secret, last-active arbitration and the hold that keeps a resting stick from cancelling a moving one, a remote packet becoming a Pelco-D frame on the serial owner, unauthenticated web requests being rejected when a password is set, a blank or missing password leaving the web UI open with the no-password warning, authenticated web requests being accepted, secrets omitted from config reads, two Pelco-D addresses sharing one serial open, the debug page saving YAML and form config, config backup download and restore, the local stylesheet and script, websocket live updates without page polling, reordered and deleted button bindings, button macros that send different actions to serial and VISCA-over-IP cameras, coarse and fine axis codes, a configurable fine-speed multiplier, config-form field and section tooltips, joystick detection, Farm Sim control labels, and named code dropdowns for that panel, joystick and serial debug views, `--dump-devices` printing axes when evdev returns AbsInfo tuples, a missing or wrong joystick path leaving the web UI up, Pelco-D, Pelco-P, and VISCA byte decoding, and `ptz-update` keeping the config, rejecting a bad checksum, installing the archive wheel, falling back to the source tree when that wheel is missing, reusing a valid virtual environment, skipping `daemon-reload` when unit files are unchanged, printing each step, restoring the previous application when the new one fails, and putting that install back after Ctrl-C. No hardware is required.

## License

No license is set in this repository yet.
