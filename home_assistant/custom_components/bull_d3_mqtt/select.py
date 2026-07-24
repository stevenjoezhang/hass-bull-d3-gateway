"""Charge-mode select for the D3 MQTT gateway."""

from typing import ClassVar

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import D3Runtime
from .const import DOMAIN
from .entity import D3Entity

OPTIONS = {"plug_and_charge": 0, "automatic_start": 1}
OPTIONS_BY_VALUE = {value: option for option, value in OPTIONS.items()}


class D3ChargeModeSelect(D3Entity, SelectEntity):
    _attr_translation_key = "charge_mode"
    _attr_options: ClassVar[list[str]] = list(OPTIONS)

    def __init__(self, entry: ConfigEntry, runtime: D3Runtime) -> None:
        super().__init__(entry, runtime.gateway, "charge_mode")

    @property
    def current_option(self) -> str | None:
        value = self.gateway.state.get("charge_mode")
        return OPTIONS_BY_VALUE.get(value) if isinstance(value, int) else None

    async def async_select_option(self, option: str) -> None:
        await self.gateway.async_command("mode", OPTIONS[option])


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime: D3Runtime = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([D3ChargeModeSelect(entry, runtime)])
