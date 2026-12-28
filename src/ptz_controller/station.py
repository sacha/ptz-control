"""Serial owner, local stick packets, and the UDP socket that connects stations."""

from __future__ import annotations

import logging
import socket
import threading
import time

from ptz_controller.arbiter import Arbiter
from ptz_controller.cameras import CameraBank
from ptz_controller.runtime import LiveState
from ptz_controller.station_proto import (
    ActionPacket,
    MotionPacket,
    PollPacket,
    StatusPacket,
    decode,
    encode,
    encode_poll,
    encode_status,
)

logger = logging.getLogger(__name__)

# Repeat one-shot UDP commands so a lost datagram does not drop the action.
# The owner ignores a duplicate sequence, so a retry is applied only once.
ACTION_COPIES = 3


class SerialOwner:
    """Arbitrate every station and write the camera that wins."""

    def __init__(self, station_id: str, arbiter: Arbiter, bank: CameraBank) -> None:
        self.station_id = station_id
        self.arbiter = arbiter
        self.bank = bank
        self.lock = threading.Lock()
        self._unknown: set[str] = set()

    def note_station(self, station: str, now: float) -> None:
        with self.lock:
            self.arbiter.note_station(station, now)

    def handle(self, packet: MotionPacket | ActionPacket, now: float) -> bool:
        with self.lock:
            if packet.camera not in self.bank.devices:
                if packet.camera not in self._unknown:
                    self._unknown.add(packet.camera)
                    logger.warning("no camera %s on this serial owner", packet.camera)
                return False
            if not self.arbiter.decide(packet, now):
                return False
            if isinstance(packet, ActionPacket):
                self.bank.apply_action(packet.camera, packet.action, packet.arg)
            else:
                released = (
                    not packet.active
                    and packet.pan == 0.0
                    and packet.tilt == 0.0
                    and packet.zoom == 0.0
                )
                self.bank.apply_motion(
                    packet.camera,
                    packet.pan,
                    packet.tilt,
                    packet.zoom,
                    packet.focus,
                    packet.iris,
                    stop_axes=released,
                )
            return True

    def lease_views(self, now: float):
        with self.lock:
            return self.arbiter.snapshot(now)


class StickOutput:
    """Local joystick and buttons, as station packets for the selected camera."""

    def __init__(self, live: LiveState, submit) -> None:
        self.live = live
        self._submit = submit
        self._next = 1
        self.pan = 0.0
        self.tilt = 0.0
        self.zoom = 0.0
        self.focus = 0
        self.iris = 0

    @property
    def axes_idle(self) -> bool:
        return self.pan == 0.0 and self.tilt == 0.0 and self.zoom == 0.0

    def move(self, pan: float, tilt: float, zoom: float) -> None:
        self.pan, self.tilt, self.zoom = _clamp_axis(pan), _clamp_axis(tilt), _clamp_axis(zoom)
        self._send_motion(active=self._active())

    def stop_motion(self) -> None:
        self.pan = self.tilt = self.zoom = 0.0
        self._send_motion(active=self._lens_held())

    def halt(self) -> None:
        """Stop pan, tilt, zoom, focus, and iris on the selected camera."""

        self.pan = self.tilt = self.zoom = 0.0
        self.focus = self.iris = 0
        self._send_motion(active=False)

    def repeat_stop(self) -> None:
        self._send_motion(active=self._lens_held())

    def refresh(self) -> None:
        if self.focus or self.iris:
            self._send_motion(active=True)

    def set_focus(self, direction: int) -> None:
        self.focus = direction
        self._send_motion(active=self._active())

    def set_iris(self, direction: int) -> None:
        self.iris = direction
        self._send_motion(active=self._active())

    def select_camera(self, camera_id: str | None) -> None:
        current = self.live.snapshot()["selected_camera"]
        if camera_id == current:
            return
        if current and (self.pan or self.tilt or self.zoom or self.focus or self.iris):
            self._send_motion(active=False, camera=current, clear=True)
        self.live.set_selected(camera_id)
        logger.info("selected camera=%s", camera_id)

    def action_on_camera(self, camera_id: str | None, name: str, arg: int) -> None:
        if not camera_id:
            logger.warning("no camera; dropped %s", name)
            return
        packet = ActionPacket(self.live.station_id(), self._seq(), camera_id, name, arg)
        for _ in range(ACTION_COPIES):
            self._submit(packet)

    def motion_on_camera(
        self,
        camera_id: str | None,
        pan: float,
        tilt: float,
        zoom: float,
        focus: int,
        iris: int,
        *,
        active: bool,
    ) -> None:
        if not camera_id:
            logger.warning("no camera; dropped motion")
            return
        self._submit(
            MotionPacket(
                self.live.station_id(),
                self._seq(),
                camera_id,
                active,
                _clamp_axis(pan),
                _clamp_axis(tilt),
                _clamp_axis(zoom),
                focus,
                iris,
            )
        )

    def preset_store(self, preset: int | None) -> None:
        self._action("preset_store", preset or 0)

    def preset_recall(self, preset: int | None) -> None:
        self._action("preset_recall", preset or 0)

    def preset_clear(self, preset: int | None) -> None:
        self._action("preset_clear", preset or 0)

    def white_balance_auto(self) -> None:
        self._action("wb_auto", 0)

    def white_balance_one_push(self) -> None:
        self._action("wb_one_push", 0)

    def focus_auto(self) -> None:
        self._action("focus_auto", 0)

    def focus_manual(self) -> None:
        self._action("focus_manual", 0)

    def focus_one_push(self) -> None:
        self._action("focus_one_push", 0)

    def iris_auto(self) -> None:
        self._action("iris_auto", 0)

    def menu(self, on: bool | None) -> None:
        if on is True:
            self._action("menu_on", 0)
        elif on is False:
            self._action("menu_off", 0)
        else:
            self._action("menu_toggle", 0)

    def menu_confirm(self) -> None:
        self._action("menu_confirm", 0)

    def menu_return(self) -> None:
        self._action("menu_return", 0)

    def tracking_on(self) -> None:
        self._action("tracking_on", 0)

    def tracking_off(self) -> None:
        self._action("tracking_off", 0)

    def home(self) -> None:
        self._action("home", 0)

    def _active(self) -> bool:
        return bool(self.pan or self.tilt or self.zoom or self.focus or self.iris)

    def _lens_held(self) -> bool:
        return bool(self.focus or self.iris)

    def _seq(self) -> int:
        value = self._next
        self._next = 1 if value >= 0xFFFFFFFF else value + 1
        return value

    def _send_motion(
        self,
        *,
        active: bool,
        camera: str | None = None,
        clear: bool = False,
    ) -> None:
        target = camera if camera is not None else self.live.snapshot()["selected_camera"]
        if not target:
            return
        packet = MotionPacket(
            self.live.station_id(),
            self._seq(),
            target,
            active,
            0.0 if clear else self.pan,
            0.0 if clear else self.tilt,
            0.0 if clear else self.zoom,
            0 if clear else self.focus,
            0 if clear else self.iris,
        )
        if clear:
            self.pan = self.tilt = self.zoom = 0.0
            self.focus = self.iris = 0
        self._submit(packet)

    def _action(self, name: str, arg: int) -> None:
        camera = self.live.snapshot()["selected_camera"]
        if not camera:
            logger.warning("no camera selected; dropped %s", name)
            return
        self.action_on_camera(camera, name, arg)


def bind_udp(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    sock.settimeout(0.5)
    return sock


def run_station_socket(
    sock: socket.socket,
    *,
    owner: SerialOwner | None,
    live: LiveState,
    destination: tuple[str, int] | None,
    stopped,
) -> None:
    poll_at = 0.0
    while not stopped():
        current = live.get_config()
        poll_to = destination
        if owner is None and current.station is not None:
            poll_to = (current.station.serial_host, current.station.serial_port)
        secret = station_secret(live)
        if owner is None and poll_to is not None and time.monotonic() >= poll_at:
            try:
                sock.sendto(encode_poll(live.station_id(), 0, secret), poll_to)
            except (OSError, ValueError) as exc:
                logger.warning("station poll failed: %s", exc)
            poll_at = time.monotonic() + 1.0
        try:
            data, addr = sock.recvfrom(2048)
        except TimeoutError:
            continue
        except OSError:
            if stopped():
                break
            logger.warning("station socket closed")
            break
        try:
            message = decode(data, secret)
        except ValueError as exc:
            logger.debug("dropped station packet from %s: %s", addr, exc)
            continue
        if owner is not None:
            now = time.monotonic()
            if isinstance(message, (MotionPacket, ActionPacket)):
                owner.handle(message, now)
            if isinstance(message, PollPacket):
                owner.note_station(message.station, now)
            if isinstance(message, (MotionPacket, ActionPacket, PollPacket)):
                views = owner.lease_views(time.monotonic())
                live.set_leases(_lease_dicts(views))
                try:
                    sock.sendto(encode_status(owner.station_id, views, secret), addr)
                except (OSError, ValueError) as exc:
                    logger.warning("station reply failed: %s", exc)
        elif isinstance(message, StatusPacket):
            live.set_leases(_lease_dicts(message.leases))


def publish_leases(owner: SerialOwner, live: LiveState) -> None:
    live.set_leases(_lease_dicts(owner.lease_views(time.monotonic())))


def _lease_dicts(views) -> list[dict]:
    return [
        {"camera": view.camera, "owner": view.owner, "hold_ms": view.hold_ms}
        for view in views
    ]


def station_secret(live: LiveState) -> str:
    config = live.get_config()
    if config.station is None or not config.station.secret:
        return ""
    return config.station.secret


def encode_command(packet: MotionPacket | ActionPacket, secret: str) -> bytes:
    return encode(packet, secret)


def _clamp_axis(value: float) -> float:
    return max(-1.0, min(1.0, float(value)))
