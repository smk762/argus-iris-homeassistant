"""Entities built from a polled snapshot, then one stream event."""

from __future__ import annotations

import asyncio
import contextlib
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.argus_iris.api import IrisConnectionError
from custom_components.argus_iris.const import CONF_TOKEN, CONF_URL, DOMAIN

from .broker import BROKER, HEALTH, LEASES, NODE


async def _hold_stream(*_args: object) -> None:
    """Keep /events open so the test's own events are not overwritten by a reconnect poll."""
    await asyncio.Event().wait()


def _mock_broker(aioclient_mock, nodes: list | None = None) -> None:
    aioclient_mock.get(f"{BROKER}/health", json=HEALTH)
    aioclient_mock.get(f"{BROKER}/nodes", json=[NODE] if nodes is None else nodes)
    aioclient_mock.get(f"{BROKER}/leases", json=LEASES)
    aioclient_mock.get(f"{BROKER}/events", side_effect=_hold_stream)


def _state(hass: HomeAssistant, domain: str, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, unique_id)
    assert entity_id is not None, unique_id
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


async def test_entities_follow_the_snapshot_and_a_node_event(hass: HomeAssistant, aioclient_mock, enable_custom_integrations) -> None:
    _mock_broker(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: BROKER}, unique_id=BROKER)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    prefix = entry.entry_id
    assert _state(hass, "sensor", f"{prefix}_dragon_vram_used") == "8000"
    assert _state(hass, "sensor", f"{prefix}_dragon_vram_free") == "16000"
    assert _state(hass, "sensor", f"{prefix}_dragon_vram_total") == "24576"
    assert _state(hass, "sensor", f"{prefix}_dragon_utilisation") == "42"
    assert _state(hass, "sensor", f"{prefix}_dragon_host_ram_available") == "12000"
    assert _state(hass, "binary_sensor", f"{prefix}_dragon_reachable") == "on"
    assert _state(hass, "sensor", f"{prefix}_dragon_comfy_vram_held") == "8000"
    assert _state(hass, "sensor", f"{prefix}_dragon_comfy_idle") == "30"
    assert _state(hass, "binary_sensor", f"{prefix}_dragon_comfy_up") == "on"
    assert _state(hass, "binary_sensor", f"{prefix}_dragon_comfy_busy") == "on"
    assert _state(hass, "binary_sensor", f"{prefix}_dragon_comfy_pinned") == "on"
    assert _state(hass, "sensor", f"{prefix}_queued_leases") == "1"
    assert _state(hass, "sensor", f"{prefix}_granted_leases") == "1"
    assert _state(hass, "sensor", f"{prefix}_admission_mode") == "enforce"
    assert _state(hass, "binary_sensor", f"{prefix}_report_only") == "off"

    device = hass.states.get(er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{prefix}_dragon_vram_used"))
    assert device is not None
    assert device.attributes["unit_of_measurement"] == "MiB"

    coordinator = entry.runtime_data
    quiet = {
        **NODE,
        "gpu": {**NODE["gpu"], "used_mb": 100},
        "services": [{"id": "comfy", "up": False, "queue_running": 0}],
        "residents": [],
    }
    await coordinator.apply_event("node", quiet)
    await hass.async_block_till_done()
    assert _state(hass, "sensor", f"{prefix}_dragon_vram_used") == "100"
    assert _state(hass, "sensor", f"{prefix}_dragon_comfy_vram_held") == "0"
    assert _state(hass, "binary_sensor", f"{prefix}_dragon_comfy_up") == "off"
    assert _state(hass, "binary_sensor", f"{prefix}_dragon_comfy_busy") == "off"

    await coordinator.apply_event("lease", {"lease_id": "q1", "state": "granted"})
    await hass.async_block_till_done()
    assert _state(hass, "sensor", f"{prefix}_queued_leases") == "0"
    assert _state(hass, "sensor", f"{prefix}_granted_leases") == "2"

    await hass.config_entries.async_unload(entry.entry_id)


async def test_unreachable_agent_has_no_vram_reading(hass: HomeAssistant, aioclient_mock, enable_custom_integrations) -> None:
    down = {"name": "jarrah", "reachable": False, "gpu": None, "services": [], "residents": []}
    _mock_broker(aioclient_mock, [down])
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: BROKER}, unique_id=BROKER)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert _state(hass, "binary_sensor", f"{entry.entry_id}_jarrah_reachable") == "off"
    assert _state(hass, "sensor", f"{entry.entry_id}_jarrah_vram_used") == "unknown"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_setup_refuses_an_unknown_read_surface(hass: HomeAssistant, aioclient_mock, enable_custom_integrations) -> None:
    aioclient_mock.get(f"{BROKER}/health", json={**HEALTH, "wire": {"read_surface_version": "2.0"}})
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: BROKER}, unique_id=BROKER)
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_a_rejected_token_on_setup_starts_reauth(hass: HomeAssistant, aioclient_mock, enable_custom_integrations) -> None:
    _mock_broker(aioclient_mock)
    aioclient_mock.get(f"{BROKER}/auth/caller", status=401)
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_URL: BROKER, CONF_TOKEN: "expired"}, unique_id=BROKER
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert any(flow["context"]["source"] == "reauth" for flow in hass.config_entries.flow.async_progress())


async def test_a_broker_without_a_caller_token_starts_reauth(hass: HomeAssistant, aioclient_mock) -> None:
    _mock_broker(aioclient_mock)
    aioclient_mock.get(f"{BROKER}/auth/caller", status=403)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: BROKER, CONF_TOKEN: "unused"}, unique_id=BROKER)
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert any(flow["context"]["source"] == "reauth" for flow in hass.config_entries.flow.async_progress())


async def test_an_event_during_a_poll_survives_it(hass: HomeAssistant, aioclient_mock) -> None:
    _mock_broker(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: BROKER}, unique_id=BROKER)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data

    # The poll read /leases before g1 was released, and answers after the event.
    real_poll = coordinator.client.poll

    async def slow_poll():
        snapshot = await real_poll()
        await coordinator.apply_event("lease", {"lease_id": "g1", "state": "released"})
        return snapshot

    coordinator.client.poll = slow_poll
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, "sensor", f"{entry.entry_id}_granted_leases") == "0"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_a_returning_stream_drops_what_it_does_not_replay(hass: HomeAssistant, aioclient_mock) -> None:
    _mock_broker(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: BROKER}, unique_id=BROKER)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    await hass.config_entries.async_unload(entry.entry_id)  # stop the real loop; drive one by hand

    opens = 0
    refreshes: list[int] = []

    async def events(on_open):
        nonlocal opens
        opens += 1
        if opens == 1:
            raise IrisConnectionError("dropped")
        await on_open()
        yield "node", NODE
        yield "lease", {"lease_id": "q1", "state": "queued"}  # g1 ended while the stream was down
        yield "ready", {"read_surface_version": "1.0", "mode": "observe-only", "report_only": True}
        yield "lease", {"lease_id": "q2", "state": "queued"}
        await asyncio.Event().wait()

    async def refresh() -> None:
        refreshes.append(opens)

    coordinator.client.events = events
    coordinator.async_request_refresh = refresh
    with patch("custom_components.argus_iris.coordinator._SSE_BACKOFF_START", 0):
        task = asyncio.create_task(coordinator._stream_loop())
        for _ in range(10):
            await asyncio.sleep(0)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    assert refreshes == [1]  # polled when the stream dropped
    assert set(coordinator.data.leases) == {"q1", "q2"}
    assert coordinator.data.admission == "observe"
    assert coordinator.data.report_only is True


async def test_a_node_lists_its_own_leases(hass: HomeAssistant, aioclient_mock, enable_custom_integrations) -> None:
    leases = [
        {"lease_id": "q-anywhere", "state": "queued", "tenant": "echo", "vram_mb": 2000},
        {"lease_id": "q-dragon", "state": "queued", "node": "dragon", "tenant": "echo", "kind": "llm",
         "target": "ollama", "vram_mb": 3000, "priority": "batch", "created_at": "2026-12-17T01:00:00Z"},
        {"lease_id": "g-dragon", "state": "granted", "node": "dragon", "tenant": "curator", "kind": "image",
         "target": "comfy", "vram_mb": 6000, "priority": "interactive", "created_at": "2026-12-17T02:00:00Z",
         "granted_at": "2026-12-17T02:00:01Z"},
        {"lease_id": "g-elsewhere", "state": "granted", "node": "jarrah", "tenant": "echo", "vram_mb": 500},
    ]
    aioclient_mock.get(f"{BROKER}/health", json=HEALTH)
    aioclient_mock.get(f"{BROKER}/nodes", json=[NODE])
    aioclient_mock.get(f"{BROKER}/leases", json=leases)
    aioclient_mock.get(f"{BROKER}/events", side_effect=_hold_stream)
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_URL: BROKER}, unique_id=BROKER)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_dragon_leases")
    assert entity_id == "sensor.dragon_leases"
    state = hass.states.get(entity_id)
    assert state is not None
    assert state.state == "2"
    # Granted first, then by age; only this node's, and only the promised fields.
    assert [rec["lease_id"] for rec in state.attributes["leases"]] == ["g-dragon", "q-dragon"]
    assert state.attributes["leases"][0] == {
        "lease_id": "g-dragon", "tenant": "curator", "kind": "image", "target": "comfy", "state": "granted",
        "reason": None, "vram_mb": 6000, "priority": "interactive", "created_at": "2026-12-17T02:00:00Z",
        "granted_at": "2026-12-17T02:00:01Z",
    }
    assert _state(hass, "sensor", f"{entry.entry_id}_queued_leases") == "2"
