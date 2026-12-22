"""evdev listing and the open of the configured joystick.

Axis codes are not assumed. ``--dump-devices`` prints the kernel's names and
live values so the numbers in config.yaml come from this machine.
"""

from __future__ import annotations

import os
import select
from pathlib import Path

from ptz_controller.config import JoystickConfig


class DeviceNotFound(Exception):
    pass


def dump_devices(only_path: str | None = None) -> int:
    try:
        import evdev
        from evdev import ecodes
    except ImportError:
        print("evdev is not installed; install the package to read joystick devices")
        return 1

    print("serial ports:")
    serial_root = Path("/dev/serial/by-id")
    if serial_root.is_dir():
        found = False
        for entry in sorted(serial_root.iterdir()):
            found = True
            print(f"  {entry} -> {entry.resolve()}")
        if not found:
            print("  (none)")
    else:
        print("  /dev/serial/by-id is not present")
    print()
    print(
        "Axis codes below are what this kernel reports. Deflect one axis at a time and "
        "copy that code into config. This program does not guess pan, tilt, or zoom."
    )
    print()

    paths = [only_path] if only_path else evdev.list_devices()
    devices = []
    for path in paths:
        try:
            devices.append(evdev.InputDevice(path))
        except PermissionError:
            print(f"--- {path}")
            print("  permission denied; add this user to the input group or run with that group")
            continue
        except OSError as exc:
            print(f"--- {path}")
            print(f"  could not open: {exc}")
            continue

    if not devices:
        print("no evdev devices opened")
        return 1

    by_id = _by_id_links()
    live: list[evdev.InputDevice] = []
    for device in devices:
        _print_device(device, by_id, ecodes)
        caps = device.capabilities()
        has_abs = ecodes.EV_ABS in caps
        if only_path or has_abs:
            live.append(device)
        else:
            device.close()

    if not live:
        print("no absolute-axis device to follow")
        return 0

    print()
    print(f"live values from {len(live)} device(s); Ctrl-C to stop")
    for device in live:
        os.set_blocking(device.fd, False)
    fds = {device.fd: device for device in live}
    try:
        while True:
            readable, _, _ = select.select(list(fds), [], [], 0.5)
            for fd in readable:
                device = fds[fd]
                try:
                    events = list(device.read())
                except OSError as exc:
                    print(f"device gone path={device.path} error={exc}")
                    fds.pop(fd, None)
                    continue
                for event in events:
                    if event.type == ecodes.EV_ABS:
                        print(
                            f"ABS {_code_name(ecodes.ABS, event.code)}({event.code})"
                            f"={event.value} path={device.path}"
                        )
                    elif event.type == ecodes.EV_KEY:
                        print(
                            f"KEY {_code_name(ecodes.KEY, event.code)}({event.code})"
                            f"={event.value} path={device.path}"
                        )
            if not fds:
                break
    except KeyboardInterrupt:
        print()
    finally:
        for device in live:
            device.close()
    return 0


def open_joystick(config: JoystickConfig):
    import evdev

    if config.path:
        if not os.path.exists(config.path):
            raise DeviceNotFound(f"joystick path does not exist: {config.path}")
        try:
            return evdev.InputDevice(config.path)
        except PermissionError as exc:
            raise DeviceNotFound(
                f"permission denied opening {config.path}; user needs the input group"
            ) from exc

    if not config.name_contains:
        raise DeviceNotFound("set joystick.path or joystick.name_contains")

    chosen = None
    descriptions = []
    for path in evdev.list_devices():
        try:
            device = evdev.InputDevice(path)
        except (OSError, PermissionError) as exc:
            descriptions.append(f"{path} ({exc})")
            continue
        descriptions.append(f"{path} name={device.name!r}")
        if config.name_contains.lower() in (device.name or "").lower():
            if chosen is not None:
                chosen.close()
                device.close()
                raise DeviceNotFound(
                    f"more than one device matches {config.name_contains!r}; set joystick.path. "
                    + "; ".join(descriptions)
                )
            chosen = device
        else:
            device.close()
    if chosen is None:
        raise DeviceNotFound(
            f"no device name contains {config.name_contains!r}. seen: " + "; ".join(descriptions)
        )
    return chosen


def _print_device(device, by_id: dict[str, str], ecodes) -> None:
    info = device.info
    print(f"--- {device.path}")
    print(f"name: {device.name}")
    link = by_id.get(os.path.realpath(device.path))
    if link:
        print(f"by-id: {link}")
    print(
        f"vendor: {info.vendor:04x} product: {info.product:04x} "
        f"bustype: {info.bustype:04x} version: {info.version:04x}"
    )
    caps = device.capabilities()
    print("axes:")
    for code in caps.get(ecodes.EV_ABS, []):
        try:
            absolute = device.absinfo(code)
        except OSError as exc:
            print(f"  {code} {_code_name(ecodes.ABS, code)} unreadable ({exc})")
            continue
        print(
            f"  {code} {_code_name(ecodes.ABS, code)} "
            f"min={absolute.min} max={absolute.max} value={absolute.value} "
            f"flat={absolute.flat} fuzz={absolute.fuzz}"
        )
    print("buttons:")
    for code in caps.get(ecodes.EV_KEY, []):
        print(f"  {code} {_code_name(ecodes.KEY, code)}")
    if not caps.get(ecodes.EV_KEY):
        print("  (none)")
    print()


def _code_name(table: dict, code: int) -> str:
    name = table.get(code, "")
    if isinstance(name, (list, tuple)):
        return name[0] if name else ""
    return str(name)


def _by_id_links() -> dict[str, str]:
    links: dict[str, str] = {}
    root = Path("/dev/input/by-id")
    if not root.is_dir():
        return links
    for entry in root.iterdir():
        try:
            links[os.path.realpath(entry)] = str(entry)
        except OSError:
            continue
    return links
