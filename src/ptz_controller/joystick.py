"""evdev listing and the open of the configured joystick.

Axis codes are not assumed. ``--dump-devices`` prints the kernel's names and
live values so the numbers in config.yaml come from this machine.
"""

from __future__ import annotations

import errno
import os
import select
import stat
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
                            f"KEY {_code_name(_key_names(ecodes), event.code)}({event.code})"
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
        problem = _configured_path_error(config.path)
        if problem:
            raise DeviceNotFound(problem)
        try:
            return evdev.InputDevice(config.path)
        except PermissionError as exc:
            raise DeviceNotFound(
                f"permission denied opening {config.path}; user needs the input group"
            ) from exc
        except OSError as exc:
            raise DeviceNotFound(_open_error(config.path, exc)) from exc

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
    for entry in caps.get(ecodes.EV_ABS, []):
        code, absolute = _abs_capability(entry)
        if absolute is None:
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
    key_names = _key_names(ecodes)
    for entry in caps.get(ecodes.EV_KEY, []):
        code = _capability_code(entry)
        print(f"  {code} {_code_name(key_names, code)}")
    if not caps.get(ecodes.EV_KEY):
        print("  (none)")
    print()


def _configured_path_error(path: str) -> str | None:
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return f"joystick path does not exist: {path}"
    except OSError as exc:
        return f"joystick path cannot be read: {path} ({exc})"
    if stat.S_ISDIR(info.st_mode):
        return (
            f"joystick path is a directory, not an evdev event node: {path}. "
            "use /dev/input/eventN or a /dev/input/by-id/...-event-joystick link"
        )
    resolved = os.path.realpath(path)
    node = os.path.basename(resolved)
    if not stat.S_ISCHR(info.st_mode) or not _is_event_node(node):
        shown = path if resolved == path else f"{path} -> {resolved}"
        return f"joystick path is not an evdev event node: {shown}"
    return None


def _is_event_node(name: str) -> bool:
    return name.startswith("event") and name[5:].isdigit()


def _open_error(path: str, exc: OSError) -> str:
    if exc.errno == errno.ENOTTY:
        return f"joystick path is not an evdev event node: {path} ({exc})"
    return f"could not open joystick {path}: {exc}"


def _capability_code(entry) -> int:
    """Return the integer event code from a capabilities() list entry.

    Default python-evdev KEY entries are ints. ABS entries are ``(code, AbsInfo)``
    because ``capabilities()`` defaults to ``absinfo=True``. Verbose mode uses
    ``(name, code)`` and, for ABS, ``((name, code), AbsInfo)``.
    """
    if isinstance(entry, tuple):
        first = entry[0]
        if isinstance(first, tuple):
            return int(first[-1])
        if isinstance(first, int):
            return first
        return int(entry[-1])
    return int(entry)


def _abs_capability(entry) -> tuple[int, object | None]:
    """Return ``(axis_code, AbsInfo or None)`` from an EV_ABS capabilities() entry."""
    code = _capability_code(entry)
    if isinstance(entry, tuple) and len(entry) > 1 and hasattr(entry[1], "min"):
        return code, entry[1]
    return code, None


def _key_names(ecodes) -> dict:
    """Joystick buttons are BTN_* codes, which live in bytype[EV_KEY] on this evdev."""
    bytype = getattr(ecodes, "bytype", None)
    if isinstance(bytype, dict) and ecodes.EV_KEY in bytype:
        return bytype[ecodes.EV_KEY]
    keys = getattr(ecodes, "keys", None)
    if isinstance(keys, dict):
        return keys
    return ecodes.KEY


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
