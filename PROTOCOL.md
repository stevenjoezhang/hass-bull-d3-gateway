# HA ↔ DTU ↔ ESP32-C3 消息协议

协议版本为 `1`。DTU 关闭通道区分，只启用 MQTT 通道 1：

- HA 下行 topic：`bull-d3/<DN>/down`
- 网关上行 topic：`bull-d3/<DN>/up`

MQTT payload 和 UART payload 都是同一条 UTF-8 JSON，结尾带 `\n`。DTU 的
串口空闲打包时间建议设为 30 ms。所有 MQTT 消息使用 QoS 1、`retain=false`。

每条消息包含：

```json
{"v":1,"type":"heartbeat","dn":"C411E0533F92"}
```

## 握手

```text
C3  -> HA   auth_request(session)
HA  -> C3   auth_random(session, random)
C3  -> BLE  command 0x10
BLE -> C3   command 0x11(cipher)
C3  -> HA   auth_cipher(session, cipher)
HA  -> C3   auth_key(session, random, ble_key)
C3  -> BLE  command 0x12(value=00)
BLE -> C3   command 0x13
C3  -> HA   availability(online=true, authenticated=true)
```

`random` 和 `ble_key` 只用于当前 BLE 连接，不得 retain 或写入日志。

## 控制

```json
{"v":1,"type":"command","id":"uuid","command":"refresh"}
{"v":1,"type":"command","id":"uuid","command":"start"}
{"v":1,"type":"command","id":"uuid","command":"stop"}
{"v":1,"type":"command","id":"uuid","command":"mode","value":0}
```

回复：

```json
{"v":1,"type":"result","id":"uuid","ok":true}
{"v":1,"type":"result","id":"uuid","ok":false,"error":"not_plugged"}
```

状态采用完整快照，未知字段省略：

```json
{
  "v": 1,
  "type": "state",
  "work_state": 2,
  "gun_state": 1,
  "charge_mode": 0,
  "charging_time": 120,
  "voltage": 220.1,
  "current": 31.8,
  "power": 6.99,
  "energy": 3.2,
  "mainboard_temperature": 30.0,
  "slot_temperature": 31.0,
  "gun_temperature": 27.0,
  "fault": ""
}
```

ESP32-C3 同一时刻只执行一个业务命令，忙时返回 `busy`，并缓存最近 8 个请求 ID 的
结果。QoS 1 重投只会重放结果，不会再次执行控制。DTU 的 MQTT clean session 必须
保持开启，下行消息必须为 `retain=false`，避免离线后补发过期的充电命令。
