"""Sensors for GPU memory, services and the broker."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfInformation, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import service_facts, service_ids
from .const import ADMISSION_MODES
from .coordinator import IrisCoordinator
from .entity import IrisBrokerEntity, IrisNodeEntity

_PRECISION = 0


@dataclass(frozen=True, slots=True)
class NodeSensorDescription:
    """A sensor read off one node's gpu or host block."""

    key: str
    name: str
    device_class: SensorDeviceClass | None
    unit: str | None
    value: Callable[[dict[str, Any]], Any]


def _gpu_mb(field: str) -> Callable[[dict[str, Any]], Any]:
    def read(node: dict[str, Any]) -> Any:
        gpu = node.get("gpu")
        if not isinstance(gpu, dict):
            return None
        value = gpu.get(field)
        return value if isinstance(value, int) else None

    return read


def _host_available(node: dict[str, Any]) -> Any:
    host = node.get("host")
    if not isinstance(host, dict):
        return None
    value = host.get("available_mb")
    return value if isinstance(value, int) else None


def _util(node: dict[str, Any]) -> Any:
    gpu = node.get("gpu")
    if not isinstance(gpu, dict):
        return None
    value = gpu.get("util_pct")
    return value if isinstance(value, int) else None


NODE_SENSORS: tuple[NodeSensorDescription, ...] = (
    NodeSensorDescription("vram_used", "VRAM used", SensorDeviceClass.DATA_SIZE, UnitOfInformation.MEBIBYTES, _gpu_mb("used_mb")),
    NodeSensorDescription("vram_free", "VRAM free", SensorDeviceClass.DATA_SIZE, UnitOfInformation.MEBIBYTES, _gpu_mb("free_mb")),
    NodeSensorDescription("vram_total", "VRAM total", SensorDeviceClass.DATA_SIZE, UnitOfInformation.MEBIBYTES, _gpu_mb("total_mb")),
    NodeSensorDescription("utilisation", "Utilisation", None, PERCENTAGE, _util),
    NodeSensorDescription(
        "host_ram_available",
        "Host RAM available",
        SensorDeviceClass.DATA_SIZE,
        UnitOfInformation.MEBIBYTES,
        _host_available,
    ),
)

SERVICE_SENSORS: tuple[tuple[str, str, SensorDeviceClass | None, str | None], ...] = (
    ("vram_held", "VRAM held", SensorDeviceClass.DATA_SIZE, UnitOfInformation.MEBIBYTES),
    ("idle", "idle time", SensorDeviceClass.DURATION, UnitOfTime.SECONDS),
)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    """Create broker sensors now, and a node's sensors when the node first appears."""
    coordinator: IrisCoordinator = entry.runtime_data
    added: set[str] = set()
    async_add_entities(
        [
            BrokerCountSensor(
                coordinator, entry.entry_id, "queued_leases", "Queued leases", lambda data: data.queued_leases
            ),
            BrokerCountSensor(
                coordinator, entry.entry_id, "granted_leases", "Granted leases", lambda data: data.granted_leases
            ),
            AdmissionSensor(coordinator, entry.entry_id),
        ]
    )

    def _discover() -> None:
        data = coordinator.data
        if data is None:
            return
        fresh: list[SensorEntity] = []
        for name, node in data.nodes.items():
            for desc in NODE_SENSORS:
                uid = f"{entry.entry_id}_{name}_{desc.key}"
                if uid not in added:
                    added.add(uid)
                    fresh.append(NodeSensor(coordinator, entry.entry_id, name, desc))
            uid = f"{entry.entry_id}_{name}_leases"
            if uid not in added:
                added.add(uid)
                fresh.append(NodeLeaseSensor(coordinator, entry.entry_id, name))
            for service_id in service_ids(node):
                for key, label, device_class, unit in SERVICE_SENSORS:
                    uid = f"{entry.entry_id}_{name}_{service_id}_{key}"
                    if uid not in added:
                        added.add(uid)
                        fresh.append(
                            ServiceSensor(coordinator, entry.entry_id, name, service_id, key, label, device_class, unit)
                        )
        if fresh:
            async_add_entities(fresh)

    entry.async_on_unload(coordinator.async_add_listener(_discover))
    _discover()


class NodeSensor(IrisNodeEntity, SensorEntity):
    """VRAM or host RAM on one node."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = _PRECISION

    def __init__(self, coordinator: IrisCoordinator, entry_id: str, node_name: str, desc: NodeSensorDescription) -> None:
        super().__init__(coordinator, entry_id, node_name)
        self.entity_description = SensorEntityDescription(
            key=desc.key,
            name=desc.name,
            translation_key=desc.key,
            device_class=desc.device_class,
            native_unit_of_measurement=desc.unit,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=_PRECISION,
        )
        self._read = desc.value
        self._attr_unique_id = f"{entry_id}_{node_name}_{desc.key}"

    @property
    def native_value(self) -> Any:
        node = self._node()
        if node is None:
            return None
        return self._read(node)


# The LeaseRecord fields the read surface promises (argus-iris docs/read-surface.md), minus the id.
LEASE_FIELDS = ("tenant", "kind", "target", "state", "reason", "vram_mb", "priority", "created_at", "granted_at")


class NodeLeaseSensor(IrisNodeEntity, SensorEntity):
    """Queued and granted leases placed on one node: how many, and each one in the ``leases`` attribute."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _unrecorded_attributes = frozenset({"leases"})

    def __init__(self, coordinator: IrisCoordinator, entry_id: str, node_name: str) -> None:
        super().__init__(coordinator, entry_id, node_name)
        self.entity_description = SensorEntityDescription(
            key="leases",
            translation_key="node_leases",
            state_class=SensorStateClass.MEASUREMENT,
        )
        self._attr_unique_id = f"{entry_id}_{node_name}_leases"

    def _leases(self) -> list[dict[str, Any]]:
        data = self.coordinator.data
        if data is None:
            return []
        mine = [rec for rec in data.leases.values() if rec.get("node") == self._node_name]
        mine.sort(key=lambda rec: (rec.get("state") != "granted", str(rec.get("created_at") or "")))
        return [{"lease_id": rec["lease_id"], **{k: rec.get(k) for k in LEASE_FIELDS}} for rec in mine]

    @property
    def native_value(self) -> int | None:
        if self.coordinator.data is None:
            return None
        return len(self._leases())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"leases": self._leases()}


class ServiceSensor(IrisNodeEntity, SensorEntity):
    """VRAM held or idle time for one service."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = _PRECISION

    def __init__(
        self,
        coordinator: IrisCoordinator,
        entry_id: str,
        node_name: str,
        service_id: str,
        key: str,
        label: str,
        device_class: SensorDeviceClass | None,
        unit: str | None,
    ) -> None:
        super().__init__(coordinator, entry_id, node_name)
        self._service_id = service_id
        self._key = key
        self._attr_unique_id = f"{entry_id}_{node_name}_{service_id}_{key}"
        self._attr_name = f"{service_id} {label}"
        self._attr_device_class = device_class
        self._attr_native_unit_of_measurement = unit

    @property
    def available(self) -> bool:
        return super().available and service_facts(self._node() or {}, self._service_id) is not None

    @property
    def native_value(self) -> Any:
        facts = service_facts(self._node() or {}, self._service_id)
        if facts is None:
            return None
        if self._key == "vram_held":
            return facts["vram_mb"]
        return facts["idle_s"]


class BrokerCountSensor(IrisBrokerEntity, SensorEntity):
    """How many leases are queued, or granted."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: IrisCoordinator,
        entry_id: str,
        key: str,
        name: str,
        read: Callable[[Any], int],
    ) -> None:
        super().__init__(coordinator, entry_id)
        self._read = read
        self._attr_unique_id = f"{entry_id}_{key}"
        self.entity_description = SensorEntityDescription(
            key=key,
            name=name,
            translation_key=key,
            state_class=SensorStateClass.MEASUREMENT,
        )

    @property
    def native_value(self) -> int | None:
        data = self.coordinator.data
        if data is None:
            return None
        return self._read(data)


class AdmissionSensor(IrisBrokerEntity, SensorEntity):
    """Whether the broker only watches, or enforces admission."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ADMISSION_MODES

    def __init__(self, coordinator: IrisCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id)
        self._attr_unique_id = f"{entry_id}_admission_mode"
        self.entity_description = SensorEntityDescription(
            key="admission_mode",
            name="Admission mode",
            translation_key="admission_mode",
            device_class=SensorDeviceClass.ENUM,
            options=ADMISSION_MODES,
        )

    @property
    def native_value(self) -> str | None:
        data = self.coordinator.data
        if data is None:
            return None
        return data.admission
