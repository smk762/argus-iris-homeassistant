"""Live broker state: the SSE stream, with a slow poll behind it."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, HomeAssistantError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    IrisAuthError,
    IrisClient,
    IrisConnectionError,
    IrisNotIrisError,
    IrisRefusedError,
    IrisTokenUnsetError,
    IrisUnknownSurfaceError,
    Snapshot,
)
from .const import (
    DOMAIN,
    EVENT_AGENT_UNREACHABLE,
    EVENT_LEASE_GRANTED,
    EVENT_LEASE_QUEUED,
    EVENT_RESIDENT_GONE,
    KNOWN_READ_SURFACE_MAJORS,
    POLL_INTERVAL,
)
from .leases import LeaseKeeper

_LOGGER = logging.getLogger(__name__)

_SSE_BACKOFF_START = 2
_SSE_BACKOFF_MAX = 60


class IrisCoordinator(DataUpdateCoordinator[Snapshot]):
    """Broker snapshot. SSE updates it; the poll interval repairs a dropped stream."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: IrisClient) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=POLL_INTERVAL)
        self.client = client
        self._entry = entry
        self._polling = False
        # What the stream did while a poll was in flight. The poll's snapshot
        # replaces the one it was done to, so it is done again.
        self._during_poll: list[Callable[[Snapshot], object]] = []
        # Names the stream has replayed since it opened; None once ``ready`` has ended the replay.
        self._replayed: tuple[set[str], set[str]] | None = None
        self.leases = LeaseKeeper(hass, entry, client, self._act)

    def start_stream(self) -> None:
        """Begin the event stream. Call after the first poll has filled ``data``.

        A background task so a dropped stream does not block Home Assistant startup,
        and so unloading the entry cancels it.
        """
        self._entry.async_create_background_task(self.hass, self._stream_loop(), name="argus_iris_events")

    async def _async_update_data(self) -> Snapshot:
        self._during_poll = []
        self._polling = True
        try:
            snapshot = await self.client.poll()
        except (IrisAuthError, IrisTokenUnsetError) as err:
            # Both end in the reauth form, where the token can be replaced or removed.
            raise ConfigEntryAuthFailed(
                "The caller token was rejected"
                if isinstance(err, IrisAuthError)
                else "This broker has no caller token set"
            ) from err
        except IrisUnknownSurfaceError as err:
            self._flag_newer_broker(err.version)
            raise ConfigEntryError(
                f"This broker's read surface ({err.version or 'missing'}) is not one this integration understands"
            ) from err
        except IrisNotIrisError as err:
            raise ConfigEntryError("That address is not an argus-iris broker") from err
        except IrisConnectionError as err:
            raise UpdateFailed(str(err)) from err
        finally:
            self._polling = False
        ir.async_delete_issue(self.hass, DOMAIN, self._newer_broker_issue)
        for change in self._during_poll:
            change(snapshot)
        self._during_poll = []
        return snapshot

    @property
    def _newer_broker_issue(self) -> str:
        return f"broker_newer_{self._entry.entry_id}"

    def _flag_newer_broker(self, version: str | None) -> None:
        """Raise a repair issue when the broker's read surface is a later major than this integration speaks.

        A broker with no version, or an unreadable one, is too old or not ours: the setup error says so.
        """
        major = (version or "").partition(".")[0]
        if not major.isdecimal() or int(major) <= max(int(known) for known in KNOWN_READ_SURFACE_MAJORS):
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._newer_broker_issue,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="broker_newer",
            translation_placeholders={"url": self.client.url, "version": version or ""},
        )

    async def async_warm(self, service_id: str, *, force: bool = False) -> dict[str, Any]:
        return await self._act(lambda: self.client.warm(service_id, force=force))

    async def async_evict(self, resident_id: str, *, mode: str = "auto") -> dict[str, Any]:
        return await self._act(lambda: self.client.evict(resident_id, mode=mode))

    async def _act(self, call: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
        """Run a write, and say why in words when the broker does not do it."""
        if not self.client.has_token:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_token")
        try:
            return await call()
        except IrisAuthError as err:
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="token_rejected") from err
        except IrisRefusedError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="refused", translation_placeholders={"reason": err.detail}
            ) from err
        except IrisConnectionError as err:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="unreachable") from err

    def _fire_for(self, kind: str, payload: dict[str, Any]) -> None:
        """Fire bus events for what this stream event changed, against the snapshot held before it."""
        held = self.data
        if held is None:
            return
        base = {"config_entry_id": self._entry.entry_id}
        if kind == "lease" and isinstance(payload.get("lease_id"), str):
            before = held.leases.get(payload["lease_id"])
            state = payload.get("state")
            event = None
            if state == "queued" and before is None:
                event = EVENT_LEASE_QUEUED
            elif state == "granted" and (before is None or before.get("state") != "granted"):
                event = EVENT_LEASE_GRANTED
            if event:
                keys = ("lease_id", "tenant", "kind", "target", "node", "vram_mb", "priority")
                self.hass.bus.async_fire(event, base | {key: payload.get(key) for key in keys})
        elif kind == "node" and isinstance(payload.get("name"), str):
            before = held.nodes.get(payload["name"])
            if before is None or not before.get("reachable"):
                return
            if not payload.get("reachable"):
                self.hass.bus.async_fire(
                    EVENT_AGENT_UNREACHABLE, base | {"node": payload["name"], "error": payload.get("error")}
                )
                return
            now = payload.get("residents")
            still = {item.get("id") for item in now if isinstance(item, dict)} if isinstance(now, list) else set()
            was = before.get("residents")
            for item in was if isinstance(was, list) else []:
                if isinstance(item, dict) and item.get("id") not in still:
                    keys = ("service", "model", "vram_mb")
                    self.hass.bus.async_fire(
                        EVENT_RESIDENT_GONE,
                        base | {"node": payload["name"], "resident": item.get("id")} | {key: item.get(key) for key in keys},
                    )

    async def apply_event(self, kind: str, payload: dict[str, Any]) -> None:
        """Fold one stream event into the current snapshot and tell entities."""
        change: Callable[[Snapshot], object]
        if kind == "ready":
            if self._replayed is None:
                return
            nodes, leases = self._replayed
            self._replayed = None

            def change(snapshot: Snapshot) -> bool:
                snapshot.apply_ready(payload, nodes, leases)
                return True
        else:
            self._fire_for(kind, payload)
            if self._replayed is not None:
                key = {"node": ("name", 0), "lease": ("lease_id", 1)}.get(kind)
                if key and isinstance(payload.get(key[0]), str):
                    self._replayed[key[1]].add(payload[key[0]])

            def change(snapshot: Snapshot) -> bool:
                return snapshot.apply_event(kind, payload)

        if self._polling:
            self._during_poll.append(change)
        current = self.data
        if current is None or not change(current):
            return
        self.async_set_updated_data(current)

    async def _stream_loop(self) -> None:
        delay = _SSE_BACKOFF_START

        async def opened() -> None:
            # The broker now replays its nodes and active leases, then says ``ready``.
            nonlocal delay
            delay = _SSE_BACKOFF_START
            self._replayed = (set(), set())

        while True:
            try:
                async for kind, payload in self.client.events(opened):
                    await self.apply_event(kind, payload)
            except asyncio.CancelledError:
                raise
            except Exception:
                _LOGGER.debug("event stream dropped; polling until it returns", exc_info=True)
            self._replayed = None
            await self.async_request_refresh()
            await asyncio.sleep(delay)
            delay = min(delay * 2, _SSE_BACKOFF_MAX)
