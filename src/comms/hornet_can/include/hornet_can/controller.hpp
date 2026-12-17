#pragma once

#include <array>
#include <cstdint>
#include <deque>
#include <optional>
#include <string>
#include <utility>
#include <vector>

#include "hornet_can/protocol.hpp"
#include "hornet_can/thrust_map.hpp"

namespace hornet_can {

enum class ControlState {
  DISARMED,
  ARMING_HOLD,
  ARMING_RELEASE,
  ARMED,
  FAULT,
};

const char* state_name(ControlState state);

struct ControllerConfig {
  std::array<double, 8> thrust_limits_n = {
      16.25, 16.25, 16.25, 16.25, 16.25, 16.25, 16.25, 16.25};
  std::array<int, 8> thrust_signs = {1, 1, 1, 1, 1, 1, 1, 1};
  // esc_slot[i] = 0-based PWM/ESC slot driven by ROS thruster i+1 (physical number).
  // Must be a permutation of 0..7. Status output_pwm_us is reported in slot order.
  std::array<int, 8> esc_slot = {0, 1, 2, 3, 4, 5, 6, 7};
  double command_timeout_s = 0.5;
  double heartbeat_timeout_s = 1.0;
  double arm_timeout_s = 2.0;
  double fault_recovery_s = 0.5;
  bool ignore_servo_stale = true;
};

struct ControllerStatus {
  ControlState state = ControlState::DISARMED;
  std::string reason;
  std::array<double, 8> requested_n{};
  std::array<uint16_t, 8> output_pwm_us = {
      1500, 1500, 1500, 1500, 1500, 1500, 1500, 1500};
  uint16_t tx_seq = 0;
  bool mcu_hb_fresh = false;
  double mcu_hb_age_s = -1.0;
  uint8_t mcu_state = 0;
  uint8_t mcu_error_mask = 0;
  uint16_t mcu_applied_seq = 0;
  bool mcu_running = false;
  bool ready_to_arm = false;
  bool healthy = false;
  uint64_t invalid_commands = 0;
};

// Clean, recoverable thruster control state machine.
// - Always starts DISARMED (never auto-arms).
// - Explicit arm() executes the v0.9 neutral handshake (ARMING_HOLD -> ARMING_RELEASE -> ARMED).
// - disarm() always succeeds and returns to DISARMED (re-armable without restart).
// - Stale/missing thruster commands safely output 1500 us neutral without faulting the bridge.
// - Hardware/MCU faults while ARMED enter FAULT (TSTOP=1, arm=0, 1500 us) and
//   auto-recover to DISARMED (never ARMED) once clean MCU feedback returns.
class VehicleController {
 public:
  VehicleController(const ControllerConfig& cfg,
                    const T200ThrustMap& thrust_map,
                    double start_time_s);

  std::pair<bool, std::string> arm(double now_s);
  void disarm(double now_s, const std::string& reason = "operator disarm");

  void set_command(int channel, double force_n, double now_s);
  void on_thr_heartbeat(const ThrHeartbeat& hb, double now_s);
  void on_bus_error(const std::string& reason, double now_s);
  void clear_bus_error();

  // Generates the 50 Hz command batch (+ 10 Hz TSTOP/Jetson HB, or immediate on transition).
  std::vector<CanFrame> tick(double now_s);

  ControlState state() const { return state_; }
  ControllerStatus status(double now_s) const;

 private:
  struct SentRecord {
    uint16_t seq = 0;
    double sent_s = 0.0;
    ControlState state = ControlState::DISARMED;
    bool armed = false;
    bool neutral = true;
  };

  void enter_state(ControlState next, double now_s, const std::string& reason);
  uint8_t effective_error(uint8_t raw_err) const;
  const SentRecord* find_ack(uint16_t seq, double now_s) const;
  bool is_hb_fresh(double now_s) const;
  bool is_ready_to_arm(double now_s) const;

  ControllerConfig cfg_;
  const T200ThrustMap& thrust_map_;

  ControlState state_ = ControlState::DISARMED;
  std::string reason_ = "startup disarmed; waiting for THR heartbeat";
  double start_s_ = 0.0;
  double state_entered_s_ = 0.0;
  double next_slow_s_ = 0.0;

  uint16_t seq_ = 0;
  std::deque<SentRecord> history_;

  std::array<double, 8> cmd_force_n_{};
  std::array<std::optional<double>, 8> cmd_time_s_{};
  std::array<uint16_t, 8> last_pwm_us_ = {
      1500, 1500, 1500, 1500, 1500, 1500, 1500, 1500};
  uint64_t invalid_commands_ = 0;

  std::optional<double> last_hb_s_;
  ThrHeartbeat last_hb_{};
  std::optional<uint16_t> last_uptime_s_;
  std::optional<double> clean_since_s_;
  bool bus_error_ = false;
  std::string bus_error_reason_;
};

}  // namespace hornet_can
