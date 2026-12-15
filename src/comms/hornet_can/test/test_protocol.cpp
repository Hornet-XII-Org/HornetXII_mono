#include <gtest/gtest.h>
#include <cmath>

#include "hornet_can/imu_assembler.hpp"
#include "hornet_can/protocol.hpp"

using namespace hornet_can;

TEST(Protocol, DecodeLeakAndMprls) {
  // 11234 centi-kPa = 112.34 kPa = 112340 Pa, t_us = 0x01020304
  CanFrame leak;
  leak.id = can_id::LEAK;
  leak.dlc = 6;
  leak.data = {0xE2, 0x2B, 0x04, 0x03, 0x02, 0x01, 0, 0};
  auto res = decode_leak(leak);
  ASSERT_TRUE(res.has_value());
  ASSERT_TRUE(res->pressure_pa.has_value());
  EXPECT_DOUBLE_EQ(*res->pressure_pa, 112340.0);
  EXPECT_EQ(res->timestamp_us, 0x01020304u);

  // 0xFFFF marks unavailable
  leak.data[0] = 0xFF;
  leak.data[1] = 0xFF;
  res = decode_leak(leak);
  ASSERT_TRUE(res.has_value());
  EXPECT_FALSE(res->pressure_pa.has_value());

  // 0x024 MPRLS uses the same 6-byte centi-kPa + uint32 t_us layout
  CanFrame mprls = leak;
  mprls.id = can_id::MPRLS;
  mprls.data = {0xE2, 0x2B, 0x10, 0x00, 0x00, 0x00, 0, 0};
  auto mres = decode_mprls(mprls);
  ASSERT_TRUE(mres.has_value());
  ASSERT_TRUE(mres->pressure_pa.has_value());
  EXPECT_DOUBLE_EQ(*mres->pressure_pa, 112340.0);
  EXPECT_EQ(mres->timestamp_us, 16u);
}

TEST(Protocol, DecodeDepth) {
  CanFrame f;
  f.id = can_id::DEPTH;
  f.dlc = 8;
  // measured = 10500 (105.00 kPa), atm = 10132 (101.32 kPa), t_us = 1000
  f.data = {0x04, 0x29, 0x94, 0x27, 0xE8, 0x03, 0x00, 0x00};
  auto d = decode_depth(f);
  ASSERT_TRUE(d.has_value());
  EXPECT_DOUBLE_EQ(*d->pressure_pa, 105000.0);
  EXPECT_DOUBLE_EQ(*d->surface_pressure_pa, 101320.0);
  EXPECT_EQ(d->timestamp_us, 1000u);
}

TEST(Protocol, DecodeMagnetometer) {
  CanFrame f;
  f.id = can_id::MAG;
  f.dlc = 8;
  // x=400 (10 uT = 1e-5 T), y=-400, z=0, seq=42
  f.data = {0x90, 0x01, 0x70, 0xFE, 0x00, 0x00, 0x2A, 0x00};
  auto m = decode_mag(f);
  ASSERT_TRUE(m.has_value());
  EXPECT_FALSE(m->all_zero);
  EXPECT_NEAR(m->mx_tesla, 1.0e-5, 1e-12);
  EXPECT_NEAR(m->my_tesla, -1.0e-5, 1e-12);
  EXPECT_DOUBLE_EQ(m->mz_tesla, 0.0);
  EXPECT_EQ(m->seq, 42u);
}

TEST(Protocol, DecodePowerAndHeartbeats) {
  CanFrame p;
  p.id = can_id::POWER_VI1;
  p.dlc = 8;
  // batt1 = 12800 * 0.00125 = 16.0 V, batt2 = 12000 * 0.00125 = 15.0 V
  p.data = {0x00, 0x32, 0x00, 0x00, 0xE0, 0x2E, 0x00, 0x00};
  auto pwr = decode_power_vi1(p);
  ASSERT_TRUE(pwr.has_value());
  EXPECT_DOUBLE_EQ(pwr->batt1_v, 16.0);
  EXPECT_DOUBLE_EQ(pwr->batt2_v, 15.0);

  CanFrame thr;
  thr.id = can_id::HB_THR;
  thr.dlc = 8;
  thr.data = {1, 0x24, 10, 0, 0x34, 0x12, 0x01, 2};
  auto hb = decode_thr_heartbeat(thr);
  ASSERT_TRUE(hb.has_value());
  EXPECT_EQ(hb->state, 1u);
  EXPECT_EQ(hb->error_mask, 0x24u);
  EXPECT_EQ(hb->uptime_s, 10u);
  EXPECT_EQ(hb->applied_seq, 0x1234u);
  EXPECT_TRUE(hb->running());
  EXPECT_EQ(hb->incomplete_sets, 2u);
}

TEST(Protocol, EncodeThrusterBatchClampsAndNeutralizesWhenDisarmed) {
  std::array<uint16_t, 8> pwms = {1000, 1400, 1500, 1600, 1700, 1800, 1900, 2200};
  auto disarmed = encode_thruster_and_servo_batch(7, pwms, false);
  // All PWMs forced to 1500 (0x05DC) when disarmed
  EXPECT_EQ(disarmed[0].id, can_id::THR_A);
  EXPECT_EQ(disarmed[0].data[2], 0xDC);
  EXPECT_EQ(disarmed[0].data[3], 0x05);
  EXPECT_EQ(disarmed[2].data[6], 0u);  // arm=0
  EXPECT_EQ(disarmed[2].data[7], PROTOCOL_VERSION);

  auto armed = encode_thruster_and_servo_batch(7, pwms, true);
  // T1 clamped to 1100 (0x044C), T8 clamped to 1900 (0x076C)
  EXPECT_EQ(armed[0].data[2], 0x4C);
  EXPECT_EQ(armed[0].data[3], 0x04);
  EXPECT_EQ(armed[2].data[4], 0x6C);
  EXPECT_EQ(armed[2].data[5], 0x07);
  EXPECT_EQ(armed[2].data[6], 1u);  // arm=1
}

TEST(ImuAssembler, AssemblesTripleBySequence) {
  ImuAssembler asm_(0.025, 32);

  CanFrame acc;
  acc.id = can_id::ACCEL;
  acc.dlc = 8;
  // az = +8192 (+1 g = 9.80665 m/s^2), seq = 5
  acc.data = {0, 0, 0, 0, 0x00, 0x20, 5, 0};

  CanFrame gyr;
  gyr.id = can_id::GYRO;
  gyr.dlc = 8;
  // gz = 655 (+10 deg/s), seq = 5
  gyr.data = {0, 0, 0, 0, 0x8F, 0x02, 5, 0};

  CanFrame ts;
  ts.id = can_id::IMU_TIME;
  ts.dlc = 6;
  ts.data = {0x10, 0x27, 0, 0, 5, 0};

  EXPECT_FALSE(asm_.feed(acc, 1.000, 1000).has_value());
  EXPECT_FALSE(asm_.feed(gyr, 1.001, 2000).has_value());
  auto out = asm_.feed(ts, 1.002, 3000);
  ASSERT_TRUE(out.has_value());
  EXPECT_EQ(out->seq, 5u);
  EXPECT_EQ(out->timestamp_us, 10000u);
  EXPECT_NEAR(out->az_mps2, 9.80665, 1e-6);
  EXPECT_NEAR(out->gz_rads, 10.0 * M_PI / 180.0, 1e-4);
}
