"""The UPnP renderer client."""
from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
import re
from unittest.mock import patch

from aiohttp import ClientConnectionError
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.devialet.devialet_api import DevialetConnectionError
from custom_components.devialet.renderer import (
    MEDIA_RENDERER_STS,
    DevialetRenderer,
    RendererNotFound,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo
from homeassistant.setup import async_setup_component

from .conftest import HOST

FIXTURES = Path(__file__).parent / "fixtures" / "upnp"
SERIAL = "SN0001"
LOCATION = f"http://{HOST}:40611/8f812c5d.xml"
NEW_LOCATION = f"http://{HOST}:45051/8f812c5d.xml"
AVT_CONTROL = "/Control/DvltRygelRendererPlugin/RygelAVTransport"
# A GetTransportInfo answer: the port no longer answers.
GONE = "GONE"
MEDIA_URL = "http://192.168.1.10:8123/api/tts_proxy/abc.mp3"

SOAP_RESPONSE = (
    '<?xml version="1.0"?>'
    '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
    's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
    '<u:{action}Response xmlns:u="{service}">{args}</u:{action}Response>'
    "</s:Body></s:Envelope>"
)
SOAP_FAULT = (
    '<?xml version="1.0"?>'
    '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
    "<s:Fault><faultcode>s:Client</faultcode><faultstring>UPnPError</faultstring>"
    '<detail><UPnPError xmlns="urn:schemas-upnp-org:control-1-0">'
    "<errorCode>{code}</errorCode><errorDescription>{description}"
    "</errorDescription></UPnPError></detail></s:Fault></s:Body></s:Envelope>"
)


def exact(url: str) -> re.Pattern[str]:
    """Match url including its port, which the mocker ignores otherwise."""
    return re.compile(f"^{re.escape(url)}$")


class FakeRenderer:
    """Serves the speaker's UPnP description and answers its SOAP actions.

    `states` are the answers to GetTransportInfo, one per call; the last one
    repeats. GONE refuses the connection instead. `transport_actions`, when
    set, is what GetCurrentTransportActions answers. `actions` records every
    AVTransport action called. SetAVTransportURI with a URL starting with one
    of `unreachable` fails as the speaker does for a URL it can't fetch (716),
    and one starting with one of `redirects` as it does for a redirect (714).
    """

    def __init__(self, states: list[str] | None = None) -> None:
        self.states = list(states or ["NO_MEDIA_PRESENT"])
        self.actions: list[str] = []
        self.bodies: list[str] = []
        self.fault: str | None = None
        self.transport_actions: str | None = None
        self.unreachable: list[str] = []
        self.redirects: list[str] = []

    @property
    def uris(self) -> list[str]:
        """The URLs SetAVTransportURI was called with, in order."""
        return [
            body.split("<CurrentURI>", 1)[1].split("</CurrentURI>", 1)[0]
            for action, body in zip(self.actions, self.bodies, strict=True)
            if action == "SetAVTransportURI"
        ]

    def serve(self, aioclient_mock: AiohttpClientMocker, location: str) -> None:
        base = location.rsplit("/", 1)[0]
        aioclient_mock.get(exact(location), text=(FIXTURES / "description.xml").read_text())
        for name in ("AVTransport2", "RenderingControl2", "ConnectionManager"):
            aioclient_mock.get(
                exact(f"{base}/xml/{name}.xml"), text=(FIXTURES / f"{name}.xml").read_text()
            )
        for service in (
            "RygelAVTransport",
            "RygelRenderingControl",
            "RygelSinkConnectionManager",
        ):
            aioclient_mock.post(
                exact(f"{base}/Control/DvltRygelRendererPlugin/{service}"),
                side_effect=self._answer,
            )
        aioclient_mock.head(MEDIA_URL, headers={"Content-Type": "audio/mpeg"})

    async def _answer(self, method, url, data) -> AiohttpClientMockResponse:
        body = data.decode() if isinstance(data, bytes) else data
        action = body.split("<u:", 1)[1].split(" ", 1)[0]
        service = body.split('xmlns:u="', 1)[1].split('"', 1)[0]
        if url.path == AVT_CONTROL:
            self.actions.append(action)
            self.bodies.append(body)
        if action == "GetTransportInfo" and self.states[0] == GONE:
            if len(self.states) > 1:
                self.states.pop(0)
            return AiohttpClientMockResponse(
                method, url, exc=ClientConnectionError("refused")
            )
        if action == self.fault:
            return AiohttpClientMockResponse(
                method,
                url,
                status=500,
                text=SOAP_FAULT.format(code=701, description="Transition not available"),
            )
        for prefixes, code, description in (
            (self.unreachable, 716, "Resource not found"),
            (self.redirects, 714, "Illegal MIME-type"),
        ):
            if action == "SetAVTransportURI" and any(
                f"<CurrentURI>{prefix}" in body for prefix in prefixes
            ):
                return AiohttpClientMockResponse(
                    method,
                    url,
                    status=500,
                    text=SOAP_FAULT.format(code=code, description=description),
                )
        args = ""
        if action == "GetTransportInfo":
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            args = (
                f"<CurrentTransportState>{state}</CurrentTransportState>"
                "<CurrentTransportStatus>OK</CurrentTransportStatus>"
                "<CurrentSpeed>1</CurrentSpeed>"
            )
        elif action == "GetCurrentTransportActions" and self.transport_actions:
            args = f"<Actions>{self.transport_actions}</Actions>"
        return AiohttpClientMockResponse(
            method,
            url,
            text=SOAP_RESPONSE.format(action=action, service=service, args=args),
        )


# The Phantom answers SSDP searches as MediaRenderer:2 only.
RENDERER_2 = "urn:schemas-upnp-org:device:MediaRenderer:2"


def renderer_info(
    location: str, serial: str, st: str = RENDERER_2
) -> SsdpServiceInfo:
    """What HA's SSDP cache holds for a renderer."""
    return SsdpServiceInfo(
        ssdp_usn=f"uuid:{serial}::{st}",
        ssdp_st=st,
        ssdp_location=location,
        upnp={"serialNumber": serial, "friendlyName": "Phantom I"},
    )


class SsdpCache:
    """HA's SSDP cache, which keeps each entry under the ST it was found with.

    `entries` is what it holds. If `sequence` is set, the n-th lookup of the
    renderer (one call per ST) sees sequence[n] instead; the last one repeats.
    """

    def __init__(self) -> None:
        self.entries = [renderer_info(LOCATION, SERIAL)]
        self.sequence: list[list[SsdpServiceInfo]] | None = None
        self.searched: list[str] = []

    async def lookup(self, hass: HomeAssistant, st: str) -> list[SsdpServiceInfo]:
        entries = self.entries
        if self.sequence:
            index = len(self.searched) // len(MEDIA_RENDERER_STS)
            entries = self.sequence[min(index, len(self.sequence) - 1)]
        self.searched.append(st)
        return [info for info in entries if info.ssdp_st == st]

    @property
    def lookups(self) -> int:
        """How many times the renderer was looked up."""
        return len(self.searched) // len(MEDIA_RENDERER_STS)


@pytest.fixture
def discovered() -> Iterator[SsdpCache]:
    """HA's SSDP cache. Holds the speaker unless a test changes it."""
    cache = SsdpCache()
    with patch(
        "custom_components.devialet.renderer.ssdp.async_get_discovery_info_by_st",
        new=cache.lookup,
    ):
        yield cache


@pytest.fixture(autouse=True)
def no_poll_delay() -> Iterator[None]:
    """Poll the transport state without waiting."""
    with patch("custom_components.devialet.renderer.POLL_INTERVAL", 0):
        yield


@pytest.fixture(autouse=True)
def rediscover_waits() -> Iterator[list[float]]:
    """Look in the SSDP cache again without waiting; record the waits."""
    waits: list[float] = []

    async def no_wait(delay: float) -> None:
        waits.append(delay)

    with patch("custom_components.devialet.renderer.sleep", new=no_wait):
        yield waits


def make_renderer(hass: HomeAssistant) -> DevialetRenderer:
    return DevialetRenderer(hass, HOST, lambda: SERIAL)


async def test_found_by_host(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    other = "http://192.168.1.60:40000/other.xml"
    discovered.entries = [
        renderer_info(other, "OTHER"),
        renderer_info(LOCATION, "SOMETHING-ELSE"),
    ]
    fake = FakeRenderer()
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)
    assert renderer.location is None

    await renderer.async_stop()

    assert renderer.location == LOCATION
    assert fake.actions == ["Stop"]
    assert discovered.searched == list(MEDIA_RENDERER_STS)


async def test_found_by_serial_when_host_differs(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    elsewhere = "http://10.0.0.9:40611/8f812c5d.xml"
    discovered.entries = [
        renderer_info("http://192.168.1.60:40000/other.xml", "OTHER"),
        renderer_info(elsewhere, SERIAL),
    ]
    fake = FakeRenderer()
    fake.serve(aioclient_mock, elsewhere)
    renderer = make_renderer(hass)

    await renderer.async_stop()

    assert renderer.location == elsewhere
    assert fake.actions == ["Stop"]


async def test_not_found_raises(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    discovered.entries = []
    renderer = make_renderer(hass)

    with pytest.raises(RendererNotFound):
        await renderer.async_play(MEDIA_URL, "Announcement", "audio/mpeg")
    assert renderer.location is None


async def test_not_found_without_serial(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    discovered.entries = [renderer_info("http://10.0.0.9:40611/x.xml", SERIAL)]
    renderer = DevialetRenderer(hass, HOST, lambda: None)

    with pytest.raises(RendererNotFound):
        await renderer.async_stop()


async def test_play_sends_uri_then_play(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    fake = FakeRenderer(["NO_MEDIA_PRESENT"])
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    await renderer.async_play(MEDIA_URL, "Announcement", "audio/mpeg")

    sent = [action for action in fake.actions if not action.startswith("Get")]
    assert sent == ["SetAVTransportURI", "Play"]
    set_uri = fake.bodies[fake.actions.index("SetAVTransportURI")]
    assert f"<CurrentURI>{MEDIA_URL}</CurrentURI>" in set_uri
    assert "Announcement" in set_uri
    assert "audio/mpeg" in set_uri


async def test_play_sends_track_info(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    fake = FakeRenderer(["NO_MEDIA_PRESENT"])
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    await renderer.async_play(
        MEDIA_URL,
        "Fun",
        "audio/flac",
        {"artist": "Coldplay", "album": "A Head Full Of Dreams"},
    )

    set_uri = fake.bodies[fake.actions.index("SetAVTransportURI")]
    assert "object.item.audioItem.musicTrack" in set_uri
    assert "upnp:artist&gt;Coldplay" in set_uri
    assert "upnp:album&gt;A Head Full Of Dreams" in set_uri


async def test_play_stops_what_is_playing(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    fake = FakeRenderer(["PLAYING", "STOPPED"])
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    await renderer.async_play(MEDIA_URL, "Announcement", None)

    sent = [action for action in fake.actions if not action.startswith("Get")]
    assert sent == ["Stop", "SetAVTransportURI", "Play"]


async def test_wait_finished(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    fake = FakeRenderer(["TRANSITIONING", "PLAYING", "PLAYING", "STOPPED"])
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    await renderer.async_wait_finished(5)

    assert fake.actions.count("GetTransportInfo") == 4


async def test_wait_finished_times_out(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    fake = FakeRenderer(["PLAYING"])
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    with (
        patch("custom_components.devialet.renderer.POLL_INTERVAL", 0.01),
        pytest.raises(TimeoutError),
    ):
        await renderer.async_wait_finished(0.1)


async def test_location_changed_is_rediscovered(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    FakeRenderer().serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)
    await renderer.async_stop()
    assert renderer.location == LOCATION

    # The speaker left the upnp source: the old port is gone, a new one is up.
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        exact(f"http://{HOST}:40611{AVT_CONTROL}"), exc=ClientConnectionError("refused")
    )
    fake = FakeRenderer()
    fake.serve(aioclient_mock, NEW_LOCATION)
    discovered.entries = [renderer_info(NEW_LOCATION, SERIAL)]

    await renderer.async_stop()

    assert renderer.location == NEW_LOCATION
    assert fake.actions == ["Stop"]
    assert discovered.lookups == 2


async def test_wait_finished_after_moving(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    """A renderer that moved to a new port mid-clip has stopped playing it."""
    FakeRenderer(["PLAYING", GONE]).serve(aioclient_mock, LOCATION)
    moved = FakeRenderer(["NO_MEDIA_PRESENT"])
    moved.serve(aioclient_mock, NEW_LOCATION)
    discovered.sequence = [
        [renderer_info(LOCATION, SERIAL)],
        [renderer_info(NEW_LOCATION, SERIAL)],
    ]
    renderer = make_renderer(hass)

    await renderer.async_wait_finished(5)

    assert renderer.location == NEW_LOCATION
    assert moved.actions.count("GetTransportInfo") == 1


async def test_connection_error_twice_raises(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    aioclient_mock.get(LOCATION, exc=ClientConnectionError("refused"))
    aioclient_mock.get(NEW_LOCATION, exc=ClientConnectionError("refused"))
    discovered.sequence = [
        [renderer_info(LOCATION, SERIAL)],
        [renderer_info(NEW_LOCATION, SERIAL)],
    ]
    renderer = make_renderer(hass)

    with pytest.raises(DevialetConnectionError):
        await renderer.async_stop()
    assert discovered.lookups == 2
    assert renderer.location is None


async def test_moved_renderer_waits_for_the_ssdp_cache(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    discovered: SsdpCache,
    rediscover_waits: list[float],
) -> None:
    """The cache only changes once the speaker announces its new location."""
    aioclient_mock.get(exact(LOCATION), exc=ClientConnectionError("refused"))
    fake = FakeRenderer()
    fake.serve(aioclient_mock, NEW_LOCATION)
    old = [renderer_info(LOCATION, SERIAL)]
    discovered.sequence = [old, old, old, [renderer_info(NEW_LOCATION, SERIAL)]]
    renderer = make_renderer(hass)

    await renderer.async_stop()

    assert renderer.location == NEW_LOCATION
    assert fake.actions == ["Stop"]
    assert discovered.lookups == 4
    assert rediscover_waits == [0.5, 0.5]


async def test_moved_renderer_never_in_the_ssdp_cache_raises(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    discovered: SsdpCache,
    rediscover_waits: list[float],
) -> None:
    aioclient_mock.get(exact(LOCATION), exc=ClientConnectionError("refused"))
    renderer = make_renderer(hass)

    with pytest.raises(DevialetConnectionError):
        await renderer.async_stop()

    # Looked again every 0.5 s for 5 s, then tried the same location again.
    assert rediscover_waits == [0.5] * 10
    assert discovered.lookups == 12
    assert renderer.location is None


async def test_brief_network_drop_retries_the_same_location(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    discovered: SsdpCache,
    rediscover_waits: list[float],
) -> None:
    """A dropped connection to a renderer that didn't move doesn't end the wait.

    The requester retries a refused request twice itself, so it's refused 3 times.
    """
    fake = FakeRenderer(["PLAYING", GONE, GONE, GONE, "PLAYING", "STOPPED"])
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    await renderer.async_wait_finished(5)

    assert renderer.location == LOCATION
    assert rediscover_waits == [0.5] * 10
    # Played to the end at the same location.
    assert fake.states == ["STOPPED"]


async def test_renderer_briefly_missing_from_the_ssdp_cache(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    """While the speaker announces itself again, the cache may not have it."""
    aioclient_mock.get(exact(LOCATION), exc=ClientConnectionError("refused"))
    fake = FakeRenderer()
    fake.serve(aioclient_mock, NEW_LOCATION)
    discovered.sequence = [
        [renderer_info(LOCATION, SERIAL)],
        [],
        [],
        [renderer_info(NEW_LOCATION, SERIAL)],
    ]
    renderer = make_renderer(hass)

    await renderer.async_stop()

    assert renderer.location == NEW_LOCATION
    assert fake.actions == ["Stop"]


async def test_renderer_still_missing_from_the_ssdp_cache_raises(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    discovered: SsdpCache,
    rediscover_waits: list[float],
) -> None:
    aioclient_mock.get(exact(LOCATION), exc=ClientConnectionError("refused"))
    discovered.sequence = [[renderer_info(LOCATION, SERIAL)], []]
    renderer = make_renderer(hass)

    with pytest.raises(RendererNotFound):
        await renderer.async_stop()

    assert rediscover_waits == [0.5] * 10
    assert discovered.lookups == 12


async def test_upnp_error_raises(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    fake = FakeRenderer()
    fake.fault = "Stop"
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    with pytest.raises(DevialetConnectionError):
        await renderer.async_stop()
    # Not a connection problem, so the renderer is kept and not looked up again.
    assert renderer.location == LOCATION
    assert discovered.lookups == 1


async def test_found_under_media_renderer_2(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    """The Phantom answers SSDP only as MediaRenderer:2, never :1."""
    discovered.entries = [
        renderer_info(LOCATION, SERIAL, st="upnp:rootdevice"),
        renderer_info(LOCATION, SERIAL, st=RENDERER_2),
    ]
    fake = FakeRenderer()
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    await renderer.async_stop()

    assert renderer.location == LOCATION
    assert fake.actions == ["Stop"]


async def test_play_raises_when_play_not_allowed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    fake = FakeRenderer(["NO_MEDIA_PRESENT"])
    fake.transport_actions = "Stop"
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    with (
        patch("custom_components.devialet.renderer.CAN_PLAY_TIMEOUT", 0),
        pytest.raises(DevialetConnectionError),
    ):
        await renderer.async_play(MEDIA_URL, "Announcement", "audio/mpeg")
    assert "SetAVTransportURI" in fake.actions
    assert "Play" not in fake.actions


async def test_wait_finished_when_never_playing(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    """A clip shorter than a poll, or never played, doesn't wait out the timeout."""
    fake = FakeRenderer(["STOPPED"])
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    with (
        patch("custom_components.devialet.renderer.POLL_INTERVAL", 0.01),
        patch("custom_components.devialet.renderer.START_TIMEOUT", 0.05),
    ):
        await asyncio.wait_for(renderer.async_wait_finished(300), 2)

    assert fake.actions.count("GetTransportInfo") > 1


async def test_wait_finished_through_rebuffering(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    fake = FakeRenderer(["PLAYING", "TRANSITIONING", "PLAYING", "STOPPED"])
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    await renderer.async_wait_finished(5)

    assert fake.actions.count("GetTransportInfo") == 4


async def test_timeout_is_rediscovered(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    FakeRenderer().serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)
    await renderer.async_stop()

    # The old port no longer answers at all; the requester times out.
    aioclient_mock.clear_requests()
    aioclient_mock.post(exact(f"http://{HOST}:40611{AVT_CONTROL}"), exc=TimeoutError())
    fake = FakeRenderer()
    fake.serve(aioclient_mock, NEW_LOCATION)
    discovered.entries = [renderer_info(NEW_LOCATION, SERIAL)]

    await renderer.async_stop()

    assert renderer.location == NEW_LOCATION
    assert fake.actions == ["Stop"]
    assert discovered.lookups == 2


STATION = "https://radio.invalid/p3.mp3"
STATION_HTTP = "http://radio.invalid/p3.mp3"
HA_URL = "http://ha.invalid:8123"


@pytest.fixture
async def station(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A station that serves its stream over HTTPS and HTTP."""
    assert await async_setup_component(hass, "http", {})
    hass.config.internal_url = HA_URL
    for url in (STATION, STATION_HTTP):
        aioclient_mock.head(url, headers={"Content-Type": "audio/mpeg"})
    aioclient_mock.get(STATION, headers={"Content-Type": "audio/mpeg"})
    aioclient_mock.head(
        re.compile(f"^{re.escape(HA_URL)}/api/devialet/stream/"),
        headers={"Content-Type": "audio/mpeg"},
    )


async def test_https_refused_plays_over_http(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    discovered: SsdpCache,
    station: None,
) -> None:
    fake = FakeRenderer(["NO_MEDIA_PRESENT"])
    fake.unreachable = ["https://"]
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    await renderer.async_play(STATION, "P3", "audio/mpeg")

    assert fake.uris == [STATION, STATION_HTTP]
    assert fake.actions[-1] == "Play"


async def test_http_refused_too_plays_through_home_assistant(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    discovered: SsdpCache,
    station: None,
) -> None:
    fake = FakeRenderer(["NO_MEDIA_PRESENT"])
    fake.unreachable = ["https://", STATION_HTTP]
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    await renderer.async_play(STATION, "P3", "audio/mpeg")

    proxied = fake.uris[-1]
    assert fake.uris[:2] == [STATION, STATION_HTTP]
    assert proxied.startswith(f"{HA_URL}/api/devialet/stream/")
    assert "authSig=" in proxied
    assert fake.actions[-1] == "Play"


async def test_refused_everywhere_raises(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    discovered: SsdpCache,
    station: None,
) -> None:
    fake = FakeRenderer(["NO_MEDIA_PRESENT"])
    fake.unreachable = ["http"]
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    with pytest.raises(DevialetConnectionError, match="716"):
        await renderer.async_play(STATION, "P3", "audio/mpeg")
    assert len(fake.uris) == 3
    assert "Play" not in fake.actions


async def test_refused_http_url_has_no_alternative(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: SsdpCache
) -> None:
    fake = FakeRenderer(["NO_MEDIA_PRESENT"])
    fake.unreachable = [MEDIA_URL]
    fake.serve(aioclient_mock, LOCATION)
    aioclient_mock.get(MEDIA_URL, headers={"Content-Type": "audio/mpeg"})
    renderer = make_renderer(hass)

    with pytest.raises(DevialetConnectionError, match="716"):
        await renderer.async_play(MEDIA_URL, "Announcement", "audio/mpeg")
    assert fake.uris == [MEDIA_URL]


async def test_redirect_is_followed(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    discovered: SsdpCache,
    station: None,
) -> None:
    """The speaker takes a redirect itself for the stream and refuses it."""
    short = "https://short.invalid/p3"
    aioclient_mock.head(short, headers={"Content-Type": "audio/mpeg"})
    fake = FakeRenderer(["NO_MEDIA_PRESENT"])
    fake.unreachable = ["https://"]
    fake.redirects = ["http://short.invalid/"]
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    with patch(
        "custom_components.devialet.stream._async_follow_redirects",
        return_value=STATION,
    ):
        await renderer.async_play(short, "P3 Musikk", "audio/mpeg")

    assert fake.uris == [short, STATION_HTTP]
    assert fake.actions[-1] == "Play"


async def test_other_upnp_errors_have_no_alternative(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    discovered: SsdpCache,
    station: None,
) -> None:
    fake = FakeRenderer(["NO_MEDIA_PRESENT"])
    fake.fault = "SetAVTransportURI"
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    with pytest.raises(DevialetConnectionError, match="701"):
        await renderer.async_play(STATION, "P3", "audio/mpeg")
    assert fake.actions.count("SetAVTransportURI") == 1
