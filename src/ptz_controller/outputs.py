"""Fan a logical PTZ action out to a list of protocol instances.

The running service routes one camera at a time through CameraBank. OutputHub
remains for callers that intentionally drive several protocol objects together.
"""

from __future__ import annotations

import logging
import time

from ptz_controller.protocols.base import CameraControl, Motion

logger = logging.getLogger(__name__)


class OutputHub:
    def __init__(self, outputs: list[CameraControl]) -> None:
        self.outputs = outputs
        self.pan = 0.0
        self.tilt = 0.0
        self.zoom = 0.0
        self.focus = 0
        self.iris = 0
        self._last_ensure = 0.0

    def ensure_started(self) -> None:
        now = time.monotonic()
        if now - self._last_ensure < 2.0:
            return
        self._last_ensure = now
        for output in self.outputs:
            if getattr(output, "ready", True):
                continue
            try:
                output.start()
            except Exception:
                logger.exception("output retry failed name=%s", getattr(output, "name", output))

    def start(self) -> None:
        for output in self.outputs:
            try:
                output.start()
            except Exception:
                logger.exception("output failed to start name=%s", getattr(output, "name", output))

    def close(self) -> None:
        for output in self.outputs:
            try:
                output.close()
            except Exception:
                logger.exception("output failed to close name=%s", getattr(output, "name", output))

    def move(self, pan: float, tilt: float, zoom: float) -> None:
        self.pan, self.tilt, self.zoom = pan, tilt, zoom
        self._apply(stop_axes=False)

    def stop_motion(self) -> None:
        self.pan = self.tilt = self.zoom = 0.0
        self._apply(stop_axes=True)

    def refresh(self) -> None:
        """Repeat a latched iris or focus command while the stick is centered."""

        self._apply(stop_axes=False)

    def set_focus(self, direction: int) -> None:
        self.focus = direction
        self._apply(stop_axes=False)

    def set_iris(self, direction: int) -> None:
        self.iris = direction
        self._apply(stop_axes=False)

    @property
    def axes_idle(self) -> bool:
        return self.pan == 0.0 and self.tilt == 0.0 and self.zoom == 0.0

    def preset_store(self, preset: int | None) -> None:
        self._call("preset_store", preset)

    def preset_recall(self, preset: int | None) -> None:
        self._call("preset_recall", preset)

    def preset_clear(self, preset: int | None) -> None:
        self._call("preset_clear", preset)

    def white_balance_auto(self) -> None:
        self._call("white_balance_auto")

    def white_balance_one_push(self) -> None:
        self._call("white_balance_one_push")

    def focus_auto(self) -> None:
        self._call("focus_auto")

    def focus_manual(self) -> None:
        self._call("focus_manual")

    def focus_one_push(self) -> None:
        self._call("focus_one_push")

    def iris_auto(self) -> None:
        self._call("iris_auto")

    def menu(self, on: bool | None) -> None:
        self._call("menu", on)

    def menu_confirm(self) -> None:
        self._call("menu_confirm")

    def menu_return(self) -> None:
        self._call("menu_return")

    def tracking_on(self) -> None:
        self._call("tracking_on")

    def tracking_off(self) -> None:
        self._call("tracking_off")

    def home(self) -> None:
        self._call("home")

    def _apply(self, *, stop_axes: bool) -> None:
        motion = Motion(self.pan, self.tilt, self.zoom, self.focus, self.iris)
        for output in self.outputs:
            if not getattr(output, "ready", True):
                continue
            try:
                output.apply(motion, stop_axes=stop_axes)
            except Exception:
                logger.exception("output apply failed name=%s", getattr(output, "name", output))

    def _call(self, method: str, *args: object) -> None:
        for output in self.outputs:
            if not getattr(output, "ready", True):
                continue
            try:
                getattr(output, method)(*args)
            except Exception:
                logger.exception(
                    "output command failed name=%s command=%s",
                    getattr(output, "name", output),
                method,
            )
