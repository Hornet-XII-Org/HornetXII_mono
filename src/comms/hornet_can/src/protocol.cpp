#include "hornet_can/protocol.hpp"

#include <algorithm>

namespace hornet_can {
namespace {

inline bool is_standard_data(const CanFrame& f, uint32_t expected_id, uint8_t expected_dlc) {
  return !f.is_extended && !f.is_error && !f.is_rtr &&
         f.id == expected_id && f.dlc == expected_dlc;
}

inline uint16_t read_u16_le(const uint8_t* p) {
  return static_cast<uint16_t>(p[0]) |
         (static_cast<uint16_t>(p[1]) << 8);
}

inline int16_t read_i16_le(const uint8_t* p) {
  return static_cast<int16_t>(read_u16_le(p));
}

inline uint32_t read_u32_le(const uint8_t* p) {
  return static_cast<uint32_t>(p[0]) |
         (static_cast<uint32_t>(p[1]) << 8) |
         (static_cast<uint32_t>(p[2]) << 16) |
         (static_cast<uint32_t>(p[3]) << 24);
}

inline void write_u16_le(uint8_t* p, uint16_t v) {
  p[0] = static_cast<uint8_t>(v & 0xFFu);
  p[1] = static_cast<uint8_t>((v >> 8) & 0xFFu);
}

inline std::optional<double> decode_centi_kpa_to_pa(uint16_t raw) {
  if (raw == PRESSURE_INVALID) {
    return std::nullopt;
  }
  // 1 centi-kPa = 0.01 kPa = 10 Pa
  return static_cast<double>(raw) * 10.0;
}

std::optional<PressureSample> decode_pressure_6b(const CanFrame& f, uint32_t expected_id) {
  if (!is_standard_data(f, expected_id, 6)) {
    return std::nullopt;
  }
  PressureSample out;
  out.pressure_pa = decode_centi_kpa_to_pa(read_u16_le(&f.data[0]));
  out.timestamp_us = read_u32_le(&f.data[2]);
  return out;
}

std::optional<ImuAxesFrame> decode_axes_8b(const CanFrame& f, uint32_t expected_id) {
  if (!is_standard_data(f, expected_id, 8)) {
    return std::nullopt;
  }
  ImuAxesFrame out;
  out.x = read_i16_le(&f.data[0]);
  out.y = read_i16_le(&f.data[2]);
  out.z = read_i16_le(&f.data[4]);
  out.seq = read_u16_le(&f.data[6]);
  return out;
}

}  // namespace

std::optional<PressureSample> decode_leak(const CanFrame& f) {
  return decode_pressure_6b(f, can_id::LEAK);
}

std::optional<PressureSample> decode_mprls(const CanFrame& f) {
  return decode_pressure_6b(f, can_id::MPRLS);
}

std::optional<DepthSample> decode_depth(const CanFrame& f) {
  if (!is_standard_data(f, can_id::DEPTH, 8)) {
    return std::nullopt;
  }
  DepthSample out;
  out.pressure_pa = decode_centi_kpa_to_pa(read_u16_le(&f.data[0]));
  out.surface_pressure_pa = decode_centi_kpa_to_pa(read_u16_le(&f.data[2]));
  out.timestamp_us = read_u32_le(&f.data[4]);
  return out;
}

std::optional<ImuAxesFrame> decode_accel(const CanFrame& f) {
  return decode_axes_8b(f, can_id::ACCEL);
}

std::optional<ImuAxesFrame> decode_gyro(const CanFrame& f) {
  return decode_axes_8b(f, can_id::GYRO);
}

std::optional<MagSample> decode_mag(const CanFrame& f) {
  if (!is_standard_data(f, can_id::MAG, 8)) {
    return std::nullopt;
  }
  const int16_t rx = read_i16_le(&f.data[0]);
  const int16_t ry = read_i16_le(&f.data[2]);
  const int16_t rz = read_i16_le(&f.data[4]);
  // Sheet: mG = raw * 0.25; uT = raw * 0.025 -> T = raw * 2.5e-8
  constexpr double RAW_TO_TESLA = 2.5e-8;
  MagSample out;
  out.mx_tesla = static_cast<double>(rx) * RAW_TO_TESLA;
  out.my_tesla = static_cast<double>(ry) * RAW_TO_TESLA;
  out.mz_tesla = static_cast<double>(rz) * RAW_TO_TESLA;
  out.seq = read_u16_le(&f.data[6]);
  out.all_zero = (rx == 0 && ry == 0 && rz == 0);
  return out;
}

std::optional<ImuTimeFrame> decode_imu_time(const CanFrame& f) {
  if (!is_standard_data(f, can_id::IMU_TIME, 6)) {
    return std::nullopt;
  }
  ImuTimeFrame out;
  out.timestamp_us = read_u32_le(&f.data[0]);
  out.seq = read_u16_le(&f.data[4]);
  return out;
}

std::optional<PowerVI1Sample> decode_power_vi1(const CanFrame& f) {
  if (!is_standard_data(f, can_id::POWER_VI1, 8)) {
    return std::nullopt;
  }
  PowerVI1Sample out;
  out.batt1_v = static_cast<double>(read_u16_le(&f.data[0])) * 0.00125;
  out.batt1_a = static_cast<double>(read_i16_le(&f.data[2])) * 0.002;
  out.batt2_v = static_cast<double>(read_u16_le(&f.data[4])) * 0.00125;
  out.batt2_a = static_cast<double>(read_i16_le(&f.data[6])) * 0.002;
  return out;
}

std::optional<PowerVI2Sample> decode_power_vi2(const CanFrame& f) {
  if (!is_standard_data(f, can_id::POWER_VI2, 4)) {
    return std::nullopt;
  }
  PowerVI2Sample out;
  out.main_v = static_cast<double>(read_u16_le(&f.data[0])) * 0.00125;
  out.main_a = static_cast<double>(read_i16_le(&f.data[2])) * 0.002;
  return out;
}

std::optional<ThrHeartbeat> decode_thr_heartbeat(const CanFrame& f) {
  if (!is_standard_data(f, can_id::HB_THR, 8)) {
    return std::nullopt;
  }
  ThrHeartbeat out;
  out.state = f.data[0];
  out.error_mask = f.data[1];
  out.uptime_s = read_u16_le(&f.data[2]);
  out.applied_seq = read_u16_le(&f.data[4]);
  out.outputs = f.data[6];
  out.incomplete_sets = f.data[7];
  return out;
}

std::optional<SensorHeartbeat> decode_sensor_heartbeat(const CanFrame& f) {
  if (!is_standard_data(f, can_id::HB_SNS, 4)) {
    return std::nullopt;
  }
  SensorHeartbeat out;
  out.state = f.data[0];
  out.error_mask = f.data[1];
  out.uptime_s = read_u16_le(&f.data[2]);
  return out;
}

CanFrame encode_tstop(bool stop) {
  CanFrame f;
  f.id = can_id::TSTOP;
  f.dlc = 1;
  f.data[0] = stop ? 1u : 0u;
  return f;
}

CanFrame encode_jetson_heartbeat(uint8_t state, uint8_t error_mask, uint16_t uptime_s) {
  CanFrame f;
  f.id = can_id::HB_JETSON;
  f.dlc = 4;
  f.data[0] = state;
  f.data[1] = error_mask;
  write_u16_le(&f.data[2], uptime_s);
  return f;
}

std::array<CanFrame, 4> encode_thruster_and_servo_batch(
    uint16_t seq,
    const std::array<uint16_t, 8>& pwm_us,
    bool armed,
    uint8_t servo_flags) {
  std::array<uint16_t, 8> safe_pwm{};
  for (size_t i = 0; i < 8; ++i) {
    safe_pwm[i] = armed
        ? std::clamp(pwm_us[i], PWM_HARD_MIN_US, PWM_HARD_MAX_US)
        : PWM_NEUTRAL_US;
  }

  CanFrame a;
  a.id = can_id::THR_A;
  a.dlc = 8;
  write_u16_le(&a.data[0], seq);
  write_u16_le(&a.data[2], safe_pwm[0]);
  write_u16_le(&a.data[4], safe_pwm[1]);
  write_u16_le(&a.data[6], safe_pwm[2]);

  CanFrame b;
  b.id = can_id::THR_B;
  b.dlc = 8;
  write_u16_le(&b.data[0], seq);
  write_u16_le(&b.data[2], safe_pwm[3]);
  write_u16_le(&b.data[4], safe_pwm[4]);
  write_u16_le(&b.data[6], safe_pwm[5]);

  CanFrame c;
  c.id = can_id::THR_C;
  c.dlc = 8;
  write_u16_le(&c.data[0], seq);
  write_u16_le(&c.data[2], safe_pwm[6]);
  write_u16_le(&c.data[4], safe_pwm[7]);
  c.data[6] = armed ? 1u : 0u;
  c.data[7] = PROTOCOL_VERSION;

  CanFrame s;
  s.id = can_id::SERVO;
  s.dlc = 8;
  write_u16_le(&s.data[0], seq);
  write_u16_le(&s.data[2], 0);
  write_u16_le(&s.data[4], 0);
  s.data[6] = static_cast<uint8_t>(servo_flags & 0x07u);
  s.data[7] = PROTOCOL_VERSION;

  return {a, b, c, s};
}

}  // namespace hornet_can
