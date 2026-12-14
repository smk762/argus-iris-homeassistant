"""A warm and an unload button per service, when a caller token is configured."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import residents_of, service_adapter, service_facts, service_ids
from .const import ADAPTERS_WITHOUT_WARM, DOMAIN
from .coordinator import IrisCoordinator
from .entity import IrisNodeEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    """Create a service's buttons when the service first appears. None without a token: they could only fail."""
    coordinator: IrisCoordinator = entry.runtime_data
    if not coordinator.client.has_token:
        return
    added: set[str] = set()

    def _discover() -> None:
        data = coordinator.data
        if data is None:
            return
        fresh: list[ButtonEntity] = []
        for name, node in data.nodes.items():
            for service_id in service_ids(node):
                kinds: list[type[ServiceButton]] = [UnloadButton]
                if service_adapter(node, service_id) not in ADAPTERS_WITHOUT_WARM:
                    kinds.append(WarmButton)
                for kind in kinds:
                    uid = f"{entry.entry_id}_{name}_{service_id}_{kind.key}"
                    if uid not in added:
                        added.add(uid)
                        fresh.append(kind(coordinator, entry.entry_id, name, service_id))
        if fresh:
            async_add_entities(fresh)

    entry.async_on_unload(coordinator.async_add_listener(_discover))
    _discover()


class ServiceButton(IrisNodeEntity, ButtonEntity):
    """A button that acts on one service."""

    key: str
    label: str

    def __init__(self, coordinator: IrisCoordinator, entry_id: str, node_name: str, service_id: str) -> None:
        super().__init__(coordinator, entry_id, node_name)
        self._service_id = service_id
        self._attr_unique_id = f"{entry_id}_{node_name}_{service_id}_{self.key}"
        self._attr_name = f"{service_id} {self.label}"
        self._attr_translation_key = self.key

    @property
    def available(self) -> bool:
        return super().available and service_facts(self._node() or {}, self._service_id) is not None


class WarmButton(ServiceButton):
    """Start the service if it is down, and load it."""

    key = "warm"
    label = "warm"

    async def async_press(self) -> None:
        await self.coordinator.async_warm(self._service_id)


class UnloadButton(ServiceButton):
    """Free the VRAM the service holds: every resident, moved to the CPU where the service can, else unloaded."""

    key = "unload"
    label = "unload"

    async def async_press(self) -> None:
        held = [item["id"] for item in residents_of(self._node() or {}, self._service_id) if isinstance(item.get("id"), str)]
        if not held:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="nothing_loaded",
                translation_placeholders={"service": self._service_id},
            )
        for resident_id in held:
            await self.coordinator.async_evict(resident_id)
