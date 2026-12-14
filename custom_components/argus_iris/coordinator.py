"""Live broker state: the SSE stream, with a slow poll behind it."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    IrisAuthError,
    IrisClient,
    IrisConnectionError,
    IrisNotIrisError,
    IrisTokenUnsetError,
    IrisUnknownSurfaceError,
    Snapshot,
)
from .const import DOMAIN, POLL_INTERVAL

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
        # Stream events that arrived while a poll was in flight. The poll's
        # snapshot replaces the one they were applied to, so they are applied again.
        self._during_poll: list[tuple[str, dict[str, Any]]] = []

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
            raise ConfigEntryError(
                f"This broker's read surface ({err.version or 'missing'}) is not one this integration understands"
            ) from err
        except IrisNotIrisError as err:
            raise ConfigEntryError("That address is not an argus-iris broker") from err
        except IrisConnectionError as err:
            raise UpdateFailed(str(err)) from err
        finally:
            self._polling = False
        for kind, payload in self._during_poll:
            snapshot.apply_event(kind, payload)
        self._during_poll = []
        return snapshot

    async def apply_event(self, kind: str, payload: dict[str, Any]) -> None:
        """Fold one stream event into the current snapshot and tell entities."""
        if self._polling:
            self._during_poll.append((kind, payload))
        current = self.data
        if current is None or not current.apply_event(kind, payload):
            return
        self.async_set_updated_data(current)

    async def _stream_loop(self) -> None:
        delay = _SSE_BACKOFF_START
        dropped = False

        async def opened() -> None:
            # A new stream replays nodes and active leases, and cannot say what
            # ended while it was down. The poll can.
            nonlocal delay, dropped
            delay = _SSE_BACKOFF_START
            if dropped:
                dropped = False
                await self.async_request_refresh()

        while True:
            try:
                async for kind, payload in self.client.events(opened):
                    await self.apply_event(kind, payload)
            except asyncio.CancelledError:
                raise
            except Exception:
                _LOGGER.debug("event stream dropped; polling until it returns", exc_info=True)
            dropped = True
            await self.async_request_refresh()
            await asyncio.sleep(delay)
            delay = min(delay * 2, _SSE_BACKOFF_MAX)
