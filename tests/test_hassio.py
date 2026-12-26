"""Supervisor discovery of the broker add-on."""

from __future__ import annotations

import asyncio

from homeassistant.core import HomeAssistant
from homeassistant.helpers.service_info.hassio import HassioServiceInfo
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.argus_iris.const import CONF_TOKEN, CONF_URL, DOMAIN

from .broker import HEALTH

ADDON = "http://abc123-argus-iris-broker:8120"
INFO = HassioServiceInfo(
    config={"host": "abc123-argus-iris-broker", "port": 8120, "token": "generated"},
    name="vramstoker broker",
    slug="abc123_argus_iris_broker",
    uuid="1234",
)


async def _hold_stream(*_args: object) -> None:
    await asyncio.Event().wait()


def _mock(aioclient_mock) -> None:
    aioclient_mock.get(f"{ADDON}/health", json=HEALTH)
    aioclient_mock.get(f"{ADDON}/nodes", json=[])
    aioclient_mock.get(f"{ADDON}/leases", json=[])
    aioclient_mock.get(f"{ADDON}/events", side_effect=_hold_stream)
    aioclient_mock.get(f"{ADDON}/auth/caller", status=204)


async def test_the_addon_is_offered_and_set_up_only_on_confirm(hass: HomeAssistant, aioclient_mock) -> None:
    _mock(aioclient_mock)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "hassio"}, data=INFO)
    assert result["type"] == "form"
    assert result["step_id"] == "hassio_confirm"
    assert result["description_placeholders"] == {"addon": "vramstoker broker", "version": "0.4.0"}
    assert not hass.config_entries.async_entries(DOMAIN)

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"
    assert result["title"] == "vramstoker broker"
    assert result["data"] == {CONF_URL: ADDON, CONF_TOKEN: "generated"}
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(result["result"].entry_id)


async def test_a_known_addon_only_gets_its_new_token(hass: HomeAssistant, aioclient_mock) -> None:
    _mock(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: ADDON, CONF_TOKEN: "old"}, unique_id=ADDON)
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "hassio"}, data=INFO)
    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"
    assert entry.data[CONF_TOKEN] == "generated"
    await hass.async_block_till_done()
    await hass.config_entries.async_unload(entry.entry_id)


async def test_an_addon_that_does_not_answer_is_not_offered(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.get(f"{ADDON}/health", exc=TimeoutError())
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "hassio"}, data=INFO)
    assert result["type"] == "abort"
    assert result["reason"] == "cannot_connect"
