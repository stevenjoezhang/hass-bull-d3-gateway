#pragma once

#include "esphome/components/ble_client/ble_client.h"
#include "esphome/components/json/json_util.h"
#include "esphome/components/uart/uart.h"
#include "esphome/core/component.h"

#ifdef USE_ESP32

#include <array>
#include <functional>
#include <map>
#include <string>
#include <vector>

#include <esp_gattc_api.h>

namespace esphome::bull_d3_gateway {

namespace espbt = esphome::esp32_ble_tracker;

class BullD3Gateway final : public Component,
                            public uart::UARTDevice,
                            public ble_client::BLEClientNode {
 public:
  void setup() override;
  void loop() override;
  void dump_config() override;
  float get_setup_priority() const override;
  void gattc_event_handler(esp_gattc_cb_event_t event, esp_gatt_if_t gattc_if,
                           esp_ble_gattc_cb_param_t *param) override;

  void set_device_name(const std::string &device_name) { this->device_name_ = device_name; }

 protected:
  enum class Phase : uint8_t {
    DISCONNECTED,
    GATT_READY,
    WAIT_RANDOM,
    WAIT_CIPHER,
    WAIT_KEY,
    WAIT_AUTH_DONE,
    AUTHENTICATED,
  };

  enum class PendingKind : uint8_t {
    NONE,
    REFRESH_WORK,
    REFRESH_GUN,
    REFRESH_MODE,
    REFRESH_REAL,
    REFRESH_FAULT,
    CONTROL_WORK,
    CONTROL_GUN,
    CONTROL_VERIFY,
    MODE_WRITE,
    MODE_VERIFY,
  };

  struct PendingRequest {
    PendingKind kind{PendingKind::NONE};
    uint8_t outer_id{0};
    uint8_t transaction_id{0};
    uint16_t attr_type{0};
    uint32_t deadline{0};
  };

  struct FragmentBuffer {
    uint8_t last{0};
    std::array<bool, 16> present{};
    std::array<std::vector<uint8_t>, 16> parts;
  };

  struct CommandResult {
    std::string request_id;
    bool ok{false};
    std::string error;
    bool sent{false};
  };

  void read_uart_();
  void handle_uart_line_(const std::string &line);
  void handle_command_(const std::string &request_id, const std::string &command, int value);
  void start_auth_();
  void reset_session_();
  void maybe_finish_gatt_setup_();
  void retry_gatt_connection_();
  void handle_ble_frame_(const uint8_t *data, size_t length);
  void handle_complete_frame_(uint8_t message_id, uint8_t command, const std::vector<uint8_t> &payload);
  void handle_business_(uint8_t message_id, uint8_t command, const std::vector<uint8_t> &payload);
  void process_pending_(PendingKind kind);
  void handle_pending_timeout_();

  bool write_plain_(uint8_t command, const std::vector<uint8_t> &payload);
  bool write_encrypted_(uint8_t message_id, uint8_t command, const std::vector<uint8_t> &payload);
  bool write_frame_(const std::vector<uint8_t> &frame);
  bool decrypt_(const uint8_t *cipher, size_t length, uint8_t clear_length, std::vector<uint8_t> &plain);
  bool encrypt_(const std::vector<uint8_t> &plain, std::vector<uint8_t> &cipher);
  bool send_request_(uint16_t attr_type, const std::vector<uint8_t> *value, PendingKind kind,
                     uint32_t timeout_ms = 8000);
  bool send_service_(uint16_t attr_type);
  uint8_t next_id_();

  void start_refresh_(const std::string &request_id = "");
  void finish_command_(bool ok, const std::string &error = "", bool sent = false);
  void apply_value_(uint16_t attr_type, const uint8_t *value, size_t length);
  void publish_state_();
  void publish_availability_(bool online, bool authenticated);
  void publish_heartbeat_();
  void publish_auth_request_();
  void publish_auth_cipher_(const std::vector<uint8_t> &cipher);
  void publish_result_(const std::string &request_id, bool ok, const std::string &error, bool sent);
  void write_json_(const std::function<void(JsonObject)> &builder);

  static bool parse_hex_(const std::string &hex, uint8_t *output, size_t output_length);
  static std::string to_hex_(const uint8_t *data, size_t length);
  static bool time_reached_(uint32_t now, uint32_t target);

  std::string device_name_;
  std::string uart_line_;
  std::string auth_session_;
  std::string active_request_id_;
  std::map<uint16_t, FragmentBuffer> fragments_;
  std::vector<CommandResult> recent_results_;

  Phase phase_{Phase::DISCONNECTED};
  PendingRequest pending_;
  uint8_t message_id_{0};
  uint16_t write_handle_{0};
  bool write_response_{true};
  std::vector<uint16_t> notify_handles_;
  std::vector<uint16_t> notify_descriptor_handles_;
  uint8_t notify_registrations_pending_{0};
  uint8_t notify_descriptors_pending_{0};
  bool notify_setup_failed_{false};
  std::array<uint8_t, 16> aes_key_{};
  std::array<uint8_t, 16> aes_iv_{};
  bool have_random_{false};

  int work_state_{0};
  int gun_state_{0};
  int charge_mode_{0};
  bool have_work_state_{false};
  bool have_gun_state_{false};
  bool have_charge_mode_{false};
  uint32_t charging_time_{0};
  float voltage_{0};
  float current_{0};
  float power_{0};
  float energy_{0};
  float mainboard_temperature_{0};
  float slot_temperature_{0};
  float gun_temperature_{0};
  bool have_real_info_{false};
  std::string fault_;
  bool have_fault_{false};
  bool state_dirty_{false};

  int control_action_{0};  // 1=start, 2=stop, 3=mode
  int requested_mode_{0};
  uint32_t control_confirm_at_{0};
  uint32_t gatt_setup_deadline_{0};
  uint32_t auth_deadline_{0};
  uint32_t next_refresh_at_{0};
  uint32_t next_heartbeat_at_{0};
  uint32_t state_publish_at_{0};
};

}  // namespace esphome::bull_d3_gateway

#endif
