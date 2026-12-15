#pragma once

#include <array>
#include <cstdint>
#include <optional>

namespace hornet_can {

namespace can_id {
constexpr uint32_t TSTOP      = 0x000;
constexpr uint32_t LEAK       = 0x001;
constexpr uint32_t THR_A      = 0x010;
constexpr uint32_t THR_B      = 0x011;
constexpr uint32_t THR_C      = 0x012;
constexpr uint32_t SERVO      = 0x013;
constexpr uint32_t DEPTH      = 0x020;
constexpr uint32_t ACCEL      = 0x021;
constexpr uint32_t GYRO       = 0x022;
constexpr uint32_t MAG        = 0x023;
constexpr uint32_t MPRLS      = 0x024;
constexpr uint32_t IMU_TIME   = 0x025;
constexpr uint32_t POWER_VI1  = 0x050;
constexpr uint32_t POWER_VI2  = 0x051;
constexpr uint32_t HB_JETSON  = 0x070;
constexpr uint32_t HB_THR     = 0x071;
constexpr uint32_t HB_SNS     = 0x072;
constexpr uint32_t HB_ACO     = 0x073;
constexpr uint32_t HB_PWR     = 0x074;
}  // namespace can_id

namespace thr_err {
constexpr uint8_t JETSON_HB_LOST   = 1u << 0;  // 0x01
constexpr uint8_t CMD_STALE        = 1u << 1;  // 0x02
constexpr uint8_t STOPPED          = 1u << 2;  // 0x04
constexpr uint8_t VERSION_MISMATCH = 1u << 3;  // 0x08
constexpr uint8_t NO_POWER_FRAMES  = 1u << 4;  // 0x10
constexpr uint8_t DISARMED         = 1u << 5;  // 0x20
constexpr uint8_t SERVO_STALE      = 1u << 6;  // 0x40
}  // namespace thr_err

namespace board_state {
constexpr uint8_t BOOTING = 0;
constexpr uint8_t OK      = 1;
constexpr uint8_t WARNING = 2;
constexpr uint8_t FAULT   = 3;
}  // namespace board_state

constexpr uint8_t  PROTOCOL_VERSION = 9;
constexpr uint16_t PWM_NEUTRAL_US   = 1500;
constexpr uint16_t PWM_HARD_MIN_US  = 1100;
constexpr uint16_t PWM_HARD_MAX_US  = 1900;
constexpr uint16_t PRESSURE_INVALID = 0xFFFF;

struct CanFrame {
  uint32_t id = 0;
  uint8_t dlc = 0;
  std::array<uint8_t, 8> data{};
  bool is_extended = false;
  bool is_error = false;
  bool is_rtr = false;
};

struct PressureSample {
  std::optional<double> pressure_pa;  // nullopt if raw == 0xFFFF
  uint32_t timestamp_us = 0;
};

struct DepthSample {
  std::optional<double> pressure_pa;
  std::optional<double> surface_pressure_pa;
  uint32_t timestamp_us = 0;
};

struct ImuAxesFrame {
  int16_t x = 0;
  int16_t y = 0;
  int16_t z = 0;
  uint16_t seq = 0;
};

struct ImuTimeFrame {
  uint32_t timestamp_us = 0;
  uint16_t seq = 0;
};

struct MagSample {
  double mx_tesla = 0.0;
  double my_tesla = 0.0;
  double mz_tesla = 0.0;
  uint16_t seq = 0;
  bool all_zero = true;
};

struct PowerVI1Sample {
  double batt1_v = 0.0;
  double batt1_a = 0.0;
  double batt2_v = 0.0;
  double batt2_a = 0.0;
};

struct PowerVI2Sample {
  double main_v = 0.0;
  double main_a = 0.0;
};

struct ThrHeartbeat {
  uint8_t state = 0;
  uint8_t error_mask = 0;
  uint16_t uptime_s = 0;
  uint16_t applied_seq = 0;
  uint8_t outputs = 0;
  uint8_t incomplete_sets = 0;

  bool running() const { return (outputs & 0x01u) != 0; }
};

struct SensorHeartbeat {
  uint8_t state = 0;
  uint8_t error_mask = 0;
  uint16_t uptime_s = 0;
};

// Decoders (return std::nullopt on wrong ID, flags, or DLC)
std::optional<PressureSample>  decode_leak(const CanFrame& f);
std::optional<DepthSample>     decode_depth(const CanFrame& f);
std::optional<ImuAxesFrame>    decode_accel(const CanFrame& f);
std::optional<ImuAxesFrame>    decode_gyro(const CanFrame& f);
std::optional<MagSample>       decode_mag(const CanFrame& f);
std::optional<PressureSample>  decode_mprls(const CanFrame& f);
std::optional<ImuTimeFrame>    decode_imu_time(const CanFrame& f);
std::optional<PowerVI1Sample>  decode_power_vi1(const CanFrame& f);
std::optional<PowerVI2Sample>  decode_power_vi2(const CanFrame& f);
std::optional<ThrHeartbeat>    decode_thr_heartbeat(const CanFrame& f);
std::optional<SensorHeartbeat> decode_sensor_heartbeat(const CanFrame& f);

// Encoders
CanFrame encode_tstop(bool stop);
CanFrame encode_jetson_heartbeat(uint8_t state, uint8_t error_mask, uint16_t uptime_s);
std::array<CanFrame, 4> encode_thruster_and_servo_batch(
    uint16_t seq,
    const std::array<uint16_t, 8>& pwm_us,
    bool armed,
    uint8_t servo_flags = 0);

}  // namespace hornet_can
