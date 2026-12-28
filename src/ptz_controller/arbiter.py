"""Last-active station wins, per camera.

An active packet (stick outside the deadzone, a held lens button, or a button
action) takes that camera and starts a hold. Centered packets from the station
that owns the camera still apply after that hold, so a late stick release still
stops the camera. A resting stick from any other station is ignored and does
not cancel whoever is moving. Another station's active packet preempts
immediately.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from ptz_controller.station_proto import ActionPacket, LeaseView, MotionPacket

logger = logging.getLogger(__name__)

# A station that has been silent this long is treated as restarted. Polls
# arrive about once a second, so a live station stays inside this window.
RESTART_SILENCE_SECONDS = 2.0


@dataclass
class _Lease:
    station: str
    until: float


class Arbiter:
    def __init__(self, hold_seconds: float) -> None:
        if hold_seconds <= 0:
            raise ValueError("hold_seconds must be positive")
        self.hold_seconds = hold_seconds
        self._leases: dict[str, _Lease] = {}
        self._seq: dict[tuple[str, str], int] = {}
        self._seen: dict[str, float] = {}

    def note_station(self, station: str, now: float) -> None:
        self._prune_silent(now)
        last = self._seen.get(station)
        if last is not None and (now - last) >= RESTART_SILENCE_SECONDS:
            self._forget_station(station)
            logger.info("station %s reappeared; sequence history cleared", station)
        self._seen[station] = now

    def decide(self, packet: MotionPacket | ActionPacket, now: float) -> bool:
        self.note_station(packet.station, now)
        key = (packet.station, packet.camera)
        last = self._seq.get(key)
        if last is not None and packet.seq == 1 and last > 1:
            logger.info("station %s sequence restarted", packet.station)
            self._forget_station(packet.station)
            last = None
        if last is not None and not _newer(packet.seq, last):
            return False
        self._seq[key] = packet.seq
        lease = self._leases.get(packet.camera)
        if packet.active:
            if lease is None or lease.station != packet.station:
                logger.info("lease camera=%s station=%s", packet.camera, packet.station)
            self._leases[packet.camera] = _Lease(packet.station, now + self.hold_seconds)
            return True
        if lease is not None and lease.station == packet.station:
            return True
        return False

    def snapshot(self, now: float) -> tuple[LeaseView, ...]:
        views: list[LeaseView] = []
        for camera in sorted(self._leases):
            lease = self._leases[camera]
            remain = int(round(max(0.0, lease.until - now) * 1000))
            if remain > 65535:
                remain = 65535
            views.append(LeaseView(camera, lease.station, remain))
        return tuple(views)

    def retain(self, camera_ids: set[str]) -> None:
        self._leases = {key: value for key, value in self._leases.items() if key in camera_ids}
        self._seq = {key: value for key, value in self._seq.items() if key[1] in camera_ids}

    def _prune_silent(self, now: float) -> None:
        stale = [
            station
            for station, seen in self._seen.items()
            if (now - seen) >= RESTART_SILENCE_SECONDS
        ]
        for station in stale:
            self._forget_station(station)
            self._seen.pop(station, None)

    def _forget_station(self, station: str) -> None:
        self._seq = {key: value for key, value in self._seq.items() if key[0] != station}


def _newer(seq: int, last: int) -> bool:
    if seq == last:
        return False
    return ((seq - last) & 0xFFFFFFFF) < 0x80000000
