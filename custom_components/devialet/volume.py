"""One way to change the volume of a Devialet device."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from homeassistant.core import callback

from .devialet_api import DevialetError

if TYPE_CHECKING:
    from .coordinator import DevialetCoordinator

_LOGGER = logging.getLogger(__name__)

MAX_VOLUME = 100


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
        # The cap a reported volume is being lowered to, so a repeated report
        # isn't acted on twice before the speaker confirms.
        self._lowering_to: int | None = None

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

    async def async_set(self, level: int) -> None:
        """Set the volume, lowered to the cap. Raises DevialetError on failure."""
        await self._coordinator.api.set_volume(max(0, min(self._cap, int(level))))

    async def async_step(self, up: bool) -> None:
        """Step the volume up or down. Up does nothing at or above the cap."""
        if up:
            if (current := self.current) is not None and current >= self._cap:
                return
            await self._coordinator.api.volume_up()
        else:
            await self._coordinator.api.volume_down()

    @callback
    def async_handle_update(self) -> None:
        """Lower a reported volume that is above the cap."""
        current = self.current
        if current is None or current <= self._cap:
            self._lowering_to = None
            return
        if self._lowering_to == self._cap:
            return
        self._lowering_to = self._cap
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
            # Try again on the next report.
            self._lowering_to = None
