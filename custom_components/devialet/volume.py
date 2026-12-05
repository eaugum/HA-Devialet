"""One way to change the volume of a Devialet device."""
from __future__ import annotations

import asyncio
from asyncio import sleep
import logging
from math import floor
from time import monotonic
from typing import TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError

from .const import DOMAIN
from .devialet_api import DevialetError

if TYPE_CHECKING:
    from .coordinator import DevialetCoordinator

_LOGGER = logging.getLogger(__name__)

MAX_VOLUME = 100
# The shortest time between two fade steps, in seconds.
FADE_MIN_INTERVAL = 0.25
# How long a level HA sent is newer than the reported volume, in seconds. The
# speaker reports a change within about 50 ms.
UNCONFIRMED_TTL = 2.0


class VolumeManager:
    """Sets the volume and keeps it at or below the cap.

    Every volume change from HA goes through here. It also watches each data
    update, and lowers a reported volume that is above the cap: the speaker
    can be turned up from elsewhere (the Devialet app, Spotify, the remote),
    and keeps a separate volume per source.
    """

    def __init__(self, coordinator: DevialetCoordinator) -> None:
        """Initialize the manager, with no cap."""
        self._coordinator = coordinator
        self._cap = MAX_VOLUME
        self._fade_task: asyncio.Task[None] | None = None
        # The levels the running fade has sent, and its start level. A report
        # of any other level means the volume was changed elsewhere.
        self._fade_levels: set[int] = set()
        # The last level HA sent that the speaker hasn't reported yet. Until
        # it does, the reported volume is older than this.
        self._unconfirmed: int | None = None
        self._unconfirmed_at = 0.0

    @property
    def cap(self) -> int:
        """Return the highest volume allowed."""
        return self._cap

    @property
    def current(self) -> int | None:
        """Return the volume the device last reported, 0..100."""
        volume = ((self._coordinator.data or {}).get("volume") or {}).get("volume")
        return volume if isinstance(volume, int) and not isinstance(volume, bool) else None

    async def async_set_cap(self, cap: int) -> None:
        """Set the cap, and lower the volume if it's above it."""
        self._cap = max(1, min(MAX_VOLUME, int(cap)))
        if (current := self.current) is not None and current > self._cap:
            await self.async_set(self._cap)

    def _clamp(self, level: int) -> int:
        return max(0, min(self._cap, int(level)))

    async def async_set(self, level: int) -> None:
        """Stop any fade and set the volume, lowered to the cap.

        Raises DevialetError on failure.
        """
        self.cancel_fade()
        await self._async_send(self._clamp(level))

    async def _async_send(self, level: int) -> None:
        sent_at = monotonic()
        self._unconfirmed = level
        self._unconfirmed_at = sent_at
        try:
            await self._coordinator.api.set_volume(level)
        except BaseException:
            # Failed or cancelled: it may not have reached the speaker. A newer
            # level sent meanwhile is kept.
            if self._unconfirmed == level and self._unconfirmed_at == sent_at:
                self._unconfirmed = None
            raise

    def _recently_sent(self) -> int | None:
        """Return the level HA sent last, if it's newer than the reported volume."""
        if (
            self._unconfirmed is not None
            and monotonic() - self._unconfirmed_at < UNCONFIRMED_TTL
        ):
            return self._unconfirmed
        return None

    async def async_step(self, up: bool) -> None:
        """Stop any fade and step the volume. Up does nothing at or above the cap."""
        self.cancel_fade()
        # The level after the step isn't known until the speaker reports it.
        self._unconfirmed = None
        if up:
            if (current := self.current) is not None and current >= self._cap:
                return
            await self._coordinator.api.volume_up()
        else:
            await self._coordinator.api.volume_down()

    async def async_fade(self, level: int, duration: float) -> None:
        """Fade to a level, lowered to the cap, over duration seconds.

        Returns when the fade is done, or when it is stopped by a newer fade,
        another volume change from HA, or a volume change elsewhere. Raises
        DevialetError when a step fails.
        """
        if (reported := self.current) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="volume_unknown"
            )
        self.cancel_fade()
        # Start from a level HA just sent, if the speaker hasn't reported it
        # yet. Its report, or the older one, must not stop the fade.
        sent = self._recently_sent()
        start = reported if sent is None else sent
        self._fade_levels = {reported, start}
        coordinator = self._coordinator
        # Its own task, so it can be stopped. Cancelled on unload.
        task = coordinator.config_entry.async_create_background_task(
            coordinator.hass,
            self._async_run_fade(start, self._clamp(level), duration),
            "devialet fade volume",
        )
        self._fade_task = task
        try:
            await task
        except asyncio.CancelledError:
            # A stopped fade returns normally. A cancelled action is passed on.
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
        finally:
            if self._fade_task is task:
                self._fade_task = None

    async def _async_run_fade(self, start: int, target: int, duration: float) -> None:
        steps = max(1, min(abs(target - start), floor(duration / FADE_MIN_INTERVAL)))
        wait = duration / steps
        for i in range(1, steps + 1):
            await sleep(wait)
            # The cap can be lowered while fading.
            level = self._clamp(round(start + (target - start) * i / steps))
            self._fade_levels.add(level)
            await self._async_send(level)

    @callback
    def cancel_fade(self) -> None:
        """Stop the running fade, if any."""
        if self._fade_task is not None:
            self._fade_task.cancel()
            self._fade_task = None

    @callback
    def async_handle_update(self) -> None:
        """Stop a fade on a volume it didn't send, and lower one above the cap."""
        current = self.current
        if current is not None and current == self._unconfirmed:
            self._unconfirmed = None
        if (
            self._fade_task is not None
            and current is not None
            and current not in self._fade_levels
        ):
            self.cancel_fade()
        if current is None or current <= self._cap:
            return
        # HA just sent the cap, so this report is older. If the cap never
        # takes effect, a report after UNCONFIRMED_TTL lowers it again.
        if self._recently_sent() == self._cap:
            return
        coordinator = self._coordinator
        coordinator.config_entry.async_create_task(
            coordinator.hass, self._async_lower(self._cap), "devialet lower volume"
        )

    async def _async_lower(self, cap: int) -> None:
        try:
            await self.async_set(cap)
        except DevialetError as err:
            _LOGGER.warning(
                "Could not lower the volume of %s to %s%%: %s",
                self._coordinator.api.host,
                cap,
                err,
            )
            # The next report above the cap tries again.
