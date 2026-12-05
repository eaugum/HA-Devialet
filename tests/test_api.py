"""The notification websocket protocol in DevialetAPI."""
from __future__ import annotations

import json
import logging
from typing import Any

import aiohttp
import pytest

from custom_components.devialet.const import API_VOLUME
from custom_components.devialet.devialet_api import (
    DevialetAPI,
    DevialetApiError,
    DevialetConnectionError,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession

HOST = "192.168.1.50"


@pytest.fixture(autouse=True)
def push() -> None:
    """Test the real listen_notifications, not conftest's stand-in."""


def _text(payload: Any) -> aiohttp.WSMessage:
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    return aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, raw, None)


class FakeWebSocket:
    def __init__(self, messages: list[aiohttp.WSMessage]) -> None:
        self.sent: list[Any] = []
        self._messages = messages

    async def send_json(self, data: Any) -> None:
        self.sent.append(data)

    async def __aenter__(self) -> FakeWebSocket:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def __aiter__(self):
        return self._iterate()

    async def _iterate(self):
        for message in self._messages:
            yield message


class FakeSession:
    def __init__(self, ws: FakeWebSocket | None = None, exc: Exception | None = None) -> None:
        self.ws = ws
        self.exc = exc
        self.url: str | None = None

    async def ws_connect(self, url: str, **kwargs: Any) -> FakeWebSocket:
        self.url = url
        if self.exc:
            raise self.exc
        return self.ws


async def _listen(session: FakeSession) -> tuple[list[tuple[str, dict]], int]:
    received: list[tuple[str, dict]] = []
    connected = 0

    def on_connected() -> None:
        nonlocal connected
        connected += 1

    api = DevialetAPI(HOST, session)  # type: ignore[arg-type]
    with pytest.raises(DevialetConnectionError):
        await api.listen_notifications(
            [API_VOLUME], on_connected, lambda e, d: received.append((e, d))
        )
    return received, connected


async def test_subscribes_and_delivers_notifications() -> None:
    ws = FakeWebSocket(
        [
            _text({"messageType": "subscriptionManagement",
                   "messageData": {"currentSubscriptions": ["/systems/current/sources/current/soundControl/volume"],
                                   "failedSubscriptions": []}}),
            _text({"messageType": "notification",
                   "subscription": "/systems/current/sources/current/soundControl/volume",
                   "messageData": {"volume": 35}}),
        ]
    )
    session = FakeSession(ws)
    received, connected = await _listen(session)

    assert session.url == f"ws://{HOST}/ipcontrol/v1/notifications"
    assert ws.sent == [
        {
            "messageType": "subscriptionManagement",
            "messageData": {
                "requiredSubscriptions": ["/systems/current/sources/current/soundControl/volume"]
            },
        }
    ]
    assert connected == 1
    assert received == [(API_VOLUME, {"volume": 35})]


async def test_ignores_bad_messages() -> None:
    ws = FakeWebSocket(
        [
            _text("not json"),
            _text([1, 2]),
            aiohttp.WSMessage(aiohttp.WSMsgType.BINARY, b"\x00", None),
            _text({"messageType": "somethingElse"}),
            _text({"messageType": "notification", "subscription": "/x", "messageData": "nope"}),
            _text({"messageType": "notification",
                   "subscription": "/systems/current/sources/current/soundControl/volume",
                   "messageData": {"volume": 1}}),
        ]
    )
    received, _ = await _listen(FakeSession(ws))
    assert received == [(API_VOLUME, {"volume": 1})]


async def test_warns_about_failed_subscriptions(caplog: pytest.LogCaptureFixture) -> None:
    ws = FakeWebSocket(
        [
            _text({"messageType": "subscriptionManagement",
                   "messageData": {"failedSubscriptions": ["/systems/current/settings/audio/nightMode"]}}),
            _text({"messageType": "subscriptionManagement", "messageData": {},
                   "error": {"code": "InvalidValue"}}),
        ]
    )
    with caplog.at_level(logging.WARNING):
        await _listen(FakeSession(ws))
    assert "nightMode" in caplog.text
    assert "InvalidValue" in caplog.text


@pytest.mark.parametrize("exc", [aiohttp.ClientError("refused"), TimeoutError()])
async def test_connect_errors_become_connection_errors(exc: Exception) -> None:
    received, connected = await _listen(FakeSession(exc=exc))
    assert (received, connected) == ([], 0)


async def test_http_error_without_error_body(hass, aioclient_mock) -> None:
    aioclient_mock.get(f"http://{HOST}{API_VOLUME}", status=500, json={})
    session = async_get_clientsession(hass)
    with pytest.raises(DevialetApiError, match="HTTP 500"):
        await DevialetAPI(HOST, session).get(API_VOLUME)


async def test_unknown_eq_preset_is_rejected(hass) -> None:
    with pytest.raises(ValueError, match="Invalid EQ preset"):
        await DevialetAPI(HOST, async_get_clientsession(hass)).set_eq_preset("nope")
