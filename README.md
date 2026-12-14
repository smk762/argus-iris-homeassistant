# Argus Iris for Home Assistant

A [Home Assistant](https://www.home-assistant.io/) integration for [argus-iris](https://github.com/smk762/argus-iris), the VRAM-aware GPU lease broker. It reads a broker on the LAN and exposes each GPU, the services holding VRAM on it, and the broker's queue.

The broker add-on (running the broker on Home Assistant OS) is a later issue. This repository is the integration.

## What it shows

One device per GPU node:

- VRAM used, free and total (MiB)
- Utilisation
- Host RAM available
- Whether the agent is reachable

Per service on that node: up, VRAM held, idle time, busy, pinned.

On the broker: queued leases, granted leases, admission mode (observe or enforce), and whether it is report-only.

State comes from the broker's `/events` stream. A poll once a minute covers a dropped stream, and a node removed from the broker, which the stream does not announce.

The caller token is optional. Without one the integration is read-only. With one, a token the broker rejects (or a broker that has no caller token set) starts a reauthentication, where the token can be replaced or left empty to go back to read-only. Warm, evict and lease actions are not in this version.

## Read surface

Setup refuses a broker that does not advertise read surface **1.x** at `/health` → `wire.read_surface_version`. That field is the compatibility promise from [argus-iris#155](https://github.com/smk762/argus-iris/issues/155): a minor version only adds, so any `1.<minor>` is accepted, and unknown fields, lease states and event kinds are ignored. The routes and fields the integration reads are listed at the top of `custom_components/argus_iris/api.py`.

A broker with no such field (0.3.0 and earlier), or with another major version, is rejected with a config-flow error. No released broker advertises it yet, so this integration will not set up until one with #155 ships.

A caller token is checked with `GET /auth/caller`, which is part of the same surface and changes nothing on the broker.

## Develop

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/ruff check .
.venv/bin/pytest
```

Tests run against Home Assistant 2026.10.4 via `pytest-homeassistant-custom-component` 0.13.375, on Python 3.14.
