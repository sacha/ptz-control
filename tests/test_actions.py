import logging

from ptz_controller.actions import ButtonBinding, Dispatcher
from ptz_controller.companion import CompanionAction, CompanionClient, CompanionConnection
from ptz_controller.outputs import OutputHub
from ptz_controller.protocols.pelco_d import PelcoD
from ptz_controller.protocols.pelco_p import PelcoP
from ptz_controller.protocols.visca import ViscaSerial
from ptz_controller.protocols.visca_ip import ViscaIP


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

    def preset_store(self, preset):
        self.calls.append(("store", preset))

    def preset_clear(self, preset):
        self.calls.append(("clear", preset))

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


def _preset_dispatcher(hub):
    return Dispatcher(
        [
            ButtonBinding("save", 40, "hold", "ptz:preset_save"),
            ButtonBinding("recall", 41, "press", "ptz:preset_recall", preset=4),
            ButtonBinding("store", 42, "press", "ptz:preset_store", preset=7),
        ],
        hub,
        _Companion(),
    )


def test_preset_save_modifier_alone_sends_nothing():
    hub = _Hub()
    dispatcher = _preset_dispatcher(hub)
    dispatcher.handle_key(40, 1, now=0)
    dispatcher.handle_key(40, 0, now=0.1)
    dispatcher.handle_key(40, 2, now=0.2)
    assert hub.calls == []


def test_preset_recall_without_modifier_recalls():
    hub = _Hub()
    dispatcher = _preset_dispatcher(hub)
    dispatcher.handle_key(41, 1, now=0)
    dispatcher.handle_key(41, 0, now=0.1)
    assert hub.calls == [("recall", 4)]


def test_preset_recall_while_save_held_stores_same_preset():
    hub = _Hub()
    dispatcher = _preset_dispatcher(hub)
    dispatcher.handle_key(40, 1, now=0)
    dispatcher.handle_key(41, 1, now=0.1)
    dispatcher.handle_key(41, 0, now=0.2)
    dispatcher.handle_key(40, 0, now=0.3)
    assert hub.calls == [("store", 4)]


def test_preset_recall_release_does_not_double_send():
    hub = _Hub()
    dispatcher = _preset_dispatcher(hub)
    dispatcher.handle_key(41, 1, now=0)
    dispatcher.handle_key(41, 0, now=0.1)
    dispatcher.handle_key(40, 1, now=0.2)
    dispatcher.handle_key(41, 1, now=0.3)
    dispatcher.handle_key(41, 0, now=0.4)
    dispatcher.handle_key(40, 0, now=0.5)
    assert hub.calls == [("recall", 4), ("store", 4)]


def test_explicit_preset_store_still_works_with_or_without_modifier():
    hub = _Hub()
    dispatcher = _preset_dispatcher(hub)
    dispatcher.handle_key(42, 1, now=0)
    dispatcher.handle_key(42, 0, now=0.1)
    dispatcher.handle_key(40, 1, now=0.2)
    dispatcher.handle_key(42, 1, now=0.3)
    dispatcher.handle_key(42, 0, now=0.4)
    dispatcher.handle_key(40, 0, now=0.5)
    assert hub.calls == [("store", 7), ("store", 7)]


class _ViscaIPSocket:
    def __init__(self):
        self.sent = []

    def sendto(self, data, address):
        self.sent.append(bytes(data))

    def close(self):
        return None


def test_save_modifier_uses_existing_preset_store_on_every_protocol():
    pelco_d = PelcoD(address=1, writer=(pelco_d_frames := []).append)
    pelco_p = PelcoP(address=1, writer=(pelco_p_frames := []).append)
    visca = ViscaSerial(address=1, writer=(visca_frames := []).append)
    visca_ip_sock = _ViscaIPSocket()
    visca_ip = ViscaIP("192.0.2.40", 52381, socket_factory=lambda: visca_ip_sock)
    visca_ip.start()
    hub = OutputHub([pelco_d, pelco_p, visca, visca_ip])
    dispatcher = Dispatcher(
        [
            ButtonBinding("save", 40, "hold", "ptz:preset_save"),
            ButtonBinding("recall", 41, "press", "ptz:preset_recall", preset=1),
        ],
        hub,
        _Companion(),
    )
    dispatcher.handle_key(41, 1, now=0)
    dispatcher.handle_key(41, 0, now=0.1)
    dispatcher.handle_key(40, 1, now=0.2)
    dispatcher.handle_key(41, 1, now=0.3)
    dispatcher.handle_key(41, 0, now=0.4)
    dispatcher.handle_key(40, 0, now=0.5)
    assert pelco_d_frames == [
        bytes.fromhex("ff010007000109"),
        bytes.fromhex("ff010003000105"),
    ]
    assert pelco_p_frames == [
        bytes.fromhex("a00000070001af09"),
        bytes.fromhex("a00000030001af0d"),
    ]
    assert visca_frames == [
        bytes.fromhex("8101043f0201ff"),
        bytes.fromhex("8101043f0101ff"),
    ]
    assert visca_ip_sock.sent[0] == bytes.fromhex("020000010000000001")
    assert visca_ip_sock.sent[1][8:] == bytes.fromhex("8101043f0201ff")
    assert visca_ip_sock.sent[2][8:] == bytes.fromhex("8101043f0101ff")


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
