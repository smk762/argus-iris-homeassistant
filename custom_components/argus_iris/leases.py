"""Leases taken from automations: keep them alive, and give them back.

Home Assistant starts the work and cannot see it, so three rules bound a lease taken here:

- **Home Assistant heartbeats.** The broker expires a lease whose caller stops beating; the caller here is Home
  Assistant, so it beats for as long as it runs. If it dies, the broker takes the lease back within ``LEASE_TTL_S``.
- **Every lease has a longest hold.** A heartbeat proves Home Assistant is alive, not that the work is still going
  (argus-iris ADR-0006), so a lease the automation never releases is released here once it has been held that long.
- **Nothing is kept across a restart.** Stopping Home Assistant or unloading the broker releases what is held. The
  script that took the lease does not survive a restart either, so nothing is left to give it back.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .api import IrisAuthError, IrisClient, IrisConnectionError, IrisRefusedError
from .const import ACTIVE_LEASE_STATES, EVENT_LEASE_ENDED, EVENT_LEASE_YIELD_REQUESTED

_LOGGER = logging.getLogger(__name__)

TENANT = "home-assistant"
LEASE_TTL_S = 60.0  # the broker expires the lease this long after the last heartbeat
BEAT_S = LEASE_TTL_S / 3
LONG_POLL_S = 20.0  # a queued lease nobody polls for 30 s is dropped by the broker
RETRY_S = 5.0
QUEUE_PAUSE_S = 1.0
SHUTDOWN_S = 5.0  # the longest stopping Home Assistant waits for the releases

_STATUS_KEYS = ("lease_id", "state", "node", "device", "base_url", "vram_mb", "position", "reason")

Act = Callable[[Callable[[], Awaitable[dict[str, Any]]]], Awaitable[dict[str, Any]]]


def summary(status: dict[str, Any]) -> dict[str, Any]:
    """What an automation is told about a lease."""
    return {key: status.get(key) for key in _STATUS_KEYS}


@dataclass
class HeldLease:
    lease_id: str
    name: str
    hold_s: float
    status: dict[str, Any]
    settled: asyncio.Event = field(default_factory=asyncio.Event)  # set once it is no longer queued
    yield_told: bool = False
    task: asyncio.Task[None] | None = None

    @property
    def state(self) -> str | None:
        state = self.status.get("state")
        return state if isinstance(state, str) else None


class LeaseKeeper:
    """The leases one broker's config entry holds."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: IrisClient, act: Act) -> None:
        self._hass = hass
        self._entry = entry
        self._client = client
        self._act = act
        self._held: dict[str, HeldLease] = {}

    @property
    def held(self) -> list[dict[str, Any]]:
        return [summary(lease.status) | {"name": lease.name} for lease in self._held.values()]

    async def async_acquire(
        self,
        *,
        vram_mb: int,
        target: str | None = None,
        node: str | None = None,
        priority: str | None = None,
        name: str = "",
        hold_s: float,
        wait_s: float = 0,
    ) -> dict[str, Any]:
        """Ask for VRAM. A busy GPU answers ``queued``, never an error; the lease keeps its place after this returns."""
        body: dict[str, Any] = {
            "tenant": TENANT,
            "caller": name,
            "vram_mb": vram_mb,
            "ttl_s": LEASE_TTL_S,
            "request_id": uuid.uuid4().hex,  # a retried request must not take a second lease
        }
        if target:
            body["target"] = target
        if node:
            body["constraints"] = {"node": node}
        if priority:
            body["priority"] = priority
        status = await self._act(lambda: self._client.request_lease(body))
        lease_id = status.get("lease_id")
        if not isinstance(lease_id, str) or status.get("state") not in ACTIVE_LEASE_STATES:
            return summary(status)  # refused: the reason is in the answer
        lease = HeldLease(lease_id, name, hold_s, status)
        if lease.state != "queued":
            lease.settled.set()
        self._held[lease_id] = lease
        lease.task = self._entry.async_create_background_task(
            self._hass, self._keep(lease), name=f"argus_iris_lease_{lease_id}"
        )
        if wait_s > 0 and not lease.settled.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(lease.settled.wait(), wait_s)
        return summary(lease.status)

    async def async_release(self, lease_id: str) -> dict[str, Any]:
        """Give a lease back, or give up a queued one. Works for a lease this integration does not hold too."""
        lease = self._held.pop(lease_id, None)
        queued = lease is not None and lease.state == "queued"
        if lease is not None and lease.task is not None:
            lease.task.cancel()
        return summary(await self._act(lambda: self._client.release_lease(lease_id, cancelled=queued)))

    async def async_release_all(self) -> None:
        """Give everything back; called when the entry unloads and when Home Assistant stops."""
        leases = list(self._held.values())
        self._held.clear()
        for lease in leases:
            if lease.task is not None:
                lease.task.cancel()
        if not leases:
            return
        calls = [self._client.release_lease(lease.lease_id, cancelled=lease.state == "queued") for lease in leases]
        try:
            async with asyncio.timeout(SHUTDOWN_S):
                await asyncio.gather(*calls, return_exceptions=True)
        except TimeoutError:
            _LOGGER.warning("the broker did not take back %d lease(s) in time; they expire on their own", len(leases))

    def _ended(self, lease: HeldLease, state: str, reason: str | None) -> None:
        """Tell automations a lease they held is gone without their releasing it."""
        self._hass.bus.async_fire(
            EVENT_LEASE_ENDED,
            {
                "config_entry_id": self._entry.entry_id,
                "lease_id": lease.lease_id,
                "name": lease.name,
                "state": state,
                "reason": reason,
            },
        )

    async def _keep(self, lease: HeldLease) -> None:
        """Poll while queued, heartbeat while granted, release at the longest hold."""
        loop = self._hass.loop
        release_at: float | None = None
        try:
            while True:
                try:
                    if lease.state == "queued":
                        lease.status = await self._client.lease_status(lease.lease_id, wait_s=LONG_POLL_S)
                        if lease.state == "queued":
                            await asyncio.sleep(QUEUE_PAUSE_S)  # in case something in between answers at once
                        continue
                    if lease.state != "granted":
                        self._ended(lease, lease.state or "unknown", lease.status.get("reason"))
                        return
                    lease.settled.set()
                    if release_at is None:
                        release_at = loop.time() + lease.hold_s
                    if loop.time() >= release_at:
                        await self._client.release_lease(lease.lease_id)
                        self._ended(lease, "released", f"held for {lease.hold_s:g} s, the longest it was taken for")
                        return
                    reply = await self._client.heartbeat(lease.lease_id)
                except IrisConnectionError:
                    await asyncio.sleep(RETRY_S)  # if this lasts, the broker expires the lease and says so below
                    continue
                except IrisRefusedError as err:
                    self._ended(lease, "expired", err.detail)
                    return
                except IrisAuthError:
                    self._entry.async_start_reauth(self._hass)
                    self._ended(lease, "expired", "the broker rejected the caller token")
                    return
                lease.status = lease.status | {"state": reply.get("state"), "reason": reply.get("reason")}
                if reply.get("yield_requested") and not lease.yield_told:
                    lease.yield_told = True
                    self._hass.bus.async_fire(
                        EVENT_LEASE_YIELD_REQUESTED,
                        {
                            "config_entry_id": self._entry.entry_id,
                            "lease_id": lease.lease_id,
                            "name": lease.name,
                            "reason": reply.get("reason"),
                        },
                    )
                if lease.state == "granted":
                    await asyncio.sleep(max(0.0, min(BEAT_S, release_at - loop.time())))
        finally:
            lease.settled.set()
            if self._held.get(lease.lease_id) is lease:
                del self._held[lease.lease_id]
