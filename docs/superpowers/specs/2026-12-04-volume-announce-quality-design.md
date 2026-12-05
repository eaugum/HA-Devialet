# Volume control, announcements and quality scale: design

Date: 2026-12-04. Covers five features chosen from the feature list:

1. Announcements and TTS (`play_media`, with announce)
2. Volume per source
3. Smooth volume change (`devialet.fade_volume`)
4. Volume cap
12. Quality scale (`quality_scale.yaml`, Silver and Gold)

## Research findings

### The speaker (measured 2026-12-04)

- Phantom I, `model: "Phantom 108 dB"`, DOS `2.19.1.49152`, `role: "Mono"`, `systemType: "single"`, IP 10.1.2.40.
- `systems/current.availableFeatures`: `nightMode`, `equalizer`, `preferredInterfaceControl`, `powerManagement`, `latencyControlPerSource`.
- Sources: `bluetooth`, `spotifyconnect`, `airplay2`, `optical` (with `streamLockAvailable`), `raat`, `upnp`. Each source has a `deviceId` and a UUID `sourceId`.
- IP Control volume is an integer 0–100 (`{"volume": 35}`).
- The UPnP renderer is Rygel/GUPnP: `urn:schemas-upnp-org:device:MediaRenderer:2`. SSDP answers to `ST: urn:schemas-upnp-org:device:MediaRenderer:1`.
  - Location: `http://10.1.2.40:40611/<uuid>.xml`. **The port is dynamic**, so it has to be discovered and can't be configured.
  - The description has `<serialNumber>` equal to `devices/current.serial`, and `<friendlyName>` equal to `deviceName`.
  - Services: AVTransport:2, RenderingControl:2 and ConnectionManager:2, with the usual actions: `SetAVTransportURI`, `Play`, `Stop`, `Pause`, `Seek`, `GetTransportInfo`, `GetMediaInfo`, `GetPositionInfo`.
  - The sink accepts `audio/mpeg`, `audio/flac`, `audio/wav`, `audio/aac`, `audio/mp4`, `audio/ogg`, `audio/opus`, L16 and more. HA's TTS mp3 plays without transcoding.
  - At rest: `CurrentTransportState` is `NO_MEDIA_PRESENT`.
  - UPnP `GetVolume` returned 34 while IP Control returned 35. The scales differ, so **volume is only ever set over IP Control**.
- The user's HA already has a `dlna_dmr` entity for this speaker (`media_player.devialet_upnp`), which has played NRK radio. Plain UPnP playback works.

### Home Assistant

- Core `dlna_dmr` implements `play_media` but **not** `MEDIA_ANNOUNCE`. Announcing with source and volume restored is what this integration adds.
- HA's `ssdp` component ships `async-upnp-client` (0.45.0 in 2025.10, 0.49.0 in 2026.10). `ssdp.async_get_discovery_info_by_st(hass, st)` returns `SsdpServiceInfo` with `ssdp_location` and the `upnp` description dict.
- `async_upnp_client.profiles.dlna.DmrDevice(device, event_handler=None)` works without event subscriptions. It offers `async_update()`, `transport_state`, `construct_play_media_metadata()`, `async_set_transport_uri()`, `async_play()` and `async_stop()`. `UpnpFactory(AiohttpSessionRequester(session, with_sleep=True), non_strict=True)` is what `dlna_dmr` uses.
- `homeassistant.helpers.service.async_register_platform_entity_service` (needed for the `action-setup` rule) **first appears in HA 2025.10.0**.
- Hassfest skips `quality_scale.yaml` for custom integrations (`validate_iqs_file`: `if not integration.core: return`). Our own test has to keep the file complete.
- Quality scale rules: 20 Bronze, 10 Silver, 21 Gold, 3 Platinum (list in the plan, Task 2).

### The code today

- Coverage is 95% in total. Below 95%: `coordinator.py` 93%, `devialet_api.py` 93%, `media_player.py` 93%, `switch.py` 92%. `config_flow.py` is at 96%, but `config-flow-test-coverage` wants all of it.
- Entity services are registered per entry in `media_player.async_setup_entry`. That breaks `action-setup`.
- Error messages are hard-coded English `HomeAssistantError`s. That breaks `action-exceptions` (bad input should raise `ServiceValidationError`) and `exception-translations`.
- `translations/en.json` is identical to `strings.json`. Both must be changed together.

## Open questions only the real speaker can answer (Task 1, the spike)

| # | Question | What depends on it |
|---|---|---|
| S1 | Playing a URL over UPnP while on Optical or Spotify: does the IP Control source switch to `upnp` on its own? | Announce flow |
| S2 | When the clip ends: what does `GetTransportInfo` report (`STOPPED`? `NO_MEDIA_PRESENT`?), what is IP Control's `playingState`, and how soon? | How the end is detected |
| S3 | After the announcement: does `play_source(optical id)` bring Optical back? Does `play_source(spotify id)` resume Spotify? AirPlay? | Which sources get restored |
| S4 | Does the speaker already keep a separate volume per source? | **Feature 2 may not be needed** |
| S5 | Does the speaker take a volume POST every 250 ms for 5 s without errors, and push each change? | Fade step interval |

## Spike results (measured 2026-12-05)

Run against the Phantom I at 10.1.2.40 with core `dlna_dmr` (`media_player.devialet_upnp`) and Google Translate TTS, polling IP Control and UPnP `GetTransportInfo` every 0.5 s.

| # | Answer |
|---|---|
| S1 | Yes. About 0.6 s after `SetAVTransportURI`, IP Control reports source `upnp`, `playingState: playing`. Same from Optical, Spotify and AirPlay. |
| S2 | Transport states in order: `NO_MEDIA_PRESENT` → `STOPPED` → `PLAYING` → `STOPPED`. `STOPPED` comes right as the clip ends. IP Control follows about 0.5 s later with `playingState: paused`, and the source stays `upnp`. |
| S3 | **Optical**: `play_source(optical id)` brings it back, playing. **Spotify**: the POST returns 200, but the speaker is left with no current source (`NoCurrentSource`) and the phone shows Spotify paused. A second POST gives HTTP 500. **AirPlay**: the POST returns 200, but the source stays `upnp`, paused. So `RESTORABLE_SOURCES = {"optical"}`. |
| S4 | **The speaker keeps a volume per source itself.** Spotify set to 20, switch to Optical: 35 (Optical's own). Optical set to 30, Spotify again: 20. `upnp` has its own volume too (33 in every run). **Phase C is dropped.** |
| S5 | 20 POSTs 250 ms apart: no failures, and every change is pushed on the notification websocket within about 50 ms. `FADE_MIN_INTERVAL = 0.25` holds. |

Other findings:

- **The renderer's port changes** every time the speaker leaves the `upnp` source (40611 → 45051 → 46817 in one session), and the `upnp` source gets a new `sourceId`. Core `dlna_dmr` kept working across the changes, so HA's SSDP cache picks up the new location. The Optical, Spotify and AirPlay source IDs stayed the same.
- Because volume is per source, a volume set before the URL is played lands on the old source, not on `upnp`. See the open point under "1. Announcements and play_media".

## Decisions

### Shared: one way to change volume

All volume writes (media player, fade, cap, per source, announce) go through `VolumeManager` in a new `volume.py`, owned by the coordinator. It knows the cap, runs fades, and watches every data update (push or poll) for changes.

### 4. Volume cap

- `number.<name>_max_volume`: `EntityCategory.CONFIG`, 1–100 %, step 1, default 100 (no cap), stored with `RestoreNumber`.
- A volume set above the cap is lowered to the cap without an error, because a dashboard slider shouldn't fail. Volume up at or above the cap sends nothing.
- When the speaker reports a volume above the cap (from the Devialet app, Spotify or the remote), the integration sets it back to the cap right away. Documented limitation: it can be louder for a moment, until the push arrives.
- Lowering the cap below the current volume lowers the volume at once.

### 3. Fade

- `devialet.fade_volume`: `volume_level` (0–1, required) and `duration` (seconds, 0–3600, required). It targets a Devialet media player.
- Integer steps, no more often than every 250 ms (`FADE_MIN_INTERVAL`). Steps = `min(|target − start|, floor(duration / 0.25))`, and at least 1. The first step comes after `duration / steps`, so the fade takes the requested time. The target is clamped to the cap.
- The action call returns when the fade is done, so scripts can sequence on it. A newer fade, any other volume command from HA, or a reported volume that the fade didn't send stops the fade. A stopped fade returns without an error.
- Mute is left as it is.
- With no current volume known, it raises `ServiceValidationError` (`volume_unknown`).

### 2. Volume per source: dropped

The spike (S4) showed the speaker already does this. The original design is kept below for reference.

#### Original design

- Option **Remember volume per source** in **Configure** (`volume_per_source`, off by default).
- Keyed by source **type** (`optical`, `spotifyconnect`, …), and stored with `helpers.storage.Store` under `devialet.<entry_id>.volumes`. The store is removed with the entry.
- Record: a volume report, with the same source as the last report, and at least `SOURCE_SETTLE_SECONDS = 3` after the last source change. This keeps the old volume from being stored under the new source.
- Apply: the source type changes to a type that has a stored volume, and it isn't the first update after setup. The integration then sets `min(stored, cap)`.
- Both are paused while an announcement runs.

### 1. Announcements and play_media

- New features: `PLAY_MEDIA`, `MEDIA_ANNOUNCE` and `BROWSE_MEDIA` (media source, audio only). `play_media` accepts media source IDs and URLs, resolved the same way `dlna_dmr` does it.
- Without `announce`, the URL is played over UPnP and the speaker stays on that source. This also gives radio and file playback.
- With `announce: true`, under a lock so announcements play one at a time:
  1. Remember the source (ID and type), whether it was playing, the volume and mute. Stop any fade.
  2. Unmute. Play the URL over UPnP.
  3. If **Announcement volume** (option `announce_volume`, 0 = keep, default 0) is set: wait until IP Control reports source `upnp` (polled every 0.5 s, up to `SOURCE_SWITCH_TIMEOUT = 5` s), then set it, clamped to the cap. The speaker keeps a volume per source (spike S4), so this only changes the `upnp` source's volume. It's left there, so the next announcement starts at that level.
  4. Wait until the renderer has been `PLAYING` and then isn't (polled every 0.5 s). Give up after `ANNOUNCE_TIMEOUT = 300` s and stop it.
  5. Always (in `finally`): put back mute. If something was playing on a restorable source (spike S3: only `optical`), call `play_source(id)`; the speaker brings back that source's own volume. Otherwise set the volume back to the remembered level.
- Decided after the spike (2026-12-05): the announcement volume is set after the switch to `upnp`, not before. Known limitation: the first ~0.6 s of an announcement plays at the `upnp` source's previous level.
- The renderer is found through HA's SSDP cache: match `ssdp_location` host to the configured host, or `upnp.serialNumber` to the device serial. The location is cached. On a connection error the cache is cleared and the call retried once. Not found raises `HomeAssistantError` (`renderer_not_found`), which tells the user to check that UPnP is on in the Devialet app.
- Manifest: `dependencies: ["ssdp"]`, `after_dependencies: ["media_source", "zeroconf"]`, `requirements: ["async-upnp-client>=0.45.0"]` (already installed with HA, so nothing new is downloaded).

### 12. Quality scale

- `custom_components/devialet/quality_scale.yaml` lists every rule, with `done`, `todo` or `exempt` and a comment. A test fails if a rule is missing or unknown. Hassfest doesn't check this file for custom integrations.
- Target: everything in Bronze, Silver and Gold is `done` or `exempt`. Platinum `strict-typing` stays `todo`.
- The minimum HA version goes up to **2025.10.0** (in `hacs.json` and the README) for `async_register_platform_entity_service`.
- A CI coverage gate keeps every module above 95% and `config_flow.py` at 100%.

## Shipping

One PR per phase, each followed by a merge and a non-prerelease GitHub release, as usual:

| Phase | Content | Version |
|---|---|---|
| A | Quality scale (12) | 1.13.0 |
| B | VolumeManager, volume cap (4), fade (3) | 1.14.0 |
| C | Volume per source (2): **dropped** after the spike (S4) | — |
| D | play_media and announcements (1) | 1.15.0 (moved up from 1.16.0 after C was dropped) |

The spike (Task 1) runs first, with the user at the speaker, because it decides C and the shape of D.
