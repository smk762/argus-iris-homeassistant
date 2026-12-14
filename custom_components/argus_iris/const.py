"""Constants for the Argus Iris integration."""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "argus_iris"

CONF_URL = "url"
CONF_TOKEN = "token"

PLATFORMS = ["sensor", "binary_sensor"]

# /health wire key the broker must advertise. argus-iris#155 owns publishing it.
# The value is "MAJOR.MINOR". A minor only adds, so any minor of a known major
# is understood; another major is not (see README).
READ_SURFACE_WIRE_KEY = "read_surface_version"
KNOWN_READ_SURFACE_MAJORS = frozenset({"1"})

ACTIVE_LEASE_STATES = frozenset({"queued", "granted"})

# SSE is the live path. This poll covers a dropped stream, and a node removed
# from the broker, which the stream does not announce.
POLL_INTERVAL = timedelta(seconds=60)

HEALTH_MODE_TO_ADMISSION = {"observe-only": "observe", "admission": "enforce"}
ADMISSION_MODES = ["observe", "enforce"]
