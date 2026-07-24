"""Gateway and charging-gun binary sensors."""

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import D3Runtime
from .const import DOMAIN
from .entity import D3Entity


class D3ConnectivitySensor(D3Entity, BinarySensorEntity):
    _attr_translation_key = "connectivity"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY

    def __init__(self, entry: ConfigEntry, runtime: D3Runtime) -> None:
        super().__init__(entry, runtime.gateway, "connectivity")

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.gateway.available


class D3GunConnectedSensor(D3Entity, BinarySensorEntity):
    _attr_translation_key = "gun_connected"
    _attr_device_class = BinarySensorDeviceClass.PLUG

    def __init__(self, entry: ConfigEntry, runtime: D3Runtime) -> None:
        super().__init__(entry, runtime.gateway, "gun_connected")

    @property
    def is_on(self) -> bool | None:
        value = self.gateway.state.get("gun_state")
        return value == 1 if isinstance(value, int) else None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime: D3Runtime = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [D3ConnectivitySensor(entry, runtime), D3GunConnectedSensor(entry, runtime)]
    )
