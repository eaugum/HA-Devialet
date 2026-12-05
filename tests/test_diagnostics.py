"""Diagnostics."""
from __future__ import annotations

import json

from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)

from custom_components.devialet.const import (
    API_CURRENT_SOURCE,
    API_DEVICES_CURRENT,
    API_POSITION,
    API_SYSTEMS_CURRENT,
)
from homeassistant.components.diagnostics import REDACTED
from homeassistant.core import HomeAssistant

from .conftest import HOST
from .test_init import _setup

DEVICE_ID = "abc-123"
SERIAL = "SN0001"


async def test_diagnostics(
    hass: HomeAssistant, hass_client, aioclient_mock, config_entry, device_state
) -> None:
    # Identifiers also appear nested, as on a real Phantom I.
    device_state[API_SYSTEMS_CURRENT]["devices"] = [
        {"deviceId": DEVICE_ID, "serial": SERIAL, "role": "Mono"}
    ]
    for source in device_state["/ipcontrol/v1/groups/current/sources"]["sources"]:
        source["deviceId"] = DEVICE_ID
    # The position has a timestamp, which must survive the JSON download.
    device_state[API_CURRENT_SOURCE]["metadata"]["duration"] = 200000
    device_state[API_POSITION] = {"position": 1000}
    await _setup(hass, aioclient_mock, config_entry, device_state)

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, config_entry)

    assert diagnostics["entry"] == {"data": {"host": HOST}, "options": {}}
    assert diagnostics["push_connected"] is False
    assert diagnostics["volume_cap"] == 100
    assert diagnostics["renderer_location"] is None
    assert diagnostics["last_update_success"] is True
    device = diagnostics["device_info"]
    assert device["deviceName"] == "Living Room"
    assert device["release"] == device_state[API_DEVICES_CURRENT]["release"]
    assert device["deviceId"] == REDACTED
    assert device["serial"] == REDACTED
    assert diagnostics["system_info"]["availableFeatures"] == ["nightMode"]
    assert diagnostics["data"]["volume"] == {"volume": 42}
    assert diagnostics["data"]["playback"]["playingState"] == "playing"
    assert diagnostics["data"]["position"]["position"] == 1000
    assert diagnostics["data"]["position"]["updated_at"]

    dumped = json.dumps(diagnostics)
    assert DEVICE_ID not in dumped
    assert SERIAL not in dumped
