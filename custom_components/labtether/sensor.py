"""Sensor platform for LabTether."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CPU_METRIC,
    DISK_METRIC,
    DOMAIN,
    INACTIVE_ASSET_STATUSES,
    MEMORY_METRIC,
    CONF_IMPORT_SENSORS,
    DEFAULT_IMPORT_SENSORS,
    asset_usage_metrics,
    entry_pref,
    usage_metrics,
)
from .coordinator import LabTetherCoordinator
from .entity import LabTetherEntity, LabTetherHubEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up LabTether sensors."""
    coordinator: LabTetherCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    # The hub's Devices and Active alerts sensors are always created; the
    # "CPU, memory and disk sensors" option covers only the usage sensors.
    entities: list[SensorEntity] = [
        LabTetherTotalAssetsSensor(coordinator),
        LabTetherActiveAlertsSensor(coordinator),
    ]
    if not entry_pref(entry, CONF_IMPORT_SENSORS, DEFAULT_IMPORT_SENSORS):
        async_add_entities(entities)
        return

    added: set[tuple[str, str]] = set()

    def _new_usage_sensors() -> list[SensorEntity]:
        """One sensor per usage metric the Hub sends, once per device."""
        nonlocal added
        # A device that is gone, or changed kind, gets its sensors again when it
        # returns. One that only stopped reporting a value keeps its sensors.
        added = {
            (asset["id"], metric)
            for asset in coordinator.data.assets
            for metric in usage_metrics(asset.get("type"))
            if (asset["id"], metric) in added
        }
        sensors: list[SensorEntity] = []
        for asset in coordinator.data.assets:
            metrics = asset_usage_metrics(asset)
            for sensor_class in _USAGE_SENSORS:
                key = (asset["id"], sensor_class._metric_key)
                if key[1] in metrics and key not in added:
                    added.add(key)
                    sensors.append(sensor_class(coordinator, asset["id"]))
        return sensors

    async_add_entities([*entities, *_new_usage_sensors()])

    @callback
    def _async_add_new_entities() -> None:
        if new_entities := _new_usage_sensors():
            async_add_entities(new_entities)

    entry.async_on_unload(coordinator.async_add_listener(_async_add_new_entities))


class LabTetherTotalAssetsSensor(LabTetherHubEntity, SensorEntity):
    """Sensor showing the number of devices on the hub."""

    _attr_translation_key = "devices"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: LabTetherCoordinator) -> None:
        super().__init__(coordinator)
        # Keep the 1.x unique_id so existing entity IDs survive the rename.
        self._attr_unique_id = f"{DOMAIN}_{coordinator.entry_id}_hub_total_assets"

    @property
    def native_value(self) -> int:
        return len(self.coordinator.data.assets)


class LabTetherActiveAlertsSensor(LabTetherHubEntity, SensorEntity):
    """Sensor showing number of firing alerts."""

    _attr_translation_key = "active_alerts"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: LabTetherCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_{coordinator.entry_id}_hub_active_alerts"

    @property
    def native_value(self) -> int:
        return self.coordinator.data.firing_alerts_count

    @property
    def extra_state_attributes(self) -> dict[str, list[str]]:
        """Name the devices that have a firing alert."""
        return {"devices": list(self.coordinator.data.alerting_device_names)}


class _LabTetherMetricSensor(LabTetherEntity, SensorEntity):
    """Base class for per-asset metric sensors."""

    # Utilization percentages do not map to a dedicated SensorDeviceClass.
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE
    # The Hub sends full floats; show one decimal like the LabTether console.
    _attr_suggested_display_precision = 1
    _metric_key: str = ""

    def __init__(self, coordinator: LabTetherCoordinator, asset_id: str) -> None:
        super().__init__(coordinator, asset_id)
        self._attr_unique_id = f"{DOMAIN}_{coordinator.entry_id}_{asset_id}_{self._metric_key}"

    @property
    def available(self) -> bool:
        """Unavailable while the device is offline or stopped: its values are old."""
        if not super().available:
            return False
        status = str(self._asset.get("status", "")).strip().lower()
        return status not in INACTIVE_ASSET_STATUSES

    @property
    def native_value(self) -> float | None:
        return self._metrics.get(self._metric_key)


class LabTetherCpuSensor(_LabTetherMetricSensor):
    """CPU usage sensor."""

    _attr_translation_key = "cpu_usage"
    _metric_key = CPU_METRIC


class LabTetherMemorySensor(_LabTetherMetricSensor):
    """Memory usage sensor."""

    _attr_translation_key = "memory_usage"
    _metric_key = MEMORY_METRIC


class LabTetherDiskSensor(_LabTetherMetricSensor):
    """Disk usage sensor."""

    _attr_translation_key = "disk_usage"
    _metric_key = DISK_METRIC


_USAGE_SENSORS = (LabTetherCpuSensor, LabTetherMemorySensor, LabTetherDiskSensor)
