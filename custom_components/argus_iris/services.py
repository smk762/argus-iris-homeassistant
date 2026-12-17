"""The actions: warm, evict, and taking and releasing a lease."""

from __future__ import annotations

from datetime import timedelta

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import (
    ACTION_ACQUIRE_LEASE,
    ACTION_EVICT,
    ACTION_RELEASE_LEASE,
    ACTION_WARM,
    DOMAIN,
    EVICT_MODES,
    LEASE_PRIORITIES,
)
from .coordinator import IrisCoordinator

ATTR_ENTRY = "config_entry_id"
ATTR_SERVICE = "service"
ATTR_FORCE = "force"
ATTR_RESIDENT = "resident"
ATTR_MODE = "mode"
ATTR_VRAM = "vram_mb"
ATTR_NODE = "node"
ATTR_PRIORITY = "priority"
ATTR_NAME = "name"
ATTR_HOLD = "max_hold"
ATTR_WAIT = "wait"
ATTR_LEASE = "lease_id"

_WARM = vol.Schema(
    {
        vol.Optional(ATTR_ENTRY): cv.string,
        vol.Required(ATTR_SERVICE): cv.string,
        vol.Optional(ATTR_FORCE, default=False): cv.boolean,
    }
)
_EVICT = vol.Schema(
    {
        vol.Optional(ATTR_ENTRY): cv.string,
        vol.Required(ATTR_RESIDENT): cv.string,
        vol.Optional(ATTR_MODE, default="auto"): vol.In(EVICT_MODES),
    }
)
# The broker's own patterns for a lease target and a node name, so a typo is caught here in words.
_TARGET = vol.All(cv.string, vol.Match(r"^[a-z][a-z0-9-]*(:\S+)?$"))
_NODE = vol.All(cv.string, vol.Match(r"^[a-z0-9][a-z0-9._-]*$"))
_ACQUIRE = vol.Schema(
    {
        vol.Optional(ATTR_ENTRY): cv.string,
        vol.Required(ATTR_VRAM): vol.All(vol.Coerce(int), vol.Range(min=1)),
        vol.Optional(ATTR_SERVICE): _TARGET,
        vol.Optional(ATTR_NODE): _NODE,
        vol.Optional(ATTR_PRIORITY): vol.In(LEASE_PRIORITIES),
        vol.Optional(ATTR_NAME, default=""): vol.All(cv.string, vol.Length(max=200)),
        vol.Optional(ATTR_HOLD, default=timedelta(minutes=10)): vol.All(
            cv.positive_time_period, vol.Range(min=timedelta(seconds=10), max=timedelta(hours=24))
        ),
        vol.Optional(ATTR_WAIT, default=timedelta(0)): vol.All(
            cv.positive_time_period, vol.Range(max=timedelta(minutes=5))
        ),
    }
)
_RELEASE = vol.Schema({vol.Optional(ATTR_ENTRY): cv.string, vol.Required(ATTR_LEASE): cv.string})


def _coordinator(hass: HomeAssistant, call: ServiceCall) -> IrisCoordinator:
    """The broker an action is for: the one named, or the only one set up."""
    loaded = [entry for entry in hass.config_entries.async_entries(DOMAIN) if entry.state is ConfigEntryState.LOADED]
    entry_id = call.data.get(ATTR_ENTRY)
    if entry_id is not None:
        loaded = [entry for entry in loaded if entry.entry_id == entry_id]
        if not loaded:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_such_broker")
    if len(loaded) != 1:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="which_broker" if loaded else "no_such_broker"
        )
    return loaded[0].runtime_data


@callback
def async_register_services(hass: HomeAssistant) -> None:
    async def warm(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        return await coordinator.async_warm(call.data[ATTR_SERVICE], force=call.data[ATTR_FORCE])

    async def evict(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        return await coordinator.async_evict(call.data[ATTR_RESIDENT], mode=call.data[ATTR_MODE])

    async def acquire_lease(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        return await coordinator.leases.async_acquire(
            vram_mb=call.data[ATTR_VRAM],
            target=call.data.get(ATTR_SERVICE),
            node=call.data.get(ATTR_NODE),
            priority=call.data.get(ATTR_PRIORITY),
            name=call.data[ATTR_NAME],
            hold_s=call.data[ATTR_HOLD].total_seconds(),
            wait_s=call.data[ATTR_WAIT].total_seconds(),
        )

    async def release_lease(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call)
        return await coordinator.leases.async_release(call.data[ATTR_LEASE])

    hass.services.async_register(
        DOMAIN, ACTION_ACQUIRE_LEASE, acquire_lease, schema=_ACQUIRE, supports_response=SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN, ACTION_RELEASE_LEASE, release_lease, schema=_RELEASE, supports_response=SupportsResponse.OPTIONAL
    )
    hass.services.async_register(DOMAIN, ACTION_WARM, warm, schema=_WARM, supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(
        DOMAIN, ACTION_EVICT, evict, schema=_EVICT, supports_response=SupportsResponse.OPTIONAL
    )
