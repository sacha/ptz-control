"""Shared web credentials for tests that open the debug page."""

from __future__ import annotations

import base64
import urllib.request

import pytest

WEB_PASSWORD = "change-me-web"
STATION_SECRET = "change-me-station"


def basic_auth_header(password: str = WEB_PASSWORD, username: str = "ptz") -> str:
    token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    return f"Basic {token}"


class _PasswordAuth(urllib.request.BaseHandler):
    def http_request(self, request: urllib.request.Request) -> urllib.request.Request:
        if request.get_header("Authorization") is None:
            request.add_unredirected_header("Authorization", basic_auth_header())
        return request

    https_request = http_request


@pytest.fixture(autouse=True)
def _install_web_password() -> None:
    opener = urllib.request.build_opener(_PasswordAuth)
    urllib.request.install_opener(opener)
    yield
    urllib.request.install_opener(urllib.request.build_opener())
