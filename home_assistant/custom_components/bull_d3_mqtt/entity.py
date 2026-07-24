"""Base entity for one dedicated D3 gateway."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import (
    CONF_DEVICE_LABEL,
    CONF_DEVICE_NAME,
    CONF_IOT_ID,
    DOMAIN,
    MANUFACTURER,
    MODEL,
)
from .gateway import D3Gateway


class D3Entity(Entity):
    """Push-updated entity attached to a D3Gateway."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, gateway: D3Gateway, key: str) -> None:
        self.gateway = gateway
        self._attr_unique_id = f"{entry.data[CONF_IOT_ID]}.{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.data[CONF_IOT_ID])},
            name=entry.data.get(CONF_DEVICE_LABEL, "Bull D3-B32EB"),
            manufacturer=MANUFACTURER,
            model=MODEL,
            model_id=MODEL,
            serial_number=entry.data[CONF_DEVICE_NAME],
        )

    @property
    def available(self) -> bool:
        return self.gateway.available

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.gateway.async_add_listener(self.async_write_ha_state))
