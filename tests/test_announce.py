"""Announcements: play a URL over UPnP, then put back what was playing."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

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
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .conftest import BASE, DEVICE_INFO, HOST, FakeRenderer, mock_device
from .test_init import PLAYER, _posts, _setup
from .test_volume_cap import _set_cap

OPTICAL = {
    "playingState": "playing",
    "muteState": "unmuted",
    "source": {"type": "optical", "sourceId": "src-optical"},
}
UPNP = {
    "playingState": "playing",
    "muteState": "unmuted",
    "source": {"type": "upnp", "sourceId": "src-upnp"},
}
NO_SOURCE = {"error": {"code": "NoCurrentSource"}}
PLAY_OPTICAL = API_PLAY_SOURCE.format(source_id="src-optical")
URL = "http://example.invalid/tts.mp3"


def _entry(announce_volume: int) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Living Room",
        unique_id=DEVICE_INFO["deviceId"],
        data={"host": HOST},
        options={"announce_volume": announce_volume},
    )


def _serve(
    aioclient_mock: AiohttpClientMocker, state: dict[str, Any], **changes: Any
) -> None:
    """Serve state, with changes, and accept every command."""
    mock_device(aioclient_mock, {**state, **changes})
    _accept_commands(aioclient_mock)


def _accept_commands(aioclient_mock: AiohttpClientMocker) -> None:
    for endpoint in (API_VOLUME, API_MUTE, API_UNMUTE, PLAY_OPTICAL):
        aioclient_mock.post(f"{BASE}{endpoint}", json={})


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


async def _announce_and_finish(hass: HomeAssistant, renderer: FakeRenderer) -> None:
    task = hass.async_create_task(_announce(hass))
    await _until(lambda: len(renderer.plays) == 1)
    renderer.finish()
    await task


@pytest.fixture
def fast_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """Don't wait between polls for the upnp source."""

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
    device_state[API_CURRENT_SOURCE] = OPTICAL
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _serve(aioclient_mock, device_state, **{API_CURRENT_SOURCE: UPNP})

    task = hass.async_create_task(_announce(hass))
    await _until(lambda: len(renderer.plays) == 1)
    assert renderer.plays == [(URL, "Home Assistant", None)]
    assert _posts(aioclient_mock) == []
    renderer.finish()
    await task

    # The speaker brings back Optical's own volume, so none is sent.
    assert _posts(aioclient_mock) == [(PLAY_OPTICAL, {})]
    assert hass.states.get(PLAYER).attributes["volume_level"] == 0.42


async def test_announce_volume_option(
    hass: HomeAssistant, aioclient_mock, device_state, renderer
) -> None:
    device_state[API_CURRENT_SOURCE] = OPTICAL
    await _setup(hass, aioclient_mock, _entry(60), device_state)
    _serve(aioclient_mock, device_state)
    await _set_cap(hass, 50)
    _serve(aioclient_mock, device_state, **{API_CURRENT_SOURCE: UPNP})

    await _announce_and_finish(hass, renderer)

    # Set to the cap once on upnp; not set back, as Optical has its own.
    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 50}), (PLAY_OPTICAL, {})]


async def test_announce_volume_waits_for_upnp(
    hass: HomeAssistant, aioclient_mock, device_state, renderer, fast_poll
) -> None:
    device_state[API_CURRENT_SOURCE] = OPTICAL
    await _setup(hass, aioclient_mock, _entry(60), device_state)
    # Still Optical, then no source, then upnp.
    answers = iter([OPTICAL, NO_SOURCE, UPNP])

    async def current_source(method, url, data) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(method, url, json=next(answers))

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE}{API_CURRENT_SOURCE}", side_effect=current_source)
    for endpoint, body in device_state.items():
        aioclient_mock.get(f"{BASE}{endpoint}", json=body)
    _accept_commands(aioclient_mock)

    await _announce_and_finish(hass, renderer)

    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 60}), (PLAY_OPTICAL, {})]


async def test_announce_volume_skipped_without_upnp(
    hass: HomeAssistant, aioclient_mock, device_state, renderer, fast_poll
) -> None:
    await _setup(hass, aioclient_mock, _entry(60), device_state)
    _serve(aioclient_mock, device_state)

    await _announce_and_finish(hass, renderer)

    # Never switched, so the volume is only set back.
    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 42})]


async def test_announce_volume_restored_when_nothing_resumed(
    hass: HomeAssistant, aioclient_mock, device_state, renderer
) -> None:
    device_state[API_CURRENT_SOURCE] = NO_SOURCE
    await _setup(hass, aioclient_mock, _entry(60), device_state)
    _serve(aioclient_mock, device_state, **{API_CURRENT_SOURCE: UPNP})

    await _announce_and_finish(hass, renderer)

    assert _posts(aioclient_mock) == [
        (API_VOLUME, {"volume": 60}),
        (API_VOLUME, {"volume": 42}),
    ]


async def test_announce_unmutes_and_mutes_again(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    device_state[API_CURRENT_SOURCE] = {**OPTICAL, "muteState": "muted"}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _serve(aioclient_mock, device_state, **{API_CURRENT_SOURCE: UPNP})

    task = hass.async_create_task(_announce(hass))
    await _until(lambda: len(renderer.plays) == 1)
    assert _posts(aioclient_mock) == [(API_UNMUTE, {})]
    renderer.finish()
    await task

    assert _posts(aioclient_mock) == [
        (API_UNMUTE, {}),
        (API_MUTE, {}),
        (PLAY_OPTICAL, {}),
    ]


async def test_announce_when_idle(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    device_state[API_CURRENT_SOURCE] = NO_SOURCE
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _serve(aioclient_mock, device_state, **{API_CURRENT_SOURCE: UPNP})

    await _announce_and_finish(hass, renderer)

    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 42})]


async def test_announce_does_not_resume_airplay(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    device_state[API_CURRENT_SOURCE] = {
        **OPTICAL,
        "source": {"type": "airplay2", "sourceId": "src-airplay"},
    }
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _serve(aioclient_mock, device_state, **{API_CURRENT_SOURCE: UPNP})

    await _announce_and_finish(hass, renderer)

    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 42})]


async def test_announce_does_not_resume_paused_optical(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    device_state[API_CURRENT_SOURCE] = {**OPTICAL, "playingState": "paused"}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _serve(aioclient_mock, device_state, **{API_CURRENT_SOURCE: UPNP})

    await _announce_and_finish(hass, renderer)

    assert _posts(aioclient_mock) == [(API_VOLUME, {"volume": 42})]


async def test_announcements_wait_for_each_other(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    device_state[API_CURRENT_SOURCE] = OPTICAL
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _serve(aioclient_mock, device_state, **{API_CURRENT_SOURCE: UPNP})

    first = hass.async_create_task(_announce(hass, "http://example.invalid/1.mp3"))
    await _until(lambda: len(renderer.plays) == 1)
    second = hass.async_create_task(_announce(hass, "http://example.invalid/2.mp3"))
    for _ in range(50):
        await asyncio.sleep(0)
    assert [play[0] for play in renderer.plays] == ["http://example.invalid/1.mp3"]

    renderer.finish()
    await first
    await _until(lambda: len(renderer.plays) == 2)
    assert renderer.plays[1][0] == "http://example.invalid/2.mp3"
    # Nothing is put back while another announcement is waiting.
    assert _posts(aioclient_mock) == []

    renderer.finish()
    await second
    assert _posts(aioclient_mock) == [(PLAY_OPTICAL, {})]


async def test_failed_announce_in_a_burst_restores_once(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    device_state[API_CURRENT_SOURCE] = OPTICAL
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _serve(aioclient_mock, device_state, **{API_CURRENT_SOURCE: UPNP})

    async def play(url: str, title: str, mime_type: str | None) -> None:
        if url.endswith("2.mp3"):
            raise RendererNotFound("gone")
        await FakeRenderer.async_play(renderer, url, title, mime_type)

    renderer.async_play = play
    first = hass.async_create_task(_announce(hass, "http://example.invalid/1.mp3"))
    await _until(lambda: len(renderer.plays) == 1)
    second = hass.async_create_task(_announce(hass, "http://example.invalid/2.mp3"))
    third = hass.async_create_task(_announce(hass, "http://example.invalid/3.mp3"))
    for _ in range(50):
        await asyncio.sleep(0)

    renderer.finish()
    await first
    with pytest.raises(HomeAssistantError):
        await second
    await _until(lambda: len(renderer.plays) == 2)
    assert _posts(aioclient_mock) == []
    renderer.finish()
    await third

    assert [play[0] for play in renderer.plays] == [
        "http://example.invalid/1.mp3",
        "http://example.invalid/3.mp3",
    ]
    assert _posts(aioclient_mock) == [(PLAY_OPTICAL, {})]


async def test_failed_announce_restores(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    device_state[API_CURRENT_SOURCE] = {
        "playingState": "playing",
        "muteState": "muted",
        "source": {"type": "spotifyconnect", "sourceId": "src-spotify"},
    }
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _serve(aioclient_mock, device_state)
    renderer.play_error = RendererNotFound("none")

    with pytest.raises(HomeAssistantError) as err:
        await _announce(hass)

    assert err.value.translation_key == "renderer_not_found"
    assert _posts(aioclient_mock) == [
        (API_UNMUTE, {}),
        (API_MUTE, {}),
        (API_VOLUME, {"volume": 42}),
    ]


async def test_announce_timeout_stops_renderer(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    device_state[API_CURRENT_SOURCE] = OPTICAL
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _serve(aioclient_mock, device_state, **{API_CURRENT_SOURCE: UPNP})
    renderer.wait_error = TimeoutError()

    await _announce(hass)

    assert renderer.stops == 1
    assert _posts(aioclient_mock) == [(PLAY_OPTICAL, {})]


async def test_announce_cancelled_while_waiting_restores(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    device_state[API_CURRENT_SOURCE] = OPTICAL
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _serve(aioclient_mock, device_state, **{API_CURRENT_SOURCE: UPNP})

    first = hass.async_create_task(_announce(hass, "http://example.invalid/1.mp3"))
    await _until(lambda: len(renderer.plays) == 1)
    second = hass.async_create_task(_announce(hass, "http://example.invalid/2.mp3"))
    for _ in range(50):
        await asyncio.sleep(0)
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second

    renderer.finish()
    await first
    assert len(renderer.plays) == 1
    assert _posts(aioclient_mock) == [(PLAY_OPTICAL, {})]

