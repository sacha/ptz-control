# Controller

This page documents the Logitech G Farm Sim Vehicle Side Panel used as the PTZ controller. Linux reports that deck as `Mad Catz Saitek Side Panel Control Deck`, USB `0738:2218`. The measured codes live in `src/ptz_controller/data/logitech-g-farm-sim-side-panel.yaml`. When the connected or configured joystick is that model, the web config form chooses axis and button codes from dropdowns that show the control names below.

The recorded mappings name each physical control and its evdev code. Camera actions and pan, tilt, and zoom axis assignments are made in the config file. `config/config.example.yaml` leaves every axis code and every button code as `null`. A `null` code is a template and is ignored until a code is set.

Confirm live values on the Pi with `ptz-controller --dump-devices`. A code in config may be a decimal integer or an evdev name such as `ABS_X`.

## Stick

The panel has one stick. The stick reports three absolute axes at a time. Which three depends on the right stick button.

| Axis | Code | Indicator | Web UI label |
| --- | --- | --- | --- |
| `ABS_X` | 0 | blue | Stick ABS_X (blue indicator) |
| `ABS_Y` | 1 | blue | Stick ABS_Y (blue indicator) |
| `ABS_Z` | 2 | blue | Stick ABS_Z (blue indicator) |
| `ABS_RX` | 3 | red | Stick ABS_RX (red indicator) |
| `ABS_RY` | 4 | red | Stick ABS_RY (red indicator) |
| `ABS_RZ` | 5 | red | Stick ABS_RZ (red indicator) |

Pan, tilt, and zoom each have a coarse `code` and a fine `fine_code`. Either axis set can be assigned to coarse or fine. Fine motion uses `joystick.fine_speed` times coarse at the same deflection. Default `0.5` is half speed. A `code` of `null` disables the coarse axis. A `fine_code` of `null` disables the fine axis. A code must not be reused by another axis. On the same axis, the fine code must differ from the coarse code.

The last absolute event on a mapped coarse or fine code selects which set is driving. On the Joystick tab, each of pan, tilt, and zoom shows **Set** as `coarse` or `fine`, the coarse **Raw** value, the **Fine raw** value, the **Calibrated** value that is actually sent, and **Center**. When the live joystick is this panel, the Axis cell also shows the mapped control names for the coarse and fine codes.

The web form help for the three camera axes says:

- **pan**: left and right. Positive pan is camera right.
- **tilt**: up and down. Positive tilt is camera up.
- **zoom**: the twist axis on the side panel. Positive zoom is tele.

Set `invert` if the live value moves the camera the wrong way. `center` is the raw evdev value that means stopped. When it is `null`, the midpoint of the kernel min and max is used.

## Right stick button

The right button on the stick has no code of its own. It only toggles the stick mapping between the `_Y` set and the `_RY` set. This applies to all three stick axes, not only Y.

- Indicator blue: the stick reports `ABS_X`, `ABS_Y`, and `ABS_Z`.
- Indicator red: the stick reports `ABS_RX`, `ABS_RY`, and `ABS_RZ`.

Because that button has no code, it is absent from the bindable button list. The controller follows the axis codes that the stick is reporting.

## Red button on the stick

| Control | Code | Web UI label |
| --- | --- | --- |
| Red button on the stick | 715 | Red button on the stick |

This is a bindable button. Bind it in `buttons[]` like any other button code. The recorded mapping names the control and its code. The action is chosen in config.

## Scroll wheel

There is only one scroll wheel. Click, Up, and Down report as button codes.

| Control | Code | Web UI label |
| --- | --- | --- |
| Click | 712 | Scroll wheel Click |
| Up | 713 | Scroll wheel Up |
| Down | 714 | Scroll wheel Down |

Bind each code in `buttons[]` if that detent or click should run an action. The recorded mapping names the three scroll-wheel controls and their codes. The example config includes `dial-focus-far` and `dial-focus-near` templates with `code: null`; those templates stay unused until a code is set.

## Buttons 1-24

Buttons 1-10 and 11-16 are labeled on the panel. Buttons 17-21 are the next labeled group. Buttons 22-24 sit to the right of the stick.

| Label | Code | Web UI label |
| --- | --- | --- |
| 1 | 304 | Button 1 |
| 2 | 305 | Button 2 |
| 3 | 306 | Button 3 |
| 4 | 307 | Button 4 |
| 5 | 308 | Button 5 |
| 6 | 309 | Button 6 |
| 7 | 310 | Button 7 |
| 8 | 311 | Button 8 |
| 9 | 312 | Button 9 |
| 10 | 313 | Button 10 |
| 11 | 314 | Button 11 |
| 12 | 315 | Button 12 |
| 13 | 316 | Button 13 |
| 14 | 317 | Button 14 |
| 15 | 318 | Button 15 |
| 16 | 319 | Button 16 |
| 17 | 704 | Button 17 |
| 18 | 705 | Button 18 |
| 19 | 706 | Button 19 |
| 20 | 707 | Button 20 |
| 21 | 708 | Button 21 |
| 22 | 709 | Button 22 |
| 23 | 710 | Button 23 |
| 24 | 711 | Button 24 |

Each binding maps one code to a `ptz:`, `companion:`, or `macro:` action. The recorded mapping names buttons 1-24 and their codes. The action for each button is chosen in config. Two bindings cannot use the same code. Kernel auto-repeat is ignored.

On the Joystick tab, a binding with a code set appears in the Buttons table as **Name**, **Code**, **State** (`down` or `up`), and **Action**. When the live joystick is this panel, **Code** is shown as the decimal code and the mapped control name, for example `304 — Button 1`. Bindings whose code is still `null` stay hidden.

## Binding a control

On this panel, the config form lists the mapped names above. A configured code that is not in the map stays a plain value; change it in advanced YAML. Other joysticks keep typed code fields.

`edge` is when a binding fires: `press` or `down` on key down, `up` on release, `hold` on down and up. Lens actions need `edge: hold`, or `edge: press` with `pulse_ms`. The panel has no focus rocker and no iris wheel, so focus and iris are button actions.

The PTZ actions a binding can run are listed in the README under **Config reference**. A `ptz:` action is sent to the camera selected on that station. `ptz:select_camera` changes which camera this station sends to.
