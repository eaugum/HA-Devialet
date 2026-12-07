"""Constants for the Devialet IP Control integration."""
from awesomeversion import AwesomeVersion

DOMAIN = "devialet"

# Configuration
CONF_SCAN_INTERVAL = "scan_interval"
DEFAULT_SCAN_INTERVAL = 10
MIN_SCAN_INTERVAL = 5
MAX_SCAN_INTERVAL = 60
# Volume for announcements, 0..100. 0 keeps the current volume.
CONF_ANNOUNCE_VOLUME = "announce_volume"
DEFAULT_ANNOUNCE_VOLUME = 0
# Polling is only a fallback while push notifications are connected
PUSH_SCAN_INTERVAL = 60

MANUFACTURER = "Devialet"
DEFAULT_MODEL = "Phantom"

# Firmware (DOS) needed for the restart endpoint
REBOOT_MIN_VERSION = AwesomeVersion("2.16.0")

# Services (entity services on the media player)
SERVICE_SET_NIGHT_MODE = "set_night_mode"
SERVICE_SET_EQ_PRESET = "set_eq_preset"
SERVICE_SET_CUSTOM_EQ = "set_custom_eq"
SERVICE_POWER_OFF_SYSTEM = "power_off_system"
SERVICE_REBOOT_SYSTEM = "reboot_system"
SERVICE_FADE_VOLUME = "fade_volume"

# Service attributes
ATTR_NIGHT_MODE = "night_mode"
ATTR_EQ_PRESET = "preset"
ATTR_EQ_LOW = "low"
ATTR_EQ_HIGH = "high"
ATTR_DURATION = "duration"

# Feature names reported in systems/current availableFeatures
FEATURE_NIGHT_MODE = "nightMode"

# API endpoints
API_BASE = "/ipcontrol/v1"
API_DEVICES_CURRENT = f"{API_BASE}/devices/current"
API_SYSTEMS_CURRENT = f"{API_BASE}/systems/current"
API_VOLUME = f"{API_BASE}/systems/current/sources/current/soundControl/volume"
API_VOLUME_UP = f"{API_BASE}/systems/current/sources/current/soundControl/volumeUp"
API_VOLUME_DOWN = f"{API_BASE}/systems/current/sources/current/soundControl/volumeDown"
API_PLAY = f"{API_BASE}/groups/current/sources/current/playback/play"
API_PAUSE = f"{API_BASE}/groups/current/sources/current/playback/pause"
API_MUTE = f"{API_BASE}/groups/current/sources/current/playback/mute"
API_UNMUTE = f"{API_BASE}/groups/current/sources/current/playback/unmute"
API_NEXT = f"{API_BASE}/groups/current/sources/current/playback/next"
API_PREVIOUS = f"{API_BASE}/groups/current/sources/current/playback/previous"
API_POSITION = f"{API_BASE}/groups/current/sources/current/playback/position"
API_SOURCES = f"{API_BASE}/groups/current/sources"
API_CURRENT_SOURCE = f"{API_BASE}/groups/current/sources/current"
API_PLAY_SOURCE = f"{API_BASE}/groups/current/sources/{{source_id}}/playback/play"
API_NIGHT_MODE = f"{API_BASE}/systems/current/settings/audio/nightMode"
API_EQUALIZER = f"{API_BASE}/systems/current/settings/audio/equalizer"
API_SYSTEM_POWER_OFF = f"{API_BASE}/systems/current/powerOff"
API_SYSTEM_REBOOT = f"{API_BASE}/devices/current/restart"
API_NOTIFICATIONS = f"{API_BASE}/notifications"

# Source type -> name shown in the UI
SOURCE_NAMES = {
    "spotifyconnect": "Spotify Connect",
    "airplay2": "AirPlay",
    "upnp": "UPnP/DLNA",
    "optical": "Optical",
}
# Sources that can't be selected over IP Control
HIDDEN_SOURCES = {"bluetooth", "raat"}


def source_name(source_type: str) -> str:
    """Return the name shown for a source type."""
    return SOURCE_NAMES.get(source_type.lower(), source_type)


# EQ presets
EQ_PRESET_FLAT = "flat"
EQ_PRESET_VOICE = "voice"
EQ_PRESET_CUSTOM = "custom"
EQ_PRESETS = [EQ_PRESET_FLAT, EQ_PRESET_VOICE, EQ_PRESET_CUSTOM]
# Not an EQ preset on the speaker: night mode turns the EQ off. Offered with
# the presets so that one select shows what shapes the sound.
EQ_PRESET_NIGHT = "night"

# Custom EQ gain range (dB) when the device doesn't report its gainRange
EQ_GAIN_MIN = -12.0
EQ_GAIN_MAX = 12.0
EQ_GAIN_STEP = 0.5
