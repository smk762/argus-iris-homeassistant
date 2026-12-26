"""Constants for the vramstoker integration."""

from __future__ import annotations

from datetime import timedelta

# The domain and the event names keep the old name: changing them would orphan every install and automation.
DOMAIN = "argus_iris"

CONF_URL = "url"
CONF_TOKEN = "token"

PLATFORMS = ["sensor", "binary_sensor", "button"]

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

ACTION_WARM = "warm"
ACTION_EVICT = "evict"
EVICT_MODES = ["auto", "evict", "unload"]
ACTION_ACQUIRE_LEASE = "acquire_lease"
ACTION_RELEASE_LEASE = "release_lease"
LEASE_PRIORITIES = ["realtime", "interactive", "batch", "background"]

# Fired on the Home Assistant event bus, from changes the event stream reports.
# The broker has no such events of its own: they are the difference between one
# node or lease body and the last one held.
EVENT_LEASE_QUEUED = "argus_iris_lease_queued"
EVENT_LEASE_GRANTED = "argus_iris_lease_granted"
EVENT_RESIDENT_GONE = "argus_iris_resident_gone"
EVENT_AGENT_UNREACHABLE = "argus_iris_agent_unreachable"
# For leases taken with the acquire_lease action only.
EVENT_LEASE_ENDED = "argus_iris_lease_ended"
EVENT_LEASE_YIELD_REQUESTED = "argus_iris_lease_yield_requested"

# An Ollama model is warmed by a lease that names it, never per service.
ADAPTERS_WITHOUT_WARM = frozenset({"ollama"})
