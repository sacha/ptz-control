import logging

from ptz_controller.actions import ButtonBinding, Dispatcher
from ptz_controller.companion import CompanionAction, CompanionClient, CompanionConnection
from ptz_controller.outputs import OutputHub
from ptz_controller.protocols.pelco_d import PelcoD
from ptz_controller.protocols.visca import ViscaSerial


class _Companion:
    def __init__(self):
        self.calls = []

    def trigger(self, action_id, endpoint=None):
        self.calls.append((action_id, endpoint))


class _Hub:
    def __init__(self):
        self.calls = []

    def preset_recall(self, preset):
        self.calls.append(("recall", preset))

    def set_iris(self, direction):
        self.calls.append(("iris", direction))

    def set_focus(self, direction):
        self.calls.append(("focus", direction))


class _Boom:
    name = "boom"

    def preset_recall(self, _preset):
        raise RuntimeError("down")

    def apply(self, _motion, stop_axes=False):
        raise RuntimeError("down")

    def start(self):
        return None

    def close(self):
        return None


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return b""


def test_companion_press_and_hold_use_location_endpoints():
    companion = _Companion()
    dispatcher = Dispatcher(
        [
            ButtonBinding("go", 10, "press", "companion:example"),
            ButtonBinding("held", 11, "hold", "companion:example"),
        ],
        _Hub(),
        companion,
    )
    dispatcher.handle_key(10, 1, now=0)
    dispatcher.handle_key(10, 0, now=0.1)
    dispatcher.handle_key(11, 1, now=0.2)
    dispatcher.handle_key(11, 0, now=0.3)
    dispatcher.handle_key(10, 2, now=0.4)
    assert companion.calls == [
        ("example", None),
        ("example", "down"),
        ("example", "up"),
    ]


def test_preset_recall_and_iris_hold_and_focus_pulse():
    hub = _Hub()
    dispatcher = Dispatcher(
        [
            ButtonBinding("preset", 20, "press", "ptz:preset_recall", preset=4),
            ButtonBinding("iris", 21, "hold", "ptz:iris_open"),
            ButtonBinding("dial", 22, "press", "ptz:focus_far", pulse_ms=80),
        ],
        hub,
        _Companion(),
    )
    dispatcher.handle_key(99, 1, now=0)
    dispatcher.handle_key(20, 1, now=0)
    dispatcher.handle_key(21, 1, now=0)
    dispatcher.handle_key(21, 0, now=0.2)
    dispatcher.handle_key(22, 1, now=1.0)
    dispatcher.poll(1.05)
    dispatcher.poll(1.08)
    assert hub.calls == [
        ("recall", 4),
        ("iris", 1),
        ("iris", 0),
        ("focus", 1),
        ("focus", 0),
    ]


def test_http_client_posts_documented_press_path():
    seen = []

    def opener(request, timeout=None):
        seen.append(
            (
                request.get_full_url(),
                request.get_method(),
                request.headers.get("Authorization"),
                timeout,
            )
        )
        return _Response()

    client = CompanionClient(
        {"main": CompanionConnection("10.0.0.8", 8000, authorization="Bearer proxy")},
        {"example": CompanionAction("main", page=1, row=0, column=2, endpoint="press")},
        opener=opener,
    )
    client.trigger("example")
    assert seen == [
        ("http://10.0.0.8:8000/api/location/1/0/2/press", "POST", "Bearer proxy", 2.0)
    ]


def test_select_camera_stays_on_the_hub():
    hub = _Hub()

    def select_camera(camera):
        hub.calls.append(("select", camera))

    hub.select_camera = select_camera
    dispatcher = Dispatcher(
        [ButtonBinding("cam", 30, "press", "ptz:select_camera", camera="astra")],
        hub,
        _Companion(),
    )
    dispatcher.handle_key(30, 1, now=0)
    assert hub.calls == [("select", "astra")]


def test_hub_fans_out_and_keeps_going_when_one_output_fails(caplog):
    pelco = PelcoD(address=1, writer=(pelco_frames := []).append)
    visca = ViscaSerial(address=1, writer=(visca_frames := []).append)
    hub = OutputHub([_Boom(), pelco, visca])
    with caplog.at_level(logging.ERROR):
        hub.preset_recall(1)
    assert pelco_frames[-1] == bytes.fromhex("ff010007000109")
    assert visca_frames[-1] == bytes.fromhex("8101043f0201ff")
    assert "boom" in caplog.text
