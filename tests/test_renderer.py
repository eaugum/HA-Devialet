"""The UPnP renderer client."""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import re
from unittest.mock import AsyncMock, patch

from aiohttp import ClientConnectionError
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.devialet.devialet_api import DevialetConnectionError
from custom_components.devialet.renderer import (
    MEDIA_RENDERER_ST,
    DevialetRenderer,
    RendererNotFound,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo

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
    "<errorCode>701</errorCode><errorDescription>Transition not available"
    "</errorDescription></UPnPError></detail></s:Fault></s:Body></s:Envelope>"
)


def exact(url: str) -> re.Pattern[str]:
    """Match url including its port, which the mocker ignores otherwise."""
    return re.compile(f"^{re.escape(url)}$")


class FakeRenderer:
    """Serves the speaker's UPnP description and answers its SOAP actions.

    `states` are the answers to GetTransportInfo, one per call; the last one
    repeats. GONE refuses the connection instead. `actions` records every
    AVTransport action called.
    """

    def __init__(self, states: list[str] | None = None) -> None:
        self.states = list(states or ["NO_MEDIA_PRESENT"])
        self.actions: list[str] = []
        self.bodies: list[str] = []
        self.fault: str | None = None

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
            return AiohttpClientMockResponse(
                method, url, exc=ClientConnectionError("refused")
            )
        if action == self.fault:
            return AiohttpClientMockResponse(method, url, status=500, text=SOAP_FAULT)
        args = ""
        if action == "GetTransportInfo":
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            args = (
                f"<CurrentTransportState>{state}</CurrentTransportState>"
                "<CurrentTransportStatus>OK</CurrentTransportStatus>"
                "<CurrentSpeed>1</CurrentSpeed>"
            )
        return AiohttpClientMockResponse(
            method,
            url,
            text=SOAP_RESPONSE.format(action=action, service=service, args=args),
        )


def renderer_info(location: str, serial: str) -> SsdpServiceInfo:
    """What HA's SSDP cache holds for a renderer."""
    return SsdpServiceInfo(
        ssdp_usn=f"uuid:{serial}::{MEDIA_RENDERER_ST}",
        ssdp_st=MEDIA_RENDERER_ST,
        ssdp_location=location,
        upnp={"serialNumber": serial, "friendlyName": "Phantom I"},
    )


@pytest.fixture
def discovered() -> Iterator[AsyncMock]:
    """HA's SSDP cache. Holds the speaker unless a test changes it."""
    with patch(
        "custom_components.devialet.renderer.ssdp.async_get_discovery_info_by_st",
        return_value=[renderer_info(LOCATION, SERIAL)],
    ) as lookup:
        yield lookup


@pytest.fixture(autouse=True)
def no_poll_delay() -> Iterator[None]:
    """Poll the transport state without waiting."""
    with patch("custom_components.devialet.renderer.POLL_INTERVAL", 0):
        yield


def make_renderer(hass: HomeAssistant) -> DevialetRenderer:
    return DevialetRenderer(hass, HOST, lambda: SERIAL)


async def test_found_by_host(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: AsyncMock
) -> None:
    other = "http://192.168.1.60:40000/other.xml"
    discovered.return_value = [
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
    discovered.assert_awaited_once_with(hass, MEDIA_RENDERER_ST)


async def test_found_by_serial_when_host_differs(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: AsyncMock
) -> None:
    elsewhere = "http://10.0.0.9:40611/8f812c5d.xml"
    discovered.return_value = [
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
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: AsyncMock
) -> None:
    discovered.return_value = []
    renderer = make_renderer(hass)

    with pytest.raises(RendererNotFound):
        await renderer.async_play(MEDIA_URL, "Announcement", "audio/mpeg")
    assert renderer.location is None


async def test_not_found_without_serial(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: AsyncMock
) -> None:
    discovered.return_value = [renderer_info("http://10.0.0.9:40611/x.xml", SERIAL)]
    renderer = DevialetRenderer(hass, HOST, lambda: None)

    with pytest.raises(RendererNotFound):
        await renderer.async_stop()


async def test_play_sends_uri_then_play(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: AsyncMock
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


async def test_play_stops_what_is_playing(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: AsyncMock
) -> None:
    fake = FakeRenderer(["PLAYING", "STOPPED"])
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    await renderer.async_play(MEDIA_URL, "Announcement", None)

    sent = [action for action in fake.actions if not action.startswith("Get")]
    assert sent == ["Stop", "SetAVTransportURI", "Play"]


async def test_wait_finished(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: AsyncMock
) -> None:
    fake = FakeRenderer(["TRANSITIONING", "PLAYING", "PLAYING", "STOPPED"])
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    await renderer.async_wait_finished(5)

    assert fake.actions.count("GetTransportInfo") == 4


async def test_wait_finished_times_out(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: AsyncMock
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
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: AsyncMock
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
    discovered.return_value = [renderer_info(NEW_LOCATION, SERIAL)]

    await renderer.async_stop()

    assert renderer.location == NEW_LOCATION
    assert fake.actions == ["Stop"]
    assert discovered.await_count == 2


async def test_wait_finished_after_moving(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: AsyncMock
) -> None:
    """A renderer that moved to a new port mid-clip has stopped playing it."""
    FakeRenderer(["PLAYING", GONE]).serve(aioclient_mock, LOCATION)
    moved = FakeRenderer(["NO_MEDIA_PRESENT"])
    moved.serve(aioclient_mock, NEW_LOCATION)
    discovered.side_effect = [
        [renderer_info(LOCATION, SERIAL)],
        [renderer_info(NEW_LOCATION, SERIAL)],
    ]
    renderer = make_renderer(hass)

    await renderer.async_wait_finished(5)

    assert renderer.location == NEW_LOCATION
    assert moved.actions.count("GetTransportInfo") == 1


async def test_connection_error_twice_raises(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: AsyncMock
) -> None:
    aioclient_mock.get(LOCATION, exc=ClientConnectionError("refused"))
    renderer = make_renderer(hass)

    with pytest.raises(DevialetConnectionError):
        await renderer.async_stop()
    assert discovered.await_count == 2
    assert renderer.location is None


async def test_upnp_error_raises(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, discovered: AsyncMock
) -> None:
    fake = FakeRenderer()
    fake.fault = "Stop"
    fake.serve(aioclient_mock, LOCATION)
    renderer = make_renderer(hass)

    with pytest.raises(DevialetConnectionError):
        await renderer.async_stop()
    # Not a connection problem, so the renderer is kept and not looked up again.
    assert renderer.location == LOCATION
    assert discovered.await_count == 1
