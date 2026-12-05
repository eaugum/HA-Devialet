"""play_media and browse_media over UPnP."""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from custom_components.devialet.renderer import RendererNotFound
from homeassistant.components import media_source
from homeassistant.components.media_player import MediaPlayerEntityFeature as F
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .test_init import PLAYER, _setup


async def _play(hass: HomeAssistant, media_id: str, **data) -> None:
    await hass.services.async_call(
        "media_player",
        "play_media",
        {
            "entity_id": PLAYER,
            "media_content_type": "music",
            "media_content_id": media_id,
            **data,
        },
        blocking=True,
    )


async def test_play_url(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    await _play(hass, "http://example.invalid/a.mp3")
    assert renderer.plays == [("http://example.invalid/a.mp3", "Home Assistant", None)]


async def test_play_uses_extra_title(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    await _play(hass, "http://example.invalid/a.mp3", extra={"title": "Doorbell"})
    assert renderer.plays[0][1] == "Doorbell"


async def test_play_media_source(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    resolved = media_source.PlayMedia("/media/local/a.mp3", "audio/mpeg")
    with (
        patch.object(media_source, "is_media_source_id", return_value=True),
        patch.object(
            media_source, "async_resolve_media", AsyncMock(return_value=resolved)
        ),
        patch(
            "custom_components.devialet.media_player.async_process_play_media_url",
            side_effect=lambda _hass, url: f"http://ha.invalid:8123{url}",
        ),
    ):
        await _play(hass, "media-source://media_source/local/a.mp3")
    assert renderer.plays == [
        ("http://ha.invalid:8123/media/local/a.mp3", "Home Assistant", "audio/mpeg")
    ]


async def test_features_include_play_media(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    features = F(hass.states.get(PLAYER).attributes["supported_features"])
    assert features & F.PLAY_MEDIA
    assert features & F.BROWSE_MEDIA


async def test_browse_media_is_audio_only(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    entity = hass.data["media_player"].get_entity(PLAYER)
    with patch.object(media_source, "async_browse_media", AsyncMock()) as browse:
        await entity.async_browse_media(None, "media-source://media_source")
    browse.assert_awaited_once()
    assert browse.await_args.args[1] == "media-source://media_source"
    keep = browse.await_args.kwargs["content_filter"]

    class Item:
        def __init__(self, content_type: str) -> None:
            self.media_content_type = content_type

    assert keep(Item("audio/mpeg"))
    assert not keep(Item("video/mp4"))


async def test_renderer_not_found_is_translated(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, renderer
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    renderer.play_error = RendererNotFound("none")
    with pytest.raises(HomeAssistantError) as err:
        await _play(hass, "http://example.invalid/a.mp3")
    assert err.value.translation_key == "renderer_not_found"
