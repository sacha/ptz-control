"""Turn evdev button edges into Companion calls or local PTZ actions."""

from __future__ import annotations

import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)

LENS_DIRECTION = {
    "iris_open": ("iris", 1),
    "iris_close": ("iris", -1),
    "focus_far": ("focus", 1),
    "focus_near": ("focus", -1),
}

DISCRETE_PTZ = {
    "preset_store",
    "preset_recall",
    "preset_clear",
    "wb_auto",
    "wb_one_push",
    "focus_auto",
    "focus_manual",
    "focus_one_push",
    "iris_auto",
    "menu_on",
    "menu_off",
    "menu_toggle",
    "home",
}

# Held locally. While down, a preset_recall press stores that same preset.
# The modifier itself sends no camera command.
MODIFIER_PTZ = {"preset_save"}

# Actions a station may forward to the serial owner. select_camera stays on
# the station that pressed the button. Lens directions travel inside motion
# packets, not as actions. preset_save stays on the station that holds it;
# the converted store is what is forwarded.
REMOTE_ACTIONS = frozenset(DISCRETE_PTZ)

# Hollyland Astra P1 auto-tracking is intentionally not a button action.
# The Astra P1 Quick Guide (English PDF and HL0152) maps IR remote F3 to
# tracking on and F4 to tracking off, and describes the OSD and the camera's
# own web page. The HL P1 joystick guide uses that controller's F1/F2 keys.
# Hollyland's Astra P1 FAQ says tracking disables manual pan/tilt. None of
# those documents publish a VISCA, Pelco-D, Pelco-P, or HTTP command for the
# toggle. Other vendors' tracking opcodes are not Astra commands and are not
# sent. Sources:
# https://download.hollyland.com/User_manual/Astra%20P1/%5BEnglish%5D%20Astra%20P1%20-%20Quick%20Guide.pdf
# https://www.prolight.co.uk/files/9003f2be-ca22-4708-b66c-e29e4a1bb4c1/HL0152_Manual.pdf
# https://download.hollyland.com/User_manual/Astra%20P1/HL%20P1%20PTZ%20Camera%20Joystick%20Controller_QuickGuide_EN.pdf
# https://www.hollyland.com/support/faq/astra-p1/general-13


@dataclass(frozen=True)
class ButtonBinding:
    name: str
    code: int | None
    edge: str
    action: str
    preset: int | None = None
    pulse_ms: int | None = None
    camera: str | None = None

    @property
    def kind(self) -> str:
        return self.action.split(":", 1)[0]

    @property
    def target(self) -> str:
        return self.action.split(":", 1)[1]


class Dispatcher:
    def __init__(self, bindings: list[ButtonBinding], hub: object, companion: object) -> None:
        self._hub = hub
        self._companion = companion
        self._by_code: dict[int, ButtonBinding] = {}
        for binding in bindings:
            if binding.code is None:
                continue
            self._by_code[binding.code] = binding
        self._pulses: list[tuple[float, ButtonBinding]] = []
        self._save_held: set[int] = set()

    def handle_key(self, code: int, value: int, now: float) -> None:
        # 2 is the kernel auto-repeat. A PTZ binding wants the real edges.
        if value == 2:
            return
        binding = self._by_code.get(code)
        if binding is None:
            logger.debug("unbound button code=%s value=%s", code, value)
            return
        logger.info(
            "button name=%s code=%s value=%s action=%s",
            binding.name,
            code,
            value,
            binding.action,
        )
        if binding.kind == "companion":
            self._companion_edge(binding, value)
            return
        if binding.target in LENS_DIRECTION:
            self._lens_edge(binding, value, now)
            return
        if binding.target in MODIFIER_PTZ:
            self._modifier_edge(code, value)
            return
        if value == 1 and binding.edge in {"press", "down"}:
            self._discrete(binding)
        elif value == 0 and binding.edge == "up":
            self._discrete(binding)

    def _modifier_edge(self, code: int, value: int) -> None:
        if value == 1:
            self._save_held.add(code)
        elif value == 0:
            self._save_held.discard(code)

    def poll(self, now: float) -> None:
        pending: list[tuple[float, ButtonBinding]] = []
        for due, binding in self._pulses:
            if due <= now:
                axis, _direction = LENS_DIRECTION[binding.target]
                self._set_lens(axis, 0)
            else:
                pending.append((due, binding))
        self._pulses = pending

    def _companion_edge(self, binding: ButtonBinding, value: int) -> None:
        if binding.edge == "hold":
            if value == 1:
                self._companion.trigger(binding.target, endpoint="down")
            elif value == 0:
                self._companion.trigger(binding.target, endpoint="up")
            return
        if binding.edge in {"press", "down"} and value == 1:
            self._companion.trigger(binding.target)
        elif binding.edge == "up" and value == 0:
            self._companion.trigger(binding.target)

    def _lens_edge(self, binding: ButtonBinding, value: int, now: float) -> None:
        axis, direction = LENS_DIRECTION[binding.target]
        if binding.edge == "hold":
            self._set_lens(axis, direction if value == 1 else 0)
            return
        if binding.edge == "press" and value == 1 and binding.pulse_ms:
            self._set_lens(axis, direction)
            self._pulses.append((now + binding.pulse_ms / 1000.0, binding))

    def _set_lens(self, axis: str, direction: int) -> None:
        if axis == "iris":
            self._hub.set_iris(direction)
        else:
            self._hub.set_focus(direction)

    def _discrete(self, binding: ButtonBinding) -> None:
        name = binding.target
        hub = self._hub
        if name == "preset_store":
            hub.preset_store(binding.preset)
        elif name == "preset_recall":
            if self._save_held:
                hub.preset_store(binding.preset)
            else:
                hub.preset_recall(binding.preset)
        elif name == "preset_clear":
            hub.preset_clear(binding.preset)
        elif name == "wb_auto":
            hub.white_balance_auto()
        elif name == "wb_one_push":
            hub.white_balance_one_push()
        elif name == "focus_auto":
            hub.focus_auto()
        elif name == "focus_manual":
            hub.focus_manual()
        elif name == "focus_one_push":
            hub.focus_one_push()
        elif name == "iris_auto":
            hub.iris_auto()
        elif name == "menu_on":
            hub.menu(True)
        elif name == "menu_off":
            hub.menu(False)
        elif name == "menu_toggle":
            hub.menu(None)
        elif name == "home":
            hub.home()
        elif name == "select_camera":
            hub.select_camera(binding.camera)
        else:
            logger.error("unknown ptz action %s", binding.action)
