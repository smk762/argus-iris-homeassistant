"""The read-surface parser, with no Home Assistant."""

from __future__ import annotations

import pytest

from custom_components.argus_iris.api import (
    IrisUnknownSurfaceError,
    normalize_broker_url,
    read_sse,
    read_surface_version,
    service_facts,
    snapshot_from,
    surface_is_known,
)

from .broker import HEALTH, LEASES, NODE


def test_normalize_accepts_the_dashboard_path() -> None:
    assert normalize_broker_url("http://broker.local:8120/ui/") == "http://broker.local:8120"
    assert normalize_broker_url("https://broker.local") == "https://broker.local"


@pytest.mark.parametrize(
    "value",
    [
        "broker.local:8120",
        "ftp://broker.local",
        "http://user:secret@broker.local",
        "http://broker.local/nodes",
        "http://broker.local:8120?token=1",
    ],
)
def test_normalize_rejects_anything_but_an_origin(value: str) -> None:
    with pytest.raises(ValueError):
        normalize_broker_url(value)


def test_read_surface_version_is_the_wire_field() -> None:
    assert read_surface_version(HEALTH) == "1.0"
    assert read_surface_version({"wire": {}}) is None


@pytest.mark.parametrize(("version", "known"), [("1.0", True), ("1.7", True), ("2.0", False), ("1", False), ("1.x", False), (None, False)])
def test_any_minor_of_major_one_is_known(version: str | None, known: bool) -> None:
    assert surface_is_known(version) is known


def test_ready_drops_what_the_replay_left_out() -> None:
    snapshot = snapshot_from(HEALTH, [NODE, {"name": "gone"}], LEASES)
    snapshot.apply_ready({"mode": "observe-only", "report_only": True}, {"dragon"}, {"q1"})
    assert set(snapshot.nodes) == {"dragon"}
    assert set(snapshot.leases) == {"q1"}
    assert snapshot.admission == "observe"
    assert snapshot.report_only is True


def test_snapshot_keeps_active_leases_and_maps_admission() -> None:
    snapshot = snapshot_from(HEALTH, [NODE], LEASES)
    assert snapshot.broker_version == "0.4.0"
    assert snapshot.admission == "enforce"
    assert snapshot.report_only is False
    assert set(snapshot.leases) == {"q1", "g1"}
    assert snapshot.queued_leases == 1
    assert snapshot.granted_leases == 1


def test_observe_mode_and_a_missing_node_name() -> None:
    health = {**HEALTH, "mode": "observe-only", "report_only": True}
    snapshot = snapshot_from(health, [{"gpu": {}}], [])
    assert snapshot.admission == "observe"
    assert snapshot.report_only is True
    assert snapshot.nodes == {}


def test_service_facts_sum_residents() -> None:
    facts = service_facts(NODE, "comfy")
    assert facts == {"up": True, "vram_mb": 8000, "idle_s": 30, "busy": True, "pinned": True}
    assert service_facts(NODE, "missing") is None


def test_ended_lease_event_drops_it() -> None:
    snapshot = snapshot_from(HEALTH, [NODE], LEASES)
    assert snapshot.apply_event("lease", {"lease_id": "g1", "state": "released"})
    assert "g1" not in snapshot.leases
    assert snapshot.apply_event("node", {"name": "jarrah", "reachable": False, "services": []})
    assert "jarrah" in snapshot.nodes
    assert snapshot.apply_event("comment", {}) is False


def test_unknown_surface_carries_the_version() -> None:
    err = IrisUnknownSurfaceError("9")
    assert err.version == "9"


async def test_sse_keeps_objects_and_drops_keepalive() -> None:
    async def chunks():
        yield b"event: node\n"
        yield b'data: {"name": "dragon", "reachable": true}\n'
        yield b"\n"
        yield b": keepalive\n"
        yield b"\n"
        yield b"event: lease\n"
        yield b"data: not-json\n"
        yield b"\n"

    assert [item async for item in read_sse(chunks())] == [("node", {"name": "dragon", "reachable": True})]



async def test_sse_joins_a_line_split_across_reads() -> None:
    async def chunks():
        yield b'event: node\r\ndata: {"name": "dra'
        yield b'gon"}\r\n\r\nevent: lease\ndata: {"lease_id": "q1"}\n'
        yield b"\n"

    assert [item async for item in read_sse(chunks())] == [("node", {"name": "dragon"}), ("lease", {"lease_id": "q1"})]
