"""Config flow against a mocked broker."""

from __future__ import annotations

import asyncio

import aiohttp
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.argus_iris.const import CONF_TOKEN, CONF_URL, DOMAIN

from .broker import BROKER, HEALTH


async def _hold_stream(*_args: object) -> None:
    await asyncio.Event().wait()


async def _health(aioclient_mock, health: dict | None = None, status: int = 200) -> None:
    aioclient_mock.get(f"{BROKER}/health", json=HEALTH if health is None else health, status=status)
    aioclient_mock.get(f"{BROKER}/nodes", json=[])
    aioclient_mock.get(f"{BROKER}/leases", json=[])
    aioclient_mock.get(f"{BROKER}/events", side_effect=_hold_stream)


async def test_read_only_setup_shows_the_version_then_creates(hass: HomeAssistant, aioclient_mock, enable_custom_integrations) -> None:
    await _health(aioclient_mock)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] == "form"
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: f"{BROKER}/ui/"})
    assert result["type"] == "form"
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {"version": "0.4.0", "url": BROKER}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"
    assert result["title"] == "broker.local:8120"
    assert result["data"] == {CONF_URL: BROKER}
    assert result["result"].unique_id == BROKER


async def test_token_accepted_when_the_probe_is_unknown(hass: HomeAssistant, aioclient_mock, enable_custom_integrations) -> None:
    await _health(aioclient_mock)
    aioclient_mock.get(f"{BROKER}/directory/argus-iris-ha-probe", status=404)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: BROKER, CONF_TOKEN: "caller-secret"}
    )
    assert result["step_id"] == "confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] == "create_entry"
    assert result["data"] == {CONF_URL: BROKER, CONF_TOKEN: "caller-secret"}


async def test_rejected_token_stays_on_the_form(hass: HomeAssistant, aioclient_mock, enable_custom_integrations) -> None:
    await _health(aioclient_mock)
    aioclient_mock.get(f"{BROKER}/directory/argus-iris-ha-probe", status=401)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: BROKER, CONF_TOKEN: "nope"})
    assert result["type"] == "form"
    assert result["step_id"] == "user"
    assert result["errors"] == {CONF_TOKEN: "invalid_auth"}


async def test_token_on_a_broker_that_has_none(hass: HomeAssistant, aioclient_mock, enable_custom_integrations) -> None:
    await _health(aioclient_mock)
    aioclient_mock.get(f"{BROKER}/directory/argus-iris-ha-probe", status=403)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: BROKER, CONF_TOKEN: "nope"})
    assert result["errors"] == {CONF_TOKEN: "token_not_set"}


async def test_unknown_read_surface_is_refused(hass: HomeAssistant, aioclient_mock, enable_custom_integrations) -> None:
    await _health(aioclient_mock, {**HEALTH, "wire": {"lease_version": "1.1"}})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: BROKER})
    assert result["errors"] == {"base": "unknown_read_surface"}

    aioclient_mock.clear_requests()
    await _health(aioclient_mock, {**HEALTH, "wire": {"read_surface_version": "9"}})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: BROKER})
    assert result["errors"] == {"base": "unknown_read_surface"}


async def test_not_iris_and_unreachable_and_a_bad_url(hass: HomeAssistant, aioclient_mock, enable_custom_integrations) -> None:
    await _health(aioclient_mock, {"service": "something-else", "wire": {"read_surface_version": "1"}})
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: BROKER})
    assert result["errors"] == {"base": "not_iris"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: "http://broker.local/nodes"})
    assert result["errors"] == {"base": "invalid_url"}

    aioclient_mock.clear_requests()
    aioclient_mock.get("http://missing.local:8120/health", exc=aiohttp.ClientConnectionError())
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: "http://missing.local:8120"})
    assert result["errors"] == {"base": "cannot_connect"}


async def test_same_broker_twice_aborts(hass: HomeAssistant, aioclient_mock, enable_custom_integrations) -> None:
    MockConfigEntry(domain=DOMAIN, data={CONF_URL: BROKER}, unique_id=BROKER).add_to_hass(hass)
    await _health(aioclient_mock)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: BROKER})
    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"


async def test_reauth_replaces_the_token(hass: HomeAssistant, aioclient_mock, enable_custom_integrations) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: BROKER, CONF_TOKEN: "old"}, unique_id=BROKER)
    entry.add_to_hass(hass)
    await _health(aioclient_mock)
    aioclient_mock.get(f"{BROKER}/directory/argus-iris-ha-probe", status=404)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: "new-secret"})
    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.data[CONF_TOKEN] == "new-secret"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_a_broker_that_times_out_is_unreachable(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.get(f"{BROKER}/health", exc=TimeoutError())
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_URL: BROKER})
    assert result["type"] == "form"
    assert result["errors"] == {"base": "cannot_connect"}


async def test_reauth_with_no_token_goes_read_only(hass: HomeAssistant, aioclient_mock) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: BROKER, CONF_TOKEN: "old"}, unique_id=BROKER)
    entry.add_to_hass(hass)
    await _health(aioclient_mock)
    aioclient_mock.get(f"{BROKER}/directory/argus-iris-ha-probe", status=403)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: "still-set"})
    assert result["errors"] == {CONF_TOKEN: "token_not_set"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.data == {CONF_URL: BROKER}
    assert entry.state is ConfigEntryState.LOADED
    await hass.config_entries.async_unload(entry.entry_id)
