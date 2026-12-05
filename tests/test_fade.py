"""The fade_volume action."""
from __future__ import annotations

import asyncio
from collections.abc import Iterator

import aiohttp
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.devialet.const import API_VOLUME, DOMAIN
from custom_components.devialet.volume import UNCONFIRMED_TTL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .conftest import BASE, FakePush
from .test_init import PLAYER, _posts, _setup
from .test_push import _settle
from .test_volume_cap import _accept_posts, _set_cap

REAL_SLEEP = asyncio.sleep


class FakeSleep:
    """Stands in for the fade's sleep: records each wait and returns at once.

    After `hold_after` sleeps, it waits until `resume` is set, so a test can
    act while the fade is still running.
    """

    def __init__(self) -> None:
        self.waits: list[float] = []
        self.hold_after: int | None = None
        self.held = asyncio.Event()
        self.resume = asyncio.Event()

    async def __call__(self, delay: float) -> None:
        self.waits.append(delay)
        await REAL_SLEEP(0)
        if self.hold_after is not None and len(self.waits) > self.hold_after:
            self.held.set()
            await self.resume.wait()


@pytest.fixture
def sleep(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSleep]:
    """Replace the sleep between fade steps, so tests don't wait."""
    fake = FakeSleep()
    monkeypatch.setattr("custom_components.devialet.volume.sleep", fake)
    return fake


async def _fade(hass: HomeAssistant, level: float, duration: float) -> None:
    await hass.services.async_call(
        DOMAIN,
        "fade_volume",
        {"entity_id": PLAYER, "volume_level": level, "duration": duration},
        blocking=True,
    )


def _volumes(aioclient_mock: AiohttpClientMocker) -> list[int]:
    return [data["volume"] for endpoint, data in _posts(aioclient_mock) if endpoint == API_VOLUME]


async def _start_held_fade(
    hass: HomeAssistant, sleep: FakeSleep, level: float, duration: float, steps: int
) -> asyncio.Task:
    """Start a fade that holds after `steps` steps, and wait until it does."""
    sleep.hold_after = steps
    task = hass.async_create_task(_fade(hass, level, duration))
    async with asyncio.timeout(1):
        await sleep.held.wait()
    return task


async def test_fade_steps_down_to_target(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _fade(hass, 0.32, 10)
    assert _volumes(aioclient_mock) == list(range(41, 31, -1))
    assert sleep.waits == [1.0] * 10


async def test_fade_is_limited_to_four_steps_per_second(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _fade(hass, 0, 1)
    # 4 steps from 42: round(42 - 42 * i / 4) for i in 1..4.
    assert _volumes(aioclient_mock) == [32, 21, 10, 0]
    assert sleep.waits == [0.25] * 4


async def test_fade_target_is_clamped_to_cap(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _set_cap(hass, 50)
    aioclient_mock.mock_calls.clear()
    await _fade(hass, 1.0, 10)
    volumes = _volumes(aioclient_mock)
    assert volumes == list(range(43, 51))
    assert volumes[-1] == 50


async def test_zero_duration_sets_at_once(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _fade(hass, 0.1, 0)
    assert _volumes(aioclient_mock) == [10]


async def test_volume_set_stops_fade(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    fade = await _start_held_fade(hass, sleep, 0.32, 10, steps=2)
    assert _volumes(aioclient_mock) == [41, 40]

    # Runs while the fade action is still waiting: the actions don't block
    # each other.
    async with asyncio.timeout(1):
        await hass.services.async_call(
            "media_player", "volume_set",
            {"entity_id": PLAYER, "volume_level": 0.6}, blocking=True,
        )
        await fade
    assert fade.exception() is None
    sleep.resume.set()
    await hass.async_block_till_done()
    assert _volumes(aioclient_mock) == [41, 40, 60]
    assert config_entry.runtime_data.volume._fade_task is None  # noqa: SLF001


async def test_new_fade_stops_running_fade(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    first = await _start_held_fade(hass, sleep, 0.32, 10, steps=1)
    assert _volumes(aioclient_mock) == [41]

    sleep.hold_after = None
    async with asyncio.timeout(1):
        await _fade(hass, 0.45, 1)
        await first
    assert first.exception() is None
    sleep.resume.set()
    await hass.async_block_till_done()
    # The second fade starts from the level the first one sent last (41), not
    # from the last reported volume (42).
    assert _volumes(aioclient_mock) == [41, 42, 43, 44, 45]


async def test_late_report_of_volume_set_does_not_stop_fade(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    # The speaker hasn't reported 10 yet when the fade starts.
    await hass.services.async_call(
        "media_player", "volume_set",
        {"entity_id": PLAYER, "volume_level": 0.1}, blocking=True,
    )
    fade = await _start_held_fade(hass, sleep, 0.14, 4, steps=1)
    push.send(API_VOLUME, {"volume": 10})
    await _settle()
    assert not fade.done()
    sleep.resume.set()
    async with asyncio.timeout(1):
        await fade
    # It fades from 10, not from the older reported 42.
    assert _volumes(aioclient_mock) == [10, 11, 12, 13, 14]


async def test_cancelled_action_cancels_fade(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    fade = await _start_held_fade(hass, sleep, 0.32, 10, steps=1)
    fade.cancel()
    with pytest.raises(asyncio.CancelledError):
        await fade
    assert config_entry.runtime_data.volume._fade_task is None  # noqa: SLF001
    sleep.resume.set()
    await hass.async_block_till_done()
    assert _volumes(aioclient_mock) == [41]


async def test_reported_volume_not_from_fade_stops_it(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    fade = await _start_held_fade(hass, sleep, 0.32, 10, steps=3)

    # Reports of the fade's own levels, even a late one, don't stop it.
    push.send(API_VOLUME, {"volume": 40})
    push.send(API_VOLUME, {"volume": 41})
    push.send(API_VOLUME, {"volume": 42})
    await _settle()
    assert not fade.done()

    push.send(API_VOLUME, {"volume": 77})
    await _settle()
    async with asyncio.timeout(1):
        await fade
    assert fade.exception() is None
    sleep.resume.set()
    await hass.async_block_till_done()
    assert _volumes(aioclient_mock) == [41, 40, 39]


async def test_fade_runs_to_the_end_with_its_own_reports(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    fade = await _start_held_fade(hass, sleep, 0.38, 4, steps=2)
    push.send(API_VOLUME, {"volume": 40})
    await _settle()
    sleep.resume.set()
    async with asyncio.timeout(1):
        await fade
    assert _volumes(aioclient_mock) == [41, 40, 39, 38]


async def test_unreachable_mid_fade(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    count = 0

    async def answer(method, url, data):
        nonlocal count
        count += 1
        if count == 3:
            raise aiohttp.ClientConnectionError("unreachable")
        return AiohttpClientMockResponse(method, url, json={})

    aioclient_mock.post(f"{BASE}{API_VOLUME}", side_effect=answer)
    with pytest.raises(HomeAssistantError) as exc:
        await _fade(hass, 0.32, 10)
    assert exc.value.translation_key == "command_failed"
    assert _volumes(aioclient_mock) == [41, 40, 39]
    assert config_entry.runtime_data.volume._fade_task is None  # noqa: SLF001


async def test_unknown_volume_raises(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep
) -> None:
    device_state[API_VOLUME] = {"error": {"code": "NoVolume"}}
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    with pytest.raises(ServiceValidationError) as exc:
        await _fade(hass, 0.5, 5)
    assert exc.value.translation_key == "volume_unknown"
    assert _volumes(aioclient_mock) == []


async def test_unload_stops_fade(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep
) -> None:
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    fade = await _start_held_fade(hass, sleep, 0.32, 10, steps=1)
    async with asyncio.timeout(1):
        assert await hass.config_entries.async_unload(config_entry.entry_id)
        await fade
    assert fade.exception() is None
    assert _volumes(aioclient_mock) == [41]


async def _volume_set(hass: HomeAssistant, level: float) -> None:
    await hass.services.async_call(
        "media_player", "volume_set",
        {"entity_id": PLAYER, "volume_level": level}, blocking=True,
    )


async def test_old_sent_level_is_not_used_as_start(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep,
    push: FakePush, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 1000.0
    monkeypatch.setattr("custom_components.devialet.volume.monotonic", lambda: now)
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _volume_set(hass, 0.1)
    # The speaker never reports 10: the app moves it to 55 first.
    push.send(API_VOLUME, {"volume": 55})
    await _settle()
    now += UNCONFIRMED_TTL + 1
    await _fade(hass, 0.57, 2)
    assert _volumes(aioclient_mock) == [10, 56, 57]


async def test_fade_after_volume_step_starts_from_report(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    await _volume_set(hass, 0.1)
    await hass.services.async_call(
        "media_player", "volume_up", {"entity_id": PLAYER}, blocking=True
    )
    await _fade(hass, 0.45, 1)
    assert _volumes(aioclient_mock) == [10, 43, 44, 45]


async def test_cancelled_step_is_not_recorded(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    in_flight = asyncio.Event()
    answer_first = asyncio.Event()

    async def answer(method, url, data):
        if data["volume"] == 41:
            in_flight.set()
            await answer_first.wait()
        return AiohttpClientMockResponse(method, url, json={})

    aioclient_mock.post(f"{BASE}{API_VOLUME}", side_effect=answer)
    fade = hass.async_create_task(_fade(hass, 0.32, 10))
    async with asyncio.timeout(1):
        await in_flight.wait()
    fade.cancel()
    with pytest.raises(asyncio.CancelledError):
        await fade

    # The next fade starts from the reported 42, not from 41.
    await _fade(hass, 0.45, 1)
    assert _volumes(aioclient_mock) == [41, 43, 44, 45]


async def test_cancelled_step_keeps_newer_volume_set(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    in_flight = asyncio.Event()

    async def answer(method, url, data):
        if data["volume"] == 41:
            # Never answered: the fade's step is still in flight when it's
            # stopped.
            in_flight.set()
            await asyncio.Event().wait()
        return AiohttpClientMockResponse(method, url, json={})

    aioclient_mock.post(f"{BASE}{API_VOLUME}", side_effect=answer)
    first = hass.async_create_task(_fade(hass, 0.32, 10))
    async with asyncio.timeout(1):
        await in_flight.wait()
        await _volume_set(hass, 0.6)
        await first
    await hass.async_block_till_done()

    # The next fade starts from 60, and the report of 60 doesn't stop it.
    sleep.waits.clear()
    fade = await _start_held_fade(hass, sleep, 0.63, 1, steps=1)
    push.send(API_VOLUME, {"volume": 60})
    await _settle()
    assert not fade.done()
    sleep.resume.set()
    async with asyncio.timeout(1):
        await fade
    assert _volumes(aioclient_mock) == [41, 60, 61, 62, 63]


async def test_volume_up_stops_fade(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    fade = await _start_held_fade(hass, sleep, 0.32, 10, steps=2)
    async with asyncio.timeout(1):
        await hass.services.async_call(
            "media_player", "volume_up", {"entity_id": PLAYER}, blocking=True
        )
        await fade
    assert fade.exception() is None
    sleep.resume.set()
    await hass.async_block_till_done()
    assert config_entry.runtime_data.volume._fade_task is None  # noqa: SLF001

    # The fade's last level (40) is forgotten: the next fade starts from the
    # reported 42.
    sleep.hold_after = None
    await _fade(hass, 0.45, 1)
    assert _volumes(aioclient_mock) == [41, 40, 43, 44, 45]


async def test_cap_below_volume_during_fade_stops_it(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    fade = await _start_held_fade(hass, sleep, 0.6, 18, steps=2)
    async with asyncio.timeout(1):
        await _set_cap(hass, 30)
        await fade
    assert fade.exception() is None
    sleep.resume.set()
    await hass.async_block_till_done()
    assert _volumes(aioclient_mock) == [43, 44, 30]
    assert config_entry.runtime_data.volume._fade_task is None  # noqa: SLF001


async def test_cap_above_volume_during_fade_caps_remaining_steps(
    hass: HomeAssistant, aioclient_mock, config_entry, device_state, sleep, push: FakePush
) -> None:
    push.available = True
    await _setup(hass, aioclient_mock, config_entry, device_state)
    _accept_posts(aioclient_mock)
    fade = await _start_held_fade(hass, sleep, 0.6, 18, steps=2)
    await _set_cap(hass, 50)
    assert not fade.done()
    sleep.resume.set()
    async with asyncio.timeout(1):
        await fade
    assert _volumes(aioclient_mock) == [*range(43, 51), *[50] * 10]
