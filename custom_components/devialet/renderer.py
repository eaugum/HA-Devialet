"""Client for the speaker's UPnP media renderer."""
from __future__ import annotations

import asyncio
from asyncio import sleep
from collections.abc import AsyncIterator, Awaitable, Callable
import logging
from urllib.parse import urlparse

import aiohttp
from async_upnp_client.aiohttp import AiohttpSessionRequester
from async_upnp_client.client_factory import UpnpFactory
from async_upnp_client.exceptions import UpnpActionError, UpnpError
from async_upnp_client.profiles.dlna import DmrDevice, TransportState

from homeassistant.components import ssdp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .devialet_api import DevialetConnectionError, DevialetError
from .stream import alternative_urls

_LOGGER = logging.getLogger(__name__)

# HA's SSDP cache keeps each entry under the ST the device answered with. The
# Phantom answers as MediaRenderer:2; match the same versions as dlna_dmr.
MEDIA_RENDERER_STS = (
    "urn:schemas-upnp-org:device:MediaRenderer:1",
    "urn:schemas-upnp-org:device:MediaRenderer:2",
    "urn:schemas-upnp-org:device:MediaRenderer:3",
)

# The DIDL class that has artist, album and album art
MUSIC_TRACK = "object.item.audioItem.musicTrack"

# The UPnP errors the renderer gives for a URL it can't fetch: 716 (resource
# not found) for HTTPS, 714 (illegal MIME type) for a redirect.
CANT_FETCH = (714, 716)

# Seconds between transport state polls while waiting for a clip to end
POLL_INTERVAL = 0.5

# Seconds to wait for a clip to start playing. A clip shorter than one poll,
# or one the renderer never plays, counts as finished after this.
START_TIMEOUT = 10

# Seconds to wait for the renderer to allow Play after a new URL
CAN_PLAY_TIMEOUT = 5

# Seconds to wait for HA's SSDP cache to show the renderer at a new location
# after the old one refused, and between looks
REDISCOVER_TIMEOUT = 5
REDISCOVER_INTERVAL = 0.5

# Transport states with media loaded that has to be stopped before a new URL
ACTIVE_STATES = (TransportState.PLAYING, TransportState.PAUSED_PLAYBACK)

# Once a clip has played, these states mean it still is (e.g. rebuffering)
STILL_PLAYING_STATES = (TransportState.PLAYING, TransportState.TRANSITIONING)


class RendererNotFound(DevialetError):
    """HA's SSDP cache has no renderer for this speaker."""


class DevialetRenderer:
    """Plays URLs on the speaker over UPnP.

    The renderer's port changes whenever the speaker leaves the upnp source,
    so its location is looked up in HA's SSDP cache rather than configured.
    It's cached; on a connection error the cache is dropped and the call
    retried once, at the next location the SSDP cache shows. The cache only
    changes when the speaker announces itself, which can take a few seconds;
    if it doesn't, the retry goes to the same location (a brief network drop).
    """

    def __init__(
        self, hass: HomeAssistant, host: str, serial: Callable[[], str | None]
    ) -> None:
        """Initialize the client."""
        self._hass = hass
        self._host = host
        self._serial = serial
        self._device: DmrDevice | None = None

    @property
    def location(self) -> str | None:
        """Return the URL of the renderer's description, once found."""
        return self._device.device.device_url if self._device else None

    async def async_play(
        self,
        url: str,
        title: str,
        mime_type: str | None,
        didl: dict[str, str] | None = None,
    ) -> None:
        """Play a URL, stopping whatever the renderer is playing first.

        didl adds DIDL properties to the title, e.g. artist, album and
        album_art_uri. The speaker shows what they say.
        """

        async def play(device: DmrDevice) -> None:
            await device.async_update(do_ping=False)
            if device.transport_state in ACTIVE_STATES:
                await device.async_stop()
            await self._async_set_uri(device, url, title, mime_type, didl)
            await device.async_wait_for_can_play(CAN_PLAY_TIMEOUT)
            if not device.can_play:
                # DmrDevice.async_play would return without sending Play.
                raise DevialetConnectionError("The renderer didn't allow Play")
            await device.async_play()

        await self._async_call(play)

    async def _async_set_uri(
        self,
        device: DmrDevice,
        url: str,
        title: str,
        mime_type: str | None,
        didl: dict[str, str] | None,
    ) -> None:
        """Hand the renderer url, or another way to the same stream if it refuses.

        The renderer refuses what it can't fetch, e.g. any HTTPS URL or a
        redirect. The alternatives are only looked up once it has refused.
        """
        alternatives: AsyncIterator[str] | None = None
        while True:
            metadata = await device.construct_play_media_metadata(
                url,
                title,
                default_mime_type=mime_type,
                override_upnp_class=MUSIC_TRACK if didl else None,
                meta_data=didl,
            )
            try:
                await device.async_set_transport_uri(url, title, metadata)
            except UpnpActionError as err:
                if err.error_code not in CANT_FETCH:
                    raise
                if alternatives is None:
                    alternatives = alternative_urls(self._hass, url)
                if (alternative := await anext(alternatives, None)) is None:
                    raise
                _LOGGER.debug("The renderer can't fetch %s, trying %s", url, alternative)
                url = alternative
            else:
                return

    async def async_wait_finished(self, timeout: float) -> None:
        """Return once the renderer has been playing and then isn't.

        Also returns if it hasn't started playing within START_TIMEOUT
        seconds. Raises TimeoutError if the clip is still playing after
        timeout seconds.
        """
        played = False
        loop = asyncio.get_running_loop()
        start_deadline = loop.time() + START_TIMEOUT

        async def poll(device: DmrDevice) -> None:
            nonlocal played
            while True:
                await device.async_update(do_ping=False)
                state = device.transport_state
                if state == TransportState.PLAYING:
                    played = True
                elif played and state not in STILL_PLAYING_STATES:
                    return
                elif not played and loop.time() >= start_deadline:
                    _LOGGER.debug("Renderer never started playing")
                    return
                await asyncio.sleep(POLL_INTERVAL)

        async with asyncio.timeout(timeout):
            await self._async_call(poll)

    async def async_stop(self) -> None:
        """Stop playback."""

        async def stop(device: DmrDevice) -> None:
            await device.async_stop()

        await self._async_call(stop)

    async def _async_call(self, action: Callable[[DmrDevice], Awaitable[None]]) -> None:
        """Run action on the renderer, finding it again if it moved.

        Raises RendererNotFound, or DevialetConnectionError on any UPnP error.
        """
        location = self.location or await self._async_find_location()
        for attempt in (1, 2):
            try:
                if self._device is None:
                    self._device = await self._async_connect(location)
                await action(self._device)
            except aiohttp.ClientConnectionError as err:
                _LOGGER.debug("Renderer at %s unreachable: %r", location, err)
                self._device = None
                if attempt == 2:
                    raise DevialetConnectionError(str(err)) from err
                location = await self._async_find_new_location(location)
            except (UpnpError, aiohttp.ClientError) as err:
                raise DevialetConnectionError(str(err)) from err
            else:
                return

    async def _async_connect(self, location: str) -> DmrDevice:
        """Read the renderer's description at location."""
        requester = AiohttpSessionRequester(
            async_get_clientsession(self._hass), with_sleep=True
        )
        device = await UpnpFactory(requester, non_strict=True).async_create_device(
            location
        )
        return DmrDevice(device, None)

    async def _async_find_new_location(self, failed: str) -> str:
        """Wait for the SSDP cache to show the renderer somewhere other than failed.

        Returns failed if it doesn't within REDISCOVER_TIMEOUT. The renderer may
        drop out of the cache while it announces itself again; RendererNotFound
        is raised only if it's still missing at the end.
        """
        missing = False
        for attempt in range(int(REDISCOVER_TIMEOUT / REDISCOVER_INTERVAL) + 1):
            if attempt:
                await sleep(REDISCOVER_INTERVAL)
            try:
                location = await self._async_find_location()
            except RendererNotFound:
                missing = True
                continue
            missing = False
            if location != failed:
                return location
        if missing:
            raise RendererNotFound(f"No UPnP renderer found for {self._host}")
        _LOGGER.debug("The renderer didn't move in %s s, trying it again", REDISCOVER_TIMEOUT)
        return failed

    async def _async_find_location(self) -> str:
        """Find the renderer in HA's SSDP cache, by host or else by serial."""
        renderers = [
            info
            for found in await asyncio.gather(
                *(
                    ssdp.async_get_discovery_info_by_st(self._hass, st)
                    for st in MEDIA_RENDERER_STS
                )
            )
            for info in found
        ]
        locations = [info.ssdp_location for info in renderers if info.ssdp_location]
        for location in locations:
            if urlparse(location).hostname == self._host:
                return location
        if serial := self._serial():
            for info in renderers:
                if info.ssdp_location and info.upnp.get("serialNumber") == serial:
                    return info.ssdp_location
        raise RendererNotFound(f"No UPnP renderer found for {self._host}")
