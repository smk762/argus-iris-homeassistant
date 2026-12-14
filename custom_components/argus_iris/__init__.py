"""The Argus Iris integration."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import IrisClient
from .const import CONF_TOKEN, CONF_URL, PLATFORMS
from .coordinator import IrisCoordinator

_LOGGER = logging.getLogger(__name__)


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
    version = coordinator.data.broker_version if coordinator.data else ""
    _LOGGER.debug("connected to argus-iris %s at %s", version, client.url)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry[IrisCoordinator]) -> bool:
    """Unload a broker and stop its event stream."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
