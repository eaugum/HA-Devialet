"""Client for the speaker's UPnP media renderer."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
from urllib.parse import urlparse

import aiohttp
from async_upnp_client.aiohttp import AiohttpSessionRequester
from async_upnp_client.client_factory import UpnpFactory
from async_upnp_client.exceptions import UpnpError
from async_upnp_client.profiles.dlna import DmrDevice, TransportState

from homeassistant.components import ssdp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .devialet_api import DevialetConnectionError, DevialetError

_LOGGER = logging.getLogger(__name__)

MEDIA_RENDERER_ST = "urn:schemas-upnp-org:device:MediaRenderer:1"

# Seconds between transport state polls while waiting for a clip to end
POLL_INTERVAL = 0.5

# Transport states with media loaded that has to be stopped before a new URL
ACTIVE_STATES = (TransportState.PLAYING, TransportState.PAUSED_PLAYBACK)


class RendererNotFound(DevialetError):
    """HA's SSDP cache has no renderer for this speaker."""


class DevialetRenderer:
    """Plays URLs on the speaker over UPnP.

    The renderer's port changes whenever the speaker leaves the upnp source,
    so its location is looked up in HA's SSDP cache rather than configured.
    It's cached; on a connection error the cache is dropped, the location
    looked up again and the call retried once.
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

    async def async_play(self, url: str, title: str, mime_type: str | None) -> None:
        """Play a URL, stopping whatever the renderer is playing first."""

        async def play(device: DmrDevice) -> None:
            await device.async_update(do_ping=False)
            if device.transport_state in ACTIVE_STATES:
                await device.async_stop()
            metadata = await device.construct_play_media_metadata(
                url, title, default_mime_type=mime_type
            )
            await device.async_set_transport_uri(url, title, metadata)
            await device.async_wait_for_can_play()
            await device.async_play()

        await self._async_call(play)

    async def async_wait_finished(self, timeout: float) -> None:
        """Return once the renderer has been playing and then isn't.

        Raises TimeoutError if that doesn't happen within timeout seconds.
        """
        played = False

        async def poll(device: DmrDevice) -> None:
            nonlocal played
            while True:
                await device.async_update(do_ping=False)
                if device.transport_state == TransportState.PLAYING:
                    played = True
                elif played:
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
        for attempt in (1, 2):
            try:
                await action(await self._async_device())
            except aiohttp.ClientConnectionError as err:
                _LOGGER.debug("Renderer at %s unreachable: %r", self.location, err)
                self._device = None
                if attempt == 2:
                    raise DevialetConnectionError(str(err)) from err
            except (UpnpError, aiohttp.ClientError) as err:
                raise DevialetConnectionError(str(err)) from err
            else:
                return

    async def _async_device(self) -> DmrDevice:
        """Return the renderer, looking it up if it isn't cached."""
        if self._device is None:
            location = await self._async_find_location()
            requester = AiohttpSessionRequester(
                async_get_clientsession(self._hass), with_sleep=True
            )
            device = await UpnpFactory(requester, non_strict=True).async_create_device(
                location
            )
            self._device = DmrDevice(device, None)
        return self._device

    async def _async_find_location(self) -> str:
        """Find the renderer in HA's SSDP cache, by host or else by serial."""
        renderers = await ssdp.async_get_discovery_info_by_st(
            self._hass, MEDIA_RENDERER_ST
        )
        locations = [info.ssdp_location for info in renderers if info.ssdp_location]
        for location in locations:
            if urlparse(location).hostname == self._host:
                return location
        if serial := self._serial():
            for info in renderers:
                if info.ssdp_location and info.upnp.get("serialNumber") == serial:
                    return info.ssdp_location
        raise RendererNotFound(f"No UPnP renderer found for {self._host}")
