"""Leases taken from automations: who keeps them alive, and when they are given back."""

from __future__ import annotations

import asyncio

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events

from custom_components.argus_iris import leases
from custom_components.argus_iris.const import CONF_TOKEN, CONF_URL, DOMAIN

from .broker import BROKER, HEALTH, LEASES, NODE

GRANTED = {"lease_id": "abc", "state": "granted", "node": "dragon", "device": 0, "vram_mb": 8000, "ttl_s": 60}
QUEUED = {"lease_id": "abc", "state": "queued", "position": 1, "vram_mb": 8000, "reason": "waiting for room on dragon"}
BEAT = {"state": "granted", "yield_requested": False, "ttl_s": 60}


async def _hold_stream(*_args: object) -> None:
    await asyncio.Event().wait()


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(leases, "BEAT_S", 0.01)
    monkeypatch.setattr(leases, "RETRY_S", 0.01)
    monkeypatch.setattr(leases, "LONG_POLL_S", 0)
    monkeypatch.setattr(leases, "QUEUE_PAUSE_S", 0.01)


async def _setup(hass: HomeAssistant, aioclient_mock, *, token: str | None = "secret") -> MockConfigEntry:
    aioclient_mock.get(f"{BROKER}/health", json=HEALTH)
    aioclient_mock.get(f"{BROKER}/nodes", json=[NODE])
    aioclient_mock.get(f"{BROKER}/leases", json=LEASES)
    aioclient_mock.get(f"{BROKER}/events", side_effect=_hold_stream)
    aioclient_mock.get(f"{BROKER}/auth/caller", status=204)
    data = {CONF_URL: BROKER} | ({CONF_TOKEN: token} if token else {})
    entry = MockConfigEntry(domain=DOMAIN, data=data, unique_id=BROKER)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _calls(aioclient_mock, method: str, suffix: str) -> list[tuple]:
    return [call for call in aioclient_mock.mock_calls if call[0] == method and str(call[1]).split("?")[0].endswith(suffix)]


async def _until(check, tries: int = 200) -> None:
    for _ in range(tries):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("did not happen")


async def _acquire(hass: HomeAssistant, **data: object) -> dict:
    return await hass.services.async_call(
        DOMAIN, "acquire_lease", {"vram_mb": 8000} | data, blocking=True, return_response=True
    )


async def test_a_granted_lease_is_kept_alive_until_it_is_released(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.post(f"{BROKER}/leases", json=GRANTED)
    aioclient_mock.post(f"{BROKER}/leases/abc/heartbeat", json=BEAT)
    aioclient_mock.post(f"{BROKER}/leases/abc/release", json=GRANTED | {"state": "released"})

    answer = await _acquire(hass, service="comfyui", node="dragon", priority="batch", name="Night render")
    assert answer["lease_id"] == "abc"
    assert answer["state"] == "granted"
    assert answer["node"] == "dragon"
    (request,) = _calls(aioclient_mock, "POST", "/leases")
    body = request[2]
    assert body["tenant"] == "home-assistant"
    assert body["target"] == "comfyui"
    assert body["constraints"] == {"node": "dragon"}
    assert body["priority"] == "batch"
    assert body["caller"] == "Night render"
    assert body["request_id"]
    assert request[3]["Authorization"] == "Bearer secret"

    await _until(lambda: len(_calls(aioclient_mock, "POST", "/heartbeat")) >= 3)
    released = await hass.services.async_call(
        DOMAIN, "release_lease", {"lease_id": "abc"}, blocking=True, return_response=True
    )
    assert released["state"] == "released"
    beats = len(_calls(aioclient_mock, "POST", "/heartbeat"))
    await asyncio.sleep(0.05)
    assert len(_calls(aioclient_mock, "POST", "/heartbeat")) == beats  # nothing beats a lease that was given back
    assert entry.runtime_data.leases.held == []
    await hass.config_entries.async_unload(entry.entry_id)


async def test_a_busy_gpu_answers_queued_and_the_lease_keeps_its_place(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.post(f"{BROKER}/leases", json=QUEUED)
    aioclient_mock.get(f"{BROKER}/leases/abc?wait_s=0", json=QUEUED)
    aioclient_mock.post(f"{BROKER}/leases/abc/heartbeat", json=BEAT)

    answer = await _acquire(hass)
    assert answer["state"] == "queued"
    assert answer["position"] == 1
    assert answer["reason"] == "waiting for room on dragon"
    # The broker drops a queued lease nobody polls, so it is polled, and not heartbeat until it is granted.
    await _until(lambda: len(_calls(aioclient_mock, "GET", "/leases/abc")) >= 3)
    assert not _calls(aioclient_mock, "POST", "/heartbeat")

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BROKER}/leases/abc?wait_s=0", json=GRANTED)
    aioclient_mock.post(f"{BROKER}/leases/abc/heartbeat", json=BEAT)
    aioclient_mock.post(f"{BROKER}/leases/abc/release", json=GRANTED | {"state": "released"})
    await _until(lambda: len(_calls(aioclient_mock, "POST", "/heartbeat")) >= 1)
    assert entry.runtime_data.leases.held[0]["state"] == "granted"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_wait_holds_the_answer_until_the_grant(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.post(f"{BROKER}/leases", json=QUEUED)
    aioclient_mock.get(f"{BROKER}/leases/abc?wait_s=0", json=GRANTED)
    aioclient_mock.post(f"{BROKER}/leases/abc/heartbeat", json=BEAT)
    aioclient_mock.post(f"{BROKER}/leases/abc/release", json=GRANTED | {"state": "released"})
    answer = await _acquire(hass, wait={"seconds": 5})
    assert answer["state"] == "granted"
    assert answer["node"] == "dragon"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_a_refused_lease_is_an_answer_and_is_not_held(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    refused = {"lease_id": "abc", "state": "refused", "reason": "80000 MB fits no node"}
    aioclient_mock.post(f"{BROKER}/leases", json=refused)
    answer = await _acquire(hass, vram_mb=80000)
    assert answer["state"] == "refused"
    assert answer["reason"] == "80000 MB fits no node"
    assert entry.runtime_data.leases.held == []
    await hass.config_entries.async_unload(entry.entry_id)


async def test_a_lease_never_released_is_released_at_its_longest_hold(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.post(f"{BROKER}/leases", json=GRANTED)
    aioclient_mock.post(f"{BROKER}/leases/abc/heartbeat", json=BEAT)
    aioclient_mock.post(f"{BROKER}/leases/abc/release", json=GRANTED | {"state": "released"})
    ended = async_capture_events(hass, "argus_iris_lease_ended")
    keeper = entry.runtime_data.leases
    await keeper.async_acquire(vram_mb=8000, name="Forgotten", hold_s=0.05)
    await _until(lambda: bool(ended))
    assert ended[0].data["lease_id"] == "abc"
    assert ended[0].data["name"] == "Forgotten"
    assert ended[0].data["state"] == "released"
    assert "longest" in ended[0].data["reason"]
    assert len(_calls(aioclient_mock, "POST", "/release")) == 1
    assert keeper.held == []
    await hass.config_entries.async_unload(entry.entry_id)


async def test_a_lease_the_broker_expired_is_reported_and_dropped(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.post(f"{BROKER}/leases", json=GRANTED)
    aioclient_mock.post(
        f"{BROKER}/leases/abc/heartbeat", status=404, json={"detail": "no live lease 'abc': re-attach with resume"}
    )
    ended = async_capture_events(hass, "argus_iris_lease_ended")
    await _acquire(hass)
    await _until(lambda: bool(ended))
    assert ended[0].data["state"] == "expired"
    assert "no live lease" in ended[0].data["reason"]
    assert entry.runtime_data.leases.held == []
    await hass.config_entries.async_unload(entry.entry_id)


async def test_a_yield_request_is_passed_on_once_and_the_lease_is_kept(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.post(f"{BROKER}/leases", json=GRANTED)
    aioclient_mock.post(
        f"{BROKER}/leases/abc/heartbeat", json=BEAT | {"yield_requested": True, "reason": "stalled: no GPU activity"}
    )
    aioclient_mock.post(f"{BROKER}/leases/abc/release", json=GRANTED | {"state": "released"})
    asked = async_capture_events(hass, "argus_iris_lease_yield_requested")
    await _acquire(hass)
    await _until(lambda: len(_calls(aioclient_mock, "POST", "/heartbeat")) >= 3)
    assert len(asked) == 1
    assert asked[0].data["reason"] == "stalled: no GPU activity"
    assert entry.runtime_data.leases.held[0]["state"] == "granted"
    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("how", ["unload", "stop"])
async def test_unloading_or_stopping_gives_everything_back(hass: HomeAssistant, aioclient_mock, how: str) -> None:
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.post(f"{BROKER}/leases", json=QUEUED)
    aioclient_mock.get(f"{BROKER}/leases/abc?wait_s=0", json=QUEUED)
    aioclient_mock.post(f"{BROKER}/leases/abc/release", json=QUEUED | {"state": "released"})
    await _acquire(hass)
    if how == "unload":
        await hass.config_entries.async_unload(entry.entry_id)
    else:
        await hass.async_stop()
    (release,) = _calls(aioclient_mock, "POST", "/release")
    assert release[2] == {"outcome": "cancelled"}  # it was still queued


async def test_a_dropped_connection_does_not_drop_the_lease(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.post(f"{BROKER}/leases", json=GRANTED)
    aioclient_mock.post(f"{BROKER}/leases/abc/heartbeat", exc=TimeoutError())
    aioclient_mock.post(f"{BROKER}/leases/abc/release", json=GRANTED | {"state": "released"})
    await _acquire(hass)
    await _until(lambda: len(_calls(aioclient_mock, "POST", "/heartbeat")) >= 3)
    assert entry.runtime_data.leases.held[0]["lease_id"] == "abc"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_the_actions_need_a_token_and_pass_on_a_refusal(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock, token=None)
    with pytest.raises(ServiceValidationError):
        await _acquire(hass)
    await hass.config_entries.async_unload(entry.entry_id)


async def test_releasing_a_lease_the_broker_does_not_have_says_so(hass: HomeAssistant, aioclient_mock) -> None:
    entry = await _setup(hass, aioclient_mock)
    aioclient_mock.post(f"{BROKER}/leases/nope/release", status=404, json={"detail": "no lease 'nope'"})
    with pytest.raises(HomeAssistantError, match="no lease 'nope'"):
        await hass.services.async_call(DOMAIN, "release_lease", {"lease_id": "nope"}, blocking=True)
    await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("bad", [{"vram_mb": 0}, {"service": "Comfy UI"}, {"priority": "urgent"}, {"max_hold": {"days": 2}}])
async def test_a_request_the_broker_would_reject_is_caught_first(hass: HomeAssistant, aioclient_mock, bad: dict) -> None:
    import voluptuous as vol

    entry = await _setup(hass, aioclient_mock)
    with pytest.raises(vol.Invalid):
        await _acquire(hass, **bad)
    assert not _calls(aioclient_mock, "POST", "/leases")
    await hass.config_entries.async_unload(entry.entry_id)
