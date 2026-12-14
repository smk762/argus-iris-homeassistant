"""Broker payloads the tests serve."""

from __future__ import annotations

from typing import Any

BROKER = "http://broker.local:8120"

HEALTH: dict[str, Any] = {
    "service": "argus-iris",
    "version": "0.4.0",
    "status": "ok",
    "wire": {"read_surface_version": "1.0", "lease_version": "1.1"},
    "mode": "admission",
    "report_only": False,
}

NODE: dict[str, Any] = {
    "name": "dragon",
    "reachable": True,
    "gpu": {"index": 0, "name": "NVIDIA GeForce RTX 3090", "used_mb": 8000, "free_mb": 16000, "total_mb": 24576, "util_pct": 42},
    "host": {"total_mb": 64000, "available_mb": 12000},
    "services": [{"id": "comfy", "up": True, "queue_running": 0}],
    "residents": [
        {
            "id": "dragon/comfy/sdxl",
            "service": "comfy",
            "vram_mb": 7000,
            "idle_s": 90,
            "busy": False,
            "policy": {"pinned": True},
        },
        {
            "id": "dragon/comfy/refiner",
            "service": "comfy",
            "vram_mb": 1000,
            "idle_s": 30,
            "busy": True,
            "policy": {"pinned": False},
        },
    ],
}

LEASES: list[dict[str, Any]] = [
    {"lease_id": "q1", "state": "queued"},
    {"lease_id": "g1", "state": "granted"},
    {"lease_id": "old", "state": "released"},
]
