"""Announcements: play a URL over UPnP, then put back what was playing."""
from __future__ import annotations

import asyncio
from asyncio import sleep
from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING

from .const import CONF_ANNOUNCE_VOLUME, DEFAULT_ANNOUNCE_VOLUME
from .devialet_api import DevialetApiError

if TYPE_CHECKING:
    from .coordinator import DevialetCoordinator

_LOGGER = logging.getLogger(__name__)

# Sources that play_source brings back after the speaker was on upnp. Spotify
# and AirPlay are left with nothing playing, so they aren't resumed.
RESTORABLE_SOURCES = frozenset({"optical"})

# Seconds an announcement may play before it's stopped
ANNOUNCE_TIMEOUT = 300

# Seconds to wait for the speaker to report the upnp source, and between polls
SOURCE_SWITCH_TIMEOUT = 5
SOURCE_POLL_INTERVAL = 0.5


@dataclass(frozen=True)
class _Snapshot:
    """What to put back after the announcements."""

    resume_source_id: str | None
    volume: int | None
    muted: bool


class Announcer:
    """Plays announcements one at a time, then puts back what was playing.

    Announcements that arrive while one plays wait for it. The first in such
    a burst remembers the state; only the last one puts it back, so the
    speaker isn't sent back to its source between announcements.
    """

    def __init__(self, coordinator: DevialetCoordinator) -> None:
        """Initialize the announcer."""
        self._coordinator = coordinator
        self._lock = asyncio.Lock()
        # Announcements playing or waiting to play
        self._pending = 0
        self._snapshot: _Snapshot | None = None

    async def async_announce(self, url: str, title: str, mime_type: str | None) -> None:
        """Play a URL as an announcement and wait until it's done.

        Raises RendererNotFound or DevialetError, after the state is put back.
        """
        self._pending += 1
        try:
            async with self._lock:
                if self._snapshot is None:
                    self._coordinator.volume.cancel_fade()
                    self._snapshot = self._take_snapshot()
                    if self._snapshot.muted:
                        await self._coordinator.api.unmute()
                await self._async_play(url, title, mime_type)
        finally:
            self._pending -= 1
            if self._pending == 0 and (snapshot := self._snapshot) is not None:
                self._snapshot = None
                async with self._lock:
                    await self._async_restore(snapshot)

    def _take_snapshot(self) -> _Snapshot:
        playback = (self._coordinator.data or {}).get("playback") or {}
        source = playback.get("source") or {}
        source_type = (source.get("type") or "").lower()
        resume = None
        if playback.get("playingState") == "playing" and source_type in RESTORABLE_SOURCES:
            resume = source.get("sourceId")
        return _Snapshot(
            resume_source_id=resume,
            volume=self._coordinator.volume.current,
            muted=playback.get("muteState") == "muted",
        )

    async def _async_play(self, url: str, title: str, mime_type: str | None) -> None:
        renderer = self._coordinator.renderer
        await renderer.async_play(url, title, mime_type)
        volume = self._coordinator.config_entry.options.get(
            CONF_ANNOUNCE_VOLUME, DEFAULT_ANNOUNCE_VOLUME
        )
        # The speaker keeps a volume per source, so it's set once on upnp.
        if volume > 0 and await self._async_wait_for_upnp():
            await self._coordinator.volume.async_set(volume)
        try:
            await renderer.async_wait_finished(ANNOUNCE_TIMEOUT)
        except TimeoutError:
            _LOGGER.warning("Announcement still playing after %s s, stopping it", ANNOUNCE_TIMEOUT)
            await renderer.async_stop()

    async def _async_wait_for_upnp(self) -> bool:
        """Return True once IP Control reports the upnp source."""
        for attempt in range(int(SOURCE_SWITCH_TIMEOUT / SOURCE_POLL_INTERVAL)):
            if attempt:
                await sleep(SOURCE_POLL_INTERVAL)
            try:
                playback = await self._coordinator.api.get_current_source()
            except DevialetApiError:
                # No current source while it switches
                continue
            if ((playback.get("source") or {}).get("type") or "").lower() == "upnp":
                return True
        _LOGGER.debug("The speaker didn't switch to upnp; announcement volume not set")
        return False

    async def _async_restore(self, snapshot: _Snapshot) -> None:
        if snapshot.muted:
            await self._coordinator.api.mute()
        if snapshot.resume_source_id is not None:
            # The speaker brings back that source's own volume.
            await self._coordinator.api.play_source(snapshot.resume_source_id)
        elif snapshot.volume is not None:
            await self._coordinator.volume.async_set(snapshot.volume)
