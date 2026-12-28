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

# One press drives the named axis at the binding's step, then stops.
# Positive pan is right, positive tilt is up, positive zoom is tele.
STEP_DIRECTION = {
    "pan_up": ("pan", 1),
    "pan_down": ("pan", -1),
    "tilt_up": ("tilt", 1),
    "tilt_down": ("tilt", -1),
    "zoom_up": ("zoom", 1),
    "zoom_down": ("zoom", -1),
}
DEFAULT_STEP_PULSE_MS = 100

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
    "menu_confirm",
    "menu_return",
    "tracking_on",
    "tracking_off",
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

# Hollyland Astra P1 tracking on/off comes from Control-2 of
# docs/Visca command list 0714.xlsx: 81 0A 11 54 02/03 FF. The spreadsheet
# notes those as remote F3 and F4. Generic VISCA, Pelco-D, and Pelco-P have
# no tracking opcode in their command lists, so those cameras do not send it.


@dataclass(frozen=True)
class ButtonBinding:
    name: str
    code: int | None
    edge: str
    action: str
    preset: int | None = None
    pulse_ms: int | None = None
    camera: str | None = None
    step: float | None = None

    @property
    def kind(self) -> str:
        return self.action.split(":", 1)[0]

    @property
    def target(self) -> str:
        return self.action.split(":", 1)[1]


@dataclass(frozen=True)
class MacroStep:
    camera: str
    action: str
    preset: int | None = None
    pulse_ms: int | None = None
    step: float | None = None

    @property
    def kind(self) -> str:
        return self.action.split(":", 1)[0]

    @property
    def target(self) -> str:
        return self.action.split(":", 1)[1]


@dataclass(frozen=True)
class Macro:
    name: str
    steps: tuple[MacroStep, ...]


@dataclass
class _MacroPulse:
    due: float
    camera: str
    pan: float
    tilt: float
    zoom: float
    focus: int
    iris: int


class Dispatcher:
    def __init__(
        self,
        bindings: list[ButtonBinding],
        hub: object,
        companion: object,
        macros: list[Macro] | tuple[Macro, ...] | None = None,
    ) -> None:
        self._hub = hub
        self._companion = companion
        self._macros = {macro.name: macro for macro in (macros or ())}
        self._by_code: dict[int, ButtonBinding] = {}
        for binding in bindings:
            if binding.code is None:
                continue
            self._by_code[binding.code] = binding
        self._pulses: list[tuple[float, ButtonBinding]] = []
        self._save_held: set[int] = set()
        self._step_motion: tuple[float, float, float] | None = None
        self._macro_pulses: list[_MacroPulse] = []
        self._lens_held: dict[int, tuple[str, int]] = {}
        self._macro_runs: list[_MacroRun] = []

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
        if binding.kind == "macro":
            if value == 1 and binding.edge in {"press", "down"}:
                self._run_macro(binding.target, now)
            elif value == 0 and binding.edge == "up":
                self._run_macro(binding.target, now)
            return
        if binding.target in LENS_DIRECTION:
            self._lens_edge(binding, code, value, now)
            return
        if binding.target in STEP_DIRECTION:
            self._step_edge(binding, value, now)
            return
        if binding.target in MODIFIER_PTZ:
            self._modifier_edge(binding, code, value)
            return
        if value == 1 and binding.edge in {"press", "down"}:
            self._discrete(binding)
        elif value == 0 and binding.edge == "up":
            self._discrete(binding)

    def _modifier_edge(self, binding: ButtonBinding, code: int, value: int) -> None:
        if binding.edge != "hold":
            return
        if value == 1:
            self._save_held.add(code)
        elif value == 0:
            self._save_held.discard(code)

    def poll(self, now: float) -> None:
        pending: list[tuple[float, ButtonBinding]] = []
        for due, binding in self._pulses:
            if due <= now:
                if binding.target in LENS_DIRECTION:
                    axis, _direction = LENS_DIRECTION[binding.target]
                    self._set_lens(axis, self._held_lens_direction(axis))
                elif binding.target in STEP_DIRECTION:
                    self._finish_step()
            else:
                pending.append((due, binding))
                if binding.target in STEP_DIRECTION:
                    self._repeat_step()
        self._pulses = pending
        held: list[_MacroPulse] = []
        for pulse in self._macro_pulses:
            if pulse.due <= now:
                self._hub.motion_on_camera(
                    pulse.camera, 0.0, 0.0, 0.0, 0, 0, active=False
                )
            else:
                held.append(pulse)
                self._hub.motion_on_camera(
                    pulse.camera,
                    pulse.pan,
                    pulse.tilt,
                    pulse.zoom,
                    pulse.focus,
                    pulse.iris,
                    active=True,
                )
        self._macro_pulses = held
        self._advance_macros(now)

    def cancel(self) -> None:
        """Finish in-flight lens, step, and macro pulses so their stops still go out."""

        for _due, binding in self._pulses:
            if binding.target in LENS_DIRECTION:
                axis, _direction = LENS_DIRECTION[binding.target]
                self._set_lens(axis, 0)
            elif binding.target in STEP_DIRECTION:
                self._finish_step()
        self._pulses = []
        self._step_motion = None
        for pulse in self._macro_pulses:
            self._hub.motion_on_camera(pulse.camera, 0.0, 0.0, 0.0, 0, 0, active=False)
        self._macro_pulses = []
        self._macro_runs = []
        for axis in {axis for axis, _direction in self._lens_held.values()}:
            self._set_lens(axis, 0)
        self._lens_held.clear()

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

    def _lens_edge(self, binding: ButtonBinding, code: int, value: int, now: float) -> None:
        axis, direction = LENS_DIRECTION[binding.target]
        if binding.edge == "hold":
            if value == 1:
                self._lens_held[code] = (axis, direction)
                self._set_lens(axis, direction)
            elif value == 0:
                self._lens_held.pop(code, None)
                self._set_lens(axis, self._held_lens_direction(axis))
            return
        if binding.edge == "press" and value == 1 and binding.pulse_ms:
            self._set_lens(axis, direction)
            self._pulses.append((now + binding.pulse_ms / 1000.0, binding))

    def _held_lens_direction(self, axis: str) -> int:
        direction = 0
        for held_axis, held_direction in self._lens_held.values():
            if held_axis == axis:
                direction = held_direction
        return direction

    def _set_lens(self, axis: str, direction: int) -> None:
        if axis == "iris":
            self._hub.set_iris(direction)
        else:
            self._hub.set_focus(direction)

    def _step_edge(self, binding: ButtonBinding, value: int, now: float) -> None:
        fire = (value == 1 and binding.edge in {"press", "down"}) or (
            value == 0 and binding.edge == "up"
        )
        if not fire or binding.step is None:
            return
        motion = self._step_axes(binding)
        self._hub.move(*motion)
        self._step_motion = motion
        pulse_ms = binding.pulse_ms if binding.pulse_ms is not None else DEFAULT_STEP_PULSE_MS
        self._pulses = [item for item in self._pulses if item[1].target not in STEP_DIRECTION]
        self._pulses.append((now + pulse_ms / 1000.0, binding))

    def _step_axes(self, binding: ButtonBinding) -> tuple[float, float, float]:
        axis, direction = STEP_DIRECTION[binding.target]
        amount = float(binding.step) * direction
        pan = amount if axis == "pan" else 0.0
        tilt = amount if axis == "tilt" else 0.0
        zoom = amount if axis == "zoom" else 0.0
        return pan, tilt, zoom

    def _current_axes(self) -> tuple[float, float, float]:
        return (
            float(getattr(self._hub, "pan", 0.0)),
            float(getattr(self._hub, "tilt", 0.0)),
            float(getattr(self._hub, "zoom", 0.0)),
        )

    def _repeat_step(self) -> None:
        if self._step_motion is None:
            return
        if self._current_axes() == self._step_motion:
            self._hub.move(*self._step_motion)

    def _finish_step(self) -> None:
        if self._step_motion is None:
            return
        if self._current_axes() == self._step_motion:
            self._hub.stop_motion()
        self._step_motion = None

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
        elif name == "menu_confirm":
            hub.menu_confirm()
        elif name == "menu_return":
            hub.menu_return()
        elif name == "tracking_on":
            hub.tracking_on()
        elif name == "tracking_off":
            hub.tracking_off()
        elif name == "home":
            hub.home()
        elif name == "select_camera":
            hub.select_camera(binding.camera)
        else:
            logger.error("unknown ptz action %s", binding.action)

    def _run_macro(self, name: str, now: float) -> None:
        macro = self._macros.get(name)
        if macro is None:
            logger.error("unknown macro %s", name)
            return
        logger.info("macro name=%s steps=%s", name, len(macro.steps))
        self._macro_runs.append(_MacroRun(list(macro.steps), 0, None))
        self._advance_macros(now)

    def _advance_macros(self, now: float) -> None:
        while self._macro_runs:
            run = self._macro_runs[0]
            if run.wait_until is not None and now < run.wait_until:
                return
            run.wait_until = None
            if run.index >= len(run.steps):
                self._macro_runs.pop(0)
                continue
            step = run.steps[run.index]
            run.index += 1
            wait_until = self._run_macro_step(step, now)
            if wait_until is not None:
                run.wait_until = wait_until
                return

    def _run_macro_step(self, step: MacroStep, now: float) -> float | None:
        name = step.target
        camera = step.camera
        hub = self._hub
        if name == "select_camera":
            hub.select_camera(camera)
            return None
        if name in LENS_DIRECTION:
            axis, direction = LENS_DIRECTION[name]
            focus = direction if axis == "focus" else 0
            iris = direction if axis == "iris" else 0
            hub.motion_on_camera(camera, 0.0, 0.0, 0.0, focus, iris, active=True)
            pulse_ms = step.pulse_ms if step.pulse_ms is not None else DEFAULT_STEP_PULSE_MS
            due = now + pulse_ms / 1000.0
            self._replace_macro_pulse(
                _MacroPulse(due, camera, 0.0, 0.0, 0.0, focus, iris)
            )
            return due
        if name in STEP_DIRECTION:
            if step.step is None:
                logger.error("macro step %s on %s is missing step", name, camera)
                return None
            axis, direction = STEP_DIRECTION[name]
            amount = float(step.step) * direction
            pan = amount if axis == "pan" else 0.0
            tilt = amount if axis == "tilt" else 0.0
            zoom = amount if axis == "zoom" else 0.0
            hub.motion_on_camera(camera, pan, tilt, zoom, 0, 0, active=True)
            pulse_ms = step.pulse_ms if step.pulse_ms is not None else DEFAULT_STEP_PULSE_MS
            due = now + pulse_ms / 1000.0
            self._replace_macro_pulse(
                _MacroPulse(due, camera, pan, tilt, zoom, 0, 0)
            )
            return due
        if name == "preset_store":
            hub.action_on_camera(camera, "preset_store", step.preset or 0)
        elif name == "preset_recall":
            if self._save_held:
                hub.action_on_camera(camera, "preset_store", step.preset or 0)
            else:
                hub.action_on_camera(camera, "preset_recall", step.preset or 0)
        elif name == "preset_clear":
            hub.action_on_camera(camera, "preset_clear", step.preset or 0)
        elif name == "wb_auto":
            hub.action_on_camera(camera, "wb_auto", 0)
        elif name == "wb_one_push":
            hub.action_on_camera(camera, "wb_one_push", 0)
        elif name == "focus_auto":
            hub.action_on_camera(camera, "focus_auto", 0)
        elif name == "focus_manual":
            hub.action_on_camera(camera, "focus_manual", 0)
        elif name == "focus_one_push":
            hub.action_on_camera(camera, "focus_one_push", 0)
        elif name == "iris_auto":
            hub.action_on_camera(camera, "iris_auto", 0)
        elif name == "menu_on":
            hub.action_on_camera(camera, "menu_on", 0)
        elif name == "menu_off":
            hub.action_on_camera(camera, "menu_off", 0)
        elif name == "menu_toggle":
            hub.action_on_camera(camera, "menu_toggle", 0)
        elif name == "menu_confirm":
            hub.action_on_camera(camera, "menu_confirm", 0)
        elif name == "menu_return":
            hub.action_on_camera(camera, "menu_return", 0)
        elif name == "tracking_on":
            hub.action_on_camera(camera, "tracking_on", 0)
        elif name == "tracking_off":
            hub.action_on_camera(camera, "tracking_off", 0)
        elif name == "home":
            hub.action_on_camera(camera, "home", 0)
        else:
            logger.error("unknown macro action %s", step.action)
        return None

    def _replace_macro_pulse(self, pulse: _MacroPulse) -> None:
        kept: list[_MacroPulse] = []
        for item in self._macro_pulses:
            if item.camera == pulse.camera:
                self._hub.motion_on_camera(item.camera, 0.0, 0.0, 0.0, 0, 0, active=False)
            else:
                kept.append(item)
        self._macro_pulses = kept
        self._macro_pulses.append(pulse)


@dataclass
class _MacroRun:
    steps: list[MacroStep]
    index: int
    wait_until: float | None
