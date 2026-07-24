"""Status and metering sensors for the D3 MQTT gateway."""

from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import D3Runtime
from .const import DOMAIN, WORK_STATE_LABELS
from .entity import D3Entity


@dataclass(frozen=True, slots=True)
class SensorDescription:
    key: str
    translation_key: str
    device_class: SensorDeviceClass | None = None
    unit: str | None = None
    state_class: SensorStateClass | None = None


SENSORS = (
    SensorDescription("work_state", "work_state"),
    SensorDescription(
        "charging_time",
        "charging_time",
        SensorDeviceClass.DURATION,
        UnitOfTime.SECONDS,
        SensorStateClass.MEASUREMENT,
    ),
    SensorDescription(
        "voltage",
        "voltage",
        SensorDeviceClass.VOLTAGE,
        UnitOfElectricPotential.VOLT,
        SensorStateClass.MEASUREMENT,
    ),
    SensorDescription(
        "current",
        "current",
        SensorDeviceClass.CURRENT,
        UnitOfElectricCurrent.AMPERE,
        SensorStateClass.MEASUREMENT,
    ),
    SensorDescription(
        "power",
        "power",
        SensorDeviceClass.POWER,
        UnitOfPower.KILO_WATT,
        SensorStateClass.MEASUREMENT,
    ),
    SensorDescription(
        "energy",
        "energy",
        SensorDeviceClass.ENERGY,
        UnitOfEnergy.KILO_WATT_HOUR,
        SensorStateClass.TOTAL,
    ),
    SensorDescription(
        "mainboard_temperature",
        "mainboard_temperature",
        SensorDeviceClass.TEMPERATURE,
        UnitOfTemperature.CELSIUS,
        SensorStateClass.MEASUREMENT,
    ),
    SensorDescription(
        "slot_temperature",
        "slot_temperature",
        SensorDeviceClass.TEMPERATURE,
        UnitOfTemperature.CELSIUS,
        SensorStateClass.MEASUREMENT,
    ),
    SensorDescription(
        "gun_temperature",
        "gun_temperature",
        SensorDeviceClass.TEMPERATURE,
        UnitOfTemperature.CELSIUS,
        SensorStateClass.MEASUREMENT,
    ),
    SensorDescription("fault", "fault"),
)


class D3Sensor(D3Entity, SensorEntity):
    def __init__(
        self, entry: ConfigEntry, runtime: D3Runtime, description: SensorDescription
    ) -> None:
        super().__init__(entry, runtime.gateway, description.key)
        self.description = description
        self._attr_translation_key = description.translation_key
        self._attr_device_class = description.device_class
        self._attr_native_unit_of_measurement = description.unit
        self._attr_state_class = description.state_class

    @property
    def native_value(self):
        value = self.gateway.state.get(self.description.key)
        if self.description.key == "work_state" and isinstance(value, int):
            return WORK_STATE_LABELS.get(value, str(value))
        return value


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime: D3Runtime = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [D3Sensor(entry, runtime, description) for description in SENSORS]
    )
