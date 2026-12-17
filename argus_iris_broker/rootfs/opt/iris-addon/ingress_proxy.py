"""The add-on's ingress proxy: Home Assistant has authenticated the user, so this adds the broker's tokens.

Home Assistant's ingress lets only a signed-in administrator reach this add-on (``panel_admin``), and the Supervisor's
ingress proxy is the only peer this listens to. The broker's own rules do not change: every write still needs a bearer
token, and its cross-site write guard still sees the browser's ``Origin``, which this passes through untouched. All
this does is put the right token on each request:

* a path under ``/operator`` gets the operator token, and so does forgetting a node (``DELETE /nodes/{name}``,
  an operator's step since broker 0.5.0);
* every other request gets the caller token.

Whatever ``Authorization`` the browser sent is dropped, so a token typed into the dashboard on another day cannot
ride along beside the real one. The tokens never leave this container: they go only to the broker on localhost.

It is a bare ASGI application so it needs nothing the broker image does not already have (httpx and uvicorn).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx

# The Supervisor's ingress proxy. Nothing else on the add-on network may use the tokens.
SUPERVISOR_INGRESS = frozenset({"172.30.32.2"})

# Hop-by-hop headers, the length httpx works out again, and the header this proxy owns.
_DROP_REQUEST = frozenset({b"authorization", b"connection", b"keep-alive", b"content-length", b"transfer-encoding"})
_DROP_RESPONSE = frozenset({b"connection", b"keep-alive", b"transfer-encoding"})

Send = Callable[[dict[str, Any]], Awaitable[None]]
Receive = Callable[[], Awaitable[dict[str, Any]]]


def read_token(path: Path) -> str | None:
    """The token the broker generated, or None until it has (its first start writes the file)."""
    try:
        return path.read_text().strip() or None
    except OSError:
        return None


def is_operator_path(path: bytes) -> bool:
    return path == b"/operator" or path.startswith(b"/operator/")


def needs_operator(method: str, path: bytes) -> bool:
    """Whether the broker checks this request against the operator token, not the caller token."""
    path = path.split(b"?", 1)[0]
    if is_operator_path(path):
        return True
    # Forgetting an announced node. Reading /nodes and /nodes/{name} stays a caller's.
    return method == "DELETE" and path.startswith(b"/nodes/") and len(path) > len(b"/nodes/")


class IngressProxy:
    def __init__(
        self,
        upstream: str,
        state_dir: Path,
        *,
        allowed: frozenset[str] = SUPERVISOR_INGRESS,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._upstream = upstream.rstrip("/")
        self._state_dir = state_dir
        self._allowed = allowed
        # No read timeout: /events is a stream that is quiet for 15 seconds at a time.
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(10, read=None))

    async def __call__(self, scope: dict[str, Any], receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._lifespan(receive, send)
            return
        if scope["type"] != "http":
            return  # the dashboard uses no websocket
        peer = scope.get("client")
        if not peer or peer[0] not in self._allowed:
            await _plain(send, 403, b"only Home Assistant's ingress may use this port\n")
            return

        path: bytes = scope.get("raw_path") or scope["path"].encode()
        # Supervisor joins its ingress prefix and `ingress_entry` with a slash, so an entry that starts with one arrives as
        # `//ui/`, which the broker answers 404. One leading slash, before the token is chosen by path.
        path = b"/" + path.lstrip(b"/")
        token = read_token(self._state_dir / ("operator-token" if needs_operator(scope["method"], path) else "caller-token"))
        headers = [(name, value) for name, value in scope["headers"] if name.lower() not in _DROP_REQUEST]
        if token:
            headers.append((b"authorization", f"Bearer {token}".encode()))
        url = self._upstream + path.decode("latin-1")
        if scope.get("query_string"):
            url += "?" + scope["query_string"].decode("latin-1")

        body = b""
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body += message.get("body", b"")
            if not message.get("more_body"):
                break

        request = self._client.build_request(scope["method"], url, headers=headers, content=body or None)
        try:
            response = await self._client.send(request, stream=True)
        except httpx.HTTPError:
            await _plain(send, 502, b"the broker did not answer\n")
            return
        try:
            await self._relay(response, receive, send)
        finally:
            await response.aclose()

    async def _relay(self, response: httpx.Response, receive: Receive, send: Send) -> None:
        """Send the broker's reply as it arrives, and stop when the browser goes: /events never ends by itself."""

        async def pump() -> None:
            kept = [(name, value) for name, value in response.headers.raw if name.lower() not in _DROP_RESPONSE]
            await send({"type": "http.response.start", "status": response.status_code, "headers": kept})
            async for chunk in response.aiter_raw():
                await send({"type": "http.response.body", "body": chunk, "more_body": True})
            await send({"type": "http.response.body", "body": b""})

        async def gone() -> None:
            while (await receive())["type"] != "http.disconnect":
                pass

        tasks = {asyncio.ensure_future(pump()), asyncio.ensure_future(gone())}
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            task.result()

    async def _lifespan(self, receive: Receive, send: Send) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await self._client.aclose()
                await send({"type": "lifespan.shutdown.complete"})
                return


async def _plain(send: Send, status: int, body: bytes) -> None:
    await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"text/plain")]})
    await send({"type": "http.response.body", "body": body})
