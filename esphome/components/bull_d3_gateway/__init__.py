"""ESPHome code generation for the Bull D3 serial MQTT BLE gateway."""

import re

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.const import CONF_ID

from esphome.components import ble_client, uart

DEPENDENCIES = ["ble_client", "uart"]
AUTO_LOAD = ["json"]
CODEOWNERS = []

CONF_DEVICE_NAME = "device_name"

bull_d3_ns = cg.esphome_ns.namespace("bull_d3_gateway")
BullD3Gateway = bull_d3_ns.class_(
    "BullD3Gateway", cg.Component, uart.UARTDevice, ble_client.BLEClientNode
)


def validate_device_name(value: str) -> str:
    """Validate the exact 12-hex MosHome DN used as the BLE MAC."""
    normalized = cv.string_strict(value).replace(":", "").upper()
    if not re.fullmatch(r"[0-9A-F]{12}", normalized):
        raise cv.Invalid("device_name must be exactly 12 hexadecimal characters")
    return normalized


CONFIG_SCHEMA = (
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(BullD3Gateway),
            cv.Required(CONF_DEVICE_NAME): validate_device_name,
        }
    )
    .extend(cv.COMPONENT_SCHEMA)
    .extend(uart.UART_DEVICE_SCHEMA)
    .extend(ble_client.BLE_CLIENT_SCHEMA)
)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    await uart.register_uart_device(var, config)
    await ble_client.register_ble_node(var, config)
    cg.add(var.set_device_name(config[CONF_DEVICE_NAME]))
