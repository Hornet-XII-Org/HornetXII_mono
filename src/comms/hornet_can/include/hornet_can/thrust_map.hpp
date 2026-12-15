#pragma once

#include <cstdint>
#include <string>
#include <utility>
#include <vector>

namespace hornet_can {

// Maps signed thrust in Newtons to T200 PWM microseconds using Blue Robotics
// static performance tables (10, 12, 14, 16, 18, 20 V).
// Out-of-range forces are clamped cleanly to [pwm_min_us, pwm_max_us].
// Non-finite inputs return neutral (1500 us).
class T200ThrustMap {
 public:
  T200ThrustMap(int voltage_v,
                uint16_t pwm_min_us,
                uint16_t pwm_max_us,
                const std::string& data_dir);

  uint16_t map_force_n(double force_n) const;

  int voltage_v() const { return voltage_v_; }
  uint16_t pwm_min_us() const { return pwm_min_us_; }
  uint16_t pwm_max_us() const { return pwm_max_us_; }
  double max_forward_n() const;
  double max_reverse_n() const;

 private:
  struct Point {
    uint16_t dist_us;  // distance from 1500 us (0..400)
    double force_n;    // non-negative regularized magnitude
  };

  double force_at_dist(const std::vector<Point>& curve, uint16_t limit_dist) const;

  int voltage_v_ = 16;
  uint16_t pwm_min_us_ = 1250;
  uint16_t pwm_max_us_ = 1750;
  std::vector<Point> forward_curve_;
  std::vector<Point> reverse_curve_;
};

}  // namespace hornet_can
