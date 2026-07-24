"""Constants for the dedicated Bull D3 MQTT gateway integration."""

from homeassistant.const import Platform

DOMAIN = "bull_d3_mqtt"
PID = 309
MODEL = "D3-B32EB"
MANUFACTURER = "Bull"
PROTOCOL_VERSION = 1

CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_IOT_ID = "iot_id"
CONF_FAMILY_ID = "family_id"
CONF_DEVICE_NAME = "device_name"
CONF_DEVICE_LABEL = "device_label"

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SELECT, Platform.SENSOR, Platform.SWITCH]

TOPIC_PREFIX = "bull-d3"
GATEWAY_TIMEOUT = 90
COMMAND_TIMEOUT = 30

WORK_STATE_LABELS = {
    0: "待机",
    1: "充电启动中",
    2: "充电中",
    3: "充电停止中",
    4: "充电完成",
    5: "充电暂停",
    6: "设备故障",
    7: "设备维护中",
    8: "待鉴权",
    9: "预约中",
    10: "降流充电中",
}
CHARGING_STATES = frozenset((2, 10))
