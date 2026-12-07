"""Media player for Devialet IP Control."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    ATTR_MEDIA_ANNOUNCE,
    ATTR_MEDIA_EXTRA,
    BrowseMedia,
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    async_process_play_media_url,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DOMAIN,
    EQ_PRESET_CUSTOM,
    EQ_PRESET_FLAT,
    EQ_PRESET_NIGHT,
    EQ_PRESET_VOICE,
)
from .coordinator import DevialetConfigEntry, DevialetCoordinator
from .entity import DevialetEntity, devialet_command
from .renderer import RendererNotFound
from .track_info import async_get_track_info

# fade_volume waits until the fade is done, and other volume actions must be
# able to stop it, so actions on the player can't wait for each other.
PARALLEL_UPDATES = 0

# Always offered. STOP (which pauses) stays even when the source can't pause,
# so automations that stop every player don't fail on this one.
BASE_FEATURES = (
    MediaPlayerEntityFeature.VOLUME_STEP
    | MediaPlayerEntityFeature.VOLUME_SET
    | MediaPlayerEntityFeature.VOLUME_MUTE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.SELECT_SOURCE
    | MediaPlayerEntityFeature.SELECT_SOUND_MODE
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.MEDIA_ANNOUNCE
    | MediaPlayerEntityFeature.BROWSE_MEDIA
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
    EQ_PRESET_NIGHT: "Night mode",
}
SOUND_MODE_TO_PRESET = {name: preset for preset, name in SOUND_MODES.items()}

# Inputs whose "playing" only means a signal is connected, not that it's audible
LIVE_INPUTS = {"optical"}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DevialetConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the media player."""
    async_add_entities([DevialetMediaPlayer(entry.runtime_data)])


class DevialetMediaPlayer(DevialetEntity, MediaPlayerEntity):
    """A Devialet speaker."""

    _attr_name = None
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER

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
    def source(self) -> str | None:
        """Return the current source."""
        return self.coordinator.current_source

    @property
    def source_list(self) -> list[str] | None:
        """Return the selectable sources."""
        return list(self.coordinator.sources) or None

    @property
    def sound_mode_list(self) -> list[str]:
        """Return the EQ presets, and night mode if the speaker has it."""
        return [
            name
            for preset, name in SOUND_MODES.items()
            if preset != EQ_PRESET_NIGHT or self.coordinator.night_mode_supported
        ]

    @property
    def sound_mode(self) -> str | None:
        """Return the current EQ preset, or night mode."""
        preset = self.coordinator.eq_preset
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
        await self.coordinator.async_select_source(source)

    @devialet_command
    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        """Play a URL or media source item over UPnP.

        An announcement plays and then puts back what was playing.
        """
        mime_type = media_type if "/" in media_type else None
        media_path = source_id = None
        if media_source.is_media_source_id(media_id):
            source_id = media_id
            sourced = await media_source.async_resolve_media(
                self.hass, media_id, self.entity_id
            )
            media_id = media_path = sourced.url
            mime_type = sourced.mime_type
        url = async_process_play_media_url(self.hass, media_id)
        extra: dict[str, Any] = kwargs.get(ATTR_MEDIA_EXTRA) or {}
        track = await async_get_track_info(
            self.hass, media_path, extra, source_id
        )
        try:
            if kwargs.get(ATTR_MEDIA_ANNOUNCE):
                await self.coordinator.announcer.async_announce(
                    url, track.title, mime_type
                )
            else:
                await self.coordinator.renderer.async_play(
                    url, track.title, mime_type, track.didl()
                )
        except RendererNotFound as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="renderer_not_found"
            ) from err

    async def async_browse_media(
        self,
        media_content_type: MediaType | str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        """Browse audio media sources."""
        return await media_source.async_browse_media(
            self.hass,
            media_content_id,
            content_filter=lambda item: item.media_content_type.startswith("audio/"),
        )

    @devialet_command
    async def async_volume_up(self) -> None:
        """Step the volume up."""
        await self.coordinator.volume.async_step(up=True)

    @devialet_command
    async def async_volume_down(self) -> None:
        """Step the volume down."""
        await self.coordinator.volume.async_step(up=False)

    @devialet_command
    async def async_set_volume_level(self, volume: float) -> None:
        """Set the volume, 0..1. Above the cap, it's set to the cap."""
        await self.coordinator.volume.async_set(round(volume * 100))

    @devialet_command
    async def async_fade_volume(self, volume_level: float, duration: float) -> None:
        """Action: fade the volume, 0..1, over duration seconds."""
        await self.coordinator.volume.async_fade(round(volume_level * 100), duration)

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
        preset = SOUND_MODE_TO_PRESET.get(sound_mode)
        if preset is None or sound_mode not in self.sound_mode_list:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_sound_mode",
                translation_placeholders={"sound_mode": sound_mode},
            )
        await self.coordinator.async_set_eq_preset(preset)

    @devialet_command
    async def async_power_off(self) -> None:
        """Service: power off the system. It can't be powered on again over IP."""
        await self.coordinator.api.power_off_system()

    @devialet_command
    async def async_set_night_mode(self, night_mode: bool) -> None:
        """Service: turn night mode on or off."""
        if not self.coordinator.night_mode_supported:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="night_mode_unsupported",
            )
        await self.coordinator.api.set_night_mode(night_mode)

    @devialet_command
    async def async_set_eq_preset(self, preset: str) -> None:
        """Service: select an EQ preset. Turns night mode off, which disables the EQ."""
        await self.coordinator.async_set_eq_preset(preset)

    @devialet_command
    async def async_set_custom_eq(self, low: float, high: float) -> None:
        """Service: set custom EQ gains."""
        await self.coordinator.api.set_custom_eq(low, high)

    @devialet_command
    async def async_reboot(self) -> None:
        """Service: restart the device."""
        if not self.coordinator.reboot_supported:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="reboot_unsupported",
                translation_placeholders={
                    "version": self.coordinator.firmware_version or "unknown"
                },
            )
        await self.coordinator.api.reboot_device()
