"""Data update coordinator for Devialet IP Control."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging
from typing import Any

from awesomeversion import AwesomeVersion, AwesomeVersionException

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .announce import Announcer
from .const import (
    API_CURRENT_SOURCE,
    API_DEVICES_CURRENT,
    API_EQUALIZER,
    API_NIGHT_MODE,
    API_POSITION,
    API_SOURCES,
    API_SYSTEMS_CURRENT,
    API_VOLUME,
    DOMAIN,
    EQ_PRESET_NIGHT,
    FEATURE_NIGHT_MODE,
    HIDDEN_SOURCES,
    PUSH_SCAN_INTERVAL,
    REBOOT_MIN_VERSION,
    source_name,
)
from .devialet_api import DevialetAPI, DevialetApiError, DevialetConnectionError
from .renderer import DevialetRenderer
from .volume import VolumeManager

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

# The device pushes the position every second while playing. Only a report
# this far (ms) from where playback should be (a seek, a new track) is used,
# so the state isn't rewritten every second.
POSITION_JUMP_MS = 2000


def _is_playing(data: dict[str, Any] | None) -> bool:
    return ((data or {}).get("playback") or {}).get("playingState") == "playing"


def _estimate(position: dict[str, Any], playing: bool, now: datetime) -> float:
    """Return where playback is now (ms), from a stored position."""
    elapsed = (now - position["updated_at"]).total_seconds() if playing else 0
    return position["position"] + elapsed * 1000


def _rebase_position(
    old: dict[str, Any] | None, new: dict[str, Any]
) -> dict[str, Any] | None:
    """Carry the stored position over to new data.

    When playback starts or stops, anchor the position where it got to, so a
    paused player shows where it stopped.
    """
    position = (old or {}).get("position")
    was_playing = _is_playing(old)
    if position is None or was_playing == _is_playing(new):
        return position
    now = dt_util.utcnow()
    # Whole ms, as the device reports it; the estimate carries float noise.
    return {"position": round(_estimate(position, was_playing, now)), "updated_at": now}


def _apply_position(
    position: dict[str, Any] | None, playing: bool, reported: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Return the position to store after the device reported one.

    Keeps the stored position (the same object) when the report is close to
    where playback should be. None when the source has no position.
    """
    value = (reported or {}).get("position")
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    now = dt_util.utcnow()
    if position is not None and abs(value - _estimate(position, playing, now)) < POSITION_JUMP_MS:
        return position
    return {"position": value, "updated_at": now}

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
        self.volume = VolumeManager(self)
        self.renderer = DevialetRenderer(
            hass, api.host, lambda: self.device_info.get("serial")
        )
        self.announcer = Announcer(self)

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
                    (*PUSHED_INFO, *PUSHED_DATA, API_POSITION),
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
        elif endpoint == API_POSITION:
            old = self.data or {}
            position = _apply_position(old.get("position"), _is_playing(old), data)
            if position is not old.get("position"):
                self.async_set_updated_data({**old, "position": position})
            return
        elif (key := PUSHED_DATA.get(endpoint)) is not None:
            self._set_section(key, data)
            return
        else:
            return
        self.async_update_listeners()

    @callback
    def async_set_playback(self, playback: dict[str, Any] | None) -> None:
        """Store a playback report read outside the poll. None means no source."""
        self._set_section("playback", playback)

    @callback
    def _set_section(self, key: str, data: dict[str, Any] | None) -> None:
        new = {**(self.data or {}), key: data}
        new["position"] = _rebase_position(self.data, new)
        self.async_set_updated_data(new)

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
                self.api.get_position(),
                return_exceptions=True,
            )
        except DevialetConnectionError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"host": self.api.host, "error": str(err)},
            ) from err
        except DevialetApiError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        data: dict[str, Any] = {}
        keys = ("playback", "volume", "sources", "night_mode", "equalizer", "position")
        for key, result in zip(keys, results, strict=True):
            if isinstance(result, DevialetConnectionError):
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="cannot_connect",
                    translation_placeholders={
                        "host": self.api.host,
                        "error": str(result),
                    },
                ) from result
            if isinstance(result, DevialetApiError):
                # The device is up but has nothing to report here, e.g. no
                # current source when idle.
                _LOGGER.debug("%s unavailable: %s", key, result)
                data[key] = None
            elif isinstance(result, BaseException):
                raise result
            else:
                data[key] = result
        data["position"] = _apply_position(
            _rebase_position(self.data, data), _is_playing(data), data["position"]
        )
        return data

    @property
    def sources(self) -> dict[str, str]:
        """Map the names of sources that can be selected to their IDs."""
        sources: dict[str, str] = {}
        for source in ((self.data or {}).get("sources") or {}).get("sources") or []:
            source_type = source.get("type")
            source_id = source.get("sourceId")
            if source_type and source_id and source_type.lower() not in HIDDEN_SOURCES:
                sources.setdefault(source_name(source_type), source_id)
        return sources

    @property
    def current_source(self) -> str | None:
        """Return the name of the current source."""
        playback = (self.data or {}).get("playback") or {}
        source_type = (playback.get("source") or {}).get("type")
        return source_name(source_type) if source_type else None

    async def async_select_source(self, name: str) -> None:
        """Switch to and play the source with this name."""
        if (source_id := self.sources.get(name)) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_source",
                translation_placeholders={"source": name},
            )
        await self.api.play_source(source_id)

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

    @property
    def night_mode_on(self) -> bool:
        """Return True if night mode is on."""
        return ((self.data or {}).get("night_mode") or {}).get("nightMode") == "on"

    @property
    def eq_preset(self) -> str | None:
        """Return the EQ preset in effect, "night" in night mode, or None while the EQ is off."""
        if self.night_mode_supported and self.night_mode_on:
            return EQ_PRESET_NIGHT
        if self.equalizer.get("enabled") is False:
            return None
        return self.equalizer.get("preset")

    async def async_set_eq_preset(self, preset: str) -> None:
        """Select an EQ preset, or night mode.

        The speaker turns the EQ off in night mode, so a preset only takes
        effect once night mode is off.
        """
        if preset == EQ_PRESET_NIGHT:
            await self.api.set_night_mode(True)
            return
        if self.night_mode_on:
            await self.api.set_night_mode(False)
        await self.api.set_eq_preset(preset)
