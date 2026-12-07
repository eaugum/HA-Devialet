"""Sensors for Devialet IP Control."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfFrequency
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType

from .coordinator import DevialetConfigEntry, DevialetCoordinator
from .entity import DevialetEntity

# Read-only; the coordinator does the fetching.
PARALLEL_UPDATES = 0


def _section(data: dict[str, Any] | None, key: str) -> dict[str, Any]:
    return (data or {}).get(key) or {}


def _metadata(data: dict[str, Any] | None, key: str) -> StateType:
    return (_section(data, "playback").get("metadata") or {}).get(key) or None


def _stream_info(data: dict[str, Any] | None) -> dict[str, Any]:
    return _section(data, "playback").get("streamInfo") or {}


def _stream_value(data: dict[str, Any] | None) -> StateType:
    info = _stream_info(data)
    codec = (info.get("codec") or "").lower()
    if not codec:
        return None
    return f"{codec} (Lossless)" if info.get("lossless") else codec


def _stream_attrs(data: dict[str, Any] | None) -> dict[str, Any]:
    info = _stream_info(data)
    if not info.get("codec"):
        return {}
    return {
        "codec": info["codec"].lower(),
        "lossless": info.get("lossless", False),
        "supported": info.get("supported", True),
    }


def _stream_number(key: str) -> Callable[[dict[str, Any] | None], StateType]:
    """Return a positive number from the stream info, or None (live sources may report 0)."""

    def value(data: dict[str, Any] | None) -> StateType:
        number = _stream_info(data).get(key)
        if isinstance(number, bool) or not isinstance(number, int | float) or number <= 0:
            return None
        return number

    return value


def _playback_attrs(data: dict[str, Any] | None) -> dict[str, Any]:
    playback = _section(data, "playback")
    attrs: dict[str, Any] = {}
    if "muteState" in playback:
        attrs["mute_state"] = playback["muteState"]
    if source := playback.get("source"):
        attrs["source_type"] = source.get("type")
    return attrs


@dataclass(frozen=True, kw_only=True)
class DevialetSensorDescription(SensorEntityDescription):
    """Describes a Devialet sensor."""

    value_fn: Callable[[dict[str, Any] | None], StateType]
    attrs_fn: Callable[[dict[str, Any] | None], dict[str, Any]] | None = None


# Listed in the order a dashboard shows them. Sensors: what is playing.
# Diagnostic: the technical details of the stream. The track and volume
# sensors repeat what the media player shows, so they are disabled by default
# for new installs; so are the stream details apart from the codec.
# Existing entities keep their state.
SENSORS: tuple[DevialetSensorDescription, ...] = (
    DevialetSensorDescription(
        key="playback_state",
        translation_key="playback_state",
        value_fn=lambda data: _section(data, "playback").get("playingState"),
        attrs_fn=_playback_attrs,
    ),
    DevialetSensorDescription(
        key="track",
        translation_key="track",
        entity_registry_enabled_default=False,
        value_fn=lambda data: _metadata(data, "title"),
    ),
    DevialetSensorDescription(
        key="artist",
        translation_key="artist",
        entity_registry_enabled_default=False,
        value_fn=lambda data: _metadata(data, "artist"),
    ),
    DevialetSensorDescription(
        key="album",
        translation_key="album",
        entity_registry_enabled_default=False,
        value_fn=lambda data: _metadata(data, "album"),
    ),
    DevialetSensorDescription(
        key="volume",
        translation_key="volume",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        value_fn=lambda data: _section(data, "volume").get("volume"),
    ),
    DevialetSensorDescription(
        key="stream_info",
        translation_key="stream_info",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_stream_value,
        attrs_fn=_stream_attrs,
    ),
    DevialetSensorDescription(
        key="sample_rate",
        translation_key="sample_rate",
        device_class=SensorDeviceClass.FREQUENCY,
        native_unit_of_measurement=UnitOfFrequency.HERTZ,
        suggested_unit_of_measurement=UnitOfFrequency.KILOHERTZ,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=_stream_number("samplingRate"),
    ),
    DevialetSensorDescription(
        key="bit_depth",
        translation_key="bit_depth",
        native_unit_of_measurement="bit",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=_stream_number("bitDepth"),
    ),
    DevialetSensorDescription(
        key="channels",
        translation_key="channels",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda data: _stream_info(data).get("channels") or None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DevialetConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensors."""
    async_add_entities(
        DevialetSensor(entry.runtime_data, description) for description in SENSORS
    )


class DevialetSensor(DevialetEntity, SensorEntity):
    """A Devialet sensor."""

    entity_description: DevialetSensorDescription

    def __init__(
        self, coordinator: DevialetCoordinator, description: DevialetSensorDescription
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType:
        """Return the state."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra attributes."""
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)
