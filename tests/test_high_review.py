"""Regression tests for the high-priority review findings."""

from __future__ import annotations

import json
import os
import pty
import socket
import threading
import time
import urllib.request
from types import SimpleNamespace

from evdev import ecodes
from evdev.device import AbsInfo

from ptz_controller.actions import ButtonBinding, Dispatcher, Macro, MacroStep
from ptz_controller.arbiter import RESTART_SILENCE_SECONDS, Arbiter
from ptz_controller.cameras import build_cameras
from ptz_controller.config import CameraConfig, SerialPortConfig, loads_config
from ptz_controller.protocols.base import Motion
from ptz_controller.runtime import LiveState
from ptz_controller.service import serve
from ptz_controller.station import StickOutput
from ptz_controller.station_proto import MotionPacket, decode, encode_motion, encode_poll

STATION_SECRET = "change-me-station"


class FakeStick:
    def __init__(self, path: str, values: dict[int, int]) -> None:
        self._rx, self._tx = socket.socketpair()
        self.fd = self._rx.fileno()
        self.path = path
        self.name = "Fake Panel"
        self.values = dict(values)
        self.events: list[SimpleNamespace] = []
        self.keys: set[int] = set()
        self.closed = False
        self._rx.setblocking(False)

    def absinfo(self, code):
        if code not in self.values:
            raise OSError(22, "Invalid argument")
        return AbsInfo(value=self.values[code], min=0, max=255, fuzz=0, flat=0, resolution=0)

    def active_keys(self):
        return list(self.keys)

    def read(self):
        try:
            self._rx.recv(64)
        except BlockingIOError:
            pass
        events = self.events
        self.events = []
        return events

    def push_abs(self, code: int, value: int) -> None:
        self.values[code] = value
        self.events.append(SimpleNamespace(type=ecodes.EV_ABS, code=code, value=value))
        self._tx.send(b"x")

    def push_key(self, code: int, value: int) -> None:
        if value:
            self.keys.add(code)
        else:
            self.keys.discard(code)
        self.events.append(SimpleNamespace(type=ecodes.EV_KEY, code=code, value=value))
        self._tx.send(b"x")

    def unplug(self) -> None:
        self.closed = True
        try:
            self._rx.close()
        except OSError:
            pass
        try:
            self._tx.close()
        except OSError:
            pass

    def close(self):
        if not self.closed:
            self.unplug()


class _Hub:
    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.pan = 0.0
        self.tilt = 0.0
        self.zoom = 0.0

    def set_iris(self, direction: int) -> None:
        self.calls.append(("iris", direction))

    def set_focus(self, direction: int) -> None:
        self.calls.append(("focus", direction))

    def move(self, pan: float, tilt: float, zoom: float) -> None:
        self.pan, self.tilt, self.zoom = pan, tilt, zoom
        self.calls.append(("move", pan, tilt, zoom))

    def stop_motion(self) -> None:
        self.pan = self.tilt = self.zoom = 0.0
        self.calls.append(("stop",))

    def motion_on_camera(self, camera, pan, tilt, zoom, focus, iris, *, active) -> None:
        self.calls.append(("motion", camera, pan, tilt, zoom, focus, iris, active))


def _move(station, seq, camera, *, active, pan=0.0, tilt=0.0, zoom=0.0):
    return MotionPacket(station, seq, camera, active, pan, tilt, zoom, 0, 0)


def _free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _free_udp_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _wait_until(predicate, timeout: float = 5.0, message: str = "condition not met"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except Exception:
            pass
        time.sleep(0.04)
    raise AssertionError(message)


def _state(port: int) -> dict:
    return json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state").read())


def _decoded(port: int) -> list[str]:
    payload = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/serial").read())
    return [event.get("decoded", "") for event in payload["events"]]


def _put_form(port: int, mapping: dict) -> None:
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/config.json",
        data=json.dumps(mapping).encode(),
        method="PUT",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request) as response:
        assert response.status == 204


def _owner_config(
    web_port: int,
    serial_path: str,
    udp_port: int,
    *,
    buttons: str = "buttons: []\n",
    extra_joystick: str = "",
) -> str:
    return f"""
joystick:
  name_contains: panel
  path: /dev/input/fake-a
  repeat_hz: 20
  pan: {{code: 0, deadzone: 0, expo: 0}}
  tilt: {{code: null, deadzone: 0, expo: 0}}
  zoom: {{code: null, deadzone: 0, expo: 0}}
{extra_joystick}serial:
  - {{port: {serial_path}, baud: 2400}}
cameras:
  - id: cam2
    protocol: pelco_d
    address: 2
    port: {serial_path}
default_camera: cam2
station:
  id: pi-1
  serial_owner: pi-1
  serial_host: 127.0.0.1
  serial_port: {udp_port}
  listen_host: 127.0.0.1
  hold_seconds: 0.2
  secret: change-me-station
web:
  enabled: true
  host: 127.0.0.1
  port: {web_port}
  password: change-me-web
{buttons}"""


def test_dispatcher_cancel_sends_pending_pulse_stops():
    hub = _Hub()
    dispatcher = Dispatcher(
        [
            ButtonBinding("nudge", 1, "press", "ptz:pan_up", pulse_ms=400, step=0.4),
            ButtonBinding("focus", 2, "press", "ptz:focus_far", pulse_ms=400),
        ],
        hub,
        companion=None,
        macros=[
            Macro(
                "bump",
                (MacroStep("cam2", "ptz:zoom_up", pulse_ms=400, step=0.3),),
            )
        ],
    )
    dispatcher.handle_key(1, 1, 0.0)
    dispatcher.handle_key(2, 1, 0.0)
    dispatcher._run_macro("bump", 0.0)
    dispatcher.cancel()
    assert ("stop",) in hub.calls
    assert ("focus", 0) in hub.calls
    assert ("motion", "cam2", 0.0, 0.0, 0.0, 0, 0, False) in hub.calls
    dispatcher.poll(1.0)
    assert hub.calls.count(("stop",)) == 1


def test_restarted_station_sequence_is_accepted():
    arbiter = Arbiter(0.4)
    assert arbiter.decide(_move("pi-2", 5, "cam", active=True, pan=1.0), 0.0)
    assert arbiter.decide(_move("pi-2", 1, "cam", active=True, pan=0.5), 0.1)
    assert arbiter.decide(_move("pi-2", 2, "cam", active=True, pan=0.4), 0.2)
    assert not arbiter.decide(_move("pi-2", 2, "cam", active=True, pan=0.3), 0.3)


def test_silent_station_sequence_history_is_cleared():
    arbiter = Arbiter(0.4)
    assert arbiter.decide(_move("pi-2", 9, "cam", active=True, pan=1.0), 0.0)
    later = RESTART_SILENCE_SECONDS + 0.1
    arbiter.note_station("pi-2", later)
    assert arbiter.decide(_move("pi-2", 3, "cam", active=True, pan=0.2), later)


def test_stick_output_clamps_axes_before_submit():
    live = LiveState(
        loads_config(
            """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
cameras:
  - {id: cam, protocol: pelco_d, address: 1, port: /dev/ttyUSB0}
default_camera: cam
"""
        ),
        "/tmp/unused-ptz.yaml",
    )
    sent: list[MotionPacket] = []
    stick = StickOutput(live, sent.append)
    stick.move(1.5, -1.7, 2.0)
    assert sent[-1].pan == 1.0
    assert sent[-1].tilt == -1.0
    assert sent[-1].zoom == 1.0
    encode_motion(sent[-1], STATION_SECRET)
    stick.motion_on_camera("cam", 1.5, 0.0, 0.0, 0, 0, active=True)
    encode_motion(sent[-1], STATION_SECRET)
    assert sent[-1].pan == 1.0


def test_serial_unplug_after_open_is_retried(monkeypatch):
    opened: list[object] = []

    class FakeSerial:
        fail_writes = False

        def __init__(self, port, baud, **_kwargs):
            self.port = port
            self.baud = baud
            opened.append(self)

        def write(self, data):
            if FakeSerial.fail_writes:
                raise OSError("serial unplugged")
            return len(data)

        def flush(self):
            if FakeSerial.fail_writes:
                raise OSError("serial unplugged")

        def close(self):
            return None

        @property
        def in_waiting(self):
            return 0

    monkeypatch.setattr("serial.Serial", FakeSerial)
    cameras = [
        CameraConfig("cam2", "pelco_d", 2, "", "/dev/ttyUSB0", 2400, 0, 63, 63, 3, 2),
        CameraConfig("cam3", "pelco_d", 3, "", "/dev/ttyUSB0", 2400, 0, 63, 63, 3, 2),
    ]
    bank = build_cameras(cameras, (SerialPortConfig("/dev/ttyUSB0", 2400),))
    try:
        bank.start()
        assert bank.devices["cam2"].ready
        assert bank.devices["cam3"].ready
        bank.devices["cam2"].apply(Motion(1, 0, 0), stop_axes=False)
        FakeSerial.fail_writes = True
        bank.apply_motion("cam2", 1.0, 0.0, 0.0, 0, 0, stop_axes=False)
        assert not bank.devices["cam2"].ready
        assert not bank.devices["cam3"].ready
        FakeSerial.fail_writes = False
        bank._last_ensure = 0.0
        bank.ensure_started()
        assert bank.devices["cam2"].ready
        assert bank.devices["cam3"].ready
        bank.devices["cam2"].apply(Motion(-1, 0, 0), stop_axes=False)
        assert len(opened) >= 2
    finally:
        bank.close()


def test_joystick_unplug_stops_a_moving_camera(tmp_path, monkeypatch):
    master, slave = pty.openpty()
    serial_path = os.ttyname(slave)
    os.close(slave)
    web_port = _free_port()
    udp_port = _free_udp_port()
    first = FakeStick("/dev/input/fake-a", {0: 128})
    second = FakeStick("/dev/input/fake-a", {0: 128})
    current = {"stick": first}

    monkeypatch.setattr(
        "ptz_controller.service.open_joystick",
        lambda config: current["stick"],
    )
    path = tmp_path / "config.yaml"
    path.write_text(_owner_config(web_port, serial_path, udp_port), encoding="utf-8")
    stop = threading.Event()
    thread = threading.Thread(target=serve, args=(str(path), stop), daemon=True)
    thread.start()
    try:
        _wait_until(
            lambda: _state(web_port)["axes"]["pan"]["raw"] == 128,
            message="joystick session did not publish pan",
        )
        first.push_abs(0, 255)
        _wait_until(
            lambda: any("pan right" in item for item in _decoded(web_port)),
            message="pan right was not written before unplug",
        )
        current["stick"] = second
        first.unplug()
        _wait_until(
            lambda: _decoded(web_port) and _decoded(web_port)[-1].endswith(" stop"),
            message="Pelco stop was not emitted after joystick unplug",
        )
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=3)
        os.close(master)
        first.close()
        second.close()


def test_reconnect_rereads_held_lens_keys(tmp_path, monkeypatch):
    master, slave = pty.openpty()
    serial_path = os.ttyname(slave)
    os.close(slave)
    web_port = _free_port()
    udp_port = _free_udp_port()
    first = FakeStick("/dev/input/fake-a", {0: 128})
    released = FakeStick("/dev/input/fake-a", {0: 128})
    held = FakeStick("/dev/input/fake-a", {0: 128})
    held.keys.add(300)
    current = {"stick": first}
    monkeypatch.setattr(
        "ptz_controller.service.open_joystick",
        lambda config: current["stick"],
    )
    buttons = """
buttons:
  - name: focus-far
    code: 300
    edge: hold
    action: ptz:focus_far
"""
    path = tmp_path / "config.yaml"
    path.write_text(
        _owner_config(web_port, serial_path, udp_port, buttons=buttons),
        encoding="utf-8",
    )
    stop = threading.Event()
    thread = threading.Thread(target=serve, args=(str(path), stop), daemon=True)
    thread.start()
    try:
        _wait_until(
            lambda: _state(web_port)["axes"]["pan"]["raw"] == 128,
            message="joystick session did not start",
        )
        first.push_key(300, 1)
        _wait_until(
            lambda: any("focus" in item for item in _decoded(web_port)),
            message="focus hold was not written",
        )
        current["stick"] = released
        first.unplug()
        _wait_until(
            lambda: _decoded(web_port) and "stop" in _decoded(web_port)[-1],
            message="lens stop was not emitted after unplug",
        )
        before = len(_decoded(web_port))
        _wait_until(
            lambda: _state(web_port)["axes"]["pan"]["raw"] == 128,
            message="joystick did not reconnect",
        )
        time.sleep(0.3)
        after_release = _decoded(web_port)[before:]
        assert not any("focus" in item for item in after_release)
        current["stick"] = held
        released.unplug()
        _wait_until(
            lambda: any("focus" in item for item in _decoded(web_port)[before:]),
            message="held focus was not restored after reconnect",
        )
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=3)
        os.close(master)
        first.close()
        released.close()
        held.close()


def test_camera_reload_stops_a_moving_camera(tmp_path, monkeypatch):
    master, slave = pty.openpty()
    serial_path = os.ttyname(slave)
    os.close(slave)
    web_port = _free_port()
    udp_port = _free_udp_port()
    stick = FakeStick("/dev/input/fake-a", {0: 128})
    monkeypatch.setattr("ptz_controller.service.open_joystick", lambda config: stick)
    path = tmp_path / "config.yaml"
    path.write_text(_owner_config(web_port, serial_path, udp_port), encoding="utf-8")
    stop = threading.Event()
    thread = threading.Thread(target=serve, args=(str(path), stop), daemon=True)
    thread.start()
    try:
        _wait_until(
            lambda: _state(web_port)["axes"]["pan"]["raw"] == 128,
            message="joystick session did not publish pan",
        )
        stick.push_abs(0, 255)
        _wait_until(
            lambda: any("pan right" in item for item in _decoded(web_port)),
            message="pan right was not written before reload",
        )
        mapping = json.loads(
            urllib.request.urlopen(f"http://127.0.0.1:{web_port}/api/config.json").read()
        )
        mapping["serial"][0]["baud"] = 4800
        _put_form(web_port, mapping)
        _wait_until(
            lambda: any(item.endswith(" stop") for item in _decoded(web_port)),
            message="camera reload did not emit a stop",
        )
        decoded = _decoded(web_port)
        last_pan = max(index for index, item in enumerate(decoded) if "pan " in item)
        last_stop = max(index for index, item in enumerate(decoded) if item.endswith(" stop"))
        assert last_stop > last_pan
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=3)
        os.close(master)
        stick.close()


def test_step_pulse_stop_survives_config_save(tmp_path, monkeypatch):
    master, slave = pty.openpty()
    serial_path = os.ttyname(slave)
    os.close(slave)
    web_port = _free_port()
    udp_port = _free_udp_port()
    stick = FakeStick("/dev/input/fake-a", {0: 128})
    monkeypatch.setattr("ptz_controller.service.open_joystick", lambda config: stick)
    buttons = """
buttons:
  - name: nudge
    code: 288
    edge: press
    action: ptz:pan_up
    step: 0.4
    pulse_ms: 800
"""
    path = tmp_path / "config.yaml"
    path.write_text(
        _owner_config(web_port, serial_path, udp_port, buttons=buttons),
        encoding="utf-8",
    )
    stop = threading.Event()
    thread = threading.Thread(target=serve, args=(str(path), stop), daemon=True)
    thread.start()
    try:
        _wait_until(
            lambda: _state(web_port)["buttons"] and _state(web_port)["buttons"][0]["code"] == 288,
            message="step button was not published",
        )
        stick.push_key(288, 1)
        _wait_until(
            lambda: any("pan right" in item for item in _decoded(web_port)),
            message="step pulse did not move the camera",
        )
        mapping = json.loads(
            urllib.request.urlopen(f"http://127.0.0.1:{web_port}/api/config.json").read()
        )
        mapping["joystick"]["repeat_hz"] = 15
        _put_form(web_port, mapping)
        _wait_until(
            lambda: _decoded(web_port) and _decoded(web_port)[-1].endswith(" stop"),
            message="config save dropped the step pulse stop",
        )
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=3)
        os.close(master)
        stick.close()


def test_failed_bind_reload_recovers_without_another_save(tmp_path, monkeypatch):
    web_port = _free_port()
    udp_port = _free_udp_port()
    blocked = _free_udp_port()
    stick = FakeStick("/dev/input/fake-a", {0: 128})
    monkeypatch.setattr("ptz_controller.service.open_joystick", lambda config: stick)
    path = tmp_path / "config.yaml"
    path.write_text(
        _owner_config(web_port, "/dev/ttyUSB-missing", udp_port),
        encoding="utf-8",
    )
    occupier = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    occupier.bind(("127.0.0.1", blocked))
    stop = threading.Event()
    thread = threading.Thread(target=serve, args=(str(path), stop), daemon=True)
    thread.start()
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.settimeout(0.4)
    try:
        _wait_until(
            lambda: _state(web_port)["control_enabled"] is True,
            message="control did not start",
        )
        _wait_until(
            lambda: _probe_owner(probe, udp_port),
            message="serial owner did not answer a poll",
        )
        mapping = json.loads(
            urllib.request.urlopen(f"http://127.0.0.1:{web_port}/api/config.json").read()
        )
        mapping["station"]["serial_port"] = blocked
        _put_form(web_port, mapping)
        time.sleep(0.4)
        occupier.close()
        _wait_until(
            lambda: _probe_owner(probe, blocked),
            timeout=6.0,
            message="control did not recover after the bind conflict cleared",
        )
        assert thread.is_alive()
    finally:
        probe.close()
        try:
            occupier.close()
        except OSError:
            pass
        stop.set()
        thread.join(timeout=3)
        stick.close()


def _probe_owner(probe: socket.socket, port: int) -> bool:
    probe.sendto(encode_poll("pi-2", 0, STATION_SECRET), ("127.0.0.1", port))
    try:
        data, _addr = probe.recvfrom(2048)
    except TimeoutError:
        return False
    return data.startswith(b"PTZ1")


def test_fine_speed_above_one_does_not_crash_remote_station(tmp_path, monkeypatch):
    web_port = _free_port()
    owner_port = _free_udp_port()
    stick = FakeStick("/dev/input/fake-a", {0: 128, 3: 128})
    monkeypatch.setattr("ptz_controller.service.open_joystick", lambda config: stick)
    owner = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    owner.bind(("127.0.0.1", owner_port))
    owner.settimeout(0.5)
    path = tmp_path / "config.yaml"
    path.write_text(
        f"""
joystick:
  name_contains: panel
  path: /dev/input/fake-a
  repeat_hz: 20
  fine_speed: 1.5
  pan: {{code: 0, fine_code: 3, deadzone: 0, expo: 0}}
  tilt: {{code: null, deadzone: 0, expo: 0}}
  zoom: {{code: null, deadzone: 0, expo: 0}}
cameras:
  - id: astra
    protocol: visca_ip
    host: 192.0.2.40
    port: 52381
default_camera: astra
station:
  id: pi-2
  serial_owner: pi-1
  serial_host: 127.0.0.1
  serial_port: {owner_port}
  listen_host: 127.0.0.1
  hold_seconds: 0.2
  secret: change-me-station
web:
  enabled: true
  host: 127.0.0.1
  port: {web_port}
  password: change-me-web
buttons: []
""",
        encoding="utf-8",
    )
    stop = threading.Event()
    thread = threading.Thread(target=serve, args=(str(path), stop), daemon=True)
    thread.start()
    try:
        _wait_until(
            lambda: _state(web_port)["axes"]["pan"]["raw"] == 128,
            message="remote joystick session did not start",
        )
        stick.push_abs(3, 255)
        packet = None
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            try:
                data, _addr = owner.recvfrom(2048)
            except TimeoutError:
                continue
            try:
                message = decode(data, STATION_SECRET)
            except ValueError:
                continue
            if isinstance(message, MotionPacket) and message.active:
                packet = message
                break
        assert packet is not None
        assert -1.0 <= packet.pan <= 1.0
        encode_motion(packet, STATION_SECRET)
        assert thread.is_alive()
    finally:
        stop.set()
        thread.join(timeout=3)
        owner.close()
        stick.close()
