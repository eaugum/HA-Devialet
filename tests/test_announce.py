"""Announcements: play a URL over UPnP, then put back what was playing."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import aiohttp
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.devialet.const import (
    API_CURRENT_SOURCE,
    API_MUTE,
    API_PLAY_SOURCE,
    API_UNMUTE,
    API_VOLUME,
    DOMAIN,
)
from custom_components.devialet.renderer import RendererNotFound
from homeassistant.components.media_player import MediaPlayerEntityFeature as F
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .conftest import BASE, DEVICE_INFO, HOST, FakePush, FakeRenderer
from .test_init import PLAYER, _posts, _setup
from .test_volume_cap import _set_cap

OPTICAL = {
    "playingState": "playing",
    "muteState": "unmuted",
    "source": {"type": "optical", "sourceId": "src-optical"},
}
SPOTIFY = {
    "playingState": "playing",
    "muteState": "unmuted",
    "source": {"type": "spotifyconnect", "sourceId": "src-spotify"},
}
UPNP = {
    "playingState": "playing",
    "muteState": "unmuted",
    "source": {"type": "upnp", "sourceId": "src-upnp"},
}
UPNP_PAUSED = {**UPNP, "playingState": "paused"}
NO_SOURCE = {"error": {"code": "NoCurrentSource"}}
PLAY_OPTICAL = API_PLAY_SOURCE.format(source_id="src-optical")
# With announce_volume 0, the volume the speaker was at is set again on upnp,
# which keeps its own.
KEEP_VOLUME = (API_VOLUME, {"volume": 42})
URL = "http://example.invalid/tts.mp3"


class Speaker:
    """What IP Control reports as the current source.

    It switches to upnp when the renderer plays and back after play_source.
    Each GET moves one step through `coming`, so a test can make a switch
    take several polls. Set `unreachable` to make GETs fail to connect.
    `posted_on` records the source type reported when each POST arrived.
    """

    def __init__(self, playback: dict[str, Any], renderer: FakeRenderer) -> None:
        self.playback = playback
        self.coming: list[dict[str, Any]] = []
        self.before_upnp: list[dict[str, Any]] = []
        self.before_resume: list[dict[str, Any]] = []
        self.switches = True
        self.unreachable = False
        self.failing_posts: set[str] = set()
        self.posted_on: list[str] = []
        self._renderer = renderer
        renderer.async_play = self._play

    async def _play(self, url: str, title: str, mime_type: str | None) -> None:
        await FakeRenderer.async_play(self._renderer, url, title, mime_type)
        if self.switches:
            self.coming = [*self.before_upnp, UPNP]

    async def get(self, method, url, data) -> AiohttpClientMockResponse:
        if self.unreachable:
            return AiohttpClientMockResponse(
                method, url, exc=aiohttp.ClientConnectionError("down")
            )
        if self.coming:
            self.playback = self.coming.pop(0)
        return AiohttpClientMockResponse(method, url, json=self.playback)

    async def post(self, method, url, data) -> AiohttpClientMockResponse:
        endpoint = str(url).removeprefix(BASE)
        self.posted_on.append(_source(self.playback).get("type", ""))
        if endpoint in self.failing_posts:
            return AiohttpClientMockResponse(method, url, json={"error": "refused"})
        if endpoint == PLAY_OPTICAL:
            self.coming = [*self.before_resume, OPTICAL]
        return AiohttpClientMockResponse(method, url, json={})


def _source(playback: dict[str, Any]) -> dict[str, Any]:
    return playback.get("source") or {}


def _entry(announce_volume: int) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Living Room",
        unique_id=DEVICE_INFO["deviceId"],
        data={"host": HOST},
        options={"announce_volume": announce_volume},
    )


async def _start(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
    state: dict[str, Any],
    renderer: FakeRenderer,
    playback: dict[str, Any],
    cap: int | None = None,
) -> Speaker:
    """Set up with this playback, then serve the speaker model."""
    state[API_CURRENT_SOURCE] = playback
    await _setup(hass, aioclient_mock, entry, state)
    if cap is not None:
        aioclient_mock.post(f"{BASE}{API_VOLUME}", json={})
        await _set_cap(hass, cap)
    speaker = Speaker(playback, renderer)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE}{API_CURRENT_SOURCE}", side_effect=speaker.get)
    for endpoint, body in state.items():
        aioclient_mock.get(f"{BASE}{endpoint}", json=body)
    for endpoint in (API_VOLUME, API_MUTE, API_UNMUTE, PLAY_OPTICAL):
        aioclient_mock.post(f"{BASE}{endpoint}", side_effect=speaker.post)
    return speaker


async def _announce(hass: HomeAssistant, url: str = URL) -> None:
    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": PLAYER,
            "media_content_type": "music",
            "media_content_id": url,
            "announce": True,
        },
        blocking=True,
    )


async def _until(condition: Callable[[], bool]) -> None:
    """Let other tasks run until condition holds."""
    async with asyncio.timeout(1):
        while not condition():
            await asyncio.sleep(0)


async def _settle() -> None:
    for _ in range(50):
        await asyncio.sleep(0)


async def _announce_and_finish(
    hass: HomeAssistant, renderer: FakeRenderer, url: str = URL
) -> None:
    played = len(renderer.plays)
    task = hass.async_create_task(_announce(hass, url))
    await _until(lambda: len(renderer.plays) == played + 1)
    renderer.finish()
    await task


@pytest.fixture(autouse=True)
def fast_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """Don't wait between polls for a source switch."""

    async def no_wait(_delay: float) -> None:
        await asyncio.sleep(0)

    monkeypatch.setattr("custom_components.devialet.announce.sleep", no_wait)


async def test_announce_feature(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    features = F(hass.states.get(PLAYER).attributes["supported_features"])
    assert features & F.MEDIA_ANNOUNCE


async def test_announce_restores_optical(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    await _start(hass, aioclient_mock, config_entry, device_state, renderer, OPTICAL)

    task = hass.async_create_task(_announce(hass))
    await _until(lambda: len(renderer.plays) == 1)
    assert renderer.plays == [(URL, "Home Assistant", None)]
    await _until(lambda: len(_posts(aioclient_mock)) == 1)
    assert _posts(aioclient_mock) == [KEEP_VOLUME]
    renderer.finish()
    await task

    # The speaker brings back Optical's own volume, so it isn't set back.
    assert _posts(aioclient_mock) == [KEEP_VOLUME, (PLAY_OPTICAL, {})]
    state = hass.states.get(PLAYER)
    assert state.attributes["source"] == "Optical"
    assert state.attributes["volume_level"] == 0.42


async def test_sequential_announcements_both_restore_optical(
    hass: HomeAssistant,
    aioclient_mock,
    config_entry,
    device_state,
    renderer,
    push: FakePush,
) -> None:
    push.available = True
    speaker = await _start(
        hass, aioclient_mock, config_entry, device_state, renderer, OPTICAL
    )
    # Right after play_source the speaker still reports upnp, paused.
    speaker.before_resume = [UPNP_PAUSED]

    task = hass.async_create_task(_announce(hass))
    await _until(lambda: len(renderer.plays) == 1)
    # The speaker pushes the switch to upnp; nothing pushes Optical back.
    push.send(API_CURRENT_SOURCE, UPNP)
    await _until(lambda: _player_source(hass) == "upnp")
    renderer.finish()
    await task
    await _announce_and_finish(hass, renderer)

    assert _posts(aioclient_mock) == [
        KEEP_VOLUME,
        (PLAY_OPTICAL, {}),
        KEEP_VOLUME,
        (PLAY_OPTICAL, {}),
    ]
    assert speaker.playback == OPTICAL


def _player_source(hass: HomeAssistant) -> str | None:
    return hass.config_entries.async_entries(DOMAIN)[0].runtime_data.data["playback"][
        "source"
    ]["type"]


async def test_announce_volume_option(
    hass: HomeAssistant, aioclient_mock, device_state, renderer
) -> None:
    await _start(hass, aioclient_mock, _entry(60), device_state, renderer, OPTICAL, cap=50)

    await _announce_and_finish(hass, renderer)

    # Set to the cap once on upnp; not set back, as Optical has its own.
    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 50}), (PLAY_OPTICAL, {})]


async def test_announce_volume_zero_keeps_the_volume(
    hass: HomeAssistant, aioclient_mock, device_state, renderer
) -> None:
    device_state[API_VOLUME] = {"volume": 15}
    speaker = await _start(
        hass, aioclient_mock, _entry(0), device_state, renderer, OPTICAL
    )
    speaker.before_upnp = [OPTICAL]

    await _announce_and_finish(hass, renderer)

    # Set on upnp, which keeps its own volume; Optical brings back its own.
    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 15}), (PLAY_OPTICAL, {})]
    assert speaker.posted_on == ["upnp", "upnp"]


async def test_announce_volume_waits_for_upnp(
    hass: HomeAssistant, aioclient_mock, device_state, renderer
) -> None:
    speaker = await _start(
        hass, aioclient_mock, _entry(60), device_state, renderer, OPTICAL
    )
    speaker.before_upnp = [OPTICAL, NO_SOURCE]

    await _announce_and_finish(hass, renderer)

    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 60}), (PLAY_OPTICAL, {})]


async def test_announce_volume_skipped_without_upnp(
    hass: HomeAssistant, aioclient_mock, device_state, renderer
) -> None:
    speaker = await _start(
        hass, aioclient_mock, _entry(60), device_state, renderer, NO_SOURCE
    )
    speaker.switches = False

    await _announce_and_finish(hass, renderer)

    # Never switched, so the volume is only set back.
    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 42})]
    assert hass.states.get(PLAYER).state == "idle"


async def test_announce_volume_restored_when_nothing_resumed(
    hass: HomeAssistant, aioclient_mock, device_state, renderer
) -> None:
    await _start(hass, aioclient_mock, _entry(60), device_state, renderer, NO_SOURCE)

    await _announce_and_finish(hass, renderer)

    assert _posts(aioclient_mock) == [
        (API_VOLUME, {"volume": 60}),
        (API_VOLUME, {"volume": 42}),
    ]


async def test_announce_unmutes_and_mutes_again(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    speaker = await _start(
        hass,
        aioclient_mock,
        config_entry,
        device_state,
        renderer,
        {**OPTICAL, "muteState": "muted"},
    )
    speaker.before_upnp = [OPTICAL]

    task = hass.async_create_task(_announce(hass))
    await _until(lambda: len(renderer.plays) == 1)
    await _until(lambda: len(_posts(aioclient_mock)) == 2)
    # Unmuted only once the speaker reports upnp.
    assert speaker.playback == UPNP
    assert _posts(aioclient_mock) == [(API_UNMUTE, {}), KEEP_VOLUME]
    renderer.finish()
    await task

    # Muted again once Optical is back.
    assert _posts(aioclient_mock) == [
        (API_UNMUTE, {}),
        KEEP_VOLUME,
        (PLAY_OPTICAL, {}),
        (API_MUTE, {}),
    ]


async def test_announce_when_idle(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    await _start(hass, aioclient_mock, config_entry, device_state, renderer, NO_SOURCE)

    await _announce_and_finish(hass, renderer)

    assert _posts(aioclient_mock) == [KEEP_VOLUME, KEEP_VOLUME]


async def test_announce_does_not_resume_airplay(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    airplay = {**OPTICAL, "source": {"type": "airplay2", "sourceId": "src-airplay"}}
    await _start(hass, aioclient_mock, config_entry, device_state, renderer, airplay)

    await _announce_and_finish(hass, renderer)

    assert _posts(aioclient_mock) == [KEEP_VOLUME, KEEP_VOLUME]


async def test_announce_does_not_resume_paused_optical(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    paused = {**OPTICAL, "playingState": "paused"}
    await _start(hass, aioclient_mock, config_entry, device_state, renderer, paused)

    await _announce_and_finish(hass, renderer)

    assert _posts(aioclient_mock) == [KEEP_VOLUME, KEEP_VOLUME]


async def test_announcements_wait_for_each_other(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    await _start(hass, aioclient_mock, config_entry, device_state, renderer, OPTICAL)

    first = hass.async_create_task(_announce(hass, "http://example.invalid/1.mp3"))
    await _until(lambda: len(renderer.plays) == 1)
    second = hass.async_create_task(_announce(hass, "http://example.invalid/2.mp3"))
    await _settle()
    assert [play[0] for play in renderer.plays] == ["http://example.invalid/1.mp3"]

    renderer.finish()
    await first
    await _until(lambda: len(renderer.plays) == 2)
    assert renderer.plays[1][0] == "http://example.invalid/2.mp3"
    # Nothing is put back while another announcement is waiting.
    assert _posts(aioclient_mock) == [KEEP_VOLUME, KEEP_VOLUME]

    renderer.finish()
    await second
    assert _posts(aioclient_mock) == [KEEP_VOLUME, KEEP_VOLUME, (PLAY_OPTICAL, {})]


async def test_failed_announce_in_a_burst_restores_once(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    speaker = await _start(
        hass, aioclient_mock, config_entry, device_state, renderer, OPTICAL
    )
    model_play = renderer.async_play

    async def play(url: str, title: str, mime_type: str | None) -> None:
        if url.endswith("2.mp3"):
            raise RendererNotFound("gone")
        await model_play(url, title, mime_type)

    renderer.async_play = play
    first = hass.async_create_task(_announce(hass, "http://example.invalid/1.mp3"))
    await _until(lambda: len(renderer.plays) == 1)
    second = hass.async_create_task(_announce(hass, "http://example.invalid/2.mp3"))
    third = hass.async_create_task(_announce(hass, "http://example.invalid/3.mp3"))
    await _settle()

    renderer.finish()
    await first
    with pytest.raises(HomeAssistantError):
        await second
    await _until(lambda: len(renderer.plays) == 2)
    assert _posts(aioclient_mock) == [KEEP_VOLUME, KEEP_VOLUME]
    renderer.finish()
    await third

    assert [play[0] for play in renderer.plays] == [
        "http://example.invalid/1.mp3",
        "http://example.invalid/3.mp3",
    ]
    assert _posts(aioclient_mock) == [KEEP_VOLUME, KEEP_VOLUME, (PLAY_OPTICAL, {})]
    assert speaker.playback == OPTICAL


async def test_failed_announce_restores(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    await _start(
        hass,
        aioclient_mock,
        config_entry,
        device_state,
        renderer,
        {**SPOTIFY, "muteState": "muted"},
    )
    renderer.play_error = RendererNotFound("none")

    with pytest.raises(HomeAssistantError) as err:
        await _announce(hass)

    assert err.value.translation_key == "renderer_not_found"
    # Never unmuted, so not muted again.
    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 42})]


async def test_restore_carries_on_after_a_failed_step(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    speaker = await _start(
        hass,
        aioclient_mock,
        config_entry,
        device_state,
        renderer,
        {**OPTICAL, "muteState": "muted"},
    )
    speaker.failing_posts = {PLAY_OPTICAL}

    with pytest.raises(HomeAssistantError) as err:
        await _announce_and_finish(hass, renderer)

    assert err.value.translation_key == "command_failed"
    assert _posts(aioclient_mock) == [
        (API_UNMUTE, {}),
        KEEP_VOLUME,
        (PLAY_OPTICAL, {}),
        (API_MUTE, {}),
    ]


async def test_restore_error_keeps_the_announcement_error(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    speaker = await _start(
        hass,
        aioclient_mock,
        config_entry,
        device_state,
        renderer,
        {**OPTICAL, "muteState": "muted"},
    )
    speaker.failing_posts = {API_MUTE}
    renderer.wait_error = RendererNotFound("gone")

    with pytest.raises(HomeAssistantError) as err:
        await _announce(hass)

    assert err.value.translation_key == "renderer_not_found"
    assert _posts(aioclient_mock) == [
        (API_UNMUTE, {}),
        KEEP_VOLUME,
        (PLAY_OPTICAL, {}),
        (API_MUTE, {}),
    ]


async def test_unreachable_while_waiting_for_upnp(
    hass: HomeAssistant, aioclient_mock, device_state, renderer
) -> None:
    speaker = await _start(
        hass, aioclient_mock, _entry(60), device_state, renderer, SPOTIFY
    )
    speaker.unreachable = True

    task = hass.async_create_task(_announce(hass))
    await _until(lambda: len(renderer.plays) == 1)
    await _settle()
    # Still waiting for the clip to finish.
    assert not task.done()
    renderer.finish()
    await task

    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 42})]


async def test_announce_timeout_stops_renderer(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    await _start(hass, aioclient_mock, config_entry, device_state, renderer, OPTICAL)
    renderer.wait_error = TimeoutError()

    await _announce(hass)

    assert renderer.stops == 1
    assert _posts(aioclient_mock) == [KEEP_VOLUME, (PLAY_OPTICAL, {})]


async def test_cancelled_announce_stops_and_restores(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    await _start(hass, aioclient_mock, config_entry, device_state, renderer, OPTICAL)

    task = hass.async_create_task(_announce(hass))
    await _until(lambda: len(renderer.plays) == 1)
    await _settle()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert renderer.stops == 1
    assert _posts(aioclient_mock) == [KEEP_VOLUME, (PLAY_OPTICAL, {})]


async def test_cancelled_stop_failure_still_restores(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    await _start(hass, aioclient_mock, config_entry, device_state, renderer, OPTICAL)

    async def stop() -> None:
        raise RendererNotFound("gone")

    renderer.async_stop = stop
    task = hass.async_create_task(_announce(hass))
    await _until(lambda: len(renderer.plays) == 1)
    await _settle()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert _posts(aioclient_mock) == [KEEP_VOLUME, (PLAY_OPTICAL, {})]


async def test_announce_cancelled_while_waiting_restores(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    await _start(hass, aioclient_mock, config_entry, device_state, renderer, OPTICAL)

    first = hass.async_create_task(_announce(hass, "http://example.invalid/1.mp3"))
    await _until(lambda: len(renderer.plays) == 1)
    second = hass.async_create_task(_announce(hass, "http://example.invalid/2.mp3"))
    await _settle()
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second

    renderer.finish()
    await first
    assert len(renderer.plays) == 1
    assert renderer.stops == 0
    assert _posts(aioclient_mock) == [KEEP_VOLUME, (PLAY_OPTICAL, {})]


async def test_failed_unmute_stops_the_announcement(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    speaker = await _start(
        hass,
        aioclient_mock,
        config_entry,
        device_state,
        renderer,
        {**OPTICAL, "muteState": "muted"},
    )
    speaker.failing_posts = {API_UNMUTE}

    with pytest.raises(HomeAssistantError) as err:
        await _announce(hass)

    assert err.value.translation_key == "command_failed"
    # Not left playing muted; never unmuted, so not muted again.
    assert renderer.stops == 1
    assert _posts(aioclient_mock) == [(API_UNMUTE, {}), (PLAY_OPTICAL, {})]


async def test_cancelled_while_starting_stops(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    await _start(hass, aioclient_mock, config_entry, device_state, renderer, OPTICAL)
    starting = asyncio.Event()

    async def play(url: str, title: str, mime_type: str | None) -> None:
        starting.set()
        await asyncio.Event().wait()

    renderer.async_play = play
    task = hass.async_create_task(_announce(hass))
    await _until(starting.is_set)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert renderer.stops == 1
    assert _posts(aioclient_mock) == [(PLAY_OPTICAL, {})]


async def test_failed_resume_does_not_wait_for_the_source(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    speaker = await _start(
        hass, aioclient_mock, config_entry, device_state, renderer, OPTICAL
    )
    speaker.failing_posts = {PLAY_OPTICAL}

    with pytest.raises(HomeAssistantError):
        await _announce_and_finish(hass, renderer)

    calls = [(method, str(url)) for method, url, _, _ in aioclient_mock.mock_calls]
    after_resume = calls[calls.index(("POST", f"{BASE}{PLAY_OPTICAL}")) + 1 :]
    # Only the read that stores the current source, no wait for Optical.
    assert after_resume == [("GET", f"{BASE}{API_CURRENT_SOURCE}")]


async def test_unload_stops_the_announcement(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    await _start(hass, aioclient_mock, config_entry, device_state, renderer, OPTICAL)

    task = hass.async_create_task(_announce(hass))
    await _until(lambda: len(renderer.plays) == 1)
    await _until(lambda: len(_posts(aioclient_mock)) == 1)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await task

    assert config_entry.state is ConfigEntryState.NOT_LOADED
    assert renderer.stops == 1
    assert _posts(aioclient_mock) == [KEEP_VOLUME, (PLAY_OPTICAL, {})]
