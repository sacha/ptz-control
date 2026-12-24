"""Shared motion value and the surface a camera protocol implements.

A new protocol is a class with these methods. The serial owner calls them for
the one camera a station has selected. Unsupported commands should log once
and return, not invent bytes.
"""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Motion:
    """Normalized stick state plus latched lens buttons.

    pan, tilt, and zoom are in [-1, 1] after deadzone and expo. 0 means that
    axis is released. focus is -1 near, +1 far, 0 released. iris is -1 close,
    +1 open, 0 released. Positive pan is right, positive tilt is up, positive
    zoom is tele.
    """

    pan: float = 0.0
    tilt: float = 0.0
    zoom: float = 0.0
    focus: int = 0
    iris: int = 0

    @property
    def axes_active(self) -> bool:
        return self.pan != 0.0 or self.tilt != 0.0 or self.zoom != 0.0

    @property
    def lens_active(self) -> bool:
        return self.focus != 0 or self.iris != 0


class CameraControl(Protocol):
    """Extension point for another PTZ protocol."""

    name: str

    def start(self) -> None: ...

    def close(self) -> None: ...

    def apply(self, motion: Motion, *, stop_axes: bool = False) -> None: ...

    def preset_store(self, preset: int) -> None: ...

    def preset_recall(self, preset: int) -> None: ...

    def preset_clear(self, preset: int) -> None: ...

    def white_balance_auto(self) -> None: ...

    def white_balance_one_push(self) -> None: ...

    def focus_auto(self) -> None: ...

    def focus_manual(self) -> None: ...

    def focus_one_push(self) -> None: ...

    def iris_auto(self) -> None: ...

    def menu(self, on: bool | None) -> None: ...

    def menu_confirm(self) -> None: ...

    def menu_return(self) -> None: ...

    def tracking_on(self) -> None: ...

    def tracking_off(self) -> None: ...

    def home(self) -> None: ...
