"""Regression tests for remaining medium and low review findings."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from ptz_controller.actions import ButtonBinding, Dispatcher, Macro, MacroStep
from ptz_controller.arbiter import RESTART_SILENCE_SECONDS, Arbiter
from ptz_controller.cameras import CameraBank
from ptz_controller.config import ConfigError, load_config, save_config_text, update_axis_center
from ptz_controller.protocols.base import Motion
from ptz_controller.protocols.pelco_d import PelcoD
from ptz_controller.protocols.visca import ViscaSerial
from ptz_controller.protocols.visca_ip import ViscaIP
from ptz_controller.runtime import LiveState
from ptz_controller.service import _AsyncTrigger
from ptz_controller.station import ACTION_COPIES, StickOutput
from ptz_controller.station_proto import ActionPacket, MotionPacket, decode, encode_motion
from ptz_controller.web import _handler

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "config.example.yaml"


class _Companion:
    def __init__(self):
        self.calls = []

    def trigger(self, action_id, endpoint=None):
        self.calls.append((action_id, endpoint))


class _Hub:
    def __init__(self):
        self.calls = []
        self.pan = 0.0
        self.tilt = 0.0
        self.zoom = 0.0

    def preset_recall(self, preset):
        self.calls.append(("recall", preset))

    def set_iris(self, direction):
        self.calls.append(("iris", direction))

    def set_focus(self, direction):
        self.calls.append(("focus", direction))

    def move(self, pan, tilt, zoom):
        self.pan, self.tilt, self.zoom = pan, tilt, zoom
        self.calls.append(("move", pan, tilt, zoom))

    def stop_motion(self):
        self.pan = self.tilt = self.zoom = 0.0
        self.calls.append(("stop",))

    def motion_on_camera(self, camera, pan, tilt, zoom, focus, iris, *, active):
        self.calls.append(("motion", camera, pan, tilt, zoom, focus, iris, active))

    def action_on_camera(self, camera, name, arg):
        self.calls.append(("action", camera, name, arg))

    def select_camera(self, camera):
        self.calls.append(("select", camera))


def test_overlapping_iris_holds_keep_the_first_button():
    hub = _Hub()
    dispatcher = Dispatcher(
        [
            ButtonBinding("open", 21, "hold", "ptz:iris_open"),
            ButtonBinding("close", 22, "hold", "ptz:iris_close"),
        ],
        hub,
        _Companion(),
    )
    dispatcher.handle_key(21, 1, now=0)
    dispatcher.handle_key(22, 1, now=0.1)
    dispatcher.handle_key(22, 0, now=0.2)
    dispatcher.handle_key(21, 0, now=0.3)
    assert hub.calls == [("iris", 1), ("iris", -1), ("iris", 1), ("iris", 0)]


def test_config_save_keeps_mode_and_group(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    path.chmod(0o660)
    save_config_text(path, path.read_text(encoding="utf-8"))
    assert path.stat().st_mode & 0o777 == 0o660


def test_companion_up_is_kept_when_the_queue_is_full():
    started = threading.Event()
    release = threading.Event()

    class _Slow:
        def __init__(self):
            self.calls = []

        def trigger(self, action_id, endpoint=None):
            started.set()
            release.wait(2)
            self.calls.append((action_id, endpoint))

    client = _Slow()
    trigger = _AsyncTrigger(client)
    try:
        trigger.trigger("held", endpoint="down")
        assert started.wait(1)
        for index in range(40):
            trigger.trigger(f"press-{index}")
        trigger.trigger("held", endpoint="up")
        release.set()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and ("held", "up") not in client.calls:
            time.sleep(0.01)
        assert ("held", "up") in client.calls
    finally:
        release.set()
        trigger.close()


def test_one_shot_actions_are_repeated_with_the_same_sequence():
    sent = []
    live = LiveState(load_config(EXAMPLE), EXAMPLE)
    stick = StickOutput(live, sent.append)
    stick.home()
    assert len(sent) == ACTION_COPIES
    assert all(isinstance(packet, ActionPacket) for packet in sent)
    assert {packet.seq for packet in sent} == {sent[0].seq}
    assert {packet.action for packet in sent} == {"home"}


def test_visca_ip_start_is_idempotent_and_retries_each_datagram():
    sockets = []

    class _Socket:
        def __init__(self):
            self.sent = []
            self.closed = False
            sockets.append(self)

        def sendto(self, data, address):
            self.sent.append((bytes(data), address))

        def close(self):
            self.closed = True

    camera = ViscaIP("192.0.2.40", 52381, socket_factory=_Socket)
    camera.start()
    camera.start()
    assert len(sockets) == 1
    camera.preset_recall(1)
    assert sockets[0].sent[0][0][:2] == bytes.fromhex("0200")
    assert len(sockets[0].sent) == 6


def test_macro_waits_for_a_pulse_before_the_next_step():
    hub = _Hub()
    dispatcher = Dispatcher(
        [ButtonBinding("scene", 11, "press", "macro:pulse")],
        hub,
        _Companion(),
        [
            Macro(
                "pulse",
                (
                    MacroStep("cam2", "ptz:focus_far", pulse_ms=80),
                    MacroStep("cam2", "ptz:home"),
                ),
            )
        ],
    )
    dispatcher.handle_key(11, 1, now=0)
    assert hub.calls == [("motion", "cam2", 0.0, 0.0, 0.0, 1, 0, True)]
    dispatcher.poll(0.05)
    assert ("action", "cam2", "home", 0) not in hub.calls
    dispatcher.poll(0.09)
    assert hub.calls[-2] == ("motion", "cam2", 0.0, 0.0, 0.0, 0, 0, False)
    assert hub.calls[-1] == ("action", "cam2", "home", 0)


def test_decode_rejects_axes_outside_the_documented_range():
    packet = MotionPacket("a", 1, "cam", True, 0.5, 0.0, 0.0, 0, 0)
    encoded = bytearray(encode_motion(packet, "s"))
    encoded[-8:-6] = (20000).to_bytes(2, "big", signed=True)
    with pytest.raises(ValueError, match="axis out of range"):
        decode(bytes(encoded), "s")


def test_silent_station_sequence_history_is_pruned():
    arbiter = Arbiter(0.4)
    packet = MotionPacket("a", 1, "cam", True, 1.0, 0.0, 0.0, 0, 0)
    assert arbiter.decide(packet, 0.0)
    assert ("a", "cam") in arbiter._seq
    later = MotionPacket("b", 1, "cam", True, -1.0, 0.0, 0.0, 0, 0)
    assert arbiter.decide(later, RESTART_SILENCE_SECONDS + 0.1)
    assert ("a", "cam") not in arbiter._seq


def test_center_edit_ignores_a_quoted_hash():
    text = (
        "joystick:\n  name_contains: \"panel #1\"\n  pan:\n    code: null\n"
        "    deadzone: 0.1\n    expo: 0\n    center: 3\n  tilt:\n    code: null\n"
    )
    updated = update_axis_center(text, "pan", 42)
    assert 'name_contains: "panel #1"' in updated
    assert "center: 42" in updated
    assert "center: 3" not in updated


def test_preset_save_requires_hold_and_protocol_preset_range(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
cameras:
  - {id: cam, protocol: pelco_d, address: 1, port: /dev/ttyUSB0}
buttons:
  - {name: save, code: 40, edge: press, action: ptz:preset_save}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="needs edge: hold"):
        load_config(path)
    path.write_text(
        """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
cameras:
  - {id: cam, protocol: pelco_d, address: 1, port: /dev/ttyUSB0}
buttons:
  - {name: recall, code: 41, edge: press, action: ptz:preset_recall, preset: 0}
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="1..255"):
        load_config(path)


def test_queued_action_runs_when_the_camera_becomes_ready():
    class _Cam:
        name = "cam"

        def __init__(self):
            self.ready = False
            self.recalled = []

        def start(self):
            self.ready = True

        def close(self):
            self.ready = False

        def preset_recall(self, preset):
            self.recalled.append(preset)

        def apply(self, _motion, stop_axes=False):
            return None

    camera = _Cam()
    bank = CameraBank({"cam": camera})
    bank.apply_action("cam", "preset_recall", 4)
    assert camera.recalled == []
    bank.ensure_started()
    assert camera.recalled == [4]


def test_visca_idle_stop_does_not_repeat_zoom_stop():
    camera = ViscaSerial(address=1, writer=(frames := []).append)
    camera.apply(Motion(), stop_axes=True)
    frames.clear()
    camera.apply(Motion(), stop_axes=True)
    zoom_stops = [frame for frame in frames if frame[1:4] == b"\x01\x04\x07"]
    assert zoom_stops == []


def test_pelco_zoom_speed_is_resent_after_a_failed_write():
    frames = []
    fail = {"once": True}

    def writer(frame):
        if fail["once"]:
            fail["once"] = False
            raise OSError("unplugged")
        frames.append(frame)

    camera = PelcoD(address=1, writer=writer, zoom_speed_max=3)
    with pytest.raises(OSError):
        camera.apply(Motion(zoom=1))
    camera.apply(Motion(zoom=1))
    assert frames[0] == bytes.fromhex("ff010025000329")


def test_serial_limit_endpoint_changes_only_that_field(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    live = LiveState(load_config(path), path)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(live))
    thread = threading.Thread(target=lambda: httpd.serve_forever(poll_interval=0.2), daemon=True)
    thread.start()
    port = httpd.server_address[1]
    try:
        before = path.read_text(encoding="utf-8")
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/serial-limit",
            data=json.dumps({"serial_limit": 25}).encode(),
            method="PUT",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request) as response:
            assert response.status == 204
        loaded = load_config(path)
        assert loaded.web.serial_limit == 25
        assert loaded.web.password == "change-me-web"
        assert loaded.station is not None
        assert loaded.station.secret == "change-me-station"
        assert loaded.joystick.fine_speed == load_config(EXAMPLE).joystick.fine_speed
        assert "serial_limit: 25" in path.read_text(encoding="utf-8")
        assert before != path.read_text(encoding="utf-8")
        page = urllib.request.urlopen(f"http://127.0.0.1:{port}/app.js").read().decode()
        assert "Astra P1 uses 0 to 254" in page
        assert "/api/serial-limit" in page
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_local_archive_without_sidecar_is_rejected(tmp_path):
    import importlib.machinery
    import importlib.util

    updater = Path(__file__).resolve().parents[1] / "image" / "ptz-update"
    loader = importlib.machinery.SourceFileLoader("ptz_update_remaining", str(updater))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    archive = tmp_path / "ptz-controller-app-v0.0.0.tar.gz"
    archive.write_bytes(b"not-an-archive")
    with pytest.raises(module.UpdateError, match="missing SHA256 sidecar"):
        module.verify_local_archive(archive)


def test_preset_save_press_edge_does_not_arm_the_modifier():
    hub = _Hub()
    dispatcher = Dispatcher(
        [
            ButtonBinding("save", 40, "press", "ptz:preset_save"),
            ButtonBinding("recall", 41, "press", "ptz:preset_recall", preset=4),
        ],
        hub,
        _Companion(),
    )
    dispatcher.handle_key(40, 1, now=0)
    dispatcher.handle_key(41, 1, now=0.1)
    assert hub.calls == [("recall", 4)]
