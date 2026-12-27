# Changelog

## 0.3.0

- Broker 0.8.0, from 0.5.0: the redesigned dashboard, a benchmark, power draw per GPU and many fixes. Read "Security: read before upgrading" under 0.6.0 and 0.7.0 in the [broker's changelog](https://github.com/smk762/vramstoker/blob/dev/CHANGELOG.md): some setups need a change on the GPU machines.
- The add-on and its sidebar panel are called **vramstoker**, the broker's name since its 0.8.0. The slug is unchanged, so this is an ordinary update: the data, tokens and options stay.
- The add-on tells the broker Home Assistant's LAN address and published port, so the **Connect** tab's command no longer carries a remote-access name.

## 0.2.1

- The sidebar panel opens the dashboard. It showed `{"detail":"Not Found"}`: the ingress entry began with a slash, so
  Home Assistant asked the broker for `//ui/`.

## 0.2.0

- Broker 0.5.0. A GPU machine that announces itself must now be approved once, on the dashboard's **Services** tab, before the broker starts or stops containers on it.
- **Forget** on a node works from the sidebar again: the broker now wants the operator token for it, and the add-on sends it.

## 0.1.0

- First version: the broker on port 8120, its dashboard in the sidebar through ingress, and Supervisor discovery for the Argus Iris integration.
