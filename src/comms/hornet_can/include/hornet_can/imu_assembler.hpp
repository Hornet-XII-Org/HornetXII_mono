#pragma once

#include <cstdint>
#include <deque>
#include <optional>
#include <unordered_map>

#include "hornet_can/protocol.hpp"

namespace hornet_can {

struct ImuSample {
  uint16_t seq = 0;
  uint32_t timestamp_us = 0;
  int64_t receive_wall_ns = 0;
  double ax_mps2 = 0.0;
  double ay_mps2 = 0.0;
  double az_mps2 = 0.0;
  double gx_rads = 0.0;
  double gy_rads = 0.0;
  double gz_rads = 0.0;
};

struct ImuStats {
  uint64_t samples = 0;
  uint64_t expired = 0;
  uint64_t gaps = 0;
};

// Reassembles 200 Hz IMU triples (0x21 accel, 0x22 gyro, 0x25 time) by uint16 seq.
class ImuAssembler {
 public:
  explicit ImuAssembler(double timeout_s = 0.025, size_t max_pending = 32);

  std::optional<ImuSample> feed(const CanFrame& frame,
                                double now_monotonic_s,
                                int64_t wall_ns);

  const ImuStats& stats() const { return stats_; }

 private:
  struct Pending {
    double first_seen_s = 0.0;
    std::optional<ImuAxesFrame> accel;
    std::optional<ImuAxesFrame> gyro;
    std::optional<ImuTimeFrame> time_frame;
  };

  void prune_expired(double now_s);
  bool is_old_or_duplicate(uint16_t seq) const;

  double timeout_s_;
  size_t max_pending_;
  std::deque<uint16_t> order_;
  std::unordered_map<uint16_t, Pending> pending_;
  std::optional<uint16_t> last_seq_;
  ImuStats stats_;
};

}  // namespace hornet_can
