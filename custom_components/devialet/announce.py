"""Announcements: play a URL over UPnP, then put back what was playing."""
from __future__ import annotations

import asyncio
from asyncio import sleep
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING, Any

from .const import CONF_ANNOUNCE_VOLUME, DEFAULT_ANNOUNCE_VOLUME
from .devialet_api import DevialetApiError, DevialetConnectionError, DevialetError

if TYPE_CHECKING:
    from .coordinator import DevialetCoordinator

_LOGGER = logging.getLogger(__name__)

# Sources that play_source brings back after the speaker was on upnp. Spotify
# and AirPlay are left with nothing playing, so they aren't resumed.
RESTORABLE_SOURCES = frozenset({"optical"})

# Seconds an announcement may play before it's stopped
ANNOUNCE_TIMEOUT = 300

# Seconds to wait for the speaker to report a new source, and between polls
SOURCE_SWITCH_TIMEOUT = 5
SOURCE_POLL_INTERVAL = 0.5


@dataclass(frozen=True)
class _Snapshot:
    """What to put back after the announcements."""

    resume_source_id: str | None
    volume: int | None
    muted: bool


def _source(playback: dict[str, Any]) -> dict[str, Any]:
    return playback.get("source") or {}


class Announcer:
    """Plays announcements one at a time, then puts back what was playing.

    Announcements that arrive while one plays wait for it. The first in such
    a burst remembers the state; only the last one puts it back, so the
    speaker isn't sent back to its source between announcements.

    The speaker may keep mute per source, so it's unmuted once it reports
    upnp, and muted again once the old source is back.
    """

    def __init__(self, coordinator: DevialetCoordinator) -> None:
        """Initialize the announcer."""
        self._coordinator = coordinator
        self._lock = asyncio.Lock()
        # Announcements playing or waiting to play
        self._pending = 0
        self._snapshot: _Snapshot | None = None
        # Whether this burst unmuted the speaker
        self._unmuted = False

    async def async_announce(self, url: str, title: str, mime_type: str | None) -> None:
        """Play a URL as an announcement and wait until it's done.

        It runs as a task of the config entry, so unloading the entry stops
        it; the state is still put back, and this returns without an error.

        Raises RendererNotFound or DevialetError, after the state is put back.
        An error while putting it back is raised only if the announcement
        itself didn't fail.
        """
        coordinator = self._coordinator
        task = coordinator.config_entry.async_create_background_task(
            coordinator.hass,
            self._async_announce(url, title, mime_type),
            f"{coordinator.name} announcement",
        )
        try:
            # If the caller is cancelled, so is the announcement.
            await task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if not task.cancelled() or (current is not None and current.cancelling()):
                raise
            _LOGGER.debug("Announcement stopped because the entry was unloaded")

    async def _async_announce(self, url: str, title: str, mime_type: str | None) -> None:
        self._pending += 1
        try:
            async with self._lock:
                if self._snapshot is None:
                    self._coordinator.volume.cancel_fade()
                    self._snapshot = self._take_snapshot()
                    self._unmuted = False
                await self._async_play(url, title, mime_type, self._snapshot)
        except BaseException:
            await self._async_done()
            raise
        if (error := await self._async_done()) is not None:
            raise error

    async def _async_done(self) -> DevialetError | None:
        """Put back the state if no other announcement is waiting."""
        self._pending -= 1
        if self._pending or (snapshot := self._snapshot) is None:
            return None
        self._snapshot = None
        async with self._lock:
            return await self._async_restore(snapshot)

    def _take_snapshot(self) -> _Snapshot:
        playback = (self._coordinator.data or {}).get("playback") or {}
        source = _source(playback)
        source_type = (source.get("type") or "").lower()
        resume = None
        if playback.get("playingState") == "playing" and source_type in RESTORABLE_SOURCES:
            resume = source.get("sourceId")
        return _Snapshot(
            resume_source_id=resume,
            volume=self._coordinator.volume.current,
            muted=playback.get("muteState") == "muted",
        )

    async def _async_play(
        self, url: str, title: str, mime_type: str | None, snapshot: _Snapshot
    ) -> None:
        coordinator = self._coordinator
        renderer = coordinator.renderer
        announce_volume = coordinator.config_entry.options.get(
            CONF_ANNOUNCE_VOLUME, DEFAULT_ANNOUNCE_VOLUME
        )
        # 0 keeps the volume the speaker was at.
        volume = announce_volume if announce_volume > 0 else snapshot.volume
        try:
            await renderer.async_play(url, title, mime_type)
            if snapshot.muted or volume is not None:
                on_upnp = await self._async_wait_for_source(
                    lambda playback: (_source(playback).get("type") or "").lower() == "upnp"
                )
                if snapshot.muted and not self._unmuted:
                    # Even if upnp wasn't confirmed: a muted announcement is useless.
                    await coordinator.api.unmute()
                    self._unmuted = True
                # The speaker keeps a volume per source, so it's set once on upnp.
                if volume is not None and on_upnp:
                    await coordinator.volume.async_set(volume)
            try:
                await renderer.async_wait_finished(ANNOUNCE_TIMEOUT)
            except TimeoutError:
                _LOGGER.warning(
                    "Announcement still playing after %s s, stopping it", ANNOUNCE_TIMEOUT
                )
                await renderer.async_stop()
        except BaseException:
            # Don't leave the clip playing, e.g. muted after a failed unmute.
            try:
                await renderer.async_stop()
            except DevialetError as err:
                _LOGGER.debug("Could not stop the announcement: %s", err)
            raise

    async def _async_wait_for_source(
        self, reached: Callable[[dict[str, Any]], bool]
    ) -> dict[str, Any] | None:
        """Poll the current source until reached; return it, or None if it isn't."""
        api = self._coordinator.api
        for attempt in range(int(SOURCE_SWITCH_TIMEOUT / SOURCE_POLL_INTERVAL)):
            if attempt:
                await sleep(SOURCE_POLL_INTERVAL)
            try:
                playback = await api.get_current_source()
            except DevialetApiError:
                # No current source while it switches
                continue
            except DevialetConnectionError as err:
                _LOGGER.debug("Could not check the current source: %s", err)
                return None
            if reached(playback):
                return playback
        _LOGGER.debug("The speaker didn't switch source in %s s", SOURCE_SWITCH_TIMEOUT)
        return None

    async def _async_restore(self, snapshot: _Snapshot) -> DevialetError | None:
        """Put back the state, every step even if one fails. Return the first error."""
        coordinator = self._coordinator
        errors: list[DevialetError] = []

        async def attempt(what: str, step: Callable[[], Awaitable[None]]) -> bool:
            try:
                await step()
            except DevialetError as err:
                _LOGGER.warning("Could not %s after the announcement: %s", what, err)
                errors.append(err)
                return False
            return True

        if (source_id := snapshot.resume_source_id) is not None and await attempt(
            "resume the source", lambda: coordinator.api.play_source(source_id)
        ):
            # The speaker brings back that source's own volume.
            await self._async_wait_for_source(
                lambda playback: _source(playback).get("sourceId") == source_id
            )
        if self._unmuted:
            self._unmuted = False
            await attempt("mute", coordinator.api.mute)
        if source_id is None and snapshot.volume is not None:
            volume = snapshot.volume
            await attempt("set the volume back", lambda: coordinator.volume.async_set(volume))
        await self._async_refresh_playback()
        return errors[0] if errors else None

    async def _async_refresh_playback(self) -> None:
        """Store the current source, so the next snapshot sees what was put back.

        The speaker may not have pushed it yet, or push may be down.
        """
        try:
            playback: dict[str, Any] | None = await self._coordinator.api.get_current_source()
        except DevialetApiError:
            playback = None  # No current source
        except DevialetConnectionError as err:
            _LOGGER.debug("Could not read the current source: %s", err)
            return
        self._coordinator.async_set_playback(playback)
