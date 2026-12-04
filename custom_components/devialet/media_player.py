"""Media player for Devialet IP Control."""
from __future__ import annotations

from datetime import datetime
from typing import Any

import voluptuous as vol

from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, entity_platform
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    ATTR_EQ_HIGH,
    ATTR_EQ_LOW,
    ATTR_EQ_PRESET,
    ATTR_NIGHT_MODE,
    EQ_PRESET_CUSTOM,
    EQ_PRESET_FLAT,
    EQ_PRESET_VOICE,
    EQ_PRESETS,
    SERVICE_POWER_OFF_SYSTEM,
    SERVICE_REBOOT_SYSTEM,
    SERVICE_SET_CUSTOM_EQ,
    SERVICE_SET_EQ_PRESET,
    SERVICE_SET_NIGHT_MODE,
)
from .coordinator import DevialetConfigEntry, DevialetCoordinator
from .entity import DevialetEntity, devialet_command

PARALLEL_UPDATES = 1

# Always offered. STOP (which pauses) stays even when the source can't pause,
# so automations that stop every player don't fail on this one.
BASE_FEATURES = (
    MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.SELECT_SOURCE
    | MediaPlayerEntityFeature.SELECT_SOUND_MODE
)

# The source's availableOperations, as Home Assistant's own devialet
# integration maps them.
OPERATION_FEATURES = {
    "play": MediaPlayerEntityFeature.PLAY,
    "pause": MediaPlayerEntityFeature.PAUSE,
    "next": MediaPlayerEntityFeature.NEXT_TRACK,
    "previous": MediaPlayerEntityFeature.PREVIOUS_TRACK,
    "seek": MediaPlayerEntityFeature.SEEK,
}

# When the source doesn't report its operations (or nothing is playing),
# offer the playback controls the integration always had.
DEFAULT_FEATURES = (
    BASE_FEATURES
    | MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
)

# EQ preset <-> sound mode name shown in the UI
SOUND_MODES = {
    EQ_PRESET_FLAT: "Flat",
    EQ_PRESET_VOICE: "Voice",
    EQ_PRESET_CUSTOM: "Custom",
}
SOUND_MODE_TO_PRESET = {name: preset for preset, name in SOUND_MODES.items()}

SOURCE_NAMES = {
    "spotifyconnect": "Spotify Connect",
    "airplay2": "AirPlay",
    "upnp": "UPnP/DLNA",
    "optical": "Optical",
}
# Inputs whose "playing" only means a signal is connected, not that it's audible
LIVE_INPUTS = {"optical"}
# Sources that can't be selected over IP Control
HIDDEN_SOURCES = {"bluetooth", "raat"}

EQ_GAIN = vol.All(vol.Coerce(float), vol.Range(min=-12.0, max=12.0))


def _source_name(source_type: str) -> str:
    return SOURCE_NAMES.get(source_type.lower(), source_type)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DevialetConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the media player and its entity services."""
    async_add_entities([DevialetMediaPlayer(entry.runtime_data)])

    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        SERVICE_SET_NIGHT_MODE,
        {vol.Required(ATTR_NIGHT_MODE): cv.boolean},
        "async_set_night_mode",
    )
    platform.async_register_entity_service(
        SERVICE_SET_EQ_PRESET,
        {vol.Required(ATTR_EQ_PRESET): vol.In(EQ_PRESETS)},
        "async_set_eq_preset",
    )
    platform.async_register_entity_service(
        SERVICE_SET_CUSTOM_EQ,
        {
            vol.Optional(ATTR_EQ_LOW, default=0.0): EQ_GAIN,
            vol.Optional(ATTR_EQ_HIGH, default=0.0): EQ_GAIN,
        },
        "async_set_custom_eq",
    )
    platform.async_register_entity_service(
        SERVICE_POWER_OFF_SYSTEM, None, "async_power_off"
    )
    platform.async_register_entity_service(
        SERVICE_REBOOT_SYSTEM, None, "async_reboot"
    )


class DevialetMediaPlayer(DevialetEntity, MediaPlayerEntity):
    """A Devialet speaker."""

    _attr_name = None
    _attr_sound_mode_list = list(SOUND_MODES.values())

    def __init__(self, coordinator: DevialetCoordinator) -> None:
        """Initialize the media player."""
        super().__init__(coordinator, None)

    def _get(self, key: str) -> dict[str, Any]:
        """Return a section of the coordinator data, or {} if missing."""
        return (self.coordinator.data or {}).get(key) or {}

    @property
    def _metadata(self) -> dict[str, Any]:
        return self._get("playback").get("metadata") or {}

    @property
    def state(self) -> MediaPlayerState:
        """Return the playback state."""
        playback = self._get("playback")
        playing_state = playback.get("playingState")
        if playing_state == "playing":
            # A TV keeps sending silence over optical when paused, and the
            # device reports it as playing, so it can't tell there's sound.
            if (playback.get("source") or {}).get("type", "").lower() in LIVE_INPUTS:
                return MediaPlayerState.ON
            return MediaPlayerState.PLAYING
        if playing_state == "paused":
            return MediaPlayerState.PAUSED
        return MediaPlayerState.IDLE

    @property
    def volume_level(self) -> float | None:
        """Return the volume, 0..1."""
        volume = self._get("volume").get("volume")
        return None if volume is None else volume / 100

    @property
    def is_volume_muted(self) -> bool | None:
        """Return True if muted."""
        mute_state = self._get("playback").get("muteState")
        return None if mute_state is None else mute_state == "muted"

    @property
    def media_content_type(self) -> MediaType | None:
        """Return the content type when something is loaded."""
        return MediaType.MUSIC if self._metadata else None

    @property
    def media_title(self) -> str | None:
        """Return the track title."""
        return self._metadata.get("title")

    @property
    def media_artist(self) -> str | None:
        """Return the artist."""
        return self._metadata.get("artist")

    @property
    def media_album_name(self) -> str | None:
        """Return the album."""
        return self._metadata.get("album")

    @property
    def media_duration(self) -> float | None:
        """Return the track length in seconds. Live sources have none."""
        duration = self._metadata.get("duration")
        if not isinstance(duration, int | float) or duration <= 0:
            return None
        return duration / 1000

    @property
    def _position(self) -> dict[str, Any] | None:
        if self.media_duration is None:
            return None
        return (self.coordinator.data or {}).get("position")

    @property
    def media_position(self) -> float | None:
        """Return the position in seconds when it was last updated."""
        position = self._position
        return None if position is None else position["position"] / 1000

    @property
    def media_position_updated_at(self) -> datetime | None:
        """Return when the position was last updated."""
        position = self._position
        return None if position is None else position["updated_at"]

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        """Return the features, with playback controls the source supports."""
        operations = self._get("playback").get("availableOperations")
        if not isinstance(operations, list):
            if self.media_duration is not None:
                return DEFAULT_FEATURES | MediaPlayerEntityFeature.SEEK
            return DEFAULT_FEATURES
        features = BASE_FEATURES
        for operation in operations:
            features |= OPERATION_FEATURES.get(operation, MediaPlayerEntityFeature(0))
        return features

    @property
    def media_image_url(self) -> str | None:
        """Return the cover art URL, when the source provides one."""
        return self._metadata.get("coverArtUrl") or None

    @property
    def _sources(self) -> dict[str, str]:
        """Map selectable source names to source IDs."""
        sources: dict[str, str] = {}
        for source in self._get("sources").get("sources") or []:
            source_type = source.get("type")
            source_id = source.get("sourceId")
            if source_type and source_id and source_type.lower() not in HIDDEN_SOURCES:
                sources.setdefault(_source_name(source_type), source_id)
        return sources

    @property
    def source(self) -> str | None:
        """Return the current source."""
        source_type = (self._get("playback").get("source") or {}).get("type")
        return _source_name(source_type) if source_type else None

    @property
    def source_list(self) -> list[str] | None:
        """Return the selectable sources."""
        return list(self._sources) or None

    @property
    def sound_mode(self) -> str | None:
        """Return the current EQ preset."""
        equalizer = self._get("equalizer")
        if equalizer.get("enabled") is False:
            return None
        preset = equalizer.get("preset")
        return SOUND_MODES.get(preset, preset) if preset else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra attributes."""
        attrs: dict[str, Any] = {
            "firmware_version": self.coordinator.firmware_version,
            "reboot_supported": self.coordinator.reboot_supported,
            "power_off_supported": True,
            "local_ip": self.coordinator.api.host,
        }
        equalizer = self._get("equalizer")
        if equalizer:
            attrs["eq_preset"] = equalizer.get("preset", EQ_PRESET_FLAT)
            if custom := equalizer.get("customEqualization"):
                attrs["eq_low"] = (custom.get("low") or {}).get("gain", 0.0)
                attrs["eq_high"] = (custom.get("high") or {}).get("gain", 0.0)
        playback = self._get("playback")
        if stream_info := playback.get("streamInfo"):
            attrs["audio_codec"] = stream_info.get("codec")
            attrs["audio_lossless"] = stream_info.get("lossless", False)
            attrs["stream_supported"] = stream_info.get("supported", True)
        if peer := playback.get("peerDeviceName"):
            attrs["source_device"] = peer
        return attrs

    @devialet_command
    async def async_select_source(self, source: str) -> None:
        """Select a source."""
        if (source_id := self._sources.get(source)) is None:
            raise HomeAssistantError(f"Unknown source: {source}")
        await self.coordinator.api.play_source(source_id)

    @devialet_command
    async def async_volume_up(self) -> None:
        """Step the volume up."""
        await self.coordinator.api.volume_up()

    @devialet_command
    async def async_volume_down(self) -> None:
        """Step the volume down."""
        await self.coordinator.api.volume_down()

    @devialet_command
    async def async_set_volume_level(self, volume: float) -> None:
        """Set the volume, 0..1."""
        await self.coordinator.api.set_volume(round(volume * 100))

    @devialet_command
    async def async_mute_volume(self, mute: bool) -> None:
        """Mute or unmute."""
        if mute:
            await self.coordinator.api.mute()
        else:
            await self.coordinator.api.unmute()

    @devialet_command
    async def async_media_play(self) -> None:
        """Play."""
        await self.coordinator.api.play()

    @devialet_command
    async def async_media_pause(self) -> None:
        """Pause."""
        await self.coordinator.api.pause()

    @devialet_command
    async def async_media_stop(self) -> None:
        """Stop. The API has no stop, so this pauses."""
        await self.coordinator.api.pause()

    @devialet_command
    async def async_media_next_track(self) -> None:
        """Next track."""
        await self.coordinator.api.next_track()

    @devialet_command
    async def async_media_previous_track(self) -> None:
        """Previous track."""
        await self.coordinator.api.previous_track()

    @devialet_command
    async def async_media_seek(self, position: float) -> None:
        """Seek to a position in seconds."""
        await self.coordinator.api.seek(position)

    @devialet_command
    async def async_select_sound_mode(self, sound_mode: str) -> None:
        """Select an EQ preset."""
        if (preset := SOUND_MODE_TO_PRESET.get(sound_mode)) is None:
            raise HomeAssistantError(f"Unknown sound mode: {sound_mode}")
        await self.coordinator.api.set_eq_preset(preset)

    @devialet_command
    async def async_power_off(self) -> None:
        """Service: power off the system. It can't be powered on again over IP."""
        await self.coordinator.api.power_off_system()

    @devialet_command
    async def async_set_night_mode(self, night_mode: bool) -> None:
        """Service: turn night mode on or off."""
        if not self.coordinator.night_mode_supported:
            raise HomeAssistantError("This device does not support night mode")
        await self.coordinator.api.set_night_mode(night_mode)

    @devialet_command
    async def async_set_eq_preset(self, preset: str) -> None:
        """Service: select an EQ preset."""
        await self.coordinator.api.set_eq_preset(preset)

    @devialet_command
    async def async_set_custom_eq(self, low: float, high: float) -> None:
        """Service: set custom EQ gains."""
        await self.coordinator.api.set_custom_eq(low, high)

    @devialet_command
    async def async_reboot(self) -> None:
        """Service: restart the device."""
        if not self.coordinator.reboot_supported:
            raise HomeAssistantError(
                "Restart requires DOS 2.16 or newer "
                f"(this device runs {self.coordinator.firmware_version})"
            )
        await self.coordinator.api.reboot_device()
