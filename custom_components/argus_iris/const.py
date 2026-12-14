"""Constants for the Argus Iris integration."""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "argus_iris"

CONF_URL = "url"
CONF_TOKEN = "token"

PLATFORMS = ["sensor", "binary_sensor"]

# /health wire key the broker must advertise. argus-iris#155 owns publishing it.
# This integration speaks only version 1 of that surface (see README).
READ_SURFACE_WIRE_KEY = "read_surface_version"
KNOWN_READ_SURFACE_VERSIONS = frozenset({"1"})

# GET /directory/<this> checks a caller token without changing broker state.
# 401: rejected. 403: the broker has no caller token. 404: the token was accepted.
TOKEN_PROBE_PEER = "argus-iris-ha-probe"

ACTIVE_LEASE_STATES = frozenset({"queued", "granted"})

# SSE is the live path. This poll covers a dropped stream and the fields the
# stream does not carry (admission mode, report-only).
POLL_INTERVAL = timedelta(seconds=60)

HEALTH_MODE_TO_ADMISSION = {"observe-only": "observe", "admission": "enforce"}
ADMISSION_MODES = ["observe", "enforce"]
