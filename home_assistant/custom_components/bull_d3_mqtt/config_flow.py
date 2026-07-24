"""Config flow for the dedicated Bull D3 MQTT gateway."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .cloud import AuthenticationError, CloudError, MosHomeClient, NetworkError
from .const import (
    CONF_DEVICE_LABEL,
    CONF_DEVICE_NAME,
    CONF_FAMILY_ID,
    CONF_IOT_ID,
    CONF_PASSWORD,
    CONF_USERNAME,
    DOMAIN,
)
from .models import D3Device


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Configure one PID 309 charger and its MQTT UART gateway."""

    VERSION = 1

    def __init__(self) -> None:
        self._cloud: MosHomeClient | None = None
        self._username = ""
        self._password = ""
        self._devices: dict[str, D3Device] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Log in and discover supported devices."""
        if not self.hass.config_entries.async_entries("mqtt"):
            return self.async_abort(reason="mqtt_not_configured")

        errors: dict[str, str] = {}
        if user_input is not None:
            self._username = user_input[CONF_USERNAME].strip()
            self._password = user_input[CONF_PASSWORD]
            self._cloud = MosHomeClient(async_get_clientsession(self.hass))
            try:
                await self._cloud.async_login(self._username, self._password)
                devices = await self._cloud.async_get_d3_devices()
            except AuthenticationError:
                errors["base"] = "invalid_auth"
            except (CloudError, NetworkError):
                errors["base"] = "connection_failed"
            else:
                if not devices:
                    errors["base"] = "no_supported_devices"
                else:
                    self._devices = {device.iot_id: device for device in devices}
                    return await self.async_step_device()

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_USERNAME, default=self._username
                ): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
                ),
                vol.Required(CONF_PASSWORD): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_device(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Select exactly one D3-B32EB charger."""
        if not self._devices:
            return await self.async_step_user()
        if user_input is not None:
            device = self._devices[user_input[CONF_IOT_ID]]
            await self.async_set_unique_id(device.iot_id)
            self._abort_if_unique_id_configured()
            title = device.label or "Bull D3-B32EB"
            return self.async_create_entry(
                title=title,
                data={
                    CONF_USERNAME: self._username,
                    CONF_PASSWORD: self._password,
                    CONF_IOT_ID: device.iot_id,
                    CONF_FAMILY_ID: device.family_id,
                    CONF_DEVICE_NAME: device.device_name,
                    CONF_DEVICE_LABEL: title,
                },
            )

        options = [
            selector.SelectOptionDict(
                value=device.iot_id,
                label=(
                    f"{device.label} · {device.device_name}"
                    + (f" · {device.family_name}" if device.family_name else "")
                ),
            )
            for device in self._devices.values()
        ]
        schema = vol.Schema(
            {
                vol.Required(CONF_IOT_ID): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                )
            }
        )
        return self.async_show_form(step_id="device", data_schema=schema)

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> config_entries.ConfigFlowResult:
        """Start account reauthentication."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Replace rejected account credentials."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            cloud = MosHomeClient(async_get_clientsession(self.hass))
            try:
                await cloud.async_login(
                    user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
                )
                devices = await cloud.async_get_d3_devices()
            except AuthenticationError:
                errors["base"] = "invalid_auth"
            except (CloudError, NetworkError):
                errors["base"] = "connection_failed"
            else:
                if not any(
                    device.iot_id == entry.data[CONF_IOT_ID] for device in devices
                ):
                    errors["base"] = "device_not_in_account"
                else:
                    return self.async_update_reload_and_abort(
                        entry,
                        data_updates={
                            CONF_USERNAME: user_input[CONF_USERNAME],
                            CONF_PASSWORD: user_input[CONF_PASSWORD],
                        },
                    )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_USERNAME, default=entry.data.get(CONF_USERNAME, "")
                ): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
                ),
                vol.Required(CONF_PASSWORD): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                ),
            }
        )
        return self.async_show_form(
            step_id="reauth_confirm", data_schema=schema, errors=errors
        )
