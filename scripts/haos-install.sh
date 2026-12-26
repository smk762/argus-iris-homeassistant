#!/usr/bin/env bash
# Copy this checkout's integration and add-on to a Home Assistant OS machine, for testing before a release.
# Needs the "Terminal & SSH" (or "Advanced SSH & Web Terminal") add-on with your key in it.
# Usage: scripts/haos-install.sh root@homeassistant.local [ssh options]
#
# IRIS_BROKER_TAG=0.4.0 builds the add-on on that broker image instead of the one the Dockerfile pins, for testing
# before the pinned release is published.
#
# The integration goes to /config/custom_components/argus_iris, the add-on to /addons/argus_iris_broker, where the
# Supervisor lists it under "Local add-ons" and builds it on the machine. Nothing else on the machine is touched.
set -euo pipefail

target=${1:?usage: scripts/haos-install.sh root@homeassistant.local [ssh options]}
shift
cd "$(dirname "$0")/.."

tar -C custom_components -cf - --exclude __pycache__ argus_iris |
  ssh "$@" "$target" 'mkdir -p /config/custom_components && rm -rf /config/custom_components/argus_iris && tar -C /config/custom_components -xf -'
tar -cf - --exclude __pycache__ argus_iris_broker |
  ssh "$@" "$target" 'rm -rf /addons/argus_iris_broker && tar -C /addons -xf -'
if [ -n "${IRIS_BROKER_TAG:-}" ]; then
  case $IRIS_BROKER_TAG in *[!A-Za-z0-9._-]*) echo "bad IRIS_BROKER_TAG" >&2; exit 1 ;; esac
  ssh "$@" "$target" "sed -i 's|^ARG BUILD_FROM=.*|ARG BUILD_FROM=ghcr.io/smk762/argus-iris:$IRIS_BROKER_TAG|' /addons/argus_iris_broker/Dockerfile"
  echo "The add-on builds on ghcr.io/smk762/argus-iris:$IRIS_BROKER_TAG on that machine."
fi

cat <<'NEXT'
Copied. Now, in Home Assistant:
  1. Settings > System > Restart Home Assistant (loads the integration).
  2. Settings > Add-ons > Add-on store > menu > Check for updates. "vramstoker broker" is under Local add-ons.
     If it was installed before, uninstall it first, or use Rebuild, so the new files are built.
  3. Install and start it. It builds on the machine, which takes a minute or two.
NEXT
