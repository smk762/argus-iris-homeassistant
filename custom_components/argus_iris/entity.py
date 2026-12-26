"""Devices shared by the node and broker entities."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import IrisCoordinator


class IrisBrokerEntity(CoordinatorEntity[IrisCoordinator]):
    """An entity of the broker itself."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: IrisCoordinator, entry_id: str) -> None:
        super().__init__(coordinator)
        self._entry_id = entry_id

    @property
    def device_info(self) -> DeviceInfo:
        data = self.coordinator.data
        return DeviceInfo(
            identifiers={(DOMAIN, self._entry_id)},
            name=f"vramstoker ({self.coordinator.client.url.split('://', 1)[-1]})",
            manufacturer="Argus",
            model="vramstoker",
            sw_version=data.broker_version if data else None,
            configuration_url=f"{self.coordinator.client.url}/ui/",
        )


class IrisNodeEntity(CoordinatorEntity[IrisCoordinator]):
    """An entity of one GPU node."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: IrisCoordinator, entry_id: str, node_name: str) -> None:
        super().__init__(coordinator)
        self._entry_id = entry_id
        self._node_name = node_name

    def _node(self) -> dict[str, Any] | None:
        data = self.coordinator.data
        if data is None:
            return None
        return data.nodes.get(self._node_name)

    @property
    def available(self) -> bool:
        return super().available and self._node() is not None

    @property
    def device_info(self) -> DeviceInfo:
        node = self._node() or {}
        gpu = node.get("gpu") if isinstance(node.get("gpu"), dict) else None
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._entry_id}:{self._node_name}")},
            name=self._node_name,
            manufacturer="NVIDIA" if gpu else None,
            model=gpu.get("name") if gpu else None,
            via_device=(DOMAIN, self._entry_id),
        )
