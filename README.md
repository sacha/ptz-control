# ptz-controller

Headless PTZ controller for a Raspberry Pi. A USB joystick drives one or more cameras, and the panel's buttons either run a local camera function or press a button in [Bitfocus Companion](https://companion.free/).

The Pi image is Raspberry Pi OS Lite (64-bit, no desktop). The process is a systemd service. There is no GUI.

## Architecture

```
joystick (evdev)
    |  axes -> deadzone, expo, repeat while held, one stop on center
    |  buttons -> binding
    v
OutputHub  ----> Pelco-D over serial
           ----> VISCA over serial
           ----> VISCA over IP (UDP)
           \--> Companion HTTP (button bindings only)
```

`CameraControl` in `src/ptz_controller/protocols/base.py` is the extension point. Pelco-D and VISCA implement it. Another protocol is a new class with the same methods, constructed from `build_outputs` when its config block is enabled. Outputs that are enabled all receive the same move, stop, and button action.

The stick repeat and the button dispatch do not share a transport. Companion calls run on a side thread so a slow HTTP response does not stall pan and tilt.

## Hardware this was written for

**Joystick.** Logitech G Farm Sim Vehicle Side Panel (the Heavy Equipment side panel, previously Saitek). Logitech's product page describes one loader stick with vertical, horizontal, and twist axes, a mode switch that the game uses to double those axes, and 25 or more buttons:

https://www.logitechg.com/en-gb/shop/p/farm-simulator-side-panel

A 2020 hands-on report of the same panel matches that and adds the details that matter here: the twist is a third axis, the lower-left dial sends a button per detent in each direction, and the four switch-shaped keys are momentary buttons, not maintained switches. https://forum.keyboardmaestro.com/t/logitech-heavy-equipment-side-panel-the-ultimate-customized-usb-input-device/18668

SDL identifies that deck as USB `0738:2218` (`USB_PRODUCT_MADCATZ_SAITEK_SIDE_PANEL_CONTROL_DECK` in `src/joystick/usb_ids.h`). That id does not include a Linux evdev axis map. None was found, so this repo does not ship axis or button numbers as if they had been measured. Confirm them with `--dump-devices`.

The panel has no focus rocker and no iris wheel. Focus and iris are button actions. The dial is two button codes, not an axis. The mode switch is not three extra hardware axes.

**Serial adapter.** The DTECH DT-5119 (Amazon ASIN B076WVFXN8, https://a.co/d/0ajhVoqn) is a USB to RS-422/RS-485 cable with an **FTDI FT232**. Raspberry Pi OS drives that with `ftdi_sio`, so it shows up as `/dev/ttyUSB*` and, stably, as `/dev/serial/by-id/usb-FTDI_FT232R_USB_UART_<serial>-if00-port0`. The config accepts either path. Nothing in the image is tied to one adapter serial number.

## Joystick mapping

On the Pi, as a user in the `input` group (the service user `ptz` is):

```bash
ptz-controller --dump-devices
```

That prints each evdev device's name, USB id, axis codes with min/max/value, button codes, serial `by-id` links, and then live values until Ctrl-C. Move one axis, note which code changes, and write that code into `joystick.pan`, `joystick.tilt`, or `joystick.zoom`. Do the same for each button. A code may be a decimal integer from that listing or an evdev name such as `ABS_X` once you have seen which name it is.

`name_contains` selects the device by the evdev name. Prefer `path` set to a `/dev/input/by-id/...-event-joystick` link if more than one device matches. Event numbers change across boots.

While any shaped axis is outside center, speed commands are repeated at `joystick.repeat_hz`. The first return to center sends one stop. Sitting still does not send stops. `deadzone` is a fraction of half the reported axis range, after the value is normalized from the kernel's min and max. `expo` is 0 for linear and 1 for a cubic curve, applied after the deadzone is scaled out. `invert` flips the sign before that.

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

The service user is `ptz`, with supplementary groups `dialout` and `input`. `Restart=on-failure` and `RestartSec=2`. A missing joystick or serial device is retried inside the process. A bad config exits 78, and systemd restarts until the file is fixed.

The example config leaves every output disabled and every code null, so a first boot does not move a camera and does not contain a secret.

## Config reference

See `config/config.example.yaml` for the file the image installs. Top-level keys are `joystick`, `outputs`, `companion`, and `buttons`.

| Key | Meaning |
| --- | --- |
| `joystick.name_contains` | Case-insensitive substring of the evdev name. |
| `joystick.path` | Evdev path. Wins over the name match. |
| `joystick.repeat_hz` | Repeat rate for held stick motion and held iris/focus. |
| `joystick.pan` / `tilt` / `zoom` | `code`, `invert`, `deadzone`, `expo`. `code: null` disables that axis. |
| `outputs.pelco_serial` | `enabled`, `port`, `baud` (default 2400), `address` 1..255, speed limits. |
| `outputs.visca_serial` | `enabled`, `port`, `baud` (default 9600), `address` 1..7, speed limits. |
| `outputs.visca_ip` | `enabled`, `host`, `port` (default 52381), speed limits. Address byte is always 0x81. |
| `companion.connections.<name>` | `host`, `port` (default 8000), `scheme`, optional `authorization` header. |
| `companion.actions.<id>` | `connection`, `page`, `row`, `column`, `endpoint` (`press`, `down`, `up`, `rotate-left`, `rotate-right`). |
| `buttons[]` | `name`, `code`, `edge`, `action`, and sometimes `preset` or `pulse_ms`. |

`action` is `companion:<id>` or `ptz:<name>`. Two bindings cannot use the same code. A null code is a template and is ignored. Enabling both serial outputs on the same port is rejected.

`edge` is when the binding fires: `press` or `down` on key down, `up` on release, `hold` on down and up. Kernel auto-repeat (value 2) is ignored. A Companion `hold` binding sends `/down` and then `/up`. Other Companion edges send the action's `endpoint`.

PTZ actions:

| Action | Behavior |
| --- | --- |
| `preset_recall`, `preset_store`, `preset_clear` | Require `preset`. Pelco uses 1..255. VISCA sends the byte as given, 0..127. |
| `wb_auto` | Auto white balance. |
| `wb_one_push` | VISCA only. Pelco-D has no standard one-push trigger, so nothing is sent. |
| `iris_open`, `iris_close`, `focus_far`, `focus_near` | `edge: hold`, or `edge: press` with `pulse_ms`. Stop is sent on release or when the pulse ends. |
| `iris_auto` | Pelco auto iris, VISCA full auto exposure. |
| `focus_auto`, `focus_manual`, `focus_one_push` | VISCA. Pelco-D has no standard opcode for these; they are not sent. |
| `menu_toggle`, `menu_on`, `menu_off` | VISCA menu on/off. Pelco recalls preset 95 (Spectra SET 95), which does not take on/off. |
| `home` | VISCA pan/tilt home. Pelco "go to zero pan" (extended command data `0x22`), which zeros pan only. |

These are the RM-IP500-style functions the side panel can actually drive: stick for pan, tilt, and zoom, and buttons for preset, white balance, iris, focus, menu, and home. The RM-IP500's iris, focus, and zoom knobs are not on this panel, so iris and focus are buttons.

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
| Focus one-push | `01 04 18 01 FF` |
| Iris open / close / stop | `01 04 0B 02 / 03 / 00 FF` |
| WB auto / one-push mode | `01 04 35 00 / 03 FF` |
| WB one-push trigger | `01 04 10 05 FF` |
| Memory reset / set / recall | `01 04 3F 00 / 01 / 02 pp FF` |
| Menu on / off | `01 06 06 02 / 03 FF` |
| AE auto (iris auto action) | `01 04 39 00 FF` |

Pan direction `pp` is `01` left, `02` right, `03` stop. Tilt direction `tt` is `01` up, `02` down, `03` stop. Default speed caps are Sony's `0x18` pan and `0x14` tilt. One-push white balance sends the mode packet and then the trigger. Inquiries are not polled. The IP encoder accepts inquiry payload type `0x0110` for a later caller.

ILME-FR7 stores preset N as byte N-1 (0..63). Classic VISCA often uses `0p` with p = 0..15 and treats 1 as the first user preset. The binding's `preset` is the byte that goes on the wire. Set it to what your camera expects.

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

The workflow `.github/workflows/image.yml` runs on `workflow_dispatch` and on tags `v*`. It does not run on pull requests. Pull requests run `.github/workflows/ci.yml` (ruff and pytest) only.

The image job downloads the published **Raspberry Pi OS Lite 64-bit (Debian 13 / Trixie, 2026-12-18)** image:

`https://downloads.raspberrypi.com/raspios_lite_arm64/images/raspios_lite_arm64-2026-12-18/2026-12-18-raspios-trixie-arm64-lite.img.xz`

SHA256 `f825dceb1d0e3429b920a51cd21fb41a20d806e1f4c13290830c320729cc9ccf`, also checked against the `.sha256` file next to the image. `image/build-image.sh` extends the root partition, chroots with `qemu-aarch64-static`, and installs this package into a venv that uses the image's `python3-evdev`, `python3-serial`, `python3-yaml`, and `python3-systemd`. It enables `ptz-controller.service` and `ptz-firstboot.service`. It does not set a password, an SSH key, or a Companion token. The stock first-boot user and resize hooks are left in place, so Raspberry Pi Imager can still set the user, Wi-Fi, and SSH.

Tag builds also attach `dist/ptz-controller-raspios-trixie-arm64-lite.img.xz` to the GitHub release. Workflow-dispatch builds upload it as an artifact (kept 14 days).

This image build was **not** executed here. CI unit tests were. The first real image build is the GitHub Actions run.

### Flash

Raspberry Pi Imager: choose **Use custom**, select the `.img.xz`, and use Imager's own settings for the username, Wi-Fi, and SSH. The base is official Lite, so those settings still apply. `dd` also works:

```bash
xzcat ptz-controller-raspios-trixie-arm64-lite.img.xz | sudo dd of=/dev/sdX bs=4M status=progress conv=fsync
```

Replace `/dev/sdX` with the card. Confirm the device before you run it.

### Config before first boot

After the card is written, mount the FAT boot volume (often labeled `bootfs`) and copy your YAML to `ptz-controller.yaml` on that volume. On first boot, `ptz-firstboot` installs it to `/etc/ptz-controller/config.yaml` (mode `0640`, group `ptz`) and renames the boot file to `ptz-controller.yaml.installed` so a later edit of `/etc` is kept. You can also edit `/etc/ptz-controller/config.yaml` over SSH and restart the service. Do not commit real addresses or proxy credentials.

The image is 64-bit Lite: Pi 3, 4, 5, and Zero 2 W. It is not a 32-bit image.

## What still needs the real panel and cameras

- Which evdev code is pan, tilt, twist, and each button, including the dial's two directions and the stick's mode switch.
- The sign of each axis (`invert`).
- The FTDI adapter's `by-id` path and the baud the cameras are actually set to.
- Whether a given camera honors Pelco zoom speed `0x25`, VISCA speed caps, and FR7's preset numbering.
- Companion reachability from the Pi (HTTP API enabled, page/row/column).

## Tests

```bash
pytest
```

Unit tests cover Pelco-D frame bytes (including the manual's worked example), VISCA serial frames, VISCA-over-IP header layout and sequence numbers, button dispatch with fake outputs and a fake HTTP opener, and the speed mapper's stop-on-center behavior. No hardware is required.

## License

No license is set in this repository yet.
