#include "hornet_can/controller.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <stdexcept>

namespace hornet_can {
namespace {

std::string format_hex(uint8_t v) {
  char buf[8];
  std::snprintf(buf, sizeof(buf), "0x%02x", v);
  return std::string(buf);
}

bool is_reboot(uint16_t prev, uint16_t curr) {
  if (curr >= prev) return false;
  // Allow natural uint16 wraparound near 65535 -> 0
  return !(prev >= 65530u && curr <= 5u);
}

}  // namespace

const char* state_name(ControlState state) {
  switch (state) {
    case ControlState::DISARMED:       return "DISARMED";
    case ControlState::ARMING_HOLD:    return "ARMING_HOLD";
    case ControlState::ARMING_RELEASE: return "ARMING_RELEASE";
    case ControlState::ARMED:          return "ARMED";
    case ControlState::FAULT:          return "FAULT";
  }
  return "UNKNOWN";
}

VehicleController::VehicleController(const ControllerConfig& cfg,
                                     const T200ThrustMap& thrust_map,
                                     double start_time_s)
    : cfg_(cfg),
      thrust_map_(thrust_map),
      start_s_(start_time_s),
      state_entered_s_(start_time_s),
      next_slow_s_(start_time_s) {
  for (size_t i = 0; i < 8; ++i) {
    if (!std::isfinite(cfg_.thrust_limits_n[i]) || cfg_.thrust_limits_n[i] <= 0.0) {
      throw std::invalid_argument("thrust_limits_n entries must be positive finite");
    }
    if (cfg_.thrust_signs[i] != -1 && cfg_.thrust_signs[i] != 1) {
      throw std::invalid_argument("thrust_signs entries must be -1 or +1");
    }
  }
  {
    std::array<bool, 8> seen{};
    for (size_t i = 0; i < 8; ++i) {
      const int slot = cfg_.esc_slot[i];
      if (slot < 0 || slot > 7 || seen[static_cast<size_t>(slot)]) {
        throw std::invalid_argument("esc_slot must be a permutation of 0..7");
      }
      seen[static_cast<size_t>(slot)] = true;
    }
  }
  if (!std::isfinite(cfg_.command_timeout_s) || cfg_.command_timeout_s <= 0.0 ||
      !std::isfinite(cfg_.heartbeat_timeout_s) || cfg_.heartbeat_timeout_s <= 0.0 ||
      !std::isfinite(cfg_.arm_timeout_s) || cfg_.arm_timeout_s <= 0.0 ||
      !std::isfinite(cfg_.fault_recovery_s) || cfg_.fault_recovery_s < 0.0) {
    throw std::invalid_argument("controller timeouts must be positive finite");
  }
}

void VehicleController::enter_state(ControlState next, double now_s, const std::string& reason) {
  state_ = next;
  state_entered_s_ = now_s;
  reason_ = reason;
  next_slow_s_ = now_s;  // emit TSTOP + HB immediately on state change
  if (next != ControlState::ARMED) {
    last_pwm_us_.fill(PWM_NEUTRAL_US);
  }
  if (next == ControlState::ARMING_HOLD) {
    // Discard pre-arm commands so arming never jumps straight to old thrust.
    cmd_force_n_.fill(0.0);
    cmd_time_s_.fill(std::nullopt);
  }
  if (next != ControlState::FAULT) {
    clean_since_s_.reset();
  }
}

uint8_t VehicleController::effective_error(uint8_t raw_err) const {
  return cfg_.ignore_servo_stale
      ? static_cast<uint8_t>(raw_err & ~thr_err::SERVO_STALE)
      : raw_err;
}

const VehicleController::SentRecord* VehicleController::find_ack(uint16_t seq, double now_s) const {
  for (auto it = history_.rbegin(); it != history_.rend(); ++it) {
    if (it->seq == seq && (now_s - it->sent_s) >= 0.0 &&
        (now_s - it->sent_s) <= cfg_.heartbeat_timeout_s) {
      return &(*it);
    }
  }
  return nullptr;
}

bool VehicleController::is_hb_fresh(double now_s) const {
  return last_hb_s_.has_value() && (now_s - *last_hb_s_) <= cfg_.heartbeat_timeout_s;
}

bool VehicleController::is_ready_to_arm(double now_s) const {
  if (state_ != ControlState::DISARMED || bus_error_ || !is_hb_fresh(now_s)) {
    return false;
  }
  const uint8_t eff = effective_error(last_hb_.error_mask);
  const uint8_t allowed_disarmed = thr_err::STOPPED | thr_err::DISARMED;
  if ((eff & ~allowed_disarmed) != 0) {
    return false;
  }
  if (last_hb_.running()) {
    return false;
  }
  const SentRecord* ack = find_ack(last_hb_.applied_seq, now_s);
  return ack != nullptr && ack->neutral && !ack->armed;
}

std::pair<bool, std::string> VehicleController::arm(double now_s) {
  if (state_ == ControlState::ARMED) {
    return {false, "already armed"};
  }
  if (state_ == ControlState::ARMING_HOLD || state_ == ControlState::ARMING_RELEASE) {
    return {false, "arming handshake already in progress"};
  }
  if (state_ == ControlState::FAULT) {
    return {false, "in FAULT (" + reason_ + "); wait for recovery or call /comms/can/disarm"};
  }
  if (bus_error_) {
    return {false, "CAN bus error: " + bus_error_reason_};
  }
  if (!is_hb_fresh(now_s)) {
    return {false, "no fresh THR heartbeat (0x71); check thruster MCU power/CAN"};
  }
  const uint8_t eff = effective_error(last_hb_.error_mask);
  const uint8_t allowed_disarmed = thr_err::STOPPED | thr_err::DISARMED;
  if ((eff & ~allowed_disarmed) != 0) {
    return {false, "MCU reports error " + format_hex(last_hb_.error_mask) +
                   " (check power/kill switch/CAN)"};
  }
  if (last_hb_.running()) {
    return {false, "MCU reports outputs already running while disarmed"};
  }
  const SentRecord* ack = find_ack(last_hb_.applied_seq, now_s);
  if (ack == nullptr || !ack->neutral || ack->armed) {
    return {false, "waiting for MCU neutral acknowledgement; retry in a moment"};
  }

  enter_state(ControlState::ARMING_HOLD, now_s, "arming: waiting for MCU armed-neutral ack");
  return {true, "arming handshake started (waiting for MCU ack)"};
}

void VehicleController::disarm(double now_s, const std::string& reason) {
  enter_state(ControlState::DISARMED, now_s, reason);
}

void VehicleController::set_command(int channel, double force_n, double now_s) {
  if (channel < 0 || channel >= 8) {
    invalid_commands_++;
    return;
  }
  if (!std::isfinite(force_n)) {
    invalid_commands_++;
    cmd_force_n_[channel] = 0.0;
    cmd_time_s_[channel] = now_s;
    return;
  }
  const double lim = cfg_.thrust_limits_n[channel];
  cmd_force_n_[channel] = std::clamp(force_n, -lim, lim);
  cmd_time_s_[channel] = now_s;
}

void VehicleController::on_bus_error(const std::string& reason, double now_s) {
  bus_error_ = true;
  bus_error_reason_ = reason;
  clean_since_s_.reset();
  if (state_ == ControlState::ARMED ||
      state_ == ControlState::ARMING_HOLD ||
      state_ == ControlState::ARMING_RELEASE) {
    enter_state(ControlState::FAULT, now_s, "CAN bus error: " + reason);
  }
}

void VehicleController::clear_bus_error() {
  bus_error_ = false;
  bus_error_reason_.clear();
}

void VehicleController::on_thr_heartbeat(const ThrHeartbeat& hb, double now_s) {
  const bool rebooted = last_uptime_s_.has_value() && is_reboot(*last_uptime_s_, hb.uptime_s);
  last_uptime_s_ = hb.uptime_s;
  last_hb_ = hb;
  last_hb_s_ = now_s;

  const uint8_t eff = effective_error(hb.error_mask);
  const uint8_t allowed_disarmed = thr_err::STOPPED | thr_err::DISARMED;
  const SentRecord* ack = find_ack(hb.applied_seq, now_s);

  switch (state_) {
    case ControlState::DISARMED:
      if ((eff & ~allowed_disarmed) == 0 && !bus_error_) {
        reason_ = (ack && ack->neutral && !ack->armed)
            ? "disarmed; MCU healthy and ready to arm"
            : "disarmed; waiting for neutral ack";
      } else if (!bus_error_) {
        reason_ = "disarmed; MCU error " + format_hex(hb.error_mask);
      }
      break;

    case ControlState::ARMING_HOLD:
      if (rebooted || (eff & ~allowed_disarmed) != 0) {
        enter_state(ControlState::DISARMED, now_s,
                    "arming aborted: MCU error " + format_hex(hb.error_mask));
      } else if (ack && ack->state == ControlState::ARMING_HOLD &&
                 ack->armed && ack->neutral && eff == thr_err::STOPPED) {
        enter_state(ControlState::ARMING_RELEASE, now_s,
                    "arming: releasing TSTOP, waiting for MCU ack");
      }
      break;

    case ControlState::ARMING_RELEASE:
      if (rebooted || (eff & ~thr_err::STOPPED) != 0) {
        enter_state(ControlState::DISARMED, now_s,
                    "arming release aborted: MCU error " + format_hex(hb.error_mask));
      } else if (ack && ack->state == ControlState::ARMING_RELEASE &&
                 ack->armed && ack->neutral && eff == 0) {
        enter_state(ControlState::ARMED, now_s, "armed");
      }
      break;

    case ControlState::ARMED:
      if (rebooted) {
        enter_state(ControlState::FAULT, now_s, "THR MCU rebooted while armed");
      } else if (eff != 0) {
        enter_state(ControlState::FAULT, now_s,
                    "MCU fault while armed (err=" + format_hex(hb.error_mask) + ")");
      }
      break;

    case ControlState::FAULT:
      if (!bus_error_ && !rebooted && (eff & ~allowed_disarmed) == 0 && !hb.running()) {
        if (!clean_since_s_.has_value()) {
          clean_since_s_ = now_s;
        }
        if ((now_s - *clean_since_s_) >= cfg_.fault_recovery_s) {
          enter_state(ControlState::DISARMED, now_s,
                      "recovered from fault; disarmed (manual arm required)");
        }
      } else {
        clean_since_s_.reset();
      }
      break;
  }
}

std::vector<CanFrame> VehicleController::tick(double now_s) {
  // Check state timeouts
  if ((state_ == ControlState::ARMING_HOLD || state_ == ControlState::ARMING_RELEASE) &&
      (now_s - state_entered_s_) > cfg_.arm_timeout_s) {
    enter_state(ControlState::DISARMED, now_s, "arming handshake timeout");
  } else if (state_ == ControlState::ARMED && !is_hb_fresh(now_s)) {
    enter_state(ControlState::FAULT, now_s, "THR heartbeat timeout while armed");
  }

  const bool send_armed = (state_ == ControlState::ARMING_HOLD ||
                           state_ == ControlState::ARMING_RELEASE ||
                           state_ == ControlState::ARMED);
  const bool send_tstop = (state_ != ControlState::ARMING_RELEASE &&
                           state_ != ControlState::ARMED);

  std::array<uint16_t, 8> pwm{};
  pwm.fill(PWM_NEUTRAL_US);
  bool all_neutral = true;

  if (state_ == ControlState::ARMED) {
    for (size_t i = 0; i < 8; ++i) {
      if (cmd_time_s_[i].has_value() && (now_s - *cmd_time_s_[i]) <= cfg_.command_timeout_s) {
        const double signed_force = cmd_force_n_[i] * static_cast<double>(cfg_.thrust_signs[i]);
        const size_t slot = static_cast<size_t>(cfg_.esc_slot[i]);
        pwm[slot] = thrust_map_.map_force_n(signed_force);
        if (pwm[slot] != PWM_NEUTRAL_US) {
          all_neutral = false;
        }
      }
    }
  }
  last_pwm_us_ = pwm;

  std::vector<CanFrame> frames;
  frames.reserve(6);

  // 10 Hz slow frames (TSTOP + Jetson HB), plus immediate on state transition
  if (now_s + 1e-9 >= next_slow_s_) {
    const uint8_t hb_state = (state_ == ControlState::FAULT)
        ? board_state::FAULT : board_state::OK;
    const uint8_t hb_err = (state_ == ControlState::FAULT) ? 1u : 0u;
    const double uptime = std::max(0.0, now_s - start_s_);
    const uint16_t uptime_s = static_cast<uint16_t>(std::min<double>(65535.0, uptime));

    frames.push_back(encode_tstop(send_tstop));
    frames.push_back(encode_jetson_heartbeat(hb_state, hb_err, uptime_s));

    next_slow_s_ += 0.1;
    if (next_slow_s_ <= now_s) {
      next_slow_s_ = now_s + 0.1;
    }
  }

  seq_ = static_cast<uint16_t>(seq_ + 1u);
  const auto batch = encode_thruster_and_servo_batch(seq_, pwm, send_armed, 0);
  for (const auto& f : batch) {
    frames.push_back(f);
  }

  history_.push_back(SentRecord{seq_, now_s, state_, send_armed, all_neutral});
  while (history_.size() > 64) {
    history_.pop_front();
  }

  return frames;
}

ControllerStatus VehicleController::status(double now_s) const {
  ControllerStatus st;
  st.state = state_;
  st.reason = bus_error_ ? ("CAN bus error: " + bus_error_reason_) : reason_;
  st.requested_n = cmd_force_n_;
  st.output_pwm_us = last_pwm_us_;
  st.tx_seq = seq_;
  st.mcu_hb_fresh = is_hb_fresh(now_s);
  st.mcu_hb_age_s = last_hb_s_.has_value() ? std::max(0.0, now_s - *last_hb_s_) : -1.0;
  st.mcu_state = last_hb_.state;
  st.mcu_error_mask = last_hb_.error_mask;
  st.mcu_applied_seq = last_hb_.applied_seq;
  st.mcu_running = last_hb_.running();
  st.ready_to_arm = is_ready_to_arm(now_s);
  st.invalid_commands = invalid_commands_;

  // Healthy for green LED: no bus error, not in FAULT, fresh MCU HB with no unexpected errors.
  const uint8_t eff = effective_error(last_hb_.error_mask);
  const uint8_t allowed = (state_ == ControlState::ARMED)
      ? 0u : static_cast<uint8_t>(thr_err::STOPPED | thr_err::DISARMED);
  st.healthy = !bus_error_ && state_ != ControlState::FAULT &&
               st.mcu_hb_fresh && ((eff & ~allowed) == 0);
  return st;
}

}  // namespace hornet_can
