"""Entrypoint of the Argus Iris broker add-on.

1. As root: hand /data to the broker's user and drop to it. The Supervisor creates /data root-owned, the broker image
   runs as uid 8120, and the broker refuses a token file it does not own.
2. Write the broker's config from the add-on's options. Nodes and services are not in it: they are added in the
   dashboard's Manage tab and kept in /data.
3. Start the broker on :8120 and the ingress proxy on :8099, and stop when either does.
4. Tell the Supervisor where the broker is, so Home Assistant offers the integration with the URL and token filled in.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).parent))
from ingress_proxy import SUPERVISOR_INGRESS, IngressProxy, read_token  # noqa: E402

DATA = Path(os.environ.get("IRIS_ADDON_DATA", "/data"))
BROKER_PORT = 8120
INGRESS_PORT = int(os.environ.get("IRIS_ADDON_INGRESS_PORT", "8099"))
BROKER_UID = BROKER_GID = 8120
SUPERVISOR = "http://supervisor"
DISCOVERY_SERVICE = "argus_iris"


def log(message: str) -> None:
    print(f"[iris-addon] {message}", flush=True)


def drop_privileges() -> None:
    if os.geteuid() != 0:
        return
    for path in (DATA, *DATA.rglob("*")):
        os.chown(path, BROKER_UID, BROKER_GID, follow_symlinks=False)
    os.setgroups([])
    os.setgid(BROKER_GID)
    os.setuid(BROKER_UID)


def read_options() -> dict:
    try:
        options = json.loads((DATA / "options.json").read_text())
    except (OSError, ValueError):
        return {}
    return options if isinstance(options, dict) else {}


def write_config(options: dict) -> Path:
    admission = options.get("admission") if options.get("admission") in {"observe", "enforce"} else "observe"
    path = DATA / "iris.yaml"
    path.write_text(
        "# Written by the add-on at every start from its options. Do not edit: nodes and services are added in the\n"
        "# dashboard's Manage tab.\n"
        "nodes: {}\n"
        "services: []\n"
        f"admission: {admission}\n"
    )
    return path


async def pairing_url(client: httpx.AsyncClient) -> str | None:
    """Where a GPU machine reaches the broker: Home Assistant's own LAN address and the port published for 8120.

    ``none`` while the port is closed, and None where the Supervisor cannot say, which leaves the dashboard to guess.
    The dashboard cannot work this out itself: it is opened under whatever name reaches Home Assistant (#17).
    """
    supervisor_token = os.environ.get("SUPERVISOR_TOKEN")
    if not supervisor_token:
        return None
    headers = {"Authorization": f"Bearer {supervisor_token}"}

    async def data(path: str) -> dict:
        reply = await client.get(f"{SUPERVISOR}{path}", headers=headers)
        reply.raise_for_status()
        return reply.json()["data"]

    try:
        port = ((await data("/addons/self/info")).get("network") or {}).get(f"{BROKER_PORT}/tcp")
        if not port:
            return "none"
        for interface in (await data("/network/info"))["interfaces"]:
            addresses = (interface.get("ipv4") or {}).get("address") or []
            if interface.get("primary") and addresses:
                return f"http://{addresses[0].split('/')[0]}:{port}"
    except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError) as err:
        log(f"could not ask the Supervisor for the broker's LAN address: {err!r}")
    return None


async def announce() -> None:
    """Supervisor discovery: the integration's config flow gets the broker's address and caller token."""
    supervisor_token = os.environ.get("SUPERVISOR_TOKEN")
    if not supervisor_token:
        return
    headers = {"Authorization": f"Bearer {supervisor_token}"}
    async with httpx.AsyncClient(timeout=10) as client:
        caller_token = None
        for _ in range(60):  # the broker writes its token on its first start
            caller_token = read_token(DATA / "caller-token")
            if caller_token:
                break
            await asyncio.sleep(1)
        if not caller_token:
            log("the broker made no caller token: not announcing it to Home Assistant")
            return
        try:
            info = await client.get(f"{SUPERVISOR}/addons/self/info", headers=headers)
            info.raise_for_status()
            hostname = info.json()["data"]["hostname"]
            reply = await client.post(
                f"{SUPERVISOR}/discovery",
                headers=headers,
                json={
                    "service": DISCOVERY_SERVICE,
                    "config": {"host": hostname, "port": BROKER_PORT, "token": caller_token},
                },
            )
            reply.raise_for_status()
        except (httpx.HTTPError, KeyError, ValueError) as err:
            log(f"could not announce the broker to Home Assistant: {err!r}")
            return
    log(f"announced the broker to Home Assistant at {hostname}:{BROKER_PORT}")


async def main() -> int:
    import uvicorn  # in the broker image; not needed to test the rest of this file

    DATA.mkdir(parents=True, exist_ok=True)
    drop_privileges()
    options = read_options()
    config = write_config(options)
    env = os.environ | {
        "IRIS_CONFIG": str(config),
        "IRIS_STATE_DIR": str(DATA),
        "IRIS_GENERATE_CALLER_TOKEN": "1",
        # Lets the dashboard's writes through under whatever host name Home Assistant is opened with, and tells the
        # dashboard not to ask for a token. It grants nothing: the proxy below adds the tokens.
        "IRIS_INGRESS": "1",
        # Still /root after dropping privileges, where the broker would look for a settings file it cannot read.
        "HOME": str(DATA),
    }
    env.pop("SUPERVISOR_TOKEN", None)  # the broker has no use for it
    async with httpx.AsyncClient(timeout=10) as client:
        url = await pairing_url(client)
    if url:
        env["IRIS_PAIRING_URL"] = url  # read by brokers from 0.6.0; older ones ignore it
    if isinstance(options.get("agent_token"), str) and options["agent_token"].strip():
        env["IRIS_AGENT_TOKEN"] = options["agent_token"].strip()
    broker = await asyncio.create_subprocess_exec(
        "argus-iris", "serve", "--host", "0.0.0.0", "--port", str(BROKER_PORT), env=env
    )

    allowed = frozenset(filter(None, os.environ.get("IRIS_ADDON_INGRESS_PEERS", "").split(","))) or SUPERVISOR_INGRESS
    proxy = IngressProxy(f"http://127.0.0.1:{BROKER_PORT}", DATA, allowed=allowed)
    server = uvicorn.Server(uvicorn.Config(proxy, host="0.0.0.0", port=INGRESS_PORT, log_level="warning"))

    serving = asyncio.create_task(server.serve())  # uvicorn takes SIGTERM and returns
    exited = asyncio.create_task(broker.wait())
    announcing = asyncio.create_task(announce())
    await asyncio.wait({serving, exited}, return_when=asyncio.FIRST_COMPLETED)
    announcing.cancel()
    server.should_exit = True
    stopped_here = broker.returncode is None
    if stopped_here:
        broker.terminate()
    await asyncio.gather(serving, exited, announcing, return_exceptions=True)
    # A broker that stopped by itself is a failure the Supervisor should see; one this stopped is a clean exit.
    return 0 if stopped_here else (broker.returncode or 1)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
