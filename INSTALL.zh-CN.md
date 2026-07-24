# 安装与首次验证

## 1. 前提

- Home Assistant 已经配置自己的 MQTT 集成；
- Mosquitto 由用户控制，公网使用域名和 TLS；
- 给 DTU 单独创建 MQTT 用户，并将 ACL 限制到目标 DN：

```text
topic read bull-d3/C411E0533F92/down
topic write bull-d3/C411E0533F92/up
```

把示例 DN 换成配置流程中从 MosHome 自动发现的真实 DN。不要使用匿名账号，
不要把 MQTT 明文 1883 端口直接暴露到公网。

## 2. 安装 HA 集成

将下面目录复制到 HA 的 `/config/custom_components/`：

```text
home_assistant/custom_components/bull_d3_mqtt
```

重启 HA，然后在“设置 → 设备与服务 → 添加集成”中搜索
`Bull D3 MQTT Gateway`：

1. 输入公牛智家手机号和密码；
2. 选择一台 D3-B32EB；
3. 记下页面中显示的 12 位 DN。

配置流程不会要求手工输入 PID、DN 或 MQTT 密码。PID 固定为 309，DN 必须来自
账号下发的设备信息；MQTT 复用 HA 已经配置的 broker。

## 3. 编译 ESP32-C3 ESPHome 固件

复制 `esphome/d3_b32eb_gateway.example.yaml`，修改：

- `charger_dn`：HA 发现的 12 位 DN；
- `charger_mac`：把 DN 每两位插入冒号；
- `board`：实际 ESP32-C3 开发板；默认值为 `esp32-c3-devkitm-1`；
- DTU TX 接 ESP32-C3 GPIO20（RX），DTU RX 接 ESP32-C3 GPIO21（TX）；
- 两边必须共地，串口电平必须为 3.3 V。

构建时 `components/` 必须和 YAML 位于同一目录。ESPHome 日志使用 C3 内置的
`USB_SERIAL_JTAG`，DTU 独占 GPIO20/21。GPIO16/17 通常连接 C3 的 SPI Flash，
不要把经典 ESP32 的 GPIO16/17 接线照搬到 C3。

例如，在仓库的 `esphome/` 目录执行：

```shell
cp d3_b32eb_gateway.example.yaml d3_b32eb_gateway.yaml
esphome config d3_b32eb_gateway.yaml
esphome run d3_b32eb_gateway.yaml
```

`d3_b32eb_gateway.yaml` 包含真实设备 DN，不应提交到公开仓库。

烧录并重启时，DTU 可能把一段以 `ESP-ROM:esp32c3` 开头的 ROM 启动信息发布到
`/up`；这是 GPIO21 的上电输出，可以忽略。固件正常初始化后约 1 秒，应继续看到
JSON heartbeat。若只有 ROM 启动信息而没有 heartbeat，优先检查：

1. `board` 是否确实是 ESP32-C3；
2. YAML 是否为 `tx_pin: GPIO21`、`rx_pin: GPIO20`；
3. DTU TX/RX 是否交叉连接且已经共地；
4. DTU 串口是否为 115200、8N1；
5. `AT+SDPEN=OFF` 是否生效。

## 4. 配置飞思创 DTU

先断开 ESP32-C3 或让其停止发送数据，按照文档要求在 `+++` 前后留足串口空闲时间，
进入 AT 指令模式。以下是通道 1 的模板：

```text
AT+UART=115200,8,1,NONE,NONE
AT+UARTFL=2048
AT+UARTFT=30
AT+SDPEN=OFF
AT+WKMOD1=MQTT
AT+MQTTSV1=mqtt.example.com,8883
AT+MQTTSSL1=ON
AT+MQTTCONN1=bull-d3-C411E0533F92,独立用户名,独立密码,60,1
AT+MQTTMTPC1=OFF
AT+MQTTSUB1=bull-d3/C411E0533F92/down,1
AT+MQTTPUB1=bull-d3/C411E0533F92/up,1,0
AT+MQTTRSNUM1=0
AT+S
```

注意：

- 域名、DN、账号密码必须替换；
- `AT+SDPEN=OFF` 很重要，否则 UART 数据会被加上 `SOCKET:CH,` 前缀；
- `AT+MQTTCONN1` 最后一个参数必须保持 `1`（clean session），避免 DTU 离线后收到
  broker 积压的旧 start/stop；HA 下行也固定使用 `retain=false`；
- 文档只写明 `MQTTSSL=ON`，没有充分说明 CA、SNI 和证书校验策略；必须先实测
  DTU 能否连接当前 Mosquitto 的证书和 TLS 版本；
- 暂不配置遗嘱消息。网关每 30 秒主动上报 heartbeat，HA 90 秒未收到即离线；
- `AT+MQTTRSNUM1=0` 是否表示无限重连需要结合该批固件实测。如果实际表示不重连，
  改成足够大的数值。

## 5. 分阶段验证

不要直接测试 start。依次确认：

1. Mosquitto 日志显示 DTU 使用专用账号成功连接；
2. 订阅 `bull-d3/<DN>/up`，启动约 1 秒看到第一条 heartbeat，此后每 30 秒一条；
3. ESPHome 日志显示发现 FEB3 服务，并发出 `auth_request`；
4. HA 日志和 MQTT 消息显示握手完成，但日志中不应出现 `ble_key`；
5. HA 实体出现实时状态、电压、电流和温度；
6. 插枪后测试模式切换；
7. 最后在有人看护、可随时断电的情况下测试启动和停止。

## 6. 日志

HA 调试日志：

```yaml
logger:
  default: info
  logs:
    custom_components.bull_d3_mqtt: debug
```

实现不会主动记录密码、token、random 或 bleKey。分享日志前仍应遮盖公网域名、MQTT
用户名、设备 DN、iotId 和手机号。
