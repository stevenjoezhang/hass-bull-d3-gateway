"""Dedicated Bull D3-B32EB MQTT gateway integration."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
import homeassistant.helpers.config_validation as cv
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .cloud import AuthenticationError, CloudError, MosHomeClient, NetworkError
from .const import (
    CONF_DEVICE_NAME,
    CONF_FAMILY_ID,
    CONF_IOT_ID,
    CONF_PASSWORD,
    CONF_USERNAME,
    DOMAIN,
    PLATFORMS,
)
from .gateway import D3Gateway

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass(slots=True)
class D3Runtime:
    """Objects owned by one config entry."""

    cloud: MosHomeClient
    gateway: D3Gateway


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Log in, validate the selected device and start its MQTT bridge."""
    hass.data.setdefault(DOMAIN, {})
    cloud = MosHomeClient(
        async_get_clientsession(hass),
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
    )
    try:
        await cloud.async_login(entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD])
        devices = await cloud.async_get_d3_devices()
    except AuthenticationError as error:
        raise ConfigEntryAuthFailed(str(error)) from error
    except (CloudError, NetworkError) as error:
        raise ConfigEntryNotReady(str(error)) from error

    selected = next(
        (device for device in devices if device.iot_id == entry.data[CONF_IOT_ID]),
        None,
    )
    if selected is None:
        raise ConfigEntryAuthFailed("selected PID 309 charger is no longer in account")
    # Device discovery visits every family and therefore leaves the account on
    # the last one. The BLE confirmation endpoints must run in the selected
    # device's family, especially for shared/multi-family accounts.
    try:
        await cloud.async_switch_family(selected.family_id)
    except AuthenticationError as error:
        raise ConfigEntryAuthFailed(str(error)) from error
    except (CloudError, NetworkError) as error:
        raise ConfigEntryNotReady(str(error)) from error

    if selected.device_name != entry.data[
        CONF_DEVICE_NAME
    ] or selected.family_id != entry.data.get(CONF_FAMILY_ID):
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_DEVICE_NAME: selected.device_name,
                CONF_FAMILY_ID: selected.family_id,
            },
        )

    gateway = D3Gateway(hass, entry, cloud)
    try:
        await gateway.async_start()
    except Exception as error:
        await gateway.async_stop()
        raise ConfigEntryNotReady(str(error)) from error

    hass.data[DOMAIN][entry.entry_id] = D3Runtime(cloud, gateway)
    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        await gateway.async_stop()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    runtime: D3Runtime | None = hass.data[DOMAIN].pop(entry.entry_id, None)
    if runtime is not None:
        await runtime.gateway.async_stop()
    return True


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
