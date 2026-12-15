#include "hornet_can/imu_assembler.hpp"

#include <cmath>

namespace hornet_can {
namespace {
constexpr double ACCEL_SCALE_MPS2 = 9.80665 / 8192.0;
constexpr double GYRO_SCALE_RADS  = (M_PI / 180.0) / 65.5;
}  // namespace

ImuAssembler::ImuAssembler(double timeout_s, size_t max_pending)
    : timeout_s_(timeout_s), max_pending_(max_pending) {}

void ImuAssembler::prune_expired(double now_s) {
  while (!order_.empty()) {
    const uint16_t seq = order_.front();
    auto it = pending_.find(seq);
    if (it == pending_.end()) {
      order_.pop_front();
      continue;
    }
    if (now_s - it->second.first_seen_s > timeout_s_) {
      pending_.erase(it);
      order_.pop_front();
      stats_.expired++;
    } else {
      break;
    }
  }
}

bool ImuAssembler::is_old_or_duplicate(uint16_t seq) const {
  if (!last_seq_.has_value()) {
    return false;
  }
  const uint16_t delta = static_cast<uint16_t>(seq - *last_seq_);
  return delta == 0 || delta >= 0x8000u;
}

std::optional<ImuSample> ImuAssembler::feed(const CanFrame& frame,
                                            double now_monotonic_s,
                                            int64_t wall_ns) {
  prune_expired(now_monotonic_s);

  uint16_t seq = 0;
  std::optional<ImuAxesFrame> accel;
  std::optional<ImuAxesFrame> gyro;
  std::optional<ImuTimeFrame> time_frame;

  if (frame.id == can_id::ACCEL) {
    accel = decode_accel(frame);
    if (!accel) return std::nullopt;
    seq = accel->seq;
  } else if (frame.id == can_id::GYRO) {
    gyro = decode_gyro(frame);
    if (!gyro) return std::nullopt;
    seq = gyro->seq;
  } else if (frame.id == can_id::IMU_TIME) {
    time_frame = decode_imu_time(frame);
    if (!time_frame) return std::nullopt;
    seq = time_frame->seq;
  } else {
    return std::nullopt;
  }

  if (is_old_or_duplicate(seq)) {
    return std::nullopt;
  }

  auto it = pending_.find(seq);
  if (it == pending_.end()) {
    while (pending_.size() >= max_pending_ && !order_.empty()) {
      pending_.erase(order_.front());
      order_.pop_front();
      stats_.expired++;
    }
    order_.push_back(seq);
    it = pending_.emplace(seq, Pending{now_monotonic_s, std::nullopt, std::nullopt, std::nullopt}).first;
  }

  Pending& p = it->second;
  if (accel && !p.accel) p.accel = accel;
  if (gyro && !p.gyro) p.gyro = gyro;
  if (time_frame && !p.time_frame) p.time_frame = time_frame;

  if (!p.accel || !p.gyro || !p.time_frame) {
    return std::nullopt;
  }

  ImuSample sample;
  sample.seq = seq;
  sample.timestamp_us = p.time_frame->timestamp_us;
  sample.receive_wall_ns = wall_ns;
  sample.ax_mps2 = static_cast<double>(p.accel->x) * ACCEL_SCALE_MPS2;
  sample.ay_mps2 = static_cast<double>(p.accel->y) * ACCEL_SCALE_MPS2;
  sample.az_mps2 = static_cast<double>(p.accel->z) * ACCEL_SCALE_MPS2;
  sample.gx_rads = static_cast<double>(p.gyro->x) * GYRO_SCALE_RADS;
  sample.gy_rads = static_cast<double>(p.gyro->y) * GYRO_SCALE_RADS;
  sample.gz_rads = static_cast<double>(p.gyro->z) * GYRO_SCALE_RADS;

  if (last_seq_.has_value()) {
    const uint16_t delta = static_cast<uint16_t>(seq - *last_seq_);
    if (delta > 1) {
      stats_.gaps += static_cast<uint64_t>(delta - 1);
    }
  }
  last_seq_ = seq;
  stats_.samples++;
  pending_.erase(it);
  return sample;
}

}  // namespace hornet_can
