"""HTTP client for the vramstoker (formerly argus-iris) broker read surface.

Read surface major version 1 (the broker's ``docs/read-surface.md``), which
this integration will set up against. Unknown fields, lease states and event
kinds are ignored, as that document asks.

``GET /health``
    ``service`` is ``argus-iris`` or ``vramstoker``. ``version`` is the broker version, shown in
    the config flow. ``wire.read_surface_version`` is ``"1.<minor>"``. ``mode``
    is ``observe-only`` or ``admission``. ``report_only`` is a bool.

``GET /nodes``
    A list of node objects. Each has ``name``, ``reachable``, optional ``gpu``
    (``used_mb``, ``free_mb``, ``total_mb``, ``util_pct``, ``name``), optional
    ``host`` (``available_mb``), ``services`` (``id``, ``up``, ``queue_running``)
    and ``residents`` (``service``, ``vram_mb``, ``idle_s``, ``busy``,
    ``policy.pinned``).

``GET /leases``
    Active lease records. ``lease_id`` and ``state`` (``queued`` or ``granted``)
    are the fields the broker entities use. Any other state is not active.

``GET /events``
    Server-sent events. ``event: node`` carries one node object, ``event: lease``
    carries one lease record, and ``: keepalive`` is a comment. A lease whose
    state is no longer queued or granted has ended. On connect the broker
    replays every node and active lease, then sends one ``event: ready`` with
    ``mode`` and ``report_only``: a node or lease not replayed before it is gone.

``GET /auth/caller`` with the caller token
    Checks the token and changes nothing. 204: accepted. 401: rejected.
    403: the broker has no caller token.

Two writes, which are not part of the read surface but have stable status codes
and a ``detail`` that says why: ``POST /services/{id}/warm`` and
``POST /residents/{id}/evict``, both with the caller token. 401: bad token.
403: no caller token on the broker, or it is report-only. 404: unknown id.
409: refused (busy, no room). 422: that service cannot do it.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import aiohttp

from .const import (
    ACTIVE_LEASE_STATES,
    HEALTH_MODE_TO_ADMISSION,
    KNOWN_READ_SURFACE_MAJORS,
    READ_SURFACE_WIRE_KEY,
)

_REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=10)
# A warm waits for the service to come up, and an evict for the memory to come back.
_ACTION_TIMEOUT = aiohttp.ClientTimeout(total=180)
# The broker sends a comment every 15s. Drop the stream if nothing arrives.
_STREAM_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=45)


# What /health calls the broker. It was argus-iris before its 0.8.0, and still says so within read surface 1.
BROKER_SERVICES = ("argus-iris", "vramstoker")


class IrisError(Exception):
    """The broker could not be used."""


class IrisConnectionError(IrisError):
    """The broker did not answer."""


class IrisNotIrisError(IrisError):
    """The address answered, and it is not a vramstoker broker."""

    def __init__(self, service: str | None) -> None:
        self.service = service
        super().__init__(service or "")


class IrisUnknownSurfaceError(IrisError):
    """The broker's read-surface version is missing or not one we speak."""

    def __init__(self, version: str | None) -> None:
        self.version = version
        super().__init__(version or "missing")


class IrisAuthError(IrisError):
    """The caller token was rejected."""


class IrisTokenUnsetError(IrisError):
    """The broker has no caller token, so it cannot accept one."""


class IrisRefusedError(IrisError):
    """The broker answered a warm or an evict with a refusal. ``detail`` is its reason."""

    def __init__(self, status: int, detail: str) -> None:
        self.status = status
        self.detail = detail
        super().__init__(f"{status}: {detail}")


def normalize_broker_url(value: str) -> str:
    """Return the broker origin, accepting a pasted ``/ui/`` and nothing else."""
    raw = value.strip()
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise ValueError
    if parts.query or parts.fragment:
        raise ValueError
    path = parts.path.rstrip("/")
    if path not in {"", "/ui"}:
        raise ValueError
    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))


def read_surface_version(health: Mapping[str, Any]) -> str | None:
    """The advertised read-surface version, or None when the broker has none."""
    wire = health.get("wire")
    if not isinstance(wire, dict):
        return None
    version = wire.get(READ_SURFACE_WIRE_KEY)
    if not isinstance(version, str) or not version:
        return None
    return version


def surface_is_known(version: str | None) -> bool:
    """Whether a ``MAJOR.MINOR`` read-surface version has a major this integration speaks."""
    if not version:
        return False
    major, dot, minor = version.partition(".")
    return major in KNOWN_READ_SURFACE_MAJORS and bool(dot) and minor.isdecimal()


@dataclass
class Snapshot:
    """One consistent read of the broker."""

    broker_version: str
    admission: str | None
    report_only: bool
    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    leases: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def queued_leases(self) -> int:
        return sum(1 for rec in self.leases.values() if rec.get("state") == "queued")

    @property
    def granted_leases(self) -> int:
        return sum(1 for rec in self.leases.values() if rec.get("state") == "granted")

    def apply_event(self, kind: str, payload: Mapping[str, Any]) -> bool:
        """Fold one SSE event into this snapshot. Return whether it changed state."""
        if kind == "node":
            name = payload.get("name")
            if not isinstance(name, str) or not name:
                return False
            self.nodes[name] = dict(payload)
            return True
        if kind == "lease":
            lease_id = payload.get("lease_id")
            if not isinstance(lease_id, str) or not lease_id:
                return False
            if payload.get("state") in ACTIVE_LEASE_STATES:
                self.leases[lease_id] = dict(payload)
            else:
                self.leases.pop(lease_id, None)
            return True
        return False

    def apply_ready(self, payload: Mapping[str, Any], nodes: set[str], leases: set[str]) -> None:
        """End a connect replay: keep only what it replayed, and take the broker's mode."""
        self.nodes = {name: node for name, node in self.nodes.items() if name in nodes}
        self.leases = {lease_id: rec for lease_id, rec in self.leases.items() if lease_id in leases}
        if payload.get("mode") in HEALTH_MODE_TO_ADMISSION:
            self.admission = HEALTH_MODE_TO_ADMISSION[payload["mode"]]
        if isinstance(payload.get("report_only"), bool):
            self.report_only = payload["report_only"]


def snapshot_from(health: Mapping[str, Any], nodes: Any, leases: Any) -> Snapshot:
    """Build a snapshot from the three polled routes."""
    node_map: dict[str, dict[str, Any]] = {}
    if isinstance(nodes, list):
        for node in nodes:
            if isinstance(node, dict) and isinstance(node.get("name"), str):
                node_map[node["name"]] = node
    lease_map: dict[str, dict[str, Any]] = {}
    if isinstance(leases, list):
        for rec in leases:
            if (
                isinstance(rec, dict)
                and isinstance(rec.get("lease_id"), str)
                and rec.get("state") in ACTIVE_LEASE_STATES
            ):
                lease_map[rec["lease_id"]] = rec
    version = health.get("version")
    return Snapshot(
        broker_version=version if isinstance(version, str) else "",
        admission=HEALTH_MODE_TO_ADMISSION.get(health.get("mode")),
        report_only=bool(health.get("report_only")),
        nodes=node_map,
        leases=lease_map,
    )


def service_facts(node: Mapping[str, Any], service_id: str) -> dict[str, Any] | None:
    """Up, VRAM held, idle, busy and pinned for one service on one node.

    VRAM held is the sum of that service's residents. Idle is the smallest
    ``idle_s`` among them (the one used most recently). Busy is a resident
    reporting work, or a service queue that is running. Pinned is any resident
    whose policy says so.
    """
    services = node.get("services")
    if not isinstance(services, list):
        return None
    service = next((item for item in services if isinstance(item, dict) and item.get("id") == service_id), None)
    if service is None:
        return None
    residents = node.get("residents")
    held = (
        [item for item in residents if isinstance(item, dict) and item.get("service") == service_id]
        if isinstance(residents, list)
        else []
    )
    idles = [item["idle_s"] for item in held if isinstance(item.get("idle_s"), (int, float))]
    running = service.get("queue_running")
    return {
        "up": bool(service.get("up")),
        "vram_mb": sum(int(item.get("vram_mb") or 0) for item in held),
        "idle_s": min(idles) if idles else None,
        "busy": any(item.get("busy") for item in held) or (isinstance(running, int) and running > 0),
        "pinned": any(isinstance(item.get("policy"), dict) and item["policy"].get("pinned") for item in held),
    }


def residents_of(node: Mapping[str, Any], service_id: str) -> list[dict[str, Any]]:
    """The residents one service holds on one node."""
    residents = node.get("residents")
    if not isinstance(residents, list):
        return []
    return [item for item in residents if isinstance(item, dict) and item.get("service") == service_id]


def service_adapter(node: Mapping[str, Any], service_id: str) -> str | None:
    services = node.get("services")
    if not isinstance(services, list):
        return None
    for item in services:
        if isinstance(item, dict) and item.get("id") == service_id:
            adapter = item.get("adapter")
            return adapter if isinstance(adapter, str) else None
    return None


def service_ids(node: Mapping[str, Any]) -> list[str]:
    services = node.get("services")
    if not isinstance(services, list):
        return []
    return [item["id"] for item in services if isinstance(item, dict) and isinstance(item.get("id"), str)]


async def read_sse(chunks: AsyncIterator[bytes]) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """Parse an SSE byte stream into ``(event name, JSON object)`` pairs.

    Chunks need not end on a line: a node object can be larger than one read.
    Comments (a line starting with ``:``) are the broker's keepalive and are
    discarded. A data payload that is not a JSON object is discarded too.
    """
    event_name = "message"
    data: list[str] = []
    buffer = b""
    async for chunk in chunks:
        buffer += chunk
        *lines, buffer = buffer.split(b"\n")
        for raw in lines:
            line = raw.decode("utf-8", "replace").rstrip("\r")
            if line == "":
                if data:
                    payload = _json_object("\n".join(data))
                    if payload is not None:
                        yield event_name, payload
                event_name = "message"
                data = []
                continue
            if line.startswith(":"):
                continue
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "event":
                event_name = value
            elif field == "data":
                data.append(value)


def _detail(body: Any) -> str | None:
    """The reason in a FastAPI error body: a string, or a list of validation messages."""
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, str):
        return detail
    if isinstance(detail, list):
        parts = [item["msg"] for item in detail if isinstance(item, dict) and isinstance(item.get("msg"), str)]
        return "; ".join(parts) or None
    return None


def _json_object(raw: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if isinstance(parsed, dict):
        return parsed
    return None


class IrisClient:
    """The broker routes this integration uses. The token is sent only to /auth/caller and the write routes."""

    def __init__(self, session: aiohttp.ClientSession, url: str, token: str | None = None) -> None:
        self._session = session
        self.url = url
        self._token = token

    def _url(self, path: str) -> str:
        return f"{self.url}{path}"

    @property
    def has_token(self) -> bool:
        return bool(self._token)

    async def warm(self, service_id: str, *, force: bool = False) -> dict[str, Any]:
        """Bring a service up and warm. ``force`` warms it although the node has no room."""
        return await self._post(f"/services/{quote(service_id, safe='')}/warm", {"force": "true"} if force else {})

    async def evict(self, resident_id: str, *, mode: str = "auto") -> dict[str, Any]:
        """Free a resident's VRAM. A resident id is ``node/service[/model]``, slashes and all."""
        return await self._post(f"/residents/{quote(resident_id, safe='/')}/evict", {"mode": mode})

    async def request_lease(self, body: dict[str, Any]) -> dict[str, Any]:
        """Ask for a lease. The answer's ``state`` is ``queued`` when the GPU is busy; that is not an error."""
        return await self._post("/leases", {}, body)

    async def heartbeat(self, lease_id: str) -> dict[str, Any]:
        """Keep a granted lease alive. A lease the broker no longer has is refused with 404."""
        return await self._post(f"/leases/{quote(lease_id, safe='')}/heartbeat", {})

    async def release_lease(self, lease_id: str, *, cancelled: bool = False) -> dict[str, Any]:
        """Give a lease back. ``cancelled`` for one that was still queued."""
        body = {"outcome": "cancelled"} if cancelled else None
        return await self._post(f"/leases/{quote(lease_id, safe='')}/release", {}, body)

    async def lease_status(self, lease_id: str, *, wait_s: float = 0) -> dict[str, Any]:
        """A lease's state. With ``wait_s`` the broker holds the answer until a queued lease changes."""
        path = f"/leases/{quote(lease_id, safe='')}"
        try:
            async with self._session.get(
                self._url(path),
                params={"wait_s": f"{wait_s:g}"},
                timeout=aiohttp.ClientTimeout(total=wait_s + 10),
            ) as resp:
                try:
                    body = await resp.json(content_type=None)
                except ValueError:
                    body = None
                if resp.status == 200 and isinstance(body, dict):
                    return body
                if resp.status == 404:
                    raise IrisRefusedError(resp.status, _detail(body) or "the broker no longer has this lease")
                raise IrisConnectionError(f"{path} returned {resp.status}")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise IrisConnectionError(f"{path} failed") from err

    async def _post(self, path: str, params: dict[str, str], body: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            async with self._session.post(
                self._url(path),
                params=params,
                json=body,
                headers={"Authorization": f"Bearer {self._token or ''}"},
                timeout=_ACTION_TIMEOUT,
            ) as resp:
                try:
                    body = await resp.json(content_type=None)
                except ValueError:
                    body = None
                if resp.status == 200:
                    return body if isinstance(body, dict) else {}
                if resp.status == 401:
                    raise IrisAuthError
                raise IrisRefusedError(resp.status, _detail(body) or f"HTTP {resp.status}")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise IrisConnectionError(f"{path} failed") from err

    async def poll(self) -> Snapshot:
        """Read health, nodes and leases, and check the caller token when one is stored.

        Health is checked first, so a wrong host is reported as "not iris" or an
        unknown read surface rather than as a rejected token.
        """
        health = await self._get_json("/health")
        self._check_health(health)
        nodes, leases = await asyncio.gather(self._get_json("/nodes"), self._get_json("/leases"))
        if self._token:
            await self.check_token()
        return snapshot_from(health, nodes, leases)

    async def events(
        self, on_open: Callable[[], Awaitable[None]] | None = None
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        """Yield stream events. ``on_open`` runs once the broker has accepted the stream."""
        try:
            async with self._session.get(
                self._url("/events"),
                timeout=_STREAM_TIMEOUT,
                headers={"Accept": "text/event-stream"},
            ) as resp:
                if resp.status != 200:
                    raise IrisConnectionError(f"/events returned {resp.status}")
                if on_open is not None:
                    await on_open()
                async for kind, payload in read_sse(resp.content.iter_any()):
                    yield kind, payload
        except (aiohttp.ClientError, TimeoutError) as err:
            raise IrisConnectionError("event stream failed") from err

    async def check_token(self) -> None:
        """Raise when the stored caller token is rejected or the broker has none."""
        if not self._token:
            return
        try:
            async with self._session.get(
                self._url("/auth/caller"),
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=_REQUEST_TIMEOUT,
            ) as resp:
                if resp.status == 401:
                    raise IrisAuthError
                if resp.status == 403:
                    raise IrisTokenUnsetError
                if resp.status != 204:
                    raise IrisConnectionError(f"token check returned {resp.status}")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise IrisConnectionError("token check failed") from err

    async def _get_json(self, path: str) -> Any:
        try:
            async with self._session.get(self._url(path), timeout=_REQUEST_TIMEOUT) as resp:
                if resp.status != 200:
                    raise IrisConnectionError(f"{path} returned {resp.status}")
                try:
                    return await resp.json(content_type=None)
                except ValueError as err:  # not JSON, or not text
                    raise IrisConnectionError(f"{path} was not JSON") from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise IrisConnectionError(f"{path} failed") from err

    @staticmethod
    def _check_health(health: Any) -> None:
        if not isinstance(health, dict):
            raise IrisConnectionError("/health was not an object")
        service = health.get("service")
        if service not in BROKER_SERVICES:
            raise IrisNotIrisError(service if isinstance(service, str) else None)
        version = read_surface_version(health)
        if not surface_is_known(version):
            raise IrisUnknownSurfaceError(version)

