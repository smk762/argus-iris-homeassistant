"""Bus events, diagnostics and the repair issue."""

from __future__ import annotations

import asyncio

from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.argus_iris.const import (
    CONF_TOKEN,
    CONF_URL,
    DOMAIN,
    EVENT_AGENT_UNREACHABLE,
    EVENT_LEASE_GRANTED,
    EVENT_LEASE_QUEUED,
    EVENT_RESIDENT_GONE,
)
from custom_components.argus_iris.diagnostics import async_get_config_entry_diagnostics

from .broker import BROKER, HEALTH, LEASES, NODE


async def _hold_stream(*_args: object) -> None:
    await asyncio.Event().wait()


async def _setup(hass: HomeAssistant, aioclient_mock, data: dict | None = None) -> MockConfigEntry:
    aioclient_mock.get(f"{BROKER}/health", json=HEALTH)
    aioclient_mock.get(f"{BROKER}/nodes", json=[NODE])
    aioclient_mock.get(f"{BROKER}/leases", json=LEASES)
    aioclient_mock.get(f"{BROKER}/events", side_effect=_hold_stream)
    aioclient_mock.get(f"{BROKER}/auth/caller", status=204)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: BROKER} | (data or {}), unique_id=BROKER)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_stream_changes_fire_bus_events(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    coordinator = entry.runtime_data
    seen: list[Event] = []
    for name in (EVENT_LEASE_QUEUED, EVENT_LEASE_GRANTED, EVENT_RESIDENT_GONE, EVENT_AGENT_UNREACHABLE):
        hass.bus.async_listen(name, seen.append)

    # What the snapshot already holds says nothing new.
    await coordinator.apply_event("lease", {"lease_id": "q1", "state": "queued"})
    await coordinator.apply_event("lease", {"lease_id": "g1", "state": "granted", "vram_mb": 1})
    await coordinator.apply_event("node", NODE)
    await hass.async_block_till_done()
    assert seen == []

    await coordinator.apply_event("lease", {"lease_id": "q2", "state": "queued", "tenant": "curator", "target": "comfy"})
    await coordinator.apply_event("lease", {"lease_id": "q1", "state": "granted", "node": "dragon"})
    await coordinator.apply_event("lease", {"lease_id": "q1", "state": "released"})
    await coordinator.apply_event("node", {**NODE, "residents": NODE["residents"][:1]})
    await coordinator.apply_event("node", {**NODE, "reachable": False, "error": "timed out", "residents": []})
    await coordinator.apply_event("node", {**NODE, "reachable": False, "error": "timed out", "residents": []})
    await hass.async_block_till_done()

    assert [event.event_type for event in seen] == [
        EVENT_LEASE_QUEUED,
        EVENT_LEASE_GRANTED,
        EVENT_RESIDENT_GONE,
        EVENT_AGENT_UNREACHABLE,
    ]
    assert seen[0].data["lease_id"] == "q2"
    assert seen[0].data["tenant"] == "curator"
    assert seen[0].data["config_entry_id"] == entry.entry_id
    assert seen[1].data["node"] == "dragon"
    assert seen[2].data == {
        "config_entry_id": entry.entry_id,
        "node": "dragon",
        "resident": "dragon/comfy/refiner",
        "service": "comfy",
        "model": None,
        "vram_mb": 1000,
    }
    assert seen[3].data["node"] == "dragon"
    assert seen[3].data["error"] == "timed out"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_diagnostics_leave_the_token_out(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock, {CONF_TOKEN: "caller-secret"})
    report = await async_get_config_entry_diagnostics(hass, entry)
    assert report["entry"] == {CONF_URL: BROKER, CONF_TOKEN: "**REDACTED**"}
    assert "caller-secret" not in repr(report)
    assert report["broker"]["version"] == "0.4.0"
    assert set(report["broker"]["nodes"]) == {"dragon"}
    assert set(report["broker"]["leases"]) == {"q1", "g1"}
    await hass.config_entries.async_unload(entry.entry_id)


async def test_a_newer_broker_raises_a_repair_issue(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    issues = ir.async_get(hass)
    issue_id = f"broker_newer_{entry.entry_id}"
    assert issues.async_get_issue(DOMAIN, issue_id) is None

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BROKER}/health", json={**HEALTH, "wire": {"read_surface_version": "2.0"}})
    await entry.runtime_data.async_refresh()
    issue = issues.async_get_issue(DOMAIN, issue_id)
    assert issue is not None
    assert issue.translation_placeholders == {"url": BROKER, "version": "2.0"}

    # Back on a surface it knows, the issue goes.
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BROKER}/health", json=HEALTH)
    aioclient_mock.get(f"{BROKER}/nodes", json=[NODE])
    aioclient_mock.get(f"{BROKER}/leases", json=LEASES)
    await entry.runtime_data.async_refresh()
    assert issues.async_get_issue(DOMAIN, issue_id) is None
    await hass.config_entries.async_unload(entry.entry_id)


async def test_an_older_broker_is_not_a_repair_issue(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.get(f"{BROKER}/health", json={**HEALTH, "wire": {"lease_version": "1.1"}})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: BROKER}, unique_id=BROKER)
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"broker_newer_{entry.entry_id}") is None
