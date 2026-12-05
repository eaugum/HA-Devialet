"""Passing an HTTPS stream on to the speaker over HTTP."""
from __future__ import annotations

from unittest.mock import patch

from aiohttp import ClientError, web
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)
from yarl import URL

from custom_components.devialet.stream import (
    STREAM_URL,
    DevialetStreamView,
    alternative_urls,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

STATION = "https://radio.invalid/p3_mp3_h?token=1"
AUDIO = b"ID3" + bytes(range(256)) * 200


@pytest.fixture
async def http(hass: HomeAssistant) -> None:
    """Load http and register the stream view, as the integration does."""
    assert await async_setup_component(hass, "http", {})
    hass.config.internal_url = "http://ha.invalid:8123"
    hass.http.register_view(DevialetStreamView())


def proxied_path(hass: HomeAssistant, url: str = STATION) -> str:
    """The signed path the speaker is handed for url, without the host."""
    proxied = URL(list(alternative_urls(hass, url))[-1])
    return str(proxied.relative())


async def test_http_url_has_no_alternatives(hass: HomeAssistant) -> None:
    assert list(alternative_urls(hass, "http://radio.invalid/a.mp3")) == []


async def test_https_alternatives(hass: HomeAssistant, http: None) -> None:
    plain, proxied = alternative_urls(hass, STATION)
    assert plain == "http://radio.invalid/p3_mp3_h?token=1"
    assert proxied.startswith(f"http://ha.invalid:8123{STREAM_URL}/")
    assert "authSig=" in proxied


async def test_stream_is_passed_on(
    hass: HomeAssistant,
    http: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth,
) -> None:
    aioclient_mock.get(
        STATION,
        content=AUDIO,
        headers={"Content-Type": "audio/mpeg", "icy-name": "NRK P3", "Server": "x"},
    )
    client = await hass_client_no_auth()

    response = await client.get(proxied_path(hass))

    assert response.status == 200
    assert response.headers["Content-Type"] == "audio/mpeg"
    assert response.headers["icy-name"] == "NRK P3"
    assert "x" not in response.headers.getall("Server", [])
    assert await response.read() == AUDIO
    assert str(aioclient_mock.mock_calls[0][1]) == STATION


async def test_head_has_headers_only(
    hass: HomeAssistant,
    http: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth,
) -> None:
    aioclient_mock.get(STATION, content=AUDIO, headers={"Content-Type": "audio/aac"})
    client = await hass_client_no_auth()

    response = await client.head(proxied_path(hass))

    assert response.status == 200
    assert response.headers["Content-Type"] == "audio/aac"
    assert await response.read() == b""


async def test_station_error_is_bad_gateway(
    hass: HomeAssistant,
    http: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth,
) -> None:
    aioclient_mock.get(STATION, status=404)
    client = await hass_client_no_auth()
    assert (await client.get(proxied_path(hass))).status == 502


async def test_station_unreachable_is_bad_gateway(
    hass: HomeAssistant,
    http: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth,
) -> None:
    aioclient_mock.get(STATION, exc=ClientError("down"))
    client = await hass_client_no_auth()
    assert (await client.get(proxied_path(hass))).status == 502


@pytest.mark.parametrize(
    "token",
    [
        "a",  # not base64
        "_w",  # not UTF-8
        "aHR0cDovL3JhZGlvLmludmFsaWQv",  # http://radio.invalid/
    ],
)
async def test_only_https_streams_are_passed_on(
    hass: HomeAssistant, http: None, hass_client, token: str
) -> None:
    client = await hass_client()
    assert (await client.get(f"{STREAM_URL}/{token}")).status == 404


async def test_stream_needs_a_signed_url(
    hass: HomeAssistant, http: None, hass_client_no_auth
) -> None:
    client = await hass_client_no_auth()
    unsigned = proxied_path(hass).split("?", 1)[0]
    assert (await client.get(unsigned)).status == 401


async def test_speaker_hanging_up_ends_the_stream(
    hass: HomeAssistant,
    http: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth,
) -> None:
    aioclient_mock.get(STATION, content=AUDIO, headers={"Content-Type": "audio/mpeg"})
    client = await hass_client_no_auth()
    writes = 0

    async def hang_up(self, data: bytes) -> None:
        nonlocal writes
        writes += 1
        raise ConnectionResetError

    with patch.object(web.StreamResponse, "write", hang_up):
        response = await client.get(proxied_path(hass))

    assert response.status == 200
    assert writes == 1
