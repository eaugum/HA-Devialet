"""Other URLs to try for a stream the speaker won't take.

The speaker's UPnP renderer can't fetch HTTPS: it refuses the URL with error
716 (resource not found). It doesn't follow redirects either: it takes the
redirect itself for the stream and refuses it with 714 (illegal MIME type).

So the redirects are followed here first. Most radio stations serve the same
stream over plain HTTP. For the rest, Home Assistant fetches the stream and
passes it on to the speaker over HTTP on the local network.
"""
from __future__ import annotations

import base64
import binascii
from collections.abc import AsyncIterator
from http import HTTPStatus
import logging

from aiohttp import ClientError, ClientTimeout, hdrs, web

from homeassistant.components.http import HomeAssistantView
from homeassistant.components.media_player import async_process_play_media_url
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

_LOGGER = logging.getLogger(__name__)

STREAM_URL = "/api/devialet/stream"

# A live stream has no end, so only connecting and each read time out.
UPSTREAM_TIMEOUT = ClientTimeout(total=None, sock_connect=10, sock_read=30)

# Seconds to wait for a stream's headers when following its redirects
REDIRECT_TIMEOUT = ClientTimeout(total=10)

# Bytes passed on to the speaker at a time
CHUNK_SIZE = 16 * 1024

# Headers of the stream that are passed on to the speaker
PASSED_HEADERS = (hdrs.CONTENT_TYPE, "icy-name", "icy-br", "icy-genre")


async def alternative_urls(hass: HomeAssistant, url: str) -> AsyncIterator[str]:
    """Yield the URLs to try if the speaker refuses url, in order.

    They are where url redirects to, if that's HTTP; that URL over HTTP, if
    it's HTTPS; and then the stream passed on through Home Assistant.
    """
    final = await _async_follow_redirects(hass, url)
    tried = {url}
    if not _is_https(final):
        candidates = [final]
    else:
        candidates = ["http://" + final[len("https://") :], None]
    for candidate in candidates:
        if candidate is None:
            candidate = async_process_play_media_url(
                hass, f"{STREAM_URL}/{_encode(final)}"
            )
        if candidate not in tried:
            tried.add(candidate)
            yield candidate


async def _async_follow_redirects(hass: HomeAssistant, url: str) -> str:
    """Return where url ends up, or url itself if that can't be found out."""
    session = async_get_clientsession(hass)
    try:
        async with session.get(url, timeout=REDIRECT_TIMEOUT) as response:
            return str(response.url)
    except (ClientError, TimeoutError) as err:
        _LOGGER.debug("Can't follow %s: %r", url, err)
        return url


def _is_https(url: str) -> bool:
    return url.lower().startswith("https://")


def _encode(url: str) -> str:
    """Put url in one path segment. A query wouldn't be signed."""
    return base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")


def _decode(token: str) -> str | None:
    try:
        url = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode()
    except (binascii.Error, UnicodeDecodeError):
        return None
    return url if _is_https(url) else None


class DevialetStreamView(HomeAssistantView):
    """Passes an HTTPS stream on to the speaker over HTTP.

    The URL is signed by Home Assistant, so only streams it handed to the
    speaker can be fetched through it.
    """

    url = STREAM_URL + "/{token}"
    name = "api:devialet:stream"

    async def head(self, request: web.Request, token: str) -> web.StreamResponse:
        """Answer the renderer's look at the stream's type, without the stream."""
        return await self._async_relay(request, token, body=False)

    async def get(self, request: web.Request, token: str) -> web.StreamResponse:
        """Pass the stream on until the speaker or the station hangs up."""
        return await self._async_relay(request, token, body=True)

    async def _async_relay(
        self, request: web.Request, token: str, body: bool
    ) -> web.StreamResponse:
        if (url := _decode(token)) is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        hass: HomeAssistant = request.app["hass"]
        session = async_get_clientsession(hass)
        response: web.StreamResponse | None = None
        try:
            async with session.get(url, timeout=UPSTREAM_TIMEOUT) as upstream:
                if upstream.status != HTTPStatus.OK:
                    _LOGGER.debug("Stream %s answered %s", url, upstream.status)
                    return web.Response(status=HTTPStatus.BAD_GATEWAY)
                response = web.StreamResponse(
                    headers={
                        name: upstream.headers[name]
                        for name in PASSED_HEADERS
                        if name in upstream.headers
                    }
                )
                await response.prepare(request)
                if body:
                    async for chunk in upstream.content.iter_chunked(CHUNK_SIZE):
                        await response.write(chunk)
        except (ClientError, TimeoutError) as err:
            _LOGGER.debug("Stream %s failed: %r", url, err)
        except ConnectionResetError:
            _LOGGER.debug("The speaker stopped fetching %s", url)
        # Once the stream has started, its status can't change; it just ends.
        return response or web.Response(status=HTTPStatus.BAD_GATEWAY)
