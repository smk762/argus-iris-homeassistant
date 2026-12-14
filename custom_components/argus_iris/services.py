"""The warm and evict actions."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import ACTION_EVICT, ACTION_WARM, DOMAIN, EVICT_MODES
from .coordinator import IrisCoordinator

ATTR_ENTRY = "config_entry_id"
ATTR_SERVICE = "service"
ATTR_FORCE = "force"
ATTR_RESIDENT = "resident"
ATTR_MODE = "mode"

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

    hass.services.async_register(DOMAIN, ACTION_WARM, warm, schema=_WARM, supports_response=SupportsResponse.OPTIONAL)
    hass.services.async_register(
        DOMAIN, ACTION_EVICT, evict, schema=_EVICT, supports_response=SupportsResponse.OPTIONAL
    )
