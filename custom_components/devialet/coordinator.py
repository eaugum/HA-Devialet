"""Data update coordinator for Devialet IP Control."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
from typing import Any

from awesomeversion import AwesomeVersion, AwesomeVersionException

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, FEATURE_NIGHT_MODE, REBOOT_MIN_VERSION
from .devialet_api import DevialetAPI, DevialetApiError, DevialetConnectionError

_LOGGER = logging.getLogger(__name__)

type DevialetConfigEntry = ConfigEntry[DevialetCoordinator]


class DevialetCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Polls one Devialet device.

    Device and system info rarely change, so they are fetched at setup and
    again whenever the device comes back after being unreachable (it may have
    been updated). Everything else is fetched on every poll, in parallel.
    """

    config_entry: DevialetConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: DevialetConfigEntry,
        api: DevialetAPI,
        scan_interval: int,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {api.host}",
            update_interval=timedelta(seconds=scan_interval),
        )
        self.api = api
        self.device_info: dict[str, Any] = {}
        self.system_info: dict[str, Any] = {}

    async def async_fetch_static_info(self) -> None:
        """Fetch device and system info. Raises DevialetError on failure."""
        self.device_info, self.system_info = await asyncio.gather(
            self.api.get_device_info(), self.api.get_system_info()
        )

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch the dynamic state."""
        try:
            if not self.last_update_success or not self.device_info:
                await self.async_fetch_static_info()
            results = await asyncio.gather(
                self.api.get_current_source(),
                self.api.get_volume(),
                self.api.get_sources(),
                self.api.get_night_mode(),
                self.api.get_equalizer(),
                return_exceptions=True,
            )
        except DevialetConnectionError as err:
            raise UpdateFailed(f"Cannot reach {self.api.host}: {err}") from err
        except DevialetApiError as err:
            raise UpdateFailed(str(err)) from err

        data: dict[str, Any] = {}
        keys = ("playback", "volume", "sources", "night_mode", "equalizer")
        for key, result in zip(keys, results, strict=True):
            if isinstance(result, DevialetConnectionError):
                raise UpdateFailed(f"Cannot reach {self.api.host}: {result}") from result
            if isinstance(result, DevialetApiError):
                # The device is up but has nothing to report here, e.g. no
                # current source when idle.
                _LOGGER.debug("%s unavailable: %s", key, result)
                data[key] = None
            elif isinstance(result, BaseException):
                raise result
            else:
                data[key] = result
        return data

    @property
    def firmware_version(self) -> str | None:
        """Return the DOS version, e.g. '2.16.1'."""
        release = self.device_info.get("release") or {}
        return release.get("canonicalVersion") or release.get("version")

    @property
    def reboot_supported(self) -> bool:
        """Return True if the firmware supports the restart endpoint."""
        version = self.firmware_version
        if not version:
            return False
        try:
            return AwesomeVersion(version) >= REBOOT_MIN_VERSION
        except AwesomeVersionException:
            return False

    @property
    def night_mode_supported(self) -> bool:
        """Return True if the system reports night mode support."""
        return FEATURE_NIGHT_MODE in (self.system_info.get("availableFeatures") or [])
