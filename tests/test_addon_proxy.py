"""The add-on's ingress proxy, against a stand-in broker."""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "argus_iris_broker" / "rootfs" / "opt" / "iris-addon"))
from ingress_proxy import IngressProxy, is_operator_path, needs_operator  # noqa: E402

INGRESS = "172.30.32.2"


class _Body(httpx.AsyncByteStream):
    """A reply the proxy has to stream, as the real broker's is."""

    def __init__(self, *chunks: bytes) -> None:
        self._chunks = chunks

    async def __aiter__(self):
        for chunk in self._chunks:
            yield chunk


def _proxy(tmp_path: Path, seen: list[httpx.Request]) -> IngressProxy:
    (tmp_path / "caller-token").write_text("caller-secret\n")
    (tmp_path / "operator-token").write_text("operator-secret\n")

    def broker(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, stream=_Body(b"event: ready\n", b"data: {}\n\n"), headers={"X-Broker": "yes"})

    upstream = httpx.AsyncClient(transport=httpx.MockTransport(broker))
    return IngressProxy("http://127.0.0.1:8120", tmp_path, client=upstream)


def _browser(proxy: IngressProxy, peer: str = INGRESS) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=proxy, client=(peer, 5000)), base_url="http://ha.local:8123")


async def test_a_write_gets_the_caller_token_and_keeps_its_origin(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    async with _browser(_proxy(tmp_path, seen)) as browser:
        reply = await browser.post(
            "/residents/gpu0/ollama/llama3:8b/evict?mode=unload",
            headers={"Origin": "http://ha.local:8123", "Authorization": "Bearer typed-last-week"},
            content=b"{}",
        )
    assert reply.status_code == 200
    assert reply.headers["x-broker"] == "yes"
    assert reply.content == b"event: ready\ndata: {}\n\n"
    (request,) = seen
    assert request.url.raw_path == b"/residents/gpu0/ollama/llama3:8b/evict?mode=unload"
    assert request.headers.get_list("authorization") == ["Bearer caller-secret"]
    assert request.headers["origin"] == "http://ha.local:8123"
    assert request.headers["host"] == "ha.local:8123"
    assert request.content == b"{}"


async def test_operator_paths_get_the_operator_token(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    async with _browser(_proxy(tmp_path, seen)) as browser:
        await browser.get("/operator")
        await browser.put("/operator/nodes/gpu0", json={})
        await browser.get("/operators")
    assert [request.headers["authorization"] for request in seen] == [
        "Bearer operator-secret",
        "Bearer operator-secret",
        "Bearer caller-secret",
    ]
    assert is_operator_path(b"/operator/probe")
    assert not is_operator_path(b"/ui/operator")


async def test_only_the_ingress_peer_is_served(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    async with _browser(_proxy(tmp_path, seen), peer="172.30.33.7") as browser:
        reply = await browser.get("/ui/")
    assert reply.status_code == 403
    assert seen == []


async def test_before_the_broker_has_a_token_none_is_sent(tmp_path: Path) -> None:
    seen: list[httpx.Request] = []
    proxy = _proxy(tmp_path, seen)
    (tmp_path / "caller-token").unlink()
    async with _browser(proxy) as browser:
        await browser.get("/health", headers={"Authorization": "Bearer typed"})
    assert "authorization" not in seen[0].headers


async def test_a_broker_that_is_down_is_a_502(tmp_path: Path) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    proxy = IngressProxy("http://127.0.0.1:8120", tmp_path, client=httpx.AsyncClient(transport=httpx.MockTransport(down)))
    async with _browser(proxy) as browser:
        reply = await browser.get("/ui/")
    assert reply.status_code == 502


@pytest.mark.parametrize("option", ["enforce", "observe", "nonsense", None])
def test_the_entrypoint_writes_the_config_from_the_options(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, option: str | None) -> None:
    import json

    monkeypatch.setenv("IRIS_ADDON_DATA", str(tmp_path))
    sys.modules.pop("run", None)
    import run

    if option is not None:
        (tmp_path / "options.json").write_text(json.dumps({"admission": option}))
    text = run.write_config(run.read_options()).read_text()
    assert f"admission: {option if option in ('enforce', 'observe') else 'observe'}\n" in text
    assert "nodes: {}\n" in text


def test_forgetting_a_node_is_an_operators_step() -> None:
    assert needs_operator("DELETE", b"/nodes/gpu0")
    assert needs_operator("DELETE", b"/nodes/gpu0?x=1")
    assert needs_operator("POST", b"/operator/nodes/gpu0/approve")
    assert not needs_operator("GET", b"/nodes/gpu0")
    assert not needs_operator("GET", b"/nodes")
    assert not needs_operator("DELETE", b"/nodes/")
    assert not needs_operator("POST", b"/leases")


async def test_a_doubled_leading_slash_reaches_the_broker_as_one(tmp_path: Path) -> None:
    # Supervisor opened `<ingress>//ui/` while `ingress_entry` began with a slash; the broker 404s on `//ui/`.
    seen: list[httpx.Request] = []
    async with _browser(_proxy(tmp_path, seen)) as browser:
        reply = await browser.get("http://ha.local:8123//ui/")
        await browser.delete("http://ha.local:8123//nodes/gpu0")
    assert reply.status_code == 200
    first, second = seen
    assert first.url.raw_path == b"/ui/"
    assert second.url.raw_path == b"/nodes/gpu0"
    assert second.headers["authorization"] == "Bearer operator-secret"


def test_the_ingress_entry_is_relative_to_the_ingress_prefix() -> None:
    config = Path(__file__).parents[1] / "argus_iris_broker" / "config.yaml"
    (entry,) = [line.split(":", 1)[1].strip() for line in config.read_text().splitlines() if line.startswith("ingress_entry:")]
    assert entry == "ui/"


@pytest.mark.parametrize(
    ("port", "told"), [(8120, "http://192.0.2.4:8120"), (18120, "http://192.0.2.4:18120"), (None, "none")]
)
async def test_the_pairing_address_is_home_assistants_own_and_the_published_port(
    monkeypatch: pytest.MonkeyPatch, port: int | None, told: str
) -> None:
    import run

    def supervisor(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer sup"
        if request.url.path == "/addons/self/info":
            return httpx.Response(200, json={"data": {"network": {"8120/tcp": port}}})
        interfaces = [
            {"primary": False, "ipv4": {"address": ["198.51.100.7/24"]}},
            {"primary": True, "ipv4": {"address": ["192.0.2.4/24"]}},
        ]
        return httpx.Response(200, json={"data": {"interfaces": interfaces}})

    monkeypatch.setenv("SUPERVISOR_TOKEN", "sup")
    async with httpx.AsyncClient(transport=httpx.MockTransport(supervisor)) as client:
        assert await run.pairing_url(client) == told


@pytest.mark.parametrize("reply", [httpx.Response(403), httpx.Response(200, json={"data": []})])
async def test_a_supervisor_that_cannot_say_leaves_the_dashboard_to_guess(
    monkeypatch: pytest.MonkeyPatch, reply: httpx.Response
) -> None:
    import run

    monkeypatch.setenv("SUPERVISOR_TOKEN", "sup")
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: reply)) as client:
        assert await run.pairing_url(client) is None
