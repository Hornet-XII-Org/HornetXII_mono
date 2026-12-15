#include "hornet_can/thrust_map.hpp"
#include "hornet_can/protocol.hpp"

#include <algorithm>
#include <cmath>
#include <fstream>
#include <sstream>
#include <stdexcept>

namespace hornet_can {
namespace {

constexpr double KGF_TO_N = 9.80665;

bool is_supported_voltage(int v) {
  return v == 10 || v == 12 || v == 14 || v == 16 || v == 18 || v == 20;
}

std::string csv_filename(int voltage_v) {
  return "T200-Public-Performance-Data-10-20V-September-2019-" +
         std::to_string(voltage_v) + " V.csv";
}

}  // namespace

T200ThrustMap::T200ThrustMap(int voltage_v,
                             uint16_t pwm_min_us,
                             uint16_t pwm_max_us,
                             const std::string& data_dir)
    : voltage_v_(voltage_v), pwm_min_us_(pwm_min_us), pwm_max_us_(pwm_max_us) {
  if (!is_supported_voltage(voltage_v_)) {
    throw std::invalid_argument(
        "Unsupported T200 voltage table (expected 10, 12, 14, 16, 18, or 20 V)");
  }
  if (pwm_min_us_ < PWM_HARD_MIN_US || pwm_min_us_ > PWM_NEUTRAL_US ||
      pwm_max_us_ < PWM_NEUTRAL_US || pwm_max_us_ > PWM_HARD_MAX_US) {
    throw std::invalid_argument(
        "PWM limits must satisfy 1100 <= pwm_min_us <= 1500 <= pwm_max_us <= 1900");
  }

  const std::string path = data_dir + "/" + csv_filename(voltage_v_);
  std::ifstream file(path);
  if (!file.is_open()) {
    throw std::runtime_error("Failed to open T200 table: " + path);
  }

  std::string line;
  if (!std::getline(file, line)) {
    throw std::runtime_error("Empty T200 table: " + path);
  }

  std::vector<std::pair<int, double>> raw_fwd;
  std::vector<std::pair<int, double>> raw_rev;

  while (std::getline(file, line)) {
    if (line.empty()) continue;
    std::stringstream ss(line);
    std::string cell;
    std::vector<std::string> cols;
    while (std::getline(ss, cell, ',')) {
      cols.push_back(cell);
    }
    if (cols.size() < 6) continue;
    const int pwm = std::stoi(cols[0]);
    const double force_n = std::stod(cols[5]) * KGF_TO_N;
    if (pwm >= static_cast<int>(PWM_NEUTRAL_US)) {
      raw_fwd.emplace_back(pwm - static_cast<int>(PWM_NEUTRAL_US), std::max(0.0, force_n));
    }
    if (pwm <= static_cast<int>(PWM_NEUTRAL_US)) {
      raw_rev.emplace_back(static_cast<int>(PWM_NEUTRAL_US) - pwm, std::max(0.0, -force_n));
    }
  }

  auto build_curve = [](std::vector<std::pair<int, double>>& raw) {
    std::sort(raw.begin(), raw.end(),
              [](const auto& a, const auto& b) { return a.first < b.first; });
    std::vector<Point> curve;
    curve.reserve(raw.size());
    double peak = 0.0;
    for (const auto& [dist, f] : raw) {
      peak = std::max(peak, f);
      curve.push_back(Point{static_cast<uint16_t>(dist), peak});
    }
    return curve;
  };

  forward_curve_ = build_curve(raw_fwd);
  reverse_curve_ = build_curve(raw_rev);

  if (forward_curve_.size() < 2 || reverse_curve_.size() < 2) {
    throw std::runtime_error("Malformed T200 table: " + path);
  }
}

double T200ThrustMap::force_at_dist(const std::vector<Point>& curve, uint16_t limit_dist) const {
  if (limit_dist <= curve.front().dist_us) return curve.front().force_n;
  if (limit_dist >= curve.back().dist_us) return curve.back().force_n;
  for (size_t i = 1; i < curve.size(); ++i) {
    if (curve[i].dist_us >= limit_dist) {
      const auto& p0 = curve[i - 1];
      const auto& p1 = curve[i];
      if (p1.dist_us == p0.dist_us) return p1.force_n;
      const double t = static_cast<double>(limit_dist - p0.dist_us) /
                       static_cast<double>(p1.dist_us - p0.dist_us);
      return p0.force_n + t * (p1.force_n - p0.force_n);
    }
  }
  return curve.back().force_n;
}

double T200ThrustMap::max_forward_n() const {
  return force_at_dist(forward_curve_, static_cast<uint16_t>(pwm_max_us_ - PWM_NEUTRAL_US));
}

double T200ThrustMap::max_reverse_n() const {
  return force_at_dist(reverse_curve_, static_cast<uint16_t>(PWM_NEUTRAL_US - pwm_min_us_));
}

uint16_t T200ThrustMap::map_force_n(double force_n) const {
  if (!std::isfinite(force_n) || force_n == 0.0) {
    return PWM_NEUTRAL_US;
  }

  const bool forward = force_n > 0.0;
  const auto& curve = forward ? forward_curve_ : reverse_curve_;
  const uint16_t limit_dist = forward
      ? static_cast<uint16_t>(pwm_max_us_ - PWM_NEUTRAL_US)
      : static_cast<uint16_t>(PWM_NEUTRAL_US - pwm_min_us_);

  if (limit_dist == 0) {
    return PWM_NEUTRAL_US;
  }

  const double max_f = force_at_dist(curve, limit_dist);
  const double target = std::min(std::abs(force_n), max_f);

  if (target <= 0.0) {
    return PWM_NEUTRAL_US;
  }

  for (size_t i = 1; i < curve.size(); ++i) {
    if (curve[i].force_n >= target) {
      const auto& p0 = curve[i - 1];
      const auto& p1 = curve[i];
      double dist = static_cast<double>(p0.dist_us);
      if (p1.force_n > p0.force_n) {
        dist += static_cast<double>(p1.dist_us - p0.dist_us) *
                (target - p0.force_n) / (p1.force_n - p0.force_n);
      }
      const uint16_t clamped_dist = static_cast<uint16_t>(
          std::min<double>(std::floor(dist + 1e-9), static_cast<double>(limit_dist)));
      return forward
          ? static_cast<uint16_t>(PWM_NEUTRAL_US + clamped_dist)
          : static_cast<uint16_t>(PWM_NEUTRAL_US - clamped_dist);
    }
  }

  return forward ? pwm_max_us_ : pwm_min_us_;
}

}  // namespace hornet_can
