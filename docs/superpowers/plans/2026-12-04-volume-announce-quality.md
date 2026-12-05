# Volume control, announcements and quality scale: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a volume cap, volume fades, per-source volume, announcements over UPnP, and bring the integration to the Gold tier of HA's quality scale.

**Architecture:** All volume writes go through a new `VolumeManager` (`volume.py`), owned by the coordinator and fed by every data update. Announcements play over the speaker's UPnP renderer (`renderer.py`, via `async_upnp_client.DmrDevice`, located through HA's SSDP cache). An `Announcer` (`announce.py`) snapshots and restores state around them. The quality scale is a self-audit file kept complete by a test.

**Tech Stack:** Python 3.14, Home Assistant ≥ 2025.10, `async-upnp-client`, pytest + `pytest-homeassistant-custom-component`, ruff.

**Spec:** `docs/superpowers/specs/2026-12-04-volume-announce-quality-design.md`. Read it first: it has the research findings, the open questions S1–S5 and every decision this plan builds on.

## Global Constraints

- Minimum Home Assistant version: `2025.10.0` (in `hacs.json` and the README "Requirements").
- Keep the domain `devialet`. No rename. The integration overrides core's `devialet` on purpose.
- Names, strings and docs are in English. The README voice is plain and short, like the existing README.
- Every user-facing string goes in `strings.json` **and** `translations/en.json`. The two files stay identical.
- Every raised `HomeAssistantError` and `ServiceValidationError` uses `translation_domain=DOMAIN` and a `translation_key`.
- Volume is only set over IP Control (0–100 integers), never over UPnP RenderingControl.
- Unique IDs of existing entities don't change.
- Each phase ends with a version bump in `manifest.json`, a PR, a merge and a non-prerelease GitHub release: A → 1.13.0, B → 1.14.0, D → 1.15.0. (C was dropped after the spike; D moved up from 1.16.0.)
- Before every commit: `ruff check custom_components tests` and `pytest -q`, both clean.
- Local test environment (none is checked in): `python3.14 -m venv .venv && .venv/bin/pip install -r requirements_test.txt ruff pytest-cov`. `.venv` must be in `.gitignore`.

## Review Focus

1. **The speaker can't be reached in the middle of a fade.** The fade stops, the action raises `HomeAssistantError`, and no fade task is left running. Test in Task 8.
2. **HA restarts with the cap at 30 while the speaker is at 60.** The restored cap lowers the volume to 30 without anyone touching it. Test in Task 7.
3. **An announcement while the speaker is idle** (`playback` is `None`). It plays, the volume and mute are restored, and `play_source` is not called. Test in Task 12.
4. **Two announcements at once.** The second waits for the first. Afterwards the speaker is back on the source from before the first, not on `upnp`. Test in Task 12.
5. **An announcement fails** (renderer not found, or the SOAP call fails). The volume and mute are restored anyway, and the user sees a translated error. Test in Task 12.

---

## Task 1: Spike on the real speaker (needs the user)

Answers S1–S5 from the spec. It plays sound and switches sources on the user's Phantom I (10.1.2.40). **Start only with the user present and OK with it.** No production code is written here.

**Files:**
- Create: `tests/fixtures/upnp/description.xml`, `AVTransport2.xml`, `RenderingControl2.xml`, `ConnectionManager.xml` (copied from the speaker)
- Modify: `docs/superpowers/specs/2026-12-04-volume-announce-quality-design.md` (add a "Spike results" section)

- [ ] **Step 1: Find the renderer and save its descriptions as fixtures.** SSDP M-SEARCH for `ST: urn:schemas-upnp-org:device:MediaRenderer:1` (a short Python UDP script, run with `python3 -I`). Take the `Location` from 10.1.2.40. Save the description XML and the three SCPDs (`/xml/AVTransport2.xml`, `/xml/RenderingControl2.xml`, `/xml/ConnectionManager.xml`) under `tests/fixtures/upnp/`. In `description.xml`, replace the serial number with `SN0001` (the serial in the test `DEVICE_INFO`).
- [ ] **Step 2: S1/S2.** With the TV on Optical, call `tts.speak` against the existing `media_player.devialet_upnp` (core `dlna_dmr`), using HA's MCP or the UI. Meanwhile, poll `GET /ipcontrol/v1/groups/current/sources/current` and UPnP `GetTransportInfo` every 0.5 s, and log both with timestamps. Record: the source type during and after, `playingState` during and after, the transport states in order, and how long after the clip ends the state changes.
- [ ] **Step 3: S3.** After Step 2, `POST /ipcontrol/v1/groups/current/sources/<optical sourceId>/playback/play` and check that Optical is back. Repeat Steps 2–3 with Spotify playing from a phone, using the Spotify `sourceId`: does Spotify resume? Repeat with AirPlay and note what happens.
- [ ] **Step 4: S4.** On Optical, set the volume to 30. Switch to Spotify and read the volume. Set it to 20. Switch back to Optical and read the volume. If Optical comes back at 30, the speaker keeps per-source volume itself.
- [ ] **Step 5: S5.** Send 20 volume POSTs 250 ms apart (alternating 30/31). Count failed responses and pushed volume notifications (listen on the notification websocket the same way `DevialetAPI.listen_notifications` does).
- [ ] **Step 6: Put the original state back** (source and volume), then write "Spike results" into the spec with answers S1–S5. Set `RESTORABLE_SOURCES` (Task 12) to the source types S3 showed can be resumed. If S4 shows native per-source volume, mark Phase C **dropped** in the spec and skip Task 9.
- [ ] **Step 7: Commit**

```bash
git add tests/fixtures/upnp docs/superpowers/specs
git commit -m "Record the UPnP spike results and fixtures"
```

---

## Phase A: Quality scale (PR, release 1.13.0)

### Task 2: quality_scale.yaml and a completeness test

**Files:**
- Create: `custom_components/devialet/quality_scale.yaml`
- Create: `tests/test_quality_scale.py`
- Modify: `requirements_test.txt` (add `pyyaml` if it isn't already pulled in by HA; check with `pip show pyyaml`)

**Interfaces:**
- Produces: `quality_scale.yaml`, which Tasks 3–6 change from `todo` to `done`.

- [ ] **Step 1: Write the failing test** `tests/test_quality_scale.py`:

```python
RULES = {
    "bronze": ["action-setup", "appropriate-polling", "brands", "common-modules", "config-flow",
               "config-flow-test-coverage", "dependency-transparency", "docs-actions",
               "docs-conditions", "docs-high-level-description", "docs-installation-instructions",
               "docs-removal-instructions", "docs-triggers", "entity-event-setup", "entity-unique-id",
               "has-entity-name", "runtime-data", "test-before-configure", "test-before-setup",
               "unique-config-entry"],
    "silver": ["action-exceptions", "config-entry-unloading", "docs-configuration-parameters",
               "docs-installation-parameters", "entity-unavailable", "integration-owner",
               "log-when-unavailable", "parallel-updates", "reauthentication-flow", "test-coverage"],
    "gold": ["devices", "diagnostics", "discovery", "discovery-update-info", "docs-data-update",
             "docs-examples", "docs-known-limitations", "docs-supported-devices",
             "docs-supported-functions", "docs-troubleshooting", "docs-use-cases", "dynamic-devices",
             "entity-category", "entity-device-class", "entity-disabled-by-default",
             "entity-translations", "exception-translations", "icon-translations",
             "reconfiguration-flow", "repair-issues", "stale-devices"],
    "platinum": ["async-dependency", "inject-websession", "strict-typing"],
}

def test_every_rule_is_listed_once(): ...
    # set(file rules) == set of all RULES values, no unknown rule
def test_statuses_are_valid(): ...
    # each value is "done"/"todo", or a mapping with status in {done, todo, exempt};
    # exempt has a non-empty "comment"
def test_gold_is_reached(): ...
    # every bronze/silver/gold rule is done or exempt
```

`test_gold_is_reached` stays failing until Task 6. Mark it `@pytest.mark.xfail(strict=True, reason="until Task 6")` now. Task 6 removes the mark.

- [ ] **Step 2: Run it and check that it fails** (`pytest tests/test_quality_scale.py -v`: FileNotFoundError).
- [ ] **Step 3: Write `quality_scale.yaml`** with `rules:` and these statuses. Comments are required on `exempt` and welcome on `todo`:
  - `todo`: `action-setup`, `config-flow-test-coverage`, `docs-removal-instructions`, `action-exceptions`, `test-coverage`, `docs-examples`, `docs-supported-devices`, `docs-use-cases`, `docs-troubleshooting`, `exception-translations`, `strict-typing`.
  - `exempt`: `docs-conditions` and `docs-triggers` (the integration has none); `reauthentication-flow` (no credentials); `dynamic-devices` and `stale-devices` (one speaker per config entry, removed with the entry); `repair-issues` (no problem the user can fix from HA; an unreachable speaker shows as unavailable).
  - `done`: everything else. `async-dependency` and `inject-websession` are done because the client in `devialet_api.py` is aiohttp-based and takes HA's session.
- [ ] **Step 4: Run the test**: the first two tests pass, the third xfails.
- [ ] **Step 5: Commit** `Add a quality scale self-audit`.

### Task 3: Register actions in async_setup (`action-setup`)

**Files:**
- Modify: `custom_components/devialet/__init__.py` (add `CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)` and `async_setup`)
- Modify: `custom_components/devialet/media_player.py:87-115` (remove the per-entry registration)
- Modify: `hacs.json` (`"homeassistant": "2025.10.0"`), `readme.md` ("Home Assistant 2025.10 or newer")
- Test: `tests/test_init.py`

**Interfaces:**
- Produces: `async_setup(hass, config) -> bool`, which registers every `devialet.*` action with `homeassistant.helpers.service.async_register_platform_entity_service(hass, DOMAIN, <name>, entity_domain=MEDIA_PLAYER_DOMAIN, schema=..., func="<method name>")`. Tasks 8 and 12 add their actions here.

- [ ] **Step 1: Write the failing test** `test_actions_exist_without_entries`: `await async_setup_component(hass, DOMAIN, {})`, then for each of `set_night_mode`, `set_eq_preset`, `set_custom_eq`, `power_off_system`, `reboot_system`: `assert hass.services.has_service(DOMAIN, name)`.
- [ ] **Step 2: Run it**: FAIL (no services).
- [ ] **Step 3: Move the five registrations** into `async_setup`, with the same schemas and method names. `media_player.async_setup_entry` now only adds the entity.
- [ ] **Step 4: Run the whole suite**: PASS. The existing action tests must pass unchanged.
- [ ] **Step 5: Set `action-setup: done`** and commit `Register actions when the integration loads`.

### Task 4: Translated exceptions (`action-exceptions`, `exception-translations`)

**Files:**
- Modify: `coordinator.py:258`, `media_player.py:334,346,363`, `entity.py:53`, `__init__.py:37` (ConfigEntryNotReady), `coordinator.py:208-216,224` (UpdateFailed)
- Modify: `strings.json`, `translations/en.json` (new top-level `"exceptions"`)
- Test: `tests/test_exceptions.py` (new)

**Interfaces:**
- Produces: these exception translation keys (the message text is fixed here). Later tasks add theirs to the same section:

| key | type | message |
|---|---|---|
| `unknown_source` | ServiceValidationError | `Unknown source: {source}` |
| `unknown_sound_mode` | ServiceValidationError | `Unknown sound mode: {sound_mode}` |
| `night_mode_unsupported` | ServiceValidationError | `This speaker doesn't support night mode` |
| `reboot_unsupported` | ServiceValidationError | `Reboot requires DOS 2.16 or newer (this speaker runs {version})` |
| `command_failed` | HomeAssistantError | `The speaker didn't accept {command}: {error}` |
| `cannot_connect` | ConfigEntryNotReady / UpdateFailed | `Can't reach the speaker at {host}: {error}` |
| `update_failed` | UpdateFailed | `The speaker sent an unexpected answer: {error}` |

- [ ] **Step 1: Write failing tests**, one per row. Each calls the action or triggers the condition and asserts `exc.type`, `exc.translation_domain == DOMAIN`, `exc.translation_key == <key>` and the placeholders. Example: `test_unknown_source_is_validation_error` selects `"Nope"` on the source select and expects `ServiceValidationError` with `translation_key == "unknown_source"` and `translation_placeholders == {"source": "Nope"}`.
- [ ] **Step 2: Run them**: FAIL.
- [ ] **Step 3: Change each raise** to the type and key in the table. For `command_failed`, `command` is `func.__name__` without the `async_` prefix.
- [ ] **Step 4: Run the whole suite**: PASS. Existing tests that match on message text must now match on `translation_key`.
- [ ] **Step 5: Set both rules to `done`** and commit `Translate errors and use validation errors for bad input`.

### Task 5: Coverage above 95% per module, CI gate

**Files:**
- Create: `scripts/check_coverage.py`
- Modify: `.github/workflows/validate.yaml` (the tests job), `requirements_test.txt` (`pytest-cov`)
- Test: add tests to existing test files for the lines listed below

**Interfaces:**
- Produces: `python scripts/check_coverage.py coverage.json`, which exits 1 and lists the offenders when a module under `custom_components/devialet/` is at or below 95.0%, or `config_flow.py` is below 100%.

- [ ] **Step 1: Write `scripts/check_coverage.py`.** It reads `coverage.json` (`pytest --cov=custom_components/devialet --cov-report=json`) and checks the `files[*].summary.percent_covered` thresholds above.
- [ ] **Step 2: Run it**: it fails and names `config_flow.py` (lines 69–71, 144), `coordinator.py` (183, 213–216, 229, 258, 277, 280–281), `devialet_api.py` (92, 214–259: the unused command wrappers), `media_player.py` (269–367), `switch.py` (45, 50) and `__init__.py` (58).
- [ ] **Step 3: Add tests until it passes.** Required cases: an unexpected exception in the user step shows `unknown` (config_flow 69–71); reconfigure with a connection error shows the form again (144); a push notification for an unknown endpoint is ignored (coordinator 183); a poll with a connection error on one endpoint makes the entity unavailable (213–216); unparsable firmware → `reboot_supported` is False (280–281); every media player command posts the right endpoint (one parametrized test over volume up/down, mute/unmute, play, pause, next, previous, seek, sound mode, night mode, EQ preset, custom EQ, power off, reboot); turning the night mode switch on and off; changing options reloads the entry (`__init__` 58).
- [ ] **Step 4: Add to CI**: `pytest -q --cov=custom_components/devialet --cov-report=json` and then `python scripts/check_coverage.py coverage.json`. Add `coverage.json` and `.coverage` to `.gitignore`.
- [ ] **Step 5: Set `test-coverage` and `config-flow-test-coverage` to `done`** and commit `Test every module above 95% and gate it in CI`.

### Task 6: Documentation for Gold, release 1.13.0

**Files:**
- Modify: `readme.md`, `info.md` (if it repeats the feature list), `quality_scale.yaml`, `tests/test_quality_scale.py` (remove the xfail), `manifest.json` (`"version": "1.13.0"`)

- [ ] **Step 1: Add these README sections** in the existing voice:
  - **Supported devices**: tested on Phantom I 108 dB with DOS 2.19.1. Other speakers with IP Control (Phantom II, Phantom Reactor, Dione) should work but are untested. Stereo pairs: untested.
  - **How data is updated**: push, with a 60 s poll as a fallback while push is connected and the configured interval while it isn't. Move the sentence that's now under Configuration here.
  - **Examples**: two short YAML automations. Switch to Optical when the TV turns on; night mode on at 22:00.
  - **Removing the integration**: Settings → Devices & services → Devialet → ⋮ → Delete. Then remove it in HACS if you installed it there.
  - Extend **Troubleshooting** with "The speaker shows as unavailable" (same network, IP Control on, check the IP) and "Changes are slow" (push is down, check the diagnostics field `push_connected`).
- [ ] **Step 2: Set the docs rules to `done`, remove the xfail, and run `pytest tests/test_quality_scale.py`**: PASS.
- [ ] **Step 3: Bump to 1.13.0 and commit** `Document for the Gold quality tier`. Then open the PR, merge it, and publish release `v1.13.0` (not a prerelease).

---

## Phase B: Volume cap and fade (PR, release 1.14.0)

### Task 7: VolumeManager and the volume cap

**Files:**
- Create: `custom_components/devialet/volume.py`
- Modify: `coordinator.py` (create `self.volume = VolumeManager(self)` in `__init__`), `__init__.py` (register the listener: `entry.async_on_unload(coordinator.async_add_listener(coordinator.volume.async_handle_update))`), `media_player.py` (volume set/up/down go through the manager), `number.py` (add the cap entity), `diagnostics.py` (add `"volume_cap"`), `strings.json` + `en.json` (`entity.number.max_volume.name: "Max volume"`), `icons.json` (`mdi:volume-vibrate`)
- Test: `tests/test_volume_cap.py`

**Interfaces:**
- Produces, in `volume.py`:
  - `class VolumeManager` with `__init__(self, coordinator: DevialetCoordinator) -> None`
  - `cap -> int` (read-only property, default 100)
  - `current -> int | None` (from `coordinator.data["volume"]["volume"]`)
  - `async def async_set_cap(self, cap: int) -> None`: stores the cap and lowers the volume when it's above it
  - `async def async_set(self, level: int) -> None`: clamps to `0..cap`, stops a running fade, and posts
  - `async def async_step(self, up: bool) -> None`: volumeUp/volumeDown; up sends nothing when `current >= cap`
  - `@callback def async_handle_update(self) -> None`: the coordinator listener
- Produces, in `number.py`: `DevialetMaxVolume(DevialetEntity, RestoreNumber)` with unique-ID key `max_volume`, `EntityCategory.CONFIG`, range 1–100, step 1, unit `%`, default 100.

- [ ] **Step 1: Write failing tests** (with `_setup` and `_posts` from `test_init.py`, and `push.send` from `conftest.FakePush`):
  - `test_set_volume_above_cap_is_clamped`: set cap 40; `media_player.volume_set` 0.8 → `_posts == [(API_VOLUME, {"volume": 40})]`.
  - `test_volume_up_at_cap_sends_nothing`: cap 42, volume 42 → `volume_up` → no POST.
  - `test_pushed_volume_above_cap_is_lowered`: cap 40, push `API_VOLUME {"volume": 70}` → one POST `{"volume": 40}`. A second push of 70 before the first is confirmed doesn't send a second POST.
  - `test_lowering_cap_lowers_volume`: volume 42; set the number to 30 → POST `{"volume": 30}`.
  - `test_cap_is_restored_after_restart` (Review Focus 2): `mock_restore_cache` with `number.living_room_max_volume = 30`, device volume 60 → after setup, POST `{"volume": 30}`.
  - `test_cap_100_changes_nothing`: the default, `volume_set` 1.0 → POST `{"volume": 100}`.
- [ ] **Step 2: Run them**: FAIL (no number entity).
- [ ] **Step 3: Implement** `VolumeManager` and the number. `async_handle_update` schedules `async_set(cap)` with `config_entry.async_create_task` when `current > cap`. It remembers the level it's already lowering to, so the same report isn't acted on twice.
- [ ] **Step 4: Run the whole suite**: PASS.
- [ ] **Step 5: Commit** `Add a max volume cap`.

### Task 8: `devialet.fade_volume`

**Files:**
- Modify: `volume.py` (fade), `__init__.py` (register the action), `media_player.py` (`async_fade_volume`), `const.py` (`SERVICE_FADE_VOLUME = "fade_volume"`, `ATTR_DURATION = "duration"`), `services.yaml`, `strings.json` + `en.json` (action, fields, exception `volume_unknown: "The speaker hasn't reported its volume yet"`)
- Test: `tests/test_fade.py`

**Interfaces:**
- Consumes: `VolumeManager.async_set`, `cap` and `current` (Task 7).
- Produces: `VolumeManager.async_fade(self, level: int, duration: float) -> None`, `VolumeManager.cancel_fade(self) -> None`, `FADE_MIN_INTERVAL = 0.25`. Action schema: `volume_level: vol.All(vol.Coerce(float), vol.Range(0, 1))` (required) and `duration: vol.All(vol.Coerce(float), vol.Range(0, 3600))` (required).

- [ ] **Step 1: Write failing tests.** Patch `asyncio.sleep` in `volume.py` with an `AsyncMock`, so the tests don't wait.
  - `test_fade_steps_down_to_target`: volume 42, fade 0.32 over 10 s → POSTs `{"volume": 41}` … `{"volume": 32}` (10 POSTs). Each sleep is 1.0 s.
  - `test_fade_is_limited_to_four_steps_per_second`: 42 → 0 over 1 s → 4 POSTs ending with `{"volume": 0}`. Sleeps are 0.25 s.
  - `test_fade_target_is_clamped_to_cap`: cap 50, volume 42, fade to 1.0 → the last POST is `{"volume": 50}`.
  - `test_zero_duration_sets_at_once`: one POST at the target.
  - `test_new_fade_stops_running_fade`, and `test_volume_set_stops_fade`: the first action call returns without an error, and no more of its levels are posted.
  - `test_reported_volume_not_from_fade_stops_it`: push `{"volume": 77}` mid-fade → the fade stops and the action returns normally.
  - `test_unreachable_mid_fade` (Review Focus 1): the 3rd POST raises a connection error → `HomeAssistantError` with `translation_key == "command_failed"`, and `coordinator.volume._fade_task` is None afterwards.
  - `test_unknown_volume_raises`: `device_state[API_VOLUME]` is an API error → `ServiceValidationError` `volume_unknown`.
- [ ] **Step 2: Run them**: FAIL (unknown action).
- [ ] **Step 3: Implement.** `steps = min(abs(target - start), floor(duration / FADE_MIN_INTERVAL))`, at least 1, with `wait = duration / steps`. Sleep `wait`, then post `round(start + (target - start) * i / steps)`. The fade runs as its own task, so it can be cancelled. The action awaits it, and treats `CancelledError` caused by `cancel_fade` as a normal return. `async_handle_update` stops the fade when a reported volume isn't one of the levels the fade has sent (or the start level).
- [ ] **Step 4: Run the whole suite**: PASS.
- [ ] **Step 5: README**: the action in the Actions table, the cap in the Entities table, and the cap limitation ("the volume can be above the cap for a moment, until the speaker reports it"). Bump to 1.14.0. Commit `Add fade_volume`, then PR, merge and release `v1.14.0`.

---

## Phase C: Volume per source. DROPPED: the spike (S4) showed the speaker already does this. Task 9 is skipped.

### Task 9: Remember volume per source

**Files:**
- Modify: `volume.py`, `const.py` (`CONF_VOLUME_PER_SOURCE = "volume_per_source"`, `SOURCE_SETTLE_SECONDS = 3`), `config_flow.py` (an option, `bool`, default False), `__init__.py` (load the store before platforms; `async_remove_entry` deletes the store), `diagnostics.py` (`"source_volumes"`), `strings.json` + `en.json` (`options.step.init.data.volume_per_source: "Remember volume per source"`)
- Test: `tests/test_source_volume.py`

**Interfaces:**
- Consumes: `VolumeManager.async_set` and `cap` (Task 7).
- Produces: `VolumeManager.async_load(self, per_source: bool) -> None` (reads `Store(hass, 1, f"{DOMAIN}.{entry_id}.volumes")`), `VolumeManager.source_volumes -> dict[str, int]`, and `VolumeManager.suspend(self) -> contextlib.AbstractContextManager[None]`, which pauses recording and applying (Task 12 uses it).

- [ ] **Step 1: Write failing tests.** Patch time with `freezer` (pytest-freezer comes with the HA test package). Change sources by pushing `API_CURRENT_SOURCE` with a new `source`.
  - `test_volume_is_remembered_and_applied`: on Spotify at 42 → wait 4 s → push volume 25 (stored for `spotifyconnect`) → push source `optical` → push volume 35 after 4 s (stored for `optical`) → push source `spotifyconnect` → POST `{"volume": 25}`.
  - `test_volume_right_after_switch_is_not_stored`: switch to optical, push volume 60 after 1 s → `source_volumes` has no `optical` entry.
  - `test_first_update_after_setup_applies_nothing`.
  - `test_applied_volume_respects_cap`: stored 80, cap 50 → POST `{"volume": 50}`.
  - `test_off_by_default`: the same sequence with the option off → no POSTs and an empty store.
  - `test_store_survives_reload` (`hass_storage`), and `test_store_removed_with_entry`.
- [ ] **Step 2: Run them**: FAIL.
- [ ] **Step 3: Implement** the record and apply rules exactly as in the spec ("2. Volume per source"). Save with `Store.async_delay_save(..., 10)`.
- [ ] **Step 4: Run the whole suite**: PASS.
- [ ] **Step 5: README** (Configure section and how it works), bump to 1.15.0, commit `Remember volume per source`, then PR, merge and release `v1.15.0`.

---

## Phase D: play_media and announcements (PR, release 1.15.0)

### Task 10: DevialetRenderer (UPnP)

**Files:**
- Create: `custom_components/devialet/renderer.py`
- Modify: `manifest.json` (`"dependencies": ["ssdp"]`, `"after_dependencies": ["media_source", "zeroconf"]`, `"requirements": ["async-upnp-client>=0.45.0"]`, `"loggers": ["async_upnp_client"]`), `coordinator.py` (`self.renderer = DevialetRenderer(hass, api.host, lambda: self.device_info.get("serial"))`), `diagnostics.py` (`"renderer_location"`), `strings.json` + `en.json` (exception `renderer_not_found: "Couldn't find the speaker's UPnP renderer. Check that UPnP is on in the Devialet app."`), `requirements_test.txt` (`async-upnp-client`)
- Modify: `tests/conftest.py`: an autouse fixture patching `homeassistant.components.ssdp.Scanner` and `homeassistant.components.ssdp.Server` with `autospec=True` (as core's dlna_dmr tests do)
- Test: `tests/test_renderer.py` (serves `tests/fixtures/upnp/*` from Task 1 through `aioclient_mock`, plus SOAP responses)

**Interfaces:**
- Produces:
  - `MEDIA_RENDERER_ST = "urn:schemas-upnp-org:device:MediaRenderer:1"`
  - `class RendererNotFound(DevialetError)`
  - `class DevialetRenderer` with `__init__(self, hass: HomeAssistant, host: str, serial: Callable[[], str | None]) -> None`
  - `async def async_play(self, url: str, title: str, mime_type: str | None) -> None`: stops if needed, then `SetAVTransportURI` with `construct_play_media_metadata`, then `Play`
  - `async def async_wait_finished(self, timeout: float) -> None`: polls `async_update(do_ping=False)` every 0.5 s and returns once the state has been `PLAYING` and then isn't. Raises `TimeoutError` at the timeout.
  - `async def async_stop(self) -> None`
  - `location -> str | None`
- Errors: `UpnpError` and `aiohttp.ClientError` become `DevialetConnectionError`. A missing renderer raises `RendererNotFound`.

- [ ] **Step 1: Write failing tests.** Patch `custom_components.devialet.renderer.ssdp.async_get_discovery_info_by_st` to return `SsdpServiceInfo` lists.
  - `test_found_by_host`: two renderers, one at `HOST` → that location is used.
  - `test_found_by_serial_when_host_differs`: `upnp["serialNumber"] == "SN0001"`.
  - `test_not_found_raises`: an empty list → `RendererNotFound`.
  - `test_play_sends_uri_then_play`: the SOAP POSTs to `/Control/DvltRygelRendererPlugin/RygelAVTransport` contain `SetAVTransportURI` with the URL, then `Play`.
  - `test_wait_finished`: GetTransportInfo answers `TRANSITIONING`, `PLAYING`, `PLAYING`, `STOPPED` → returns after the 4th poll.
  - `test_wait_finished_times_out`: always `PLAYING` → `TimeoutError`.
  - `test_location_changed_is_rediscovered`: the cached location returns a connection error → the SSDP lookup runs again → a new port → the call succeeds.
- [ ] **Step 2: Run them**: FAIL.
- [ ] **Step 3: Implement** with `UpnpFactory(AiohttpSessionRequester(async_get_clientsession(hass), with_sleep=True), non_strict=True)` and `DmrDevice(device, None)`. Cache the `DmrDevice`, drop it on a connection error, and retry once.
- [ ] **Step 4: Run the whole suite**: PASS.
- [ ] **Step 5: Commit** `Add a UPnP renderer client`.

### Task 11: play_media and browse_media

**Files:**
- Modify: `media_player.py` (add `PLAY_MEDIA | BROWSE_MEDIA` to `BASE_FEATURES`; `async_play_media`, `async_browse_media`)
- Modify: `tests/conftest.py`: a `FakeRenderer` fixture (records `play` calls; `finish()` ends `async_wait_finished`), patched onto `DevialetRenderer` like `FakePush`
- Test: `tests/test_play_media.py`

**Interfaces:**
- Consumes: `DevialetRenderer.async_play` (Task 10).
- Produces: `DevialetMediaPlayer.async_play_media(media_type, media_id, **kwargs)`. A media source ID is resolved with `media_source.async_resolve_media(hass, media_id, self.entity_id)`, then `async_process_play_media_url`. The title comes from `extra.title`, falling back to `"Home Assistant"`, the same as `dlna_dmr`.

- [ ] **Step 1: Write failing tests**: `test_play_url` (`media_player.play_media` with `http://example.invalid/a.mp3`, `music` → FakeRenderer got that URL, title `"Home Assistant"`); `test_play_media_source` (patch `async_resolve_media` → a `PlayMedia` with a relative URL → the renderer gets an absolute URL); `test_features_include_play_media`; `test_browse_media_is_audio_only` (`async_browse_media` called with a `content_filter` that keeps `audio/*`); `test_renderer_not_found_is_translated` (→ `HomeAssistantError` `renderer_not_found`).
- [ ] **Step 2: Run them**: FAIL.
- [ ] **Step 3: Implement** it.
- [ ] **Step 4: Run the whole suite**: PASS. Update `tests/test_features.py`'s `ALWAYS` for the new base features.
- [ ] **Step 5: Commit** `Play media over UPnP`.

### Task 12: Announcements

**Files:**
- Create: `custom_components/devialet/announce.py`
- Modify: `media_player.py` (`MEDIA_ANNOUNCE` in `BASE_FEATURES`; `async_play_media` hands `announce=True` to the announcer), `coordinator.py` (`self.announcer = Announcer(self)`), `const.py` (`CONF_ANNOUNCE_VOLUME = "announce_volume"`), `config_flow.py` (option `announce_volume`: 0–100, default 0 = keep the current volume), `strings.json` + `en.json` (`"Announcement volume (0 keeps the current volume)"`)
- Test: `tests/test_announce.py`

**Interfaces:**
- Consumes: `VolumeManager.async_set`, `cancel_fade`, `cap` and `suspend()` (Tasks 7–9; if Phase C was dropped, add a no-op `suspend()` in this task), `DevialetRenderer.async_play`, `async_wait_finished` and `async_stop` (Task 10), and `api.play_source`, `mute` and `unmute`.
- Produces: `RESTORABLE_SOURCES: frozenset[str]` (from the spike; from the spike: `{"optical"}`), `ANNOUNCE_TIMEOUT = 300`, `class Announcer` with `async def async_announce(self, url: str, title: str, mime_type: str | None) -> None`.

- [ ] **Step 1: Write failing tests** (FakeRenderer from Task 11):
  - `test_announce_restores_optical`: on optical, playing, volume 42, unmuted → announce → after `finish()`: POST `.../sources/src-optical/playback/play`, and the volume is back at 42.
  - `test_announce_volume_option`: option 60, cap 50 → after play, once the source reports `upnp`, POST `{"volume": 50}`; after `finish()` and the Optical `play_source`, no volume POST (the speaker restores Optical's own volume).
  - `test_announce_volume_restored_when_nothing_resumed`: idle, option 60 → after `finish()`, POST back to the remembered volume.
  - `test_announce_unmutes_and_mutes_again`.
  - `test_announce_when_idle` (Review Focus 3): `playback` is None → no `play_source` POST; volume restored.
  - `test_announce_does_not_resume_airplay`: airplay playing → no `play_source`.
  - `test_announcements_wait_for_each_other` (Review Focus 4): two concurrent `play_media` announce calls → the renderer gets the 2nd URL only after the 1st `finish()`; the final `play_source` is optical, posted once.
  - `test_failed_announce_restores` (Review Focus 5): FakeRenderer raises `RendererNotFound` from `async_play` → volume and mute restored; `HomeAssistantError` `renderer_not_found`.
  - `test_announce_timeout_stops_renderer`: `async_wait_finished` raises `TimeoutError` → `async_stop` called, state restored, no error raised.
  - `test_announce_pauses_per_source_volume` (only with Phase C): the switch to `upnp` and back stores and applies nothing.
- [ ] **Step 2: Run them**: FAIL.
- [ ] **Step 3: Implement** the flow from the spec ("1. Announcements and play_media"), under an `asyncio.Lock`. The restore runs in `finally`.
- [ ] **Step 4: Run the whole suite and the coverage check**: PASS, with every module above 95%.
- [ ] **Step 5: Try it on the real speaker with the user**: `tts.speak` to `media_player.devialet_speaker` while on Optical and on Spotify. Check that both restore.
- [ ] **Step 6: README.** Features (announcements, TTS, playing URLs), Configure (announcement volume), Limitations (AirPlay and Bluetooth aren't resumed after an announcement; the renderer must be found over SSDP, so HA and the speaker must be on the same subnet), and an example `tts.speak`. Bump to 1.15.0, commit `Announce over UPnP and restore what was playing`, then PR, merge and release `v1.15.0`.
