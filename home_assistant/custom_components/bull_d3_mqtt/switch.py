"""Charging switch for the D3 MQTT gateway."""

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import D3Runtime
from .const import CHARGING_STATES, DOMAIN
from .entity import D3Entity


class D3ChargingSwitch(D3Entity, SwitchEntity):
    _attr_translation_key = "charging"
    _attr_icon = "mdi:ev-station"

    def __init__(self, entry: ConfigEntry, runtime: D3Runtime) -> None:
        super().__init__(entry, runtime.gateway, "charging")

    @property
    def is_on(self) -> bool | None:
        value = self.gateway.state.get("work_state")
        return value in CHARGING_STATES if isinstance(value, int) else None

    async def async_turn_on(self, **kwargs) -> None:
        await self.gateway.async_command("start")

    async def async_turn_off(self, **kwargs) -> None:
        await self.gateway.async_command("stop")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime: D3Runtime = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([D3ChargingSwitch(entry, runtime)])
