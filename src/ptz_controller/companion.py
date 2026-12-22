"""Bitfocus Companion HTTP remote control.

Companion 5.1 still documents button presses on the HTTP remote control API,
not on the newer ``/api/v2`` REST API (that API is for configuration, uses a
Bearer key, and does not yet document a press route). The deprecated form
``/press/bank/<page>/<bank>`` is not used.

  POST /api/location/<page>/<row>/<column>/press
  POST /api/location/<page>/<row>/<column>/down
  POST /api/location/<page>/<row>/<column>/up

See https://companion.free/user-guide/v5.1/remote-control/http-remote-control/
Page numbers in that guide are 1-based. Row and column are 0-based.
The HTTP API has no API key. ``authorization`` is sent only when set, for a
reverse proxy in front of Companion.
"""

from __future__ import annotations

import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

logger = logging.getLogger(__name__)

ENDPOINTS = ("press", "down", "up", "rotate-left", "rotate-right")
Opener = Callable[..., object]


@dataclass(frozen=True)
class CompanionConnection:
    host: str
    port: int
    scheme: str = "http"
    authorization: str | None = None


@dataclass(frozen=True)
class CompanionAction:
    connection: str
    page: int
    row: int
    column: int
    endpoint: str = "press"


class CompanionClient:
    def __init__(
        self,
        connections: dict[str, CompanionConnection],
        actions: dict[str, CompanionAction],
        *,
        timeout: float = 2.0,
        opener: Opener | None = None,
    ) -> None:
        self._connections = connections
        self._actions = actions
        self._timeout = timeout
        self._opener = opener or urllib.request.urlopen

    def trigger(self, action_id: str, endpoint: str | None = None) -> None:
        try:
            action = self._actions[action_id]
        except KeyError as exc:
            raise KeyError(f"unknown companion action {action_id!r}") from exc
        connection = self._connections[action.connection]
        chosen = endpoint or action.endpoint
        if chosen not in ENDPOINTS:
            raise ValueError(f"unsupported companion endpoint {chosen!r}")
        url = (
            f"{connection.scheme}://{connection.host}:{connection.port}"
            f"/api/location/{action.page}/{action.row}/{action.column}/{chosen}"
        )
        request = urllib.request.Request(url, data=b"", method="POST")
        if connection.authorization:
            request.add_header("Authorization", connection.authorization)
        logger.info(
            "companion action=%s endpoint=%s url=%s",
            action_id,
            chosen,
            url,
        )
        try:
            with self._opener(request, timeout=self._timeout) as response:
                response.read()
        except urllib.error.URLError:
            logger.exception("companion request failed action=%s", action_id)
            raise
