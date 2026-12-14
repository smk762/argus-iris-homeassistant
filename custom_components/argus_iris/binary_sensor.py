"""Binary sensors: agent reachability, and whether a service is up, busy or pinned."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import service_facts, service_ids
from .coordinator import IrisCoordinator
from .entity import IrisBrokerEntity, IrisNodeEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    """Create the broker flag now, and node flags when a node first appears."""
    coordinator: IrisCoordinator = entry.runtime_data
    added: set[str] = set()
    async_add_entities([ReportOnlySensor(coordinator, entry.entry_id)])

    def _discover() -> None:
        data = coordinator.data
        if data is None:
            return
        fresh: list[BinarySensorEntity] = []
        for name, node in data.nodes.items():
            uid = f"{entry.entry_id}_{name}_reachable"
            if uid not in added:
                added.add(uid)
                fresh.append(AgentSensor(coordinator, entry.entry_id, name))
            for service_id in service_ids(node):
                for key, label, device_class in (
                    ("up", "up", BinarySensorDeviceClass.CONNECTIVITY),
                    ("busy", "busy", BinarySensorDeviceClass.RUNNING),
                    ("pinned", "pinned", None),
                ):
                    service_uid = f"{entry.entry_id}_{name}_{service_id}_{key}"
                    if service_uid not in added:
                        added.add(service_uid)
                        fresh.append(
                            ServiceFlag(coordinator, entry.entry_id, name, service_id, key, label, device_class)
                        )
        if fresh:
            async_add_entities(fresh)

    entry.async_on_unload(coordinator.async_add_listener(_discover))
    _discover()


class AgentSensor(IrisNodeEntity, BinarySensorEntity):
    """Whether the node's agent answered the last poll."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, coordinator: IrisCoordinator, entry_id: str, node_name: str) -> None:
        super().__init__(coordinator, entry_id, node_name)
        self._attr_unique_id = f"{entry_id}_{node_name}_reachable"
        self.entity_description = BinarySensorEntityDescription(
            key="reachable",
            name="Agent",
            translation_key="agent_reachable",
            device_class=BinarySensorDeviceClass.CONNECTIVITY,
        )

    @property
    def is_on(self) -> bool:
        node = self._node()
        return bool(node and node.get("reachable"))


class ServiceFlag(IrisNodeEntity, BinarySensorEntity):
    """Up, busy or pinned for one service."""

    def __init__(
        self,
        coordinator: IrisCoordinator,
        entry_id: str,
        node_name: str,
        service_id: str,
        key: str,
        label: str,
        device_class: BinarySensorDeviceClass | None,
    ) -> None:
        super().__init__(coordinator, entry_id, node_name)
        self._service_id = service_id
        self._key = key
        self._attr_unique_id = f"{entry_id}_{node_name}_{service_id}_{key}"
        self._attr_name = f"{service_id} {label}"
        self._attr_device_class = device_class

    @property
    def available(self) -> bool:
        return super().available and service_facts(self._node() or {}, self._service_id) is not None

    @property
    def is_on(self) -> bool:
        facts = service_facts(self._node() or {}, self._service_id)
        if facts is None:
            return False
        return bool(facts[self._key])


class ReportOnlySensor(IrisBrokerEntity, BinarySensorEntity):
    """On when the broker will not act on what it reports."""

    def __init__(self, coordinator: IrisCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id)
        self._attr_unique_id = f"{entry_id}_report_only"
        self.entity_description = BinarySensorEntityDescription(
            key="report_only",
            name="Report-only",
            translation_key="report_only",
        )

    @property
    def is_on(self) -> bool | None:
        data = self.coordinator.data
        if data is None:
            return None
        return data.report_only
