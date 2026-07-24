#include "bull_d3_gateway.h"

#include "esphome/core/hal.h"
#include "esphome/core/log.h"

#ifdef USE_ESP32

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>

#include <mbedtls/aes.h>

namespace esphome::bull_d3_gateway {

static const char *const TAG = "bull_d3_gateway";

static constexpr uint16_t SERVICE_UUID = 0xFEB3;
static constexpr uint16_t WRITE_UUID = 0xFED5;
static constexpr uint16_t WRITE_NO_RESPONSE_UUID = 0xFED7;
static constexpr uint16_t NOTIFY_UUID = 0xFED8;
static constexpr uint16_t INDICATE_UUID = 0xFED6;

static constexpr uint8_t CMD_EVENT = 0x01;
static constexpr uint8_t CMD_REQUEST = 0x02;
static constexpr uint8_t CMD_RESPONSE = 0x03;
static constexpr uint8_t CMD_BUBBLING_EVENT = 0x0C;
static constexpr uint8_t CMD_AUTH_RANDOM = 0x10;
static constexpr uint8_t CMD_AUTH_CIPHER = 0x11;
static constexpr uint8_t CMD_AUTH_RESULT = 0x12;
static constexpr uint8_t CMD_AUTH_DONE = 0x13;

static constexpr uint16_t ATTR_WORK_STATE = 0x0105;
static constexpr uint16_t ATTR_REAL_INFO = 0x0209;
static constexpr uint16_t ATTR_FAULT_INFO = 0x0301;
static constexpr uint16_t ATTR_GUN_STATE = 0x0600;
static constexpr uint16_t ATTR_CHARGE_MODE = 0x0624;
static constexpr uint16_t SERVICE_START = 0x9000;
static constexpr uint16_t SERVICE_STOP = 0x9001;

static constexpr uint32_t AUTH_TIMEOUT_MS = 20000;
static constexpr uint32_t REFRESH_INTERVAL_MS = 15000;
static constexpr uint32_t HEARTBEAT_INTERVAL_MS = 30000;
static constexpr size_t MAX_UART_LINE = 2048;
static constexpr size_t RECENT_RESULT_COUNT = 8;

float BullD3Gateway::get_setup_priority() const { return setup_priority::DATA; }

void BullD3Gateway::setup() {
  this->uart_line_.reserve(512);
  this->next_heartbeat_at_ = millis() + 1000;
  ESP_LOGI(TAG, "D3 MQTT UART gateway initialized for DN %s", this->device_name_.c_str());
}

void BullD3Gateway::dump_config() {
  ESP_LOGCONFIG(TAG, "Bull D3 MQTT UART gateway:");
  ESP_LOGCONFIG(TAG, "  Device DN: %s", this->device_name_.c_str());
  this->check_uart_settings(115200);
}

bool BullD3Gateway::time_reached_(uint32_t now, uint32_t target) {
  return static_cast<int32_t>(now - target) >= 0;
}

void BullD3Gateway::loop() {
  this->read_uart_();
  const uint32_t now = millis();

  if (this->pending_.kind != PendingKind::NONE && this->time_reached_(now, this->pending_.deadline))
    this->handle_pending_timeout_();

  if (this->gatt_setup_deadline_ != 0 && this->time_reached_(now, this->gatt_setup_deadline_)) {
    ESP_LOGW(TAG, "D3 notification setup timed out; reconnecting to retry");
    this->gatt_setup_deadline_ = 0;
    this->retry_gatt_connection_();
  }

  if (this->control_confirm_at_ != 0 && this->pending_.kind == PendingKind::NONE &&
      this->time_reached_(now, this->control_confirm_at_)) {
    this->control_confirm_at_ = 0;
    if (!this->send_request_(ATTR_WORK_STATE, nullptr, PendingKind::CONTROL_VERIFY))
      this->finish_command_(false, "ble_write_failed", true);
  }

  if ((this->phase_ == Phase::WAIT_RANDOM || this->phase_ == Phase::WAIT_CIPHER ||
       this->phase_ == Phase::WAIT_KEY || this->phase_ == Phase::WAIT_AUTH_DONE) &&
      this->time_reached_(now, this->auth_deadline_)) {
    ESP_LOGW(TAG, "BLE authentication timed out; starting a fresh cloud exchange");
    this->start_auth_();
  }

  if (this->phase_ == Phase::AUTHENTICATED && this->pending_.kind == PendingKind::NONE &&
      this->control_confirm_at_ == 0 && this->active_request_id_.empty() &&
      this->time_reached_(now, this->next_refresh_at_)) {
    this->start_refresh_();
  }

  if (this->state_dirty_ && this->time_reached_(now, this->state_publish_at_))
    this->publish_state_();

  if (this->time_reached_(now, this->next_heartbeat_at_)) {
    this->publish_heartbeat_();
    this->next_heartbeat_at_ = now + HEARTBEAT_INTERVAL_MS;
  }
}

void BullD3Gateway::read_uart_() {
  uint8_t byte;
  while (this->available() && this->read_byte(&byte)) {
    if (byte == '\n') {
      if (!this->uart_line_.empty()) {
        this->handle_uart_line_(this->uart_line_);
        this->uart_line_.clear();
      }
      continue;
    }
    if (byte == '\r')
      continue;
    if (this->uart_line_.size() >= MAX_UART_LINE) {
      ESP_LOGW(TAG, "Discarding oversized UART JSON message");
      this->uart_line_.clear();
      continue;
    }
    this->uart_line_.push_back(static_cast<char>(byte));
  }
}

void BullD3Gateway::handle_uart_line_(const std::string &line) {
  const bool valid = json::parse_json(line, [this](JsonObject root) -> bool {
    if ((root["v"] | 0) != 1)
      return false;
    const char *dn = root["dn"] | "";
    if (dn[0] != '\0' && this->device_name_ != dn)
      return false;
    const std::string type = root["type"] | "";

    if (type == "hello_request") {
      this->publish_heartbeat_();
      if (this->phase_ == Phase::GATT_READY || this->phase_ == Phase::WAIT_RANDOM)
        this->publish_auth_request_();
      return true;
    }

    if (type == "auth_random") {
      const std::string session = root["session"] | "";
      const std::string random_value = root["random"] | "";
      if (session != this->auth_session_ || this->phase_ != Phase::WAIT_RANDOM || random_value.size() != 16)
        return false;
      std::memcpy(this->aes_iv_.data(), random_value.data(), 16);
      this->have_random_ = true;
      ESP_LOGI(TAG, "Cloud challenge received; sending BLE authentication command 0x10");
      if (!this->write_plain_(CMD_AUTH_RANDOM, std::vector<uint8_t>(random_value.begin(), random_value.end()))) {
        this->start_auth_();
        return false;
      }
      this->phase_ = Phase::WAIT_CIPHER;
      this->auth_deadline_ = millis() + AUTH_TIMEOUT_MS;
      return true;
    }

    if (type == "auth_key") {
      const std::string session = root["session"] | "";
      const std::string random_value = root["random"] | "";
      const std::string key = root["ble_key"] | "";
      if (session != this->auth_session_ || this->phase_ != Phase::WAIT_KEY || !this->have_random_ ||
          random_value.size() != 16 || std::memcmp(random_value.data(), this->aes_iv_.data(), 16) != 0 ||
          !parse_hex_(key, this->aes_key_.data(), this->aes_key_.size()))
        return false;
      ESP_LOGI(TAG, "Cloud BLE key received; sending BLE authentication command 0x12");
      if (!this->write_plain_(CMD_AUTH_RESULT, {0x00})) {
        this->start_auth_();
        return false;
      }
      this->phase_ = Phase::WAIT_AUTH_DONE;
      this->auth_deadline_ = millis() + AUTH_TIMEOUT_MS;
      return true;
    }

    if (type == "auth_error") {
      const std::string session = root["session"] | "";
      if (session == this->auth_session_)
        this->auth_deadline_ = millis() + 5000;
      return true;
    }

    if (type == "command") {
      const std::string request_id = root["id"] | "";
      const std::string command = root["command"] | "";
      const int value = root["value"] | -1;
      this->handle_command_(request_id, command, value);
      return true;
    }
    return false;
  });
  if (!valid)
    ESP_LOGW(TAG, "Ignored invalid or out-of-state UART JSON message");
}

void BullD3Gateway::handle_command_(const std::string &request_id, const std::string &command, int value) {
  if (request_id.empty())
    return;
  if (request_id == this->active_request_id_)
    return;  // QoS 1 redelivery of an in-flight command.
  for (const auto &result : this->recent_results_) {
    if (request_id == result.request_id) {
      this->publish_result_(request_id, result.ok, result.error, result.sent);
      return;
    }
  }
  if (this->phase_ != Phase::AUTHENTICATED) {
    this->publish_result_(request_id, false, "not_authenticated", false);
    return;
  }
  ESP_LOGI(TAG, "Received MQTT control command: %s", command.c_str());
  if (!this->active_request_id_.empty() || this->pending_.kind != PendingKind::NONE || this->control_confirm_at_ != 0) {
    this->publish_result_(request_id, false, "busy", false);
    return;
  }

  this->active_request_id_ = request_id;
  if (command == "refresh") {
    this->start_refresh_(request_id);
    return;
  }
  if (command == "start" || command == "stop") {
    this->control_action_ = command == "start" ? 1 : 2;
    if (!this->send_request_(ATTR_WORK_STATE, nullptr, PendingKind::CONTROL_WORK))
      this->finish_command_(false, "ble_write_failed");
    return;
  }
  if (command == "mode") {
    if (value != 0 && value != 1) {
      this->finish_command_(false, "invalid_mode");
      return;
    }
    this->control_action_ = 3;
    this->requested_mode_ = value;
    const std::vector<uint8_t> mode{static_cast<uint8_t>(value)};
    if (!this->send_request_(ATTR_CHARGE_MODE, &mode, PendingKind::MODE_WRITE, 2000))
      this->finish_command_(false, "ble_write_failed");
    return;
  }
  this->finish_command_(false, "unknown_command");
}

void BullD3Gateway::reset_session_() {
  this->phase_ = Phase::DISCONNECTED;
  this->pending_ = {};
  this->fragments_.clear();
  this->write_handle_ = 0;
  this->notify_handles_.clear();
  this->notify_descriptor_handles_.clear();
  this->notify_registrations_pending_ = 0;
  this->notify_descriptors_pending_ = 0;
  this->notify_setup_failed_ = false;
  this->gatt_setup_deadline_ = 0;
  this->have_random_ = false;
  this->auth_session_.clear();
  this->control_confirm_at_ = 0;
  if (!this->active_request_id_.empty())
    this->finish_command_(false, "ble_disconnected");
  this->publish_availability_(false, false);
}

void BullD3Gateway::retry_gatt_connection_() {
  this->gatt_setup_deadline_ = 0;
  this->node_state = espbt::ClientState::ESTABLISHED;
  this->defer("d3-gatt-retry", [this]() {
    if (this->parent() != nullptr)
      this->parent()->disconnect();
  });
}

void BullD3Gateway::maybe_finish_gatt_setup_() {
  if (this->notify_registrations_pending_ != 0 || this->notify_descriptors_pending_ != 0)
    return;
  if (this->notify_setup_failed_) {
    ESP_LOGW(TAG, "D3 notification setup failed; reconnecting to retry");
    this->retry_gatt_connection_();
    return;
  }
  this->gatt_setup_deadline_ = 0;
  this->phase_ = Phase::GATT_READY;
  this->node_state = espbt::ClientState::ESTABLISHED;
  ESP_LOGI(TAG, "D3 GATT notifications are enabled");
  this->start_auth_();
}

void BullD3Gateway::start_auth_() {
  if (this->write_handle_ == 0)
    return;
  this->phase_ = Phase::WAIT_RANDOM;
  this->have_random_ = false;
  this->pending_ = {};
  this->fragments_.clear();
  char session[24];
  std::snprintf(session, sizeof(session), "%08lX-%02X", static_cast<unsigned long>(millis()), this->next_id_());
  this->auth_session_ = session;
  this->auth_deadline_ = millis() + AUTH_TIMEOUT_MS;
  ESP_LOGI(TAG, "Requesting a fresh cloud-assisted BLE authentication session");
  this->publish_auth_request_();
}

void BullD3Gateway::gattc_event_handler(esp_gattc_cb_event_t event, esp_gatt_if_t gattc_if,
                                        esp_ble_gattc_cb_param_t *param) {
  switch (event) {
    case ESP_GATTC_DISCONNECT_EVT:
      this->reset_session_();
      break;

    case ESP_GATTC_SEARCH_CMPL_EVT: {
      auto *write = this->parent()->get_characteristic(SERVICE_UUID, WRITE_UUID);
      if (write != nullptr && (write->properties & ESP_GATT_CHAR_PROP_BIT_WRITE) != 0) {
        this->write_handle_ = write->handle;
        this->write_response_ = true;
      } else {
        write = this->parent()->get_characteristic(SERVICE_UUID, WRITE_NO_RESPONSE_UUID);
        if (write == nullptr) {
          ESP_LOGE(TAG, "D3 FEB3 write characteristic was not found");
          this->retry_gatt_connection_();
          break;
        }
        this->write_handle_ = write->handle;
        this->write_response_ = false;
      }

      this->notify_handles_.clear();
      this->notify_descriptor_handles_.clear();
      for (uint16_t uuid : {NOTIFY_UUID, INDICATE_UUID}) {
        auto *characteristic = this->parent()->get_characteristic(SERVICE_UUID, uuid);
        if (characteristic != nullptr) {
          this->notify_handles_.push_back(characteristic->handle);
          auto *descriptor = this->parent()->get_config_descriptor(characteristic->handle);
          if (descriptor != nullptr)
            this->notify_descriptor_handles_.push_back(descriptor->handle);
        }
      }
      if (this->notify_handles_.empty() ||
          this->notify_descriptor_handles_.size() != this->notify_handles_.size()) {
        ESP_LOGE(TAG, "D3 FEB3 notify characteristics or CCCD descriptors were not found");
        this->retry_gatt_connection_();
        break;
      }
      this->notify_setup_failed_ = false;
      this->notify_registrations_pending_ = this->notify_handles_.size();
      this->notify_descriptors_pending_ = this->notify_descriptor_handles_.size();
      this->gatt_setup_deadline_ = millis() + 10000;
      std::vector<uint16_t> failed_descriptors;
      for (size_t index = 0; index < this->notify_handles_.size(); index++) {
        const uint16_t handle = this->notify_handles_[index];
        const esp_err_t status = esp_ble_gattc_register_for_notify(
            this->parent()->get_gattc_if(), this->parent()->get_remote_bda(), handle);
        if (status != ESP_OK) {
          ESP_LOGW(TAG, "Could not register D3 notification handle 0x%04X: %d", handle, status);
          this->notify_setup_failed_ = true;
          if (this->notify_registrations_pending_ > 0)
            this->notify_registrations_pending_--;
          failed_descriptors.push_back(this->notify_descriptor_handles_[index]);
        }
      }
      for (uint16_t descriptor_handle : failed_descriptors) {
          auto descriptor = std::find(this->notify_descriptor_handles_.begin(),
                                      this->notify_descriptor_handles_.end(), descriptor_handle);
          if (descriptor != this->notify_descriptor_handles_.end())
            this->notify_descriptor_handles_.erase(descriptor);
      }
      this->notify_descriptors_pending_ = this->notify_descriptor_handles_.size();
      this->maybe_finish_gatt_setup_();
      break;
    }

    case ESP_GATTC_REG_FOR_NOTIFY_EVT:
      for (uint16_t handle : this->notify_handles_) {
        if (param->reg_for_notify.handle != handle)
          continue;
        if (param->reg_for_notify.status != ESP_GATT_OK) {
          ESP_LOGW(TAG, "D3 notification registration failed for 0x%04X", handle);
          this->notify_setup_failed_ = true;
        }
        if (this->notify_registrations_pending_ > 0)
          this->notify_registrations_pending_--;
        this->maybe_finish_gatt_setup_();
        break;
      }
      break;

    case ESP_GATTC_WRITE_DESCR_EVT:
      for (auto descriptor = this->notify_descriptor_handles_.begin();
           descriptor != this->notify_descriptor_handles_.end(); descriptor++) {
        const uint16_t handle = *descriptor;
        if (param->write.handle != handle)
          continue;
        if (param->write.status != ESP_GATT_OK) {
          ESP_LOGW(TAG, "D3 notification descriptor write failed for 0x%04X", handle);
          this->notify_setup_failed_ = true;
        }
        this->notify_descriptor_handles_.erase(descriptor);
        this->notify_descriptors_pending_ = this->notify_descriptor_handles_.size();
        this->maybe_finish_gatt_setup_();
        break;
      }
      break;

    case ESP_GATTC_NOTIFY_EVT:
      for (uint16_t handle : this->notify_handles_) {
        if (param->notify.handle == handle) {
          this->handle_ble_frame_(param->notify.value, param->notify.value_len);
          break;
        }
      }
      break;

    default:
      break;
  }
}

void BullD3Gateway::handle_ble_frame_(const uint8_t *data, size_t length) {
  if (length < 4)
    return;
  const uint8_t message_id = data[0] & 0x0F;
  const uint8_t command = data[1];
  const uint8_t fragment = data[2];
  const uint8_t clear_length = data[3];
  const uint8_t index = fragment & 0x0F;
  const uint8_t last = fragment >> 4;
  if (index > last || last > 15)
    return;

  std::vector<uint8_t> payload;
  const bool encrypted = (data[0] & 0x10) != 0 && command != 0x20 && command != 0x21;
  if (encrypted) {
    if (this->phase_ != Phase::AUTHENTICATED || !this->decrypt_(data + 4, length - 4, clear_length, payload))
      return;
  } else {
    payload.assign(data + 4, data + length);
    if (payload.size() != clear_length)
      return;
  }

  const uint16_t key = (static_cast<uint16_t>(message_id) << 8) | command;
  if (index == 0)
    this->fragments_.erase(key);
  auto &buffer = this->fragments_[key];
  if (index == 0)
    buffer.last = last;
  if (buffer.last != last) {
    this->fragments_.erase(key);
    return;
  }
  buffer.parts[index] = std::move(payload);
  buffer.present[index] = true;
  for (uint8_t part = 0; part <= last; part++) {
    if (!buffer.present[part])
      return;
  }
  std::vector<uint8_t> complete;
  for (uint8_t part = 0; part <= last; part++)
    complete.insert(complete.end(), buffer.parts[part].begin(), buffer.parts[part].end());
  this->fragments_.erase(key);
  this->handle_complete_frame_(message_id, command, complete);
}

void BullD3Gateway::handle_complete_frame_(uint8_t message_id, uint8_t command,
                                           const std::vector<uint8_t> &payload) {
  if (command == CMD_AUTH_CIPHER && this->phase_ == Phase::WAIT_CIPHER && payload.size() == 16) {
    ESP_LOGI(TAG, "BLE authentication cipher received; asking HA to confirm it");
    this->publish_auth_cipher_(payload);
    this->phase_ = Phase::WAIT_KEY;
    this->auth_deadline_ = millis() + AUTH_TIMEOUT_MS;
    return;
  }
  if (command == CMD_AUTH_DONE && this->phase_ == Phase::WAIT_AUTH_DONE) {
    this->phase_ = Phase::AUTHENTICATED;
    this->auth_deadline_ = 0;
    ESP_LOGI(TAG, "D3 BLE authentication completed");
    this->publish_availability_(true, true);
    this->next_refresh_at_ = millis() + REFRESH_INTERVAL_MS;
    this->start_refresh_();
    return;
  }
  if (this->phase_ == Phase::AUTHENTICATED &&
      (command == CMD_EVENT || command == CMD_BUBBLING_EVENT || command == CMD_RESPONSE))
    this->handle_business_(message_id, command, payload);
}

void BullD3Gateway::handle_business_(uint8_t message_id, uint8_t command,
                                     const std::vector<uint8_t> &payload) {
  if (payload.size() < 7 || payload[0] != 0x41)
    return;
  const uint8_t opcode = payload[1];
  const uint8_t transaction_id = payload[4];
  const uint16_t attr_type = payload[5] | (static_cast<uint16_t>(payload[6]) << 8);
  this->apply_value_(attr_type, payload.data() + 7, payload.size() - 7);

  if (command != CMD_RESPONSE || this->pending_.kind == PendingKind::NONE ||
      message_id != this->pending_.outer_id || opcode != 0xD3 ||
      transaction_id != this->pending_.transaction_id || attr_type != this->pending_.attr_type)
    return;
  const PendingKind kind = this->pending_.kind;
  this->pending_ = {};
  this->process_pending_(kind);
}

void BullD3Gateway::process_pending_(PendingKind kind) {
  switch (kind) {
    case PendingKind::REFRESH_WORK:
      if (!this->send_request_(ATTR_GUN_STATE, nullptr, PendingKind::REFRESH_GUN))
        this->finish_command_(false, "ble_write_failed");
      break;
    case PendingKind::REFRESH_GUN:
      if (!this->send_request_(ATTR_CHARGE_MODE, nullptr, PendingKind::REFRESH_MODE))
        this->finish_command_(false, "ble_write_failed");
      break;
    case PendingKind::REFRESH_MODE:
      if (!this->send_request_(ATTR_REAL_INFO, nullptr, PendingKind::REFRESH_REAL))
        this->finish_command_(false, "ble_write_failed");
      break;
    case PendingKind::REFRESH_REAL:
      if (!this->send_request_(ATTR_FAULT_INFO, nullptr, PendingKind::REFRESH_FAULT))
        this->finish_command_(false, "ble_write_failed");
      break;
    case PendingKind::REFRESH_FAULT:
      this->publish_state_();
      if (!this->active_request_id_.empty())
        this->finish_command_(true);
      break;

    case PendingKind::CONTROL_WORK:
      if (!this->send_request_(ATTR_GUN_STATE, nullptr, PendingKind::CONTROL_GUN))
        this->finish_command_(false, "ble_write_failed");
      break;
    case PendingKind::CONTROL_GUN:
      if (!this->have_work_state_ || !this->have_gun_state_) {
        this->finish_command_(false, "missing_preflight_state");
      } else if (this->gun_state_ == 0) {
        this->finish_command_(false, "not_plugged");
      } else if (this->control_action_ == 1 && (this->work_state_ == 2 || this->work_state_ == 10)) {
        this->finish_command_(false, "already_charging");
      } else if (this->control_action_ == 2 && this->work_state_ != 2 && this->work_state_ != 10) {
        this->finish_command_(false, "not_charging");
      } else if (!this->send_service_(this->control_action_ == 1 ? SERVICE_START : SERVICE_STOP)) {
        this->finish_command_(false, "ble_write_failed");
      } else {
        // The field firmware may omit command 0x03 here. Match the App by
        // observing events and explicitly reading WorkState after the write.
        this->control_confirm_at_ = millis() + 3000;
      }
      break;
    case PendingKind::CONTROL_VERIFY: {
      const bool expected = this->control_action_ == 1
                                ? (this->work_state_ == 1 || this->work_state_ == 2 || this->work_state_ == 10)
                                : (this->work_state_ == 0 || this->work_state_ == 3 || this->work_state_ == 4);
      this->finish_command_(expected, expected ? "" : "state_not_confirmed", true);
      break;
    }

    case PendingKind::MODE_WRITE:
      if (!this->send_request_(ATTR_CHARGE_MODE, nullptr, PendingKind::MODE_VERIFY))
        this->finish_command_(false, "ble_write_failed", true);
      break;
    case PendingKind::MODE_VERIFY:
      this->finish_command_(this->have_charge_mode_ && this->charge_mode_ == this->requested_mode_,
                            this->have_charge_mode_ && this->charge_mode_ == this->requested_mode_
                                ? ""
                                : "mode_not_confirmed",
                            true);
      break;
    case PendingKind::NONE:
      break;
  }
}

void BullD3Gateway::handle_pending_timeout_() {
  const PendingKind kind = this->pending_.kind;
  this->pending_ = {};
  if (kind == PendingKind::MODE_WRITE) {
    if (!this->send_request_(ATTR_CHARGE_MODE, nullptr, PendingKind::MODE_VERIFY))
      this->finish_command_(false, "ble_write_failed", true);
    return;
  }
  if (!this->active_request_id_.empty())
    this->finish_command_(false, "ble_response_timeout", this->control_action_ != 0);
  this->next_refresh_at_ = millis() + REFRESH_INTERVAL_MS;
}

uint8_t BullD3Gateway::next_id_() {
  this->message_id_ = this->message_id_ % 15 + 1;
  return this->message_id_;
}

bool BullD3Gateway::write_plain_(uint8_t command, const std::vector<uint8_t> &payload) {
  if (payload.size() > 255)
    return false;
  std::vector<uint8_t> frame{this->next_id_(), command, 0, static_cast<uint8_t>(payload.size())};
  frame.insert(frame.end(), payload.begin(), payload.end());
  return this->write_frame_(frame);
}

bool BullD3Gateway::write_encrypted_(uint8_t message_id, uint8_t command,
                                     const std::vector<uint8_t> &payload) {
  if (payload.size() > 255)
    return false;
  std::vector<uint8_t> cipher;
  if (!this->encrypt_(payload, cipher))
    return false;
  std::vector<uint8_t> frame{static_cast<uint8_t>(0x10 | message_id), command, 0,
                             static_cast<uint8_t>(payload.size())};
  frame.insert(frame.end(), cipher.begin(), cipher.end());
  return this->write_frame_(frame);
}

bool BullD3Gateway::write_frame_(const std::vector<uint8_t> &frame) {
  if (this->write_handle_ == 0 || this->parent() == nullptr)
    return false;
  const esp_err_t status = esp_ble_gattc_write_char(
      this->parent()->get_gattc_if(), this->parent()->get_conn_id(), this->write_handle_, frame.size(),
      const_cast<uint8_t *>(frame.data()),
      this->write_response_ ? ESP_GATT_WRITE_TYPE_RSP : ESP_GATT_WRITE_TYPE_NO_RSP, ESP_GATT_AUTH_REQ_NONE);
  if (status != ESP_OK)
    ESP_LOGW(TAG, "D3 GATT write failed: %d", status);
  return status == ESP_OK;
}

bool BullD3Gateway::encrypt_(const std::vector<uint8_t> &plain, std::vector<uint8_t> &cipher) {
  const size_t padding = 16 - plain.size() % 16;
  cipher = plain;
  cipher.insert(cipher.end(), padding, static_cast<uint8_t>(padding));
  std::array<uint8_t, 16> iv = this->aes_iv_;
  mbedtls_aes_context context;
  mbedtls_aes_init(&context);
  int status = mbedtls_aes_setkey_enc(&context, this->aes_key_.data(), 128);
  if (status == 0)
    status = mbedtls_aes_crypt_cbc(&context, MBEDTLS_AES_ENCRYPT, cipher.size(), iv.data(), cipher.data(), cipher.data());
  mbedtls_aes_free(&context);
  return status == 0;
}

bool BullD3Gateway::decrypt_(const uint8_t *cipher, size_t length, uint8_t clear_length,
                            std::vector<uint8_t> &plain) {
  if (length == 0 || length % 16 != 0)
    return false;
  plain.assign(cipher, cipher + length);
  std::array<uint8_t, 16> iv = this->aes_iv_;
  mbedtls_aes_context context;
  mbedtls_aes_init(&context);
  int status = mbedtls_aes_setkey_dec(&context, this->aes_key_.data(), 128);
  if (status == 0)
    status = mbedtls_aes_crypt_cbc(&context, MBEDTLS_AES_DECRYPT, length, iv.data(), plain.data(), plain.data());
  mbedtls_aes_free(&context);
  if (status != 0 || plain.empty())
    return false;
  const uint8_t padding = plain.back();
  if (padding == 0 || padding > 16 || padding > plain.size())
    return false;
  for (size_t index = plain.size() - padding; index < plain.size(); index++) {
    if (plain[index] != padding)
      return false;
  }
  plain.resize(plain.size() - padding);
  return plain.size() == clear_length;
}

bool BullD3Gateway::send_request_(uint16_t attr_type, const std::vector<uint8_t> *value, PendingKind kind,
                                  uint32_t timeout_ms) {
  if (this->phase_ != Phase::AUTHENTICATED || this->pending_.kind != PendingKind::NONE)
    return false;
  const uint8_t transaction_id = this->next_id_();
  const uint8_t outer_id = this->next_id_();
  std::vector<uint8_t> inner{0x41, value == nullptr ? static_cast<uint8_t>(0xD0) : static_cast<uint8_t>(0xD1),
                             0x12, 0x07, transaction_id, static_cast<uint8_t>(attr_type & 0xFF),
                             static_cast<uint8_t>(attr_type >> 8)};
  if (value != nullptr)
    inner.insert(inner.end(), value->begin(), value->end());
  this->pending_ = {kind, outer_id, transaction_id, attr_type, millis() + timeout_ms};
  if (this->write_encrypted_(outer_id, CMD_REQUEST, inner))
    return true;
  this->pending_ = {};
  return false;
}

bool BullD3Gateway::send_service_(uint16_t attr_type) {
  const uint8_t transaction_id = this->next_id_();
  const uint8_t outer_id = this->next_id_();
  const std::vector<uint8_t> inner{0x41, 0xD1, 0x12, 0x07, transaction_id,
                                   static_cast<uint8_t>(attr_type & 0xFF), static_cast<uint8_t>(attr_type >> 8)};
  return this->write_encrypted_(outer_id, CMD_REQUEST, inner);
}

void BullD3Gateway::start_refresh_(const std::string &request_id) {
  if (!request_id.empty())
    this->active_request_id_ = request_id;
  this->next_refresh_at_ = millis() + REFRESH_INTERVAL_MS;
  if (!this->send_request_(ATTR_WORK_STATE, nullptr, PendingKind::REFRESH_WORK) && !request_id.empty())
    this->finish_command_(false, "ble_write_failed");
}

void BullD3Gateway::finish_command_(bool ok, const std::string &error, bool sent) {
  if (!this->active_request_id_.empty())
    this->publish_result_(this->active_request_id_, ok, error, sent);
  this->active_request_id_.clear();
  this->control_action_ = 0;
  this->control_confirm_at_ = 0;
  this->next_refresh_at_ = millis() + REFRESH_INTERVAL_MS;
}

void BullD3Gateway::apply_value_(uint16_t attr_type, const uint8_t *value, size_t length) {
  if (attr_type == ATTR_WORK_STATE && length >= 1) {
    this->work_state_ = value[0];
    this->have_work_state_ = true;
  } else if (attr_type == ATTR_GUN_STATE && length >= 1) {
    this->gun_state_ = value[0];
    this->have_gun_state_ = true;
  } else if (attr_type == ATTR_CHARGE_MODE && length >= 1) {
    this->charge_mode_ = value[0];
    this->have_charge_mode_ = true;
  } else if (attr_type == ATTR_FAULT_INFO) {
    this->fault_.assign(reinterpret_cast<const char *>(value), length);
    while (!this->fault_.empty() && this->fault_.back() == '\0')
      this->fault_.pop_back();
    this->have_fault_ = true;
  } else if (attr_type == ATTR_REAL_INFO && length >= 32) {
    std::memcpy(&this->charging_time_, value, 4);
    std::memcpy(&this->voltage_, value + 4, 4);
    std::memcpy(&this->current_, value + 8, 4);
    std::memcpy(&this->power_, value + 12, 4);
    std::memcpy(&this->energy_, value + 16, 4);
    std::memcpy(&this->mainboard_temperature_, value + 20, 4);
    std::memcpy(&this->slot_temperature_, value + 24, 4);
    std::memcpy(&this->gun_temperature_, value + 28, 4);
    this->have_real_info_ = true;
  } else {
    return;
  }
  this->state_dirty_ = true;
  this->state_publish_at_ = millis() + 100;
}

void BullD3Gateway::write_json_(const std::function<void(JsonObject)> &builder) {
  auto payload = json::build_json(builder);
  this->write_array(reinterpret_cast<const uint8_t *>(payload.data()), payload.size());
  this->write_byte('\n');
}

void BullD3Gateway::publish_state_() {
  this->state_dirty_ = false;
  this->write_json_([this](JsonObject root) {
    root["v"] = 1;
    root["type"] = "state";
    root["dn"] = this->device_name_;
    if (this->have_work_state_)
      root["work_state"] = this->work_state_;
    if (this->have_gun_state_)
      root["gun_state"] = this->gun_state_;
    if (this->have_charge_mode_)
      root["charge_mode"] = this->charge_mode_;
    if (this->have_real_info_) {
      root["charging_time"] = this->charging_time_;
      if (std::isfinite(this->voltage_)) root["voltage"] = this->voltage_;
      if (std::isfinite(this->current_)) root["current"] = this->current_;
      if (std::isfinite(this->power_)) root["power"] = this->power_;
      if (std::isfinite(this->energy_)) root["energy"] = this->energy_;
      if (std::isfinite(this->mainboard_temperature_)) root["mainboard_temperature"] = this->mainboard_temperature_;
      if (std::isfinite(this->slot_temperature_)) root["slot_temperature"] = this->slot_temperature_;
      if (std::isfinite(this->gun_temperature_)) root["gun_temperature"] = this->gun_temperature_;
    }
    if (this->have_fault_)
      root["fault"] = this->fault_;
  });
}

void BullD3Gateway::publish_availability_(bool online, bool authenticated) {
  this->write_json_([this, online, authenticated](JsonObject root) {
    root["v"] = 1;
    root["type"] = "availability";
    root["dn"] = this->device_name_;
    root["online"] = online;
    root["authenticated"] = authenticated;
  });
}

void BullD3Gateway::publish_heartbeat_() {
  this->write_json_([this](JsonObject root) {
    root["v"] = 1;
    root["type"] = "heartbeat";
    root["dn"] = this->device_name_;
    root["authenticated"] = this->phase_ == Phase::AUTHENTICATED;
  });
}

void BullD3Gateway::publish_auth_request_() {
  this->write_json_([this](JsonObject root) {
    root["v"] = 1;
    root["type"] = "auth_request";
    root["dn"] = this->device_name_;
    root["session"] = this->auth_session_;
  });
}

void BullD3Gateway::publish_auth_cipher_(const std::vector<uint8_t> &cipher) {
  const std::string cipher_hex = to_hex_(cipher.data(), cipher.size());
  this->write_json_([this, &cipher_hex](JsonObject root) {
    root["v"] = 1;
    root["type"] = "auth_cipher";
    root["dn"] = this->device_name_;
    root["session"] = this->auth_session_;
    root["cipher"] = cipher_hex;
  });
}

void BullD3Gateway::publish_result_(const std::string &request_id, bool ok, const std::string &error, bool sent) {
  auto previous = std::find_if(this->recent_results_.begin(), this->recent_results_.end(),
                               [&request_id](const CommandResult &result) {
                                 return result.request_id == request_id;
                               });
  if (previous == this->recent_results_.end()) {
    if (this->recent_results_.size() >= RECENT_RESULT_COUNT)
      this->recent_results_.erase(this->recent_results_.begin());
    this->recent_results_.push_back({request_id, ok, error, sent});
  } else {
    previous->ok = ok;
    previous->error = error;
    previous->sent = sent;
  }
  if (ok) {
    ESP_LOGI(TAG, "Control request completed successfully");
  } else {
    ESP_LOGW(TAG, "Control request failed: %s%s", error.c_str(), sent ? " (write sent)" : "");
  }
  this->write_json_([this, &request_id, ok, &error, sent](JsonObject root) {
    root["v"] = 1;
    root["type"] = "result";
    root["dn"] = this->device_name_;
    root["id"] = request_id;
    root["ok"] = ok;
    if (!error.empty())
      root["error"] = error;
    if (sent)
      root["sent"] = true;
  });
}

bool BullD3Gateway::parse_hex_(const std::string &hex, uint8_t *output, size_t output_length) {
  if (hex.size() != output_length * 2)
    return false;
  auto nibble = [](char value) -> int {
    if (value >= '0' && value <= '9') return value - '0';
    if (value >= 'a' && value <= 'f') return value - 'a' + 10;
    if (value >= 'A' && value <= 'F') return value - 'A' + 10;
    return -1;
  };
  for (size_t index = 0; index < output_length; index++) {
    const int high = nibble(hex[index * 2]);
    const int low = nibble(hex[index * 2 + 1]);
    if (high < 0 || low < 0)
      return false;
    output[index] = static_cast<uint8_t>((high << 4) | low);
  }
  return true;
}

std::string BullD3Gateway::to_hex_(const uint8_t *data, size_t length) {
  static constexpr char HEX[] = "0123456789ABCDEF";
  std::string result(length * 2, '0');
  for (size_t index = 0; index < length; index++) {
    result[index * 2] = HEX[data[index] >> 4];
    result[index * 2 + 1] = HEX[data[index] & 0x0F];
  }
  return result;
}

}  // namespace esphome::bull_d3_gateway

#endif
