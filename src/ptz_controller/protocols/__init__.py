"""Camera control protocols. Pelco-D and VISCA ship today; add another by matching CameraControl."""

from ptz_controller.protocols.base import CameraControl, Motion

__all__ = ["CameraControl", "Motion"]
