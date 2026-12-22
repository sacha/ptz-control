"""Deadzone, expo, and the decision to repeat a speed command or send one stop."""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class AxisShape:
    deadzone: float = 0.08
    expo: float = 0.3

    def __post_init__(self) -> None:
        if not 0.0 <= self.deadzone < 1.0:
            raise ValueError("deadzone must be in [0, 1)")
        if not 0.0 <= self.expo <= 1.0:
            raise ValueError("expo must be in [0, 1]")


def shape_axis(value: float, deadzone: float, expo: float) -> float:
    """Map a normalized axis in [-1, 1] through deadzone and an expo curve.

    Values at or inside the deadzone become 0. Outside it, the range is
    rescaled so the deadzone edge is 0 and full deflection is 1, then
    ``(1-expo)*x + expo*x**3`` softens the middle when expo is above 0.
    """

    if not 0.0 <= deadzone < 1.0:
        raise ValueError("deadzone must be in [0, 1)")
    if not 0.0 <= expo <= 1.0:
        raise ValueError("expo must be in [0, 1]")
    clamped = max(-1.0, min(1.0, float(value)))
    magnitude = abs(clamped)
    if magnitude <= deadzone:
        return 0.0
    scaled = (magnitude - deadzone) / (1.0 - deadzone)
    shaped = (1.0 - expo) * scaled + expo * (scaled**3)
    return math.copysign(shaped, clamped)


def normalize_axis(
    value: int,
    minimum: int,
    maximum: int,
    invert: bool,
    center: int | None = None,
) -> float:
    """Map an evdev absolute axis onto [-1, 1].

    ``center`` is the raw value that means stopped. When it is omitted, the
    midpoint of the kernel's reported min and max is used. The half-range of
    that reported span is still the full-scale distance.
    """

    if maximum == minimum:
        return 0.0
    half = (maximum - minimum) / 2.0
    if half == 0.0:
        return 0.0
    origin = (minimum + maximum) / 2.0 if center is None else float(center)
    normalized = (value - origin) / half
    normalized = max(-1.0, min(1.0, normalized))
    return -normalized if invert else normalized


@dataclass(frozen=True)
class Emit:
    kind: str
    pan: float
    tilt: float
    zoom: float


class SpeedMapper:
    """Repeat a move while any axis is outside the deadzone, and stop once on center.

    The first sample that leaves center emits immediately. Further samples emit
    only after ``1/repeat_hz`` seconds. The sample that returns to center emits
    a single stop, including when that happens before the next repeat was due.
    Staying centered emits nothing.
    """

    def __init__(self, pan: AxisShape, tilt: AxisShape, zoom: AxisShape, repeat_hz: float) -> None:
        if repeat_hz <= 0:
            raise ValueError("repeat_hz must be positive")
        self._pan = pan
        self._tilt = tilt
        self._zoom = zoom
        self._interval = 1.0 / repeat_hz
        self._moving = False
        self._last_emit: float | None = None

    def configure(self, pan: AxisShape, tilt: AxisShape, zoom: AxisShape, repeat_hz: float) -> None:
        if repeat_hz <= 0:
            raise ValueError("repeat_hz must be positive")
        self._pan = pan
        self._tilt = tilt
        self._zoom = zoom
        self._interval = 1.0 / repeat_hz

    def update(self, pan: float, tilt: float, zoom: float, now: float) -> Emit | None:
        shaped_pan = shape_axis(pan, self._pan.deadzone, self._pan.expo)
        shaped_tilt = shape_axis(tilt, self._tilt.deadzone, self._tilt.expo)
        shaped_zoom = shape_axis(zoom, self._zoom.deadzone, self._zoom.expo)
        moving = shaped_pan != 0.0 or shaped_tilt != 0.0 or shaped_zoom != 0.0
        if moving:
            due = self._last_emit is None or (now - self._last_emit) >= self._interval
            if not self._moving or due:
                self._moving = True
                self._last_emit = now
                return Emit("move", shaped_pan, shaped_tilt, shaped_zoom)
            return None
        if self._moving:
            self._moving = False
            self._last_emit = now
            return Emit("stop", 0.0, 0.0, 0.0)
        return None
