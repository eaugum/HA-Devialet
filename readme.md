# Devialet for Home Assistant

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/integration)
[![Validate](https://github.com/eaugum/HA-Devialet/actions/workflows/validate.yaml/badge.svg)](https://github.com/eaugum/HA-Devialet/actions/workflows/validate.yaml)

Control a Devialet speaker (such as Phantom I or Phantom II) from Home Assistant over the local Devialet IP Control API. No cloud account needed.

## Features

- Changes on the speaker show up in Home Assistant right away (push notifications), with polling as a fallback
- Media player: play, pause, next and previous track, seek, track length and position, volume, mute, source selection and cover art
- Equalizer: preset select (Flat, Voice, Custom) and sliders for the custom low and high gain; the presets are also the media player's sound modes
- Max volume: a cap on the volume, from Home Assistant or from elsewhere
- Fade volume action, to fade to a level over a set time
- Play URLs and media from the media browser (radio streams, files) over the speaker's UPnP renderer, showing the title, artist, album and cover from the file's tags, the name and logo of a Radio Browser station (or from `extra.metadata` in `media_player.play_media`)
- Announcements and text-to-speech: the speaker plays the message, then goes back to Optical if that was playing
- Night mode switch, if the speaker supports it
- Reboot and Power off buttons on the device page, under Configuration (Reboot requires DOS 2.16 or newer)
- Sensors for playback state, and diagnostic sensors for the stream (codec, sample rate, bit depth, channels)
- Speakers that can't be reached show as unavailable
- Speakers are discovered on the network, and a new IP address is picked up automatically

## Installation

### HACS (recommended)

1. In HACS, open the three-dot menu and choose **Custom repositories**.
2. Add `https://github.com/eaugum/HA-Devialet` with the category **Integration**.
3. Install **Devialet** and restart Home Assistant.

### Manual

Copy `custom_components/devialet` into your Home Assistant `custom_components` folder and restart.

## Configuration

Speakers on your network are discovered automatically and show up under **Settings → Devices & services**. Select **Add** to set one up. To add one by hand:

1. Go to **Settings → Devices & services → Add integration** and search for **Devialet**.
2. Enter the speaker's IP address.

If a speaker gets a new IP address, the integration picks it up when the speaker announces itself on the network. You can also change it yourself: open the integration's menu (⋮) and choose **Reconfigure**. To change the polling interval (5–60 s, default 10), use **Configure**. See [How data is updated](#how-data-is-updated).

**Configure** also has **Announcement volume** (0–100, default 0). Announcements play at this volume, up to the max volume. At 0 they play at the volume the speaker was at.

## Supported devices

Tested on a Phantom I 108 dB with DOS 2.19.1. Other speakers with IP Control (Phantom II, Phantom Reactor, Dione) should work, but are untested. Stereo pairs are untested too.

## How data is updated

The speaker pushes changes to Home Assistant, so they show up right away. While push is connected, the integration also polls once a minute as a fallback. While push is down, it polls at the configured interval instead (5–60 s, default 10).

## Entities

| Entity | Notes |
| --- | --- |
| `media_player.<name>` | Main entity. |
| `number.<name>_max_volume` | Under Configuration. The highest volume Home Assistant allows (1–100 %, default 100). A higher volume, from Home Assistant or from elsewhere (the Devialet app, Spotify, the remote), is lowered to it. Kept across restarts. The cap only applies while this entity is enabled; disabling it removes the cap after a restart. |
| `select.<name>_source` | The source to play, for switching from the device page or a dashboard without opening the player. Unknown while the speaker plays a source that can't be selected, like Bluetooth. |
| `select.<name>_eq_preset` | Flat, Voice, Custom or Night mode. The speaker turns the EQ off in night mode, so choosing a preset turns night mode off. Night mode is only offered if the speaker supports it. Only created if the speaker has an equalizer. |
| `number.<name>_eq_low`, `_eq_high` | Custom EQ gains in dB. Changing one selects the Custom preset. The range comes from the speaker (±6 dB in steps of 1 on a Phantom I), or ±12 dB in steps of 0.5 if it doesn't report one. |
| `switch.<name>_night_mode` | Only created if the speaker supports night mode. |
| `button.<name>_reboot` | Under Configuration. Only created on DOS 2.16 or newer. |
| `button.<name>_power_off` | Under Configuration. Powers off the system. |
| `sensor.<name>_playback_state` | `playing`, `paused`, … |
| `sensor.<name>_volume`, `_artist`, `_track`, `_album` | Duplicates of the media player attributes. Disabled by default for new installs. |
| `sensor.<name>_codec` | Codec, e.g. `aac` or `flac (Lossless)`, under Diagnostic. Older installs keep the ID `sensor.<name>_stream_info`. |
| `sensor.<name>_sample_rate`, `_bit_depth`, `_channels` | Stream details, under Diagnostic. Disabled by default; unknown for sources that don't report them. |

The media player also has these attributes: `firmware_version`, `reboot_supported`, `eq_preset`, `eq_low`, `eq_high`, `audio_codec`, `audio_lossless`, `source_device` and `local_ip`.

## Actions

Use the standard `media_player.*` actions for playback, volume, source and sound mode. The integration adds these actions, which target a Devialet media player:

| Action | Fields |
| --- | --- |
| `devialet.set_night_mode` | `night_mode`: true/false |
| `devialet.set_eq_preset` | `preset`: `flat`, `voice` or `custom`. Turns night mode off. |
| `devialet.set_custom_eq` | `low`, `high`: −12 to 12 dB |
| `devialet.power_off_system` | — |
| `devialet.reboot_system` | — (requires DOS 2.16 or newer) |
| `devialet.fade_volume` | `volume_level`: 0 to 1, `duration`: 0 to 3600 seconds. Fades in steps of 1, at most four per second, up to the max volume. The action returns when the fade is done. A newer fade, any other volume change from Home Assistant, or a volume change on the speaker stops it. Mute is left as it is. |

```yaml
action: devialet.set_custom_eq
target:
  entity_id: media_player.living_room
data:
  low: 3
  high: -1.5
```

## Examples

Use the speaker in automations next to the TV, put night mode on a schedule, or keep a different EQ in each room.

Switch to Optical when the TV turns on:

```yaml
automation:
  - alias: Speaker to Optical with the TV
    triggers:
      - trigger: state
        entity_id: media_player.tv
        to: "on"
    actions:
      - action: media_player.select_source
        target:
          entity_id: media_player.living_room
        data:
          source: Optical
```

Say something with text-to-speech. Whatever was playing on Optical comes back afterwards:

```yaml
action: tts.speak
target:
  entity_id: tts.google_translate_en_com
data:
  media_player_entity_id: media_player.living_room
  message: The washing machine is done
```

Turn on night mode at 22:00:

```yaml
automation:
  - alias: Night mode in the evening
    triggers:
      - trigger: time
        at: "22:00:00"
    actions:
      - action: switch.turn_on
        target:
          entity_id: switch.living_room_night_mode
```

## Requirements

- Home Assistant 2025.10 or newer
- A Devialet speaker on the same network, with IP Control

## Limitations

- After a power off, the speaker can't be turned on again over the network. That's why power off is a configuration button and not the media player's off switch.
- Bluetooth and Roon Ready sources can't be selected over IP Control, so they aren't listed.
- The playback buttons follow what the current source supports. On Optical, for example, only play and stop are offered, with no pause, next, previous or seek. Volume, mute, source, sound mode and stop are always available.
- On Optical the player shows **On**, not **Playing**. A TV keeps sending silence over optical when it is paused, and the speaker reports that as playing, so it can't tell whether there is sound. Use the TV's own entity to know whether something is playing.
- After an announcement, only Optical is resumed. AirPlay, Spotify and Bluetooth aren't: start them again from the phone or app.
- Announcements and playing URLs use the speaker's UPnP renderer, which Home Assistant finds over SSDP. Home Assistant and the speaker must be on the same subnet, and UPnP must be on in the Devialet app.
- The speaker can't play HTTPS streams, and most radio stations are HTTPS. It doesn't follow redirects either. For those, the integration follows the redirects and gives the speaker the same stream over HTTP. If the station has none, Home Assistant fetches the stream and passes it on to the speaker for as long as it plays.
- The first fraction of a second of an announcement can play at the UPnP source's previous volume. The speaker keeps a volume per source, so the announcement volume can only be set once the speaker has switched to UPnP.
- When the volume is turned up from elsewhere or by a volume step, it can be above the max volume until the speaker reports it: about instantly with push, or up to the polling interval while push is down.

## Troubleshooting

On the device page, open the menu (⋮) and choose **Download diagnostics**. The file has the speaker's device and system info and its latest state, with the serial number and device ID removed. Attach it when you open an issue.

**The speaker shows as unavailable.** Check that Home Assistant and the speaker are on the same network, that IP Control is on, and that the IP address is right. You can change it with **Reconfigure**.

**Changes are slow.** Push is probably down, so the integration is polling. Open the diagnostics and check `push_connected`. If it is `false`, check the network between Home Assistant and the speaker.

## Removing the integration

1. Go to **Settings → Devices & services → Devialet**.
2. Open the menu (⋮) and choose **Delete**.
3. If you installed it with HACS, remove it there too.

## License

MIT. See [LICENSE](LICENSE).

## Development

```sh
pip install -r requirements_test.txt ruff
ruff check custom_components tests
pytest
```
