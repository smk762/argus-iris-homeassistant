"""Diagnostics download: what the integration holds for one broker, without its token."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_TOKEN
from .coordinator import IrisCoordinator

TO_REDACT = {CONF_TOKEN}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    coordinator: IrisCoordinator = entry.runtime_data
    data = coordinator.data
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "last_update_success": coordinator.last_update_success,
        "held_leases": coordinator.leases.held,
        "broker": None
        if data is None
        else {
            "version": data.broker_version,
            "admission": data.admission,
            "report_only": data.report_only,
            "nodes": data.nodes,
            "leases": data.leases,
        },
    }
