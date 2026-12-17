#include <gtest/gtest.h>
#include <cmath>

#include "hornet_can/controller.hpp"

using namespace hornet_can;

namespace {

ThrHeartbeat make_hb(uint16_t seq, uint8_t err, uint16_t uptime = 10, bool running = false) {
  ThrHeartbeat hb;
  hb.state = (err & 0x0Fu) ? board_state::WARNING : board_state::OK;
  hb.error_mask = err;
  hb.uptime_s = uptime;
  hb.applied_seq = seq;
  hb.outputs = running ? 1u : 0u;
  return hb;
}

uint16_t seq_from_batch(const std::vector<CanFrame>& frames) {
  for (const auto& f : frames) {
    if (f.id == can_id::THR_C) {
      return static_cast<uint16_t>(f.data[0]) | (static_cast<uint16_t>(f.data[1]) << 8);
    }
  }
  return 0;
}

}  // namespace

TEST(Controller, FullArmDisarmRearmLifecycleWithoutRestart) {
  T200ThrustMap map(16, 1250, 1750, HORNET_CAN_TEST_DATA_DIR);
  ControllerConfig cfg;
  VehicleController ctrl(cfg, map, 0.0);

  // Startup is DISARMED and never faults while waiting for MCU
  EXPECT_EQ(ctrl.state(), ControlState::DISARMED);
  auto frames = ctrl.tick(5.0);
  EXPECT_EQ(ctrl.state(), ControlState::DISARMED);

  // Arm rejected before MCU heartbeat arrives
  auto [ok0, msg0] = ctrl.arm(5.01);
  EXPECT_FALSE(ok0);

  // MCU sends disarmed-neutral ack (with servo stale 0x40 ignored)
  uint16_t seq = seq_from_batch(frames);
  ctrl.on_thr_heartbeat(make_hb(seq, thr_err::STOPPED | thr_err::DISARMED | thr_err::SERVO_STALE), 5.02);
  EXPECT_TRUE(ctrl.status(5.03).ready_to_arm);

  // Arm starts neutral handshake
  auto [ok1, msg1] = ctrl.arm(5.04);
  EXPECT_TRUE(ok1);
  EXPECT_EQ(ctrl.state(), ControlState::ARMING_HOLD);

  // Tick sends ARMING_HOLD neutral; MCU acks arm accepted (STOPPED only)
  frames = ctrl.tick(5.06);
  seq = seq_from_batch(frames);
  ctrl.on_thr_heartbeat(make_hb(seq, thr_err::STOPPED | thr_err::SERVO_STALE), 5.08);
  EXPECT_EQ(ctrl.state(), ControlState::ARMING_RELEASE);

  // Tick releases TSTOP; MCU acks err==0 -> ARMED
  frames = ctrl.tick(5.10);
  seq = seq_from_batch(frames);
  ctrl.on_thr_heartbeat(make_hb(seq, thr_err::SERVO_STALE, 10, true), 5.12);
  EXPECT_EQ(ctrl.state(), ControlState::ARMED);

  // Commands map and clamp; stale channels fall back to 1500 without faulting
  ctrl.set_command(0, 10.0, 5.13);
  ctrl.set_command(1, 99.0, 5.13);  // clamped to 16.25 N
  frames = ctrl.tick(5.14);
  auto st = ctrl.status(5.14);
  EXPECT_GT(st.output_pwm_us[0], 1500u);
  EXPECT_GT(st.output_pwm_us[1], st.output_pwm_us[0]);
  EXPECT_EQ(st.output_pwm_us[2], 1500u);  // uncommanded channel stays neutral

  // After command_timeout_s (0.5s), stale channels drop to 1500 us safely without FAULT
  ctrl.on_thr_heartbeat(make_hb(seq_from_batch(frames), 0, 11, true), 5.60);
  ctrl.tick(5.70);
  EXPECT_EQ(ctrl.state(), ControlState::ARMED);
  EXPECT_EQ(ctrl.status(5.70).output_pwm_us[0], 1500u);

  // Disarm returns to DISARMED and can immediately re-arm without restart!
  ctrl.disarm(5.75);
  EXPECT_EQ(ctrl.state(), ControlState::DISARMED);
  frames = ctrl.tick(5.76);
  ctrl.on_thr_heartbeat(make_hb(seq_from_batch(frames), thr_err::STOPPED | thr_err::DISARMED, 11, false), 5.78);
  auto [ok2, msg2] = ctrl.arm(5.80);
  EXPECT_TRUE(ok2);
  EXPECT_EQ(ctrl.state(), ControlState::ARMING_HOLD);
}

TEST(Controller, KillSwitchFaultAutoRecoversToDisarmedNeverArmed) {
  T200ThrustMap map(16, 1250, 1750, HORNET_CAN_TEST_DATA_DIR);
  ControllerConfig cfg;
  cfg.heartbeat_timeout_s = 1.0;
  cfg.fault_recovery_s = 0.5;
  VehicleController ctrl(cfg, map, 0.0);

  // Complete arming handshake
  auto frames = ctrl.tick(0.0);
  ctrl.on_thr_heartbeat(make_hb(seq_from_batch(frames), thr_err::STOPPED | thr_err::DISARMED), 0.02);
  ASSERT_TRUE(ctrl.arm(0.03).first);
  frames = ctrl.tick(0.04);
  ctrl.on_thr_heartbeat(make_hb(seq_from_batch(frames), thr_err::STOPPED), 0.06);
  frames = ctrl.tick(0.08);
  ctrl.on_thr_heartbeat(make_hb(seq_from_batch(frames), 0, 10, true), 0.10);
  ASSERT_EQ(ctrl.state(), ControlState::ARMED);

  // Simulate underwater kill switch cutting power -> MCU reports NO_POWER_FRAMES (0x10)
  ctrl.on_thr_heartbeat(make_hb(seq_from_batch(frames), thr_err::NO_POWER_FRAMES, 11, false), 0.20);
  EXPECT_EQ(ctrl.state(), ControlState::FAULT);
  EXPECT_FALSE(ctrl.status(0.21).healthy);

  // Kill switch reset: MCU comes back clean (STOPPED | DISARMED)
  frames = ctrl.tick(1.0);
  ctrl.on_thr_heartbeat(make_hb(seq_from_batch(frames), thr_err::STOPPED | thr_err::DISARMED, 12, false), 1.02);
  EXPECT_EQ(ctrl.state(), ControlState::FAULT);  // waiting fault_recovery_s (0.5s)

  frames = ctrl.tick(1.55);
  ctrl.on_thr_heartbeat(make_hb(seq_from_batch(frames), thr_err::STOPPED | thr_err::DISARMED, 13, false), 1.56);
  // Recovered cleanly to DISARMED (never auto-armed!)
  EXPECT_EQ(ctrl.state(), ControlState::DISARMED);
  EXPECT_TRUE(ctrl.status(1.57).ready_to_arm);
}

TEST(Controller, EscSlotMustBeAPermutation) {
  T200ThrustMap map(16, 1250, 1750, HORNET_CAN_TEST_DATA_DIR);
  ControllerConfig cfg;
  cfg.esc_slot = {7, 0, 5, 2, 6, 1, 4, 3};
  EXPECT_NO_THROW(VehicleController(cfg, map, 0.0));
  cfg.esc_slot = {0, 0, 2, 3, 4, 5, 6, 7};  // duplicate slot
  EXPECT_THROW(VehicleController(cfg, map, 0.0), std::invalid_argument);
  cfg.esc_slot = {0, 1, 2, 3, 4, 5, 6, 8};  // out of range
  EXPECT_THROW(VehicleController(cfg, map, 0.0), std::invalid_argument);
}
