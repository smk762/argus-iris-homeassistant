# vramstoker broker

This add-on runs the vramstoker (formerly argus-iris) broker and its dashboard on the Home Assistant machine. The broker needs no GPU: it reads an agent on each GPU machine over the LAN. The agent is not an add-on. Install it on each GPU machine as the [vramstoker documentation](https://github.com/smk762/vramstoker#readme) describes.

**Already running a broker?** Leave this add-on out and give the integration that broker's URL. Two brokers over the same agents each grant leases against the same VRAM.

## Where it runs

amd64 machines, and aarch64: a Raspberry Pi 3, 4 or 5 on 64-bit Home Assistant OS. 32-bit ARM is not supported.

## Setting up

1. Start the add-on and open **vramstoker** in the sidebar. The panel is shown to administrators only.
2. Open port 8120 under **Network** (see [The port](#the-port)), then run the command from the dashboard's **Connect** tab, **Add a GPU host**, on each GPU machine. An agent reports to one broker: on a machine that already runs one, do not run the command, and if that agent belongs to another broker, give the integration that broker's URL and leave this add-on out. The GPU appears by itself within a minute; then press **Approve** on it in the **Services** tab, which lets the broker start and stop containers there. Or leave the port closed, run the agent yourself, and add it in the **Manage** tab by its address (`http://<gpu-machine>:9110`). Add its services in **Manage**.
3. Home Assistant offers the **vramstoker** integration with the broker's address and token filled in. Accept it to get the entities, actions and buttons. The integration is installed separately, through HACS.

## Options

| Option | What it does |
|---|---|
| **Admission mode** | `observe` (the default) grants every lease at once and records whether it would have fit. `enforce` queues what does not fit and evicts idle models to make room. Run `observe` first. |
| **Agent token** | The `VRAMSTOKER_AGENT_TOKEN` your agents run with (`IRIS_AGENT_TOKEN` on agents before 0.8.0). The broker needs it to start and stop containers through an agent, and to accept an agent that announces itself. Leave it empty for a new setup: the broker makes one when you ask for the command on the **Connect** tab. |

Nodes and services are not options. They are added in the dashboard and kept in the add-on's data, which is part of its backup.

## The port

Port 8120, the broker's API, is closed by default. The dashboard and the integration do not need it: the dashboard goes through Home Assistant, and the integration reaches the add-on on Home Assistant's internal network.

Open it under **Network** when something on the LAN has to reach the broker:

- an agent started with `VRAMSTOKER_BROKER_URL` (`IRIS_BROKER_URL` before 0.8.0), which announces itself to the broker instead of being added in the dashboard (the command on the dashboard's **Connect** tab does this);
- a caller that takes leases.

Reading needs no token. Every write on that port still needs one.

With a 0.6.0 broker or newer, the command on the **Connect** tab carries Home Assistant's own LAN address and the port you set, however you opened Home Assistant. While the port is closed, the tab says so instead. Restart the add-on after changing either.

When Home Assistant is on its own VLAN, the broker here also has to reach port 9110 on every GPU machine, and announcing agents need a rule back to port 8120 on Home Assistant. A firewall that blocks the IoT network from starting connections into the rest of the LAN blocks the first of these: there, a broker on the GPU side, with one rule from Home Assistant to it, is simpler.

## Tokens

The broker makes its caller and operator tokens on its first start and keeps them in the add-on's data. Through the sidebar panel you never type one: Home Assistant has already checked that you are an administrator, and the add-on adds the tokens to what the dashboard sends. The integration gets the caller token through discovery.

This version has no way to show the tokens. A caller on the LAN that needs the caller token cannot be given it yet.

The dashboard opened directly on port 8120 (not through the sidebar) can read, and its write buttons do not work.

## How the sidebar panel is protected

- The add-on's panel port accepts connections only from Home Assistant's ingress proxy, which only lets a signed-in administrator through.
- The add-on replaces any `Authorization` header from the browser with the broker's own token: the operator token for the Manage tab's routes, the caller token for everything else. The tokens go only to the broker inside the add-on.
- The broker's own rules are unchanged. Every write still needs a token, and a write sent from another website is still refused, because the add-on passes the browser's `Origin` header through untouched.

## Why it starts as root

Home Assistant creates the add-on's data directory owned by root, the broker runs as an unprivileged user (uid 8120), and the broker refuses a token file it does not own. The add-on starts as root only to hand the data directory to that user. It drops to that user before it starts the broker or listens on any port.
