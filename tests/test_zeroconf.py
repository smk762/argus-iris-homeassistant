"""A broker found on the network."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from ipaddress import ip_address

from homeassistant.core import HomeAssistant
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.argus_iris.const import CONF_URL, DOMAIN

from .broker import HEALTH

FOUND = "http://192.168.1.50:8120"
INFO = ZeroconfServiceInfo(
    ip_address=ip_address("192.168.1.50"),
    ip_addresses=[ip_address("192.168.1.50")],
    port=8120,
    hostname="gpubox.local.",
    type="_argus-iris._tcp.local.",
    name="iris on gpubox._argus-iris._tcp.local.",
    properties={"version": "0.4.0"},
)


async def _hold_stream(*_args: object) -> None:
    await asyncio.Event().wait()


def _mock(aioclient_mock, health: dict = HEALTH) -> None:
    aioclient_mock.get(f"{FOUND}/health", json=health)
    aioclient_mock.get(f"{FOUND}/nodes", json=[])
    aioclient_mock.get(f"{FOUND}/leases", json=[])
    aioclient_mock.get(f"{FOUND}/events", side_effect=_hold_stream)


async def test_a_found_broker_is_offered_and_set_up_only_on_confirm(hass: HomeAssistant, aioclient_mock) -> None:
    _mock(aioclient_mock)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "zeroconf"}, data=INFO)
    assert result["type"] == "form"
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {"version": "0.4.0", "url": FOUND}
    assert not hass.config_entries.async_entries(DOMAIN)

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"
    assert result["data"] == {CONF_URL: FOUND}  # read-only: nothing on the network carries a token
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(result["result"].entry_id)


async def test_a_broker_set_up_by_its_host_name_is_not_offered_again(hass: HomeAssistant, aioclient_mock) -> None:
    _mock(aioclient_mock)
    MockConfigEntry(domain=DOMAIN, data={CONF_URL: "http://gpubox.local:8120"}, unique_id="http://gpubox.local:8120").add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "zeroconf"}, data=INFO)
    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"


async def test_a_found_broker_that_is_too_old_is_not_offered(hass: HomeAssistant, aioclient_mock) -> None:
    _mock(aioclient_mock, {**HEALTH, "wire": {}})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "zeroconf"}, data=INFO)
    assert result["type"] == "abort"
    assert result["reason"] == "cannot_connect"


async def test_a_broker_advertised_under_both_names_is_offered_once(hass: HomeAssistant, aioclient_mock) -> None:
    """A broker from 0.8.0 advertises its new type and its old one, with the same address."""
    _mock(aioclient_mock, {**HEALTH, "service": "vramstoker"})
    renamed = replace(INFO, type="_vramstoker._tcp.local.", name="vramstoker on gpubox._vramstoker._tcp.local.")
    first = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "zeroconf"}, data=renamed)
    second = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "zeroconf"}, data=INFO)
    assert first["step_id"] == "confirm"
    assert (second["type"], second["reason"]) == ("abort", "already_in_progress")
