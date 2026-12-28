from pathlib import Path

import pytest

from ptz_controller.actions import ButtonBinding, Dispatcher, Macro, MacroStep
from ptz_controller.arbiter import Arbiter
from ptz_controller.cameras import CameraBank
from ptz_controller.config import ConfigError, load_config, loads_config
from ptz_controller.protocols.pelco_d import PelcoD
from ptz_controller.protocols.visca import ViscaSerial
from ptz_controller.protocols.visca_ip import ViscaIP
from ptz_controller.runtime import LiveState
from ptz_controller.station import SerialOwner, StickOutput

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "config.example.yaml"

BASE = """
joystick:
  name_contains: panel
  pan: {code: null, deadzone: 0, expo: 0}
  tilt: {code: null, deadzone: 0, expo: 0}
  zoom: {code: null, deadzone: 0, expo: 0}
cameras:
  - {id: cam1, protocol: visca_ip, host: 192.0.2.40, port: 52381}
  - {id: cam2, protocol: pelco_d, address: 2, port: /dev/ttyUSB0}
  - {id: cam3, protocol: visca_serial, address: 1, port: /dev/ttyUSB1}
"""


class _Companion:
    def trigger(self, action_id, endpoint=None):
        return None


class _Hub:
    def __init__(self):
        self.calls = []

    def action_on_camera(self, camera, name, arg):
        self.calls.append(("action", camera, name, arg))

    def motion_on_camera(self, camera, pan, tilt, zoom, focus, iris, *, active):
        self.calls.append(("motion", camera, pan, tilt, zoom, focus, iris, active))

    def select_camera(self, camera):
        self.calls.append(("select", camera))

    def preset_recall(self, preset):
        self.calls.append(("recall", preset))


class _Socket:
    def __init__(self):
        self.sent = []

    def sendto(self, data, address):
        self.sent.append((bytes(data), address))

    def close(self):
        return None


def _write(tmp_path, body: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(BASE + body, encoding="utf-8")
    return path


def test_example_macro_loads():
    config = load_config(EXAMPLE)
    assert config.macros[0].name == "scene-wide"
    assert config.macros[0].steps[0].action == "ptz:preset_recall"


def test_macro_and_single_action_bindings_load(tmp_path):
    config = load_config(
        _write(
            tmp_path,
            """
macros:
  - name: scene
    steps:
      - {camera: cam1, action: ptz:preset_recall, preset: 7}
      - {camera: cam2, action: ptz:preset_recall, preset: 3}
      - {camera: cam3, action: ptz:preset_recall, preset: 1}
buttons:
  - {name: scene, code: 304, edge: press, action: macro:scene}
  - {name: home, code: 305, edge: press, action: ptz:home}
  - {name: pick, code: 306, edge: press, action: ptz:select_camera, camera: cam2}
""",
        )
    )
    assert [step.preset for step in config.macros[0].steps] == [7, 3, 1]
    assert config.buttons[0].action == "macro:scene"
    assert config.buttons[1].action == "ptz:home"
    assert config.buttons[2].camera == "cam2"


def test_unknown_macro_camera_is_rejected(tmp_path):
    path = _write(
        tmp_path,
        """
macros:
  - name: scene
    steps:
      - {camera: missing, action: ptz:preset_recall, preset: 1}
buttons: []
""",
    )
    with pytest.raises(ConfigError, match="unknown camera"):
        load_config(path)


def test_unknown_macro_action_is_rejected(tmp_path):
    path = _write(
        tmp_path,
        """
macros:
  - name: scene
    steps:
      - {camera: cam1, action: ptz:not_a_real_action}
buttons: []
""",
    )
    with pytest.raises(ConfigError, match="unknown ptz action"):
        load_config(path)


def test_unknown_macro_binding_is_rejected(tmp_path):
    path = _write(
        tmp_path,
        """
macros: []
buttons:
  - {name: scene, code: 304, edge: press, action: macro:missing}
""",
    )
    with pytest.raises(ConfigError, match="unknown macro"):
        load_config(path)


def test_macro_step_requires_preset_and_known_fields(tmp_path):
    path = _write(
        tmp_path,
        """
macros:
  - name: scene
    steps:
      - {camera: cam1, action: ptz:preset_recall}
buttons: []
""",
    )
    with pytest.raises(ConfigError, match="requires preset"):
        load_config(path)


def test_dispatcher_runs_macro_steps_on_named_cameras():
    hub = _Hub()
    dispatcher = Dispatcher(
        [ButtonBinding("scene", 10, "press", "macro:scene")],
        hub,
        _Companion(),
        [
            Macro(
                "scene",
                (
                    MacroStep("cam1", "ptz:preset_recall", preset=7),
                    MacroStep("cam2", "ptz:preset_recall", preset=3),
                    MacroStep("cam3", "ptz:home"),
                ),
            )
        ],
    )
    dispatcher.handle_key(10, 1, now=0)
    dispatcher.handle_key(10, 0, now=0.1)
    assert hub.calls == [
        ("action", "cam1", "preset_recall", 7),
        ("action", "cam2", "preset_recall", 3),
        ("action", "cam3", "home", 0),
    ]


def test_single_action_binding_still_uses_selected_camera():
    hub = _Hub()
    dispatcher = Dispatcher(
        [ButtonBinding("recall", 20, "press", "ptz:preset_recall", preset=4)],
        hub,
        _Companion(),
        [],
    )
    dispatcher.handle_key(20, 1, now=0)
    assert hub.calls == [("recall", 4)]


def test_macro_recalls_presets_on_visca_ip_and_serial_cameras():
    sock = _Socket()
    visca_ip = ViscaIP("192.0.2.40", 52381, socket_factory=lambda: sock)
    visca_ip.start()
    pelco_frames: list[bytes] = []
    pelco = PelcoD(address=2, writer=pelco_frames.append)
    visca_frames: list[bytes] = []
    visca_serial = ViscaSerial(address=1, writer=visca_frames.append)
    bank = CameraBank({"cam1": visca_ip, "cam2": pelco, "cam3": visca_serial})
    owner = SerialOwner("pi-1", Arbiter(0.4), bank)
    config = loads_config(
        BASE
        + """
default_camera: cam1
macros:
  - name: scene
    steps:
      - {camera: cam1, action: ptz:preset_recall, preset: 7}
      - {camera: cam2, action: ptz:preset_recall, preset: 3}
      - {camera: cam3, action: ptz:preset_recall, preset: 1}
buttons:
  - {name: scene, code: 10, edge: press, action: macro:scene}
"""
    )
    live = LiveState(config, "/tmp/unused-ptz-macros.yaml")
    stick = StickOutput(live, lambda packet: owner.handle(packet, 0.0))
    dispatcher = Dispatcher(config.buttons, stick, _Companion(), config.macros)
    dispatcher.handle_key(10, 1, now=0)
    assert live.snapshot()["selected_camera"] == "cam1"
    unique_ip = []
    for packet, _address in sock.sent:
        if not unique_ip or unique_ip[-1] != packet:
            unique_ip.append(packet)
    assert unique_ip[1][8:] == bytes.fromhex("8101043f0207ff")
    assert pelco_frames == [bytes.fromhex("ff02000700030c")]
    assert visca_frames == [bytes.fromhex("8101043f0201ff")]


def test_macro_lens_pulse_stops_the_named_camera():
    hub = _Hub()
    dispatcher = Dispatcher(
        [ButtonBinding("scene", 11, "press", "macro:pulse")],
        hub,
        _Companion(),
        [Macro("pulse", (MacroStep("cam2", "ptz:focus_far", pulse_ms=80),))],
    )
    dispatcher.handle_key(11, 1, now=0)
    dispatcher.poll(0.05)
    dispatcher.poll(0.09)
    assert hub.calls[0] == ("motion", "cam2", 0.0, 0.0, 0.0, 1, 0, True)
    assert hub.calls[-1] == ("motion", "cam2", 0.0, 0.0, 0.0, 0, 0, False)
