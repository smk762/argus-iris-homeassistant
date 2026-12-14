"""Warm and evict: the actions, the buttons, and what the user is told when the broker refuses."""

from __future__ import annotations

import asyncio

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.argus_iris.const import CONF_TOKEN, CONF_URL, DOMAIN

from .broker import BROKER, HEALTH, LEASES, NODE

OLLAMA = {"id": "ollama", "adapter": "ollama", "up": True, "queue_running": None}


async def _hold_stream(*_args: object) -> None:
    await asyncio.Event().wait()


async def _setup(hass: HomeAssistant, aioclient_mock, *, token: str | None = "secret") -> MockConfigEntry:
    node = {**NODE, "services": [{**NODE["services"][0], "adapter": "comfyui"}, OLLAMA]}
    aioclient_mock.get(f"{BROKER}/health", json=HEALTH)
    aioclient_mock.get(f"{BROKER}/nodes", json=[node])
    aioclient_mock.get(f"{BROKER}/leases", json=LEASES)
    aioclient_mock.get(f"{BROKER}/events", side_effect=_hold_stream)
    aioclient_mock.get(f"{BROKER}/auth/caller", status=204)
    data = {CONF_URL: BROKER} | ({CONF_TOKEN: token} if token else {})
    entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id=BROKER)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _posts(aioclient_mock) -> list[tuple[str, dict]]:
    return [(str(url), headers) for method, url, _data, headers in aioclient_mock.mock_calls if method == "POST"]


async def test_warm_action_returns_what_the_broker_did(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.post(f"{BROKER}/services/comfy/warm", json={"service": "comfy", "node": "dragon", "up": True})
    result = await hass.services.async_call(
        DOMAIN, "warm", {"service": "comfy", "force": True}, blocking=True, return_response=True
    )
    assert result == {"service": "comfy", "node": "dragon", "up": True}
    ((url, headers),) = _posts(aioclient_mock)
    assert url == f"{BROKER}/services/comfy/warm?force=true"
    assert headers["Authorization"] == "Bearer secret"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_evict_action_keeps_the_slashes_of_a_resident_id(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.post(f"{BROKER}/residents/dragon/ollama/llama3:8b/evict", json={"confirmed": True})
    await hass.services.async_call(
        DOMAIN, "evict", {"resident": "dragon/ollama/llama3:8b", "mode": "unload"}, blocking=True
    )
    ((url, _headers),) = _posts(aioclient_mock)
    assert url == f"{BROKER}/residents/dragon/ollama/llama3:8b/evict?mode=unload"
    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("status", "detail"),
    [
        (403, "this broker is report-only (IRIS_REPORT_ONLY): it never acts"),
        (403, "this route is closed: ARGUS_GPU_BROKER_TOKEN is not set on the broker"),
        (409, "comfy is busy (1): nothing was done; retry after the work finishes"),
    ],
)
async def test_a_refusal_carries_the_brokers_reason(hass: HomeAssistant, aioclient_mock, status: int, detail: str) -> None:
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.post(f"{BROKER}/services/comfy/warm", status=status, json={"detail": detail})
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(DOMAIN, "warm", {"service": "comfy"}, blocking=True)
    assert err.value.translation_key == "refused"
    assert err.value.translation_placeholders == {"reason": detail}
    assert detail in str(err.value)
    await hass.config_entries.async_unload(entry.entry_id)


async def test_a_rejected_token_on_an_action_starts_reauth(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.post(f"{BROKER}/services/comfy/warm", status=401, json={"detail": "bad or missing bearer token"})
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(DOMAIN, "warm", {"service": "comfy"}, blocking=True)
    assert err.value.translation_key == "token_rejected"
    await hass.async_block_till_done()
    assert any(flow["context"]["source"] == "reauth" for flow in hass.config_entries.flow.async_progress())
    await hass.config_entries.async_unload(entry.entry_id)


async def test_read_only_has_no_buttons_and_refuses_actions(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock, token=None)
    registry = er.async_get(hass)
    assert not [item for item in er.async_entries_for_config_entry(registry, entry.entry_id) if item.domain == "button"]
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(DOMAIN, "warm", {"service": "comfy"}, blocking=True)
    assert err.value.translation_key == "no_token"
    assert not _posts(aioclient_mock)
    await hass.config_entries.async_unload(entry.entry_id)


async def test_buttons_warm_and_unload_a_service(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    registry = er.async_get(hass)
    prefix = entry.entry_id
    buttons = {item.unique_id for item in er.async_entries_for_config_entry(registry, prefix) if item.domain == "button"}
    # Ollama is warmed by a lease naming a model, so it has no warm button.
    assert buttons == {f"{prefix}_dragon_comfy_warm", f"{prefix}_dragon_comfy_unload", f"{prefix}_dragon_ollama_unload"}

    aioclient_mock.post(f"{BROKER}/services/comfy/warm", json={"up": True})
    aioclient_mock.post(f"{BROKER}/residents/dragon/comfy/sdxl/evict", json={"confirmed": True})
    aioclient_mock.post(f"{BROKER}/residents/dragon/comfy/refiner/evict", json={"confirmed": True})
    for key in ("warm", "unload"):
        entity_id = registry.async_get_entity_id("button", DOMAIN, f"{prefix}_dragon_comfy_{key}")
        await hass.services.async_call("button", "press", {"entity_id": entity_id}, blocking=True)
    assert [url for url, _ in _posts(aioclient_mock)] == [
        f"{BROKER}/services/comfy/warm",
        f"{BROKER}/residents/dragon/comfy/sdxl/evict?mode=auto",
        f"{BROKER}/residents/dragon/comfy/refiner/evict?mode=auto",
    ]

    entity_id = registry.async_get_entity_id("button", DOMAIN, f"{prefix}_dragon_ollama_unload")
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call("button", "press", {"entity_id": entity_id}, blocking=True)
    assert err.value.translation_key == "nothing_loaded"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_two_brokers_need_naming(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    other = "http://other.local:8120"
    aioclient_mock.get(f"{other}/health", json=HEALTH)
    aioclient_mock.get(f"{other}/nodes", json=[])
    aioclient_mock.get(f"{other}/leases", json=[])
    aioclient_mock.get(f"{other}/events", side_effect=_hold_stream)
    second = MockConfigEntry(domain=DOMAIN, data={CONF_URL: other}, unique_id=other)
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(DOMAIN, "warm", {"service": "comfy"}, blocking=True)
    assert err.value.translation_key == "which_broker"

    aioclient_mock.post(f"{BROKER}/services/comfy/warm", json={"up": True})
    await hass.services.async_call(
        DOMAIN, "warm", {"service": "comfy", "config_entry_id": entry.entry_id}, blocking=True
    )
    assert len(_posts(aioclient_mock)) == 1
    for item in (entry, second):
        await hass.config_entries.async_unload(item.entry_id)
