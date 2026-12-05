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
    _async_follow_redirects,
    alternative_urls,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

STREAM = "custom_components.devialet.stream"
STATION = "https://radio.invalid/p3_mp3_h?token=1"
AUDIO = b"ID3" + bytes(range(256)) * 200


@pytest.fixture
async def http(hass: HomeAssistant) -> None:
    """Load http and register the stream view, as the integration does."""
    assert await async_setup_component(hass, "http", {})
    hass.config.internal_url = "http://ha.invalid:8123"
    hass.http.register_view(DevialetStreamView())


async def alternatives(hass: HomeAssistant, url: str) -> list[str]:
    return [alternative async for alternative in alternative_urls(hass, url)]


async def proxied_path(hass: HomeAssistant, url: str = STATION) -> str:
    """The signed path the speaker is handed for url, without the host."""
    with patch(f"{STREAM}._async_follow_redirects", return_value=url):
        proxied = URL((await alternatives(hass, url))[-1])
    return str(proxied.relative())


async def test_http_url_has_no_alternatives(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get("http://radio.invalid/a.mp3")
    assert await alternatives(hass, "http://radio.invalid/a.mp3") == []


async def test_https_alternatives(
    hass: HomeAssistant, http: None, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(STATION)
    plain, proxied = await alternatives(hass, STATION)
    assert plain == "http://radio.invalid/p3_mp3_h?token=1"
    assert proxied.startswith(f"http://ha.invalid:8123{STREAM_URL}/")
    assert "authSig=" in proxied


async def test_redirect_to_http_is_the_alternative(
    hass: HomeAssistant, http: None
) -> None:
    target = "http://cdn.invalid/p3musikk_mp3_h"
    with patch(f"{STREAM}._async_follow_redirects", return_value=target):
        assert await alternatives(hass, "http://lyd.invalid/p3musikk") == [target]


async def test_redirect_to_https_is_tried_over_http(
    hass: HomeAssistant, http: None
) -> None:
    target = "https://cdn.invalid/p3musikk_mp3_h"
    with patch(f"{STREAM}._async_follow_redirects", return_value=target):
        plain, proxied = await alternatives(hass, "https://lyd.invalid/p3musikk")
    assert plain == "http://cdn.invalid/p3musikk_mp3_h"
    # The stream passed on through Home Assistant skips the redirect too.
    with patch(f"{STREAM}._async_follow_redirects", return_value=target):
        assert proxied == (await alternatives(hass, target))[-1]


async def test_redirects_are_followed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(STATION)
    assert await _async_follow_redirects(hass, STATION) == STATION


async def test_unreachable_url_is_kept(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(STATION, exc=ClientError("down"))
    assert await _async_follow_redirects(hass, STATION) == STATION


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

    response = await client.get(await proxied_path(hass))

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

    response = await client.head(await proxied_path(hass))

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
    assert (await client.get(await proxied_path(hass))).status == 502


async def test_station_unreachable_is_bad_gateway(
    hass: HomeAssistant,
    http: None,
    aioclient_mock: AiohttpClientMocker,
    hass_client_no_auth,
) -> None:
    aioclient_mock.get(STATION, exc=ClientError("down"))
    client = await hass_client_no_auth()
    assert (await client.get(await proxied_path(hass))).status == 502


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
    unsigned = (await proxied_path(hass)).split("?", 1)[0]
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
        response = await client.get(await proxied_path(hass))

    assert response.status == 200
    assert writes == 1
