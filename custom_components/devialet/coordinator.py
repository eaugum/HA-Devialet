"""Data update coordinator for Devialet IP Control."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
from typing import Any

from awesomeversion import AwesomeVersion, AwesomeVersionException

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    API_CURRENT_SOURCE,
    API_DEVICES_CURRENT,
    API_EQUALIZER,
    API_NIGHT_MODE,
    API_SOURCES,
    API_SYSTEMS_CURRENT,
    API_VOLUME,
    DOMAIN,
    FEATURE_NIGHT_MODE,
    PUSH_SCAN_INTERVAL,
    REBOOT_MIN_VERSION,
)
from .devialet_api import DevialetAPI, DevialetApiError, DevialetConnectionError

_LOGGER = logging.getLogger(__name__)

# Seconds between attempts to reconnect the notification websocket
RECONNECT_MIN = 5
RECONNECT_MAX = 60

# Endpoints whose notifications replace a key of the coordinator data
PUSHED_DATA = {
    API_CURRENT_SOURCE: "playback",
    API_VOLUME: "volume",
    API_SOURCES: "sources",
    API_NIGHT_MODE: "night_mode",
    API_EQUALIZER: "equalizer",
}
PUSHED_INFO = (API_DEVICES_CURRENT, API_SYSTEMS_CURRENT)

type DevialetConfigEntry = ConfigEntry[DevialetCoordinator]


class DevialetCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Keeps the state of one Devialet device.

    The device pushes changes over a websocket (async_listen). Polling stays
    as a fallback: slow while push is connected, at the configured interval
    while it isn't. Polling also decides whether the device is available.

    Device and system info rarely change, so polling fetches them at setup and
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
        self.push_connected = False
        self._scan_interval = timedelta(seconds=scan_interval)

    async def async_fetch_static_info(self) -> None:
        """Fetch device and system info. Raises DevialetError on failure."""
        self.device_info, self.system_info = await asyncio.gather(
            self.api.get_device_info(), self.api.get_system_info()
        )

    async def async_listen(self) -> None:
        """Apply push notifications until cancelled, reconnecting as needed."""
        delay = RECONNECT_MIN
        while True:
            try:
                await self.api.listen_notifications(
                    (*PUSHED_INFO, *PUSHED_DATA),
                    self._on_push_connected,
                    self._on_notification,
                )
            except DevialetConnectionError as err:
                _LOGGER.debug("Push from %s not connected: %s", self.api.host, err)
            if self.push_connected:
                self._on_push_disconnected()
                delay = RECONNECT_MIN
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_MAX)

    @callback
    def _on_push_connected(self) -> None:
        _LOGGER.debug("Push from %s connected", self.api.host)
        self.push_connected = True
        self.update_interval = timedelta(seconds=PUSH_SCAN_INTERVAL)

    @callback
    def _on_push_disconnected(self) -> None:
        _LOGGER.debug("Push from %s disconnected, polling", self.api.host)
        self.push_connected = False
        self.update_interval = self._scan_interval
        # Catch up on anything missed while the connection was down.
        self.config_entry.async_create_task(
            self.hass, self.async_request_refresh()
        )

    @callback
    def _on_notification(self, endpoint: str, data: dict[str, Any]) -> None:
        if endpoint == API_DEVICES_CURRENT:
            self.device_info = data
        elif endpoint == API_SYSTEMS_CURRENT:
            self.system_info = data
        elif (key := PUSHED_DATA.get(endpoint)) is not None:
            self.async_set_updated_data({**(self.data or {}), key: data})
            return
        else:
            return
        self.async_update_listeners()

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
    def equalizer(self) -> dict[str, Any]:
        """Return the equalizer settings, or {} if the device has none."""
        return (self.data or {}).get("equalizer") or {}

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
