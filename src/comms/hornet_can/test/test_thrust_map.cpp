#include <gtest/gtest.h>
#include <cmath>
#include <limits>

#include "hornet_can/thrust_map.hpp"

using namespace hornet_can;

TEST(ThrustMap, SixteenVoltCovers16Point25NewtonsBothDirections) {
  T200ThrustMap map(16, 1250, 1750, HORNET_CAN_TEST_DATA_DIR);
  EXPECT_GT(map.max_forward_n(), 16.25);
  EXPECT_GT(map.max_reverse_n(), 16.25);

  // Neutral & non-finite inputs safely map to 1500
  EXPECT_EQ(map.map_force_n(0.0), 1500u);
  EXPECT_EQ(map.map_force_n(std::numeric_limits<double>::quiet_NaN()), 1500u);
  EXPECT_EQ(map.map_force_n(std::numeric_limits<double>::infinity()), 1500u);

  // +16.25 N and -16.25 N are well within [1250, 1750]
  const uint16_t fwd = map.map_force_n(16.25);
  const uint16_t rev = map.map_force_n(-16.25);
  EXPECT_GT(fwd, 1650u);
  EXPECT_LT(fwd, 1750u);
  EXPECT_LT(rev, 1320u);
  EXPECT_GT(rev, 1250u);

  // Excessive requests clamp cleanly instead of throwing
  EXPECT_EQ(map.map_force_n(100.0), 1750u);
  EXPECT_EQ(map.map_force_n(-100.0), 1250u);
}

TEST(ThrustMap, Monotonicity) {
  T200ThrustMap map(16, 1250, 1750, HORNET_CAN_TEST_DATA_DIR);
  uint16_t prev = 1500;
  for (double f = 0.0; f <= 20.0; f += 0.5) {
    const uint16_t pwm = map.map_force_n(f);
    EXPECT_GE(pwm, prev);
    prev = pwm;
  }
  prev = 1500;
  for (double f = 0.0; f >= -20.0; f -= 0.5) {
    const uint16_t pwm = map.map_force_n(f);
    EXPECT_LE(pwm, prev);
    prev = pwm;
  }
}
