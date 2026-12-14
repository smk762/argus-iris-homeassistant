"""The client against a real HTTP server: the event stream end to end."""

from __future__ import annotations

import json

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from custom_components.argus_iris.api import IrisClient, IrisConnectionError

from .broker import NODE


async def _events(request: web.Request) -> web.StreamResponse:
    resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
    await resp.prepare(request)
    body = f"event: node\ndata: {json.dumps(NODE)}\n\n: keepalive\n\n".encode()
    # Split mid-line, as a large node object arrives.
    await resp.write(body[:40])
    await resp.write(body[40:])
    await resp.write(b'event: lease\ndata: {"lease_id": "q1", "state": "queued"}\n\n')
    return resp


@pytest.mark.usefixtures("socket_enabled")
async def test_events_from_a_live_stream() -> None:
    app = web.Application()
    app.router.add_get("/events", _events)
    opened = 0

    async def on_open() -> None:
        nonlocal opened
        opened += 1

    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        client = IrisClient(session, str(server.make_url("")).rstrip("/"))
        got = [item async for item in client.events(on_open)]
    assert opened == 1
    assert got == [("node", NODE), ("lease", {"lease_id": "q1", "state": "queued"})]


@pytest.mark.usefixtures("socket_enabled")
async def test_a_stream_that_is_refused_is_a_connection_error() -> None:
    async with TestServer(web.Application()) as server, aiohttp.ClientSession() as session:
        client = IrisClient(session, str(server.make_url("")).rstrip("/"))
        with pytest.raises(IrisConnectionError):
            _ = [item async for item in client.events()]
