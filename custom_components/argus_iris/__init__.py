"""The vramstoker integration, named Argus Iris before the broker was renamed. Its domain keeps the old name."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import IrisClient
from .const import CONF_TOKEN, CONF_URL, DOMAIN, PLATFORMS
from .coordinator import IrisCoordinator
from .services import async_register_services

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions, which outlive any one broker."""
    async_register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry[IrisCoordinator]) -> bool:
    """Set up one broker from a config entry."""
    token = entry.data.get(CONF_TOKEN)
    client = IrisClient(
        async_get_clientsession(hass),
        entry.data[CONF_URL],
        token if isinstance(token, str) and token else None,
    )
    coordinator = IrisCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.start_stream()

    async def release_leases(_event: Event) -> None:
        await coordinator.leases.async_release_all()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, release_leases))
    version = coordinator.data.broker_version if coordinator.data else ""
    _LOGGER.debug("connected to vramstoker %s at %s", version, client.url)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry[IrisCoordinator]) -> bool:
    """Unload a broker: give back the leases it holds and stop its event stream."""
    await entry.runtime_data.leases.async_release_all()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Take the broker's repair issue with it."""
    ir.async_delete_issue(hass, DOMAIN, f"broker_newer_{entry.entry_id}")
