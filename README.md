# vramstoker for Home Assistant

A [Home Assistant](https://www.home-assistant.io/) integration for [vramstoker](https://github.com/smk762/vramstoker) (formerly argus-iris), the VRAM-aware GPU lease broker. It reads a broker on the LAN and exposes each GPU, the services holding VRAM on it, and the broker's queue.

The integration's domain, its `argus_iris.*` actions and `argus_iris_*` events, and the add-on's slug keep the old name, so existing setups and automations carry on unchanged. Brokers from before the rename work too.

This repository holds two things:

- the **integration** (`custom_components/argus_iris`), installed through HACS, for a broker anywhere on the LAN;
- the **broker add-on** (`argus_iris_broker`), for running the broker itself on Home Assistant OS when there is no other always-on machine. See [Broker add-on](#broker-add-on).

## Install

The integration installs through [HACS](https://hacs.xyz/) as a custom repository.

[![Open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=smk762&repository=argus-iris-homeassistant&category=integration)

1. Use the button above, or in HACS open the menu, choose **Custom repositories**, and add `https://github.com/smk762/argus-iris-homeassistant` with the type **Integration**.
2. Download **vramstoker** and restart Home Assistant.
3. Add the integration and enter the broker URL (`http://host:8120`).

[![Add the vramstoker integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=argus_iris)

A caller token is optional. `vramstoker token` (`argus-iris token` before 0.8.0) prints it where the broker runs. Without one the integration only reads.

Without HACS, copy `custom_components/argus_iris` from this repository into Home Assistant's `/config/custom_components/` (through the SSH or Samba add-on, say) and restart. Update it the same way.

**Home Assistant on its own VLAN or subnet.** Home Assistant must reach the broker's port, and a broker on another network will not be offered by itself, because zeroconf does not cross subnets: add the integration and type the URL. Allow Home Assistant to the broker's port only, and send the caller token across the boundary only inside TLS (a reverse proxy on 443). [vramstoker in Home Assistant](https://github.com/smk762/vramstoker/blob/dev/docs/home-assistant.md#home-assistant-on-its-own-network) has the connections each layout needs.

Home Assistant also offers the integration by itself in two cases, and sets nothing up until you confirm:

- the [broker add-on](#broker-add-on) is running, which fills in the address and the caller token;
- a broker on the network advertises `_vramstoker._tcp` or `_argus-iris._tcp` over zeroconf, which fills in the address only. The broker does this from 0.4.0 when it is started with `VRAMSTOKER_ZEROCONF=1` (`IRIS_ZEROCONF=1` before 0.8.0) on an address the LAN can reach.

## What it shows

One device per GPU node:

- VRAM used, free and total (MiB)
- Utilisation
- Host RAM available
- Whether the agent is reachable

Per service on that node: up, VRAM held, idle time, busy, pinned.

On the broker: queued leases, granted leases, admission mode (observe or enforce), and whether it is report-only.

State comes from the broker's `/events` stream. A poll once a minute covers a dropped stream, and a node removed from the broker, which the stream does not announce.

The caller token is optional. Without one the integration is read-only. With one, a token the broker rejects (or a broker that has no caller token set) starts a reauthentication, where the token can be replaced or left empty to go back to read-only.

## Actions and buttons

These need a caller token. Without one the buttons are not created, and the actions fail with a message that says so.

| Action | Fields | What it does |
|---|---|---|
| `argus_iris.warm` | `service`, `force` | Starts the service if it is down and loads it onto the GPU. `force` warms it although the broker says there is no room. |
| `argus_iris.evict` | `resident`, `mode` | Frees the VRAM one resident holds. `mode` is `auto` (the default), `evict` (move it to the CPU) or `unload`. |

A `resident` is `node/service`, or `node/service/model` for Ollama, as the broker's dashboard shows it. Both actions take `config_entry_id` when more than one broker is set up, and both return what the broker did as response data.

Each service also gets two buttons on its GPU's device: **warm**, and **unload**, which frees every resident the service holds. Ollama has no warm button: the broker warms an Ollama model through a lease that names it.

When the broker refuses, the error is its reason, for example "The broker refused: this broker is report-only (VRAMSTOKER_REPORT_ONLY): it never acts" or "The broker refused: comfyui is busy (1): nothing was done; retry after the work finishes".

## Holding VRAM from an automation

A lease reserves VRAM with the broker for something Home Assistant starts and the broker cannot see, such as a script on the GPU machine. Both actions need a caller token.

| Action | Fields | What it does |
|---|---|---|
| `argus_iris.acquire_lease` | `vram_mb`, and optionally `service`, `node`, `priority`, `name`, `max_hold`, `wait` | Asks for `vram_mb` MiB. Returns `lease_id`, `state`, `node`, `device`, `base_url`, `position` and `reason`. |
| `argus_iris.release_lease` | `lease_id` | Gives the lease back, or gives up one that is still queued. |

- **A busy GPU is not an error.** The answer's `state` is `granted`, `queued` or `refused`, and `reason` says why. A queued lease keeps its place after the action returns; `argus_iris_lease_granted` fires when its turn comes. `wait` (up to 5 minutes) holds the answer until then.
- **Home Assistant keeps the lease alive.** It sends the broker's heartbeats for as long as it runs. If Home Assistant crashes, the broker takes the lease back within a minute.
- **Every lease has a longest hold.** `max_hold` (default 10 minutes, at most 24 hours) counts from the grant. A lease still held then is released and `argus_iris_lease_ended` fires. A heartbeat only shows that Home Assistant is running, not that the work is, so a lease an automation forgets must not hold the GPU for ever.
- **Nothing survives a restart.** Stopping or restarting Home Assistant, or reloading the integration, releases every lease it holds. The script that took the lease does not survive a restart either.
- **`service`** names what the memory is for: a service id (`comfyui`) or `ollama:<model>`. `base_url` in the answer is then the service to call. Left empty, the lease is for a process outside the broker's services.

```yaml
script:
  night_render:
    sequence:
      - action: argus_iris.acquire_lease
        data:
          vram_mb: 12000
          name: Night render
          priority: batch
          max_hold: "02:00:00"
          wait: "00:05:00"
        response_variable: lease
      - if: "{{ lease.state == 'granted' }}"
        then:
          - action: shell_command.start_render
          - action: argus_iris.release_lease
            data:
              lease_id: "{{ lease.lease_id }}"
```

## Events

The integration fires these on the Home Assistant event bus. The broker has no such events: each is the difference between one stream update and the last, so nothing fires for changes made while the stream was down.

| Event | Fires when | Data |
|---|---|---|
| `argus_iris_lease_queued` | A lease starts waiting. | `lease_id`, `tenant`, `kind`, `target`, `node`, `vram_mb`, `priority` |
| `argus_iris_lease_granted` | A lease is granted, at once or after waiting. | The same. |
| `argus_iris_resident_gone` | A resident no longer holds VRAM. | `node`, `resident`, `service`, `model`, `vram_mb` |
| `argus_iris_agent_unreachable` | A node's agent stops answering. | `node`, `error` |
| `argus_iris_lease_ended` | A lease taken with `acquire_lease` ended without `release_lease`: it reached `max_hold`, or the broker expired or refused it. | `lease_id`, `name`, `state`, `reason` |
| `argus_iris_lease_yield_requested` | The broker asks a lease taken with `acquire_lease` to finish, because it shows no GPU activity and other work is waiting. The lease is kept; releasing it is up to the automation. | `lease_id`, `name`, `reason` |

`argus_iris_resident_gone` fires whatever the cause: an evict, idle-kill, the service unloading its own model, or its container stopping. The broker's stream does not say which. Every event also carries `config_entry_id`.

## Example automations

Entity ids below are examples. A GPU's entities are named after its node, and the broker's after its address.

Free the GPU when the gaming PC wakes:

```yaml
automation:
  - alias: Unload ComfyUI when the gaming PC wakes
    triggers:
      - trigger: state
        entity_id: binary_sensor.gaming_pc
        to: "on"
    actions:
      - action: button.press
        target:
          entity_id: button.rtx3090_comfyui_unload
```

Warm the voice model before the evening:

```yaml
automation:
  - alias: Warm the voice service at six
    triggers:
      - trigger: time
        at: "18:00:00"
    conditions:
      - condition: numeric_state
        entity_id: sensor.rtx4060_vram_free
        above: 6000
    actions:
      - action: argus_iris.warm
        data:
          service: xtts-rtx4060
```

Say when work has been waiting for a GPU for ten minutes:

```yaml
automation:
  - alias: A job has queued for ten minutes
    triggers:
      - trigger: numeric_state
        entity_id: sensor.vramstoker_broker_local_8120_queued_leases
        above: 0
        for: "00:10:00"
    actions:
      - action: notify.notify
        data:
          message: "{{ states('sensor.vramstoker_broker_local_8120_queued_leases') }} job(s) have waited ten minutes for a GPU."
```

## Diagnostics and repairs

**Download diagnostics** on the integration's page gives the nodes and leases the integration holds and the broker's version. The caller token is redacted. Node and service addresses are not.

When the broker advertises a read surface with a later major version than this integration understands, the integration stops reading it and raises a repair issue that says to update the integration.

## Broker add-on

The add-on runs the broker and its dashboard on the Home Assistant machine. The broker needs no GPU; the agents stay on the GPU machines. A broker already running elsewhere does not need it: give the integration its URL. Do not run both over the same GPU machines: two brokers do not share leases, so each admits work against the same VRAM and may unload what the other granted.

[![Add this add-on repository to Home Assistant.](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fsmk762%2Fargus-iris-homeassistant)

Add the repository with the button, or under **Settings → Add-ons → Add-on store → Repositories**, then install **vramstoker broker**. Its dashboard appears in the sidebar for administrators, and Home Assistant offers the integration with the broker's address and token filled in. [argus_iris_broker/DOCS.md](argus_iris_broker/DOCS.md) has the options, the port and how the panel is protected.

It runs on amd64 and on aarch64, which is every Raspberry Pi that runs 64-bit Home Assistant OS (3, 4 and 5). 32-bit ARM is not supported.

The add-on builds on the broker image `ghcr.io/smk762/argus-iris`, release 0.5.0. (0.4.0 was the first with the read surface, ingress support and an arm64 build; 0.5.0 makes forgetting a node an operator's step, which the add-on's proxy follows.) The **Add-on** workflow builds and checks the add-on on both architectures, against that image, or against the broker's `dev` branch, with a warning, when the pinned image is not published for one of them.

## Read surface

Setup refuses a broker that does not advertise read surface **1.x** at `/health` → `wire.read_surface_version`. That field is the compatibility promise from [vramstoker#155](https://github.com/smk762/vramstoker/issues/155): a minor version only adds, so any `1.<minor>` is accepted, and unknown fields, lease states and event kinds are ignored. The routes and fields the integration reads are listed at the top of `custom_components/argus_iris/api.py`.

A broker with no such field (0.3.0 and earlier), or with another major version, is rejected with a config-flow error. The broker needs to be 0.4.0 or later.

A caller token is checked with `GET /auth/caller`, which is part of the same surface and changes nothing on the broker.

## Develop

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/ruff check .
.venv/bin/pytest
```

Tests run against Home Assistant 2026.10.4 via `pytest-homeassistant-custom-component` 0.13.375, on Python 3.14.
