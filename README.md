# 公牛 D3-B32EB ESP32-C3 4G MQTT BLE 网关

这是一个独立的 Home Assistant 与 ESPHome 网关实现，只支持：

- 7kW 交流充电桩（优享蓝牙款）D3-B32EB；
- MosHome 全局产品 ID（PID）`309`；
- Home Assistant 自己的 MQTT 集成和 Mosquitto broker；
- 飞思创 DTU 通过 UART 连接 ESP32-C3；
- ESP32-C3 通过 BLE 连接充电桩。

目录分为两部分：

```text
home_assistant/custom_components/bull_d3_mqtt/
    Home Assistant 自定义集成：登录 MosHome、发现并选择一台 PID 309
    设备、完成云端 BLE 握手、创建实体并通过 MQTT 控制网关。

esphome/components/bull_d3_gateway/
    ESP32-C3 ESPHome 外部组件：接收 DTU 的 UART 数据、执行 FEB3 GATT/AES
    协议、读取状态并执行 start/stop/mode。
```

这不是 ESPHome Bluetooth Proxy。DTU 没有给 ESP32-C3 提供 IP 网络，标准
ESPHome Native API 无法通过这条链路工作。ESPHome 在这里仅作为 ESP32-C3
固件构建系统，HA 与 ESP32-C3 之间使用 DTU 的 MQTT 串口透传。

硬件基线为 ESP32-C3，DTU 串口固定使用：

- ESP32-C3 GPIO21（TX）→ DTU RX；
- ESP32-C3 GPIO20（RX）← DTU TX；
- 两边 GND 共地，TTL 电平必须是 3.3 V。

GPIO16/17 是经典 ESP32 示例里常见的 UART2 引脚，但在 ESP32-C3 模组上通常
用于 SPI Flash，本项目不会使用它们。

## 当前状态

HA 端已经按单设备模型实现，配置流程为：

1. 检查 HA 的 MQTT 集成已经配置；
2. 输入公牛智家手机号和密码；
3. 从账号全部家庭中选择一台 PID 309 充电桩；
4. 根据设备 DN 自动生成专用 MQTT topic。

ESP32-C3 端包含已从官方 APK 和实机日志确认的协议：

- FEB3/FED5/FED6/FED8 GATT；
- `confirmRandom -> 0x10/0x11 -> confirmDevice -> 0x12/0x13`；
- AES-128-CBC + PKCS#7；
- D0 读取、D1 写入；
- `WorkState`、`GunState`、`DeviceRealInfo`、`ChargeMode` 和故障信息；
- `AppStartCharge=0x9000`、`AppStopCharge=0x9001`；
- 无业务 ACK 时用后续 `WorkState` 读取确认 start/stop。

ESP32-C3 与 DTU 使用 GPIO21/20 双向透传、DTU 上行 MQTT 已获实机验证。示例配置
已使用 ESPHome 2026.7.2 / ESP-IDF 5.5.5 完成配置校验和完整固件编译；
Python 端已通过 Ruff、`compileall` 和 JSON 语法检查。握手消息会按 session 串行
去重，控制结果缓存最近 8 个请求 ID，以避免 MQTT QoS 1 重投导致重复控制。

完整的 HA → MQTT → DTU → ESP32-C3 → BLE → 充电桩控制链路仍应视为测试版。
请严格按 [INSTALL.zh-CN.md](INSTALL.zh-CN.md) 的分阶段步骤验证，不要直接从
公网发送首次充电命令。

## 快速开始

1. 把 `home_assistant/custom_components/bull_d3_mqtt` 复制到 HA 的
   `/config/custom_components/`；
2. 在 HA 图形界面添加 `Bull D3 MQTT Gateway` 并登录公牛智家账号；
3. 复制 `esphome/d3_b32eb_gateway.example.yaml`，填入配置流程显示的 DN；
4. 编译并烧录 ESP32-C3；
5. 按 [INSTALL.zh-CN.md](INSTALL.zh-CN.md) 配置 DTU 和 Mosquitto ACL。
