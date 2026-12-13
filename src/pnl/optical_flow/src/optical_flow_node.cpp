#include <chrono>
#include <cmath>
#include <cstdint>
#include <deque>
#include <memory>
#include <stdexcept>
#include <string>
#include <sstream>
#include <std_msgs/msg/string.hpp>
#include <std_msgs/msg/header.hpp>
#include <ament_index_cpp/get_package_share_directory.hpp>
#include <geometry_msgs/msg/pose_with_covariance_stamped.hpp>
#include <nav_msgs/msg/odometry.hpp>
#include <rclcpp/rclcpp.hpp>
#include <std_msgs/msg/bool.hpp>
#include "optical_flow/flow_tracker.hpp"
#include "optical_flow/image_message.hpp"
#include "optical_flow/metric_estimator.hpp"
#include <std_msgs/msg/float64.hpp>
#include "optical_flow/grid_height_estimator.hpp"

class OpticalFlowNode : public rclcpp::Node
{
  using Clock = std::chrono::steady_clock;
  using Image = sensor_msgs::msg::Image;
  struct Pending {Image::SharedPtr image; int64_t received_ns;};
public:
  OpticalFlowNode() : Node("optical_flow_node")
  {
    reference_frame_ = declare_parameter<std::string>("reference_frame", "odom");
    child_frame_ = declare_parameter<std::string>("child_frame", "base_link");
    assume_fixed_orientation_ = declare_parameter<bool>("assume_fixed_orientation", false);
    fixed_orientation_std_rad_ = declare_parameter<double>(
      "fixed_orientation_std_rad", 0.017453292519943295);
    auv_flow::assumedLevelOrientation(1, fixed_orientation_std_rad_);
    if (assume_fixed_orientation_) {
      RCLCPP_WARN(get_logger(),
        "TEST MODE: assuming level body, zero yaw and no rotation at every image timestamp; "
        "velocities depend on this assumption and the configured camera model");
    }
    height_ = declare_parameter<double>("body_height_m", 0.0);
    settings_.height_std_m = declare_parameter<double>("height_std_m", 0.0);
    use_grid_height_ = declare_parameter<bool>("use_grid_height", false);
    grid_fallback_to_fixed_ = declare_parameter<bool>("grid_fallback_to_fixed", true);
    fallback_height_std_m_ = declare_parameter<double>("fallback_height_std_m", 0.25);

    auv_flow::GridHeightSettings grid_cfg;
    grid_cfg.grid_width_m = declare_parameter<double>("grid_width_m", 0.20);
    grid_cfg.grid_length_m = declare_parameter<double>("grid_length_m", 0.20);
    grid_cfg.grid_size_std_m = declare_parameter<double>("grid_size_std_m", 0.005);
    grid_cfg.aspect_ratio_tol = declare_parameter<double>("grid_aspect_tol", 0.15);
    grid_cfg.min_height_m = declare_parameter<double>("min_height_m", 0.25);
    grid_cfg.max_height_m = declare_parameter<double>("max_height_m", 4.0);
    grid_cfg.min_height_std_m = declare_parameter<double>("min_height_std_m", 0.06);
    grid_cfg.max_height_std_m = declare_parameter<double>("max_height_std_m", 0.60);
    grid_cfg.height_process_std_mps = declare_parameter<double>("height_process_std_mps", 0.25);
    grid_cfg.max_grid_coast_s = declare_parameter<double>("max_grid_coast_s", 3.0);
    grid_cfg.grid_corner_std_px = declare_parameter<double>("grid_corner_std_px", 1.2);
    settings_.min_tracks = declare_parameter<int>("min_tracks", 12);
    settings_.min_inlier_ratio = declare_parameter<double>("min_inlier_ratio", 0.6);
    settings_.residual_threshold_m = declare_parameter<double>("residual_threshold_m", 0.025);
    settings_.pixel_noise_px = declare_parameter<double>("pixel_noise_px", 0.5);
    settings_.velocity_noise_mps = declare_parameter<double>("velocity_noise_mps", 0.02);
    settings_.focal_relative_std = declare_parameter<double>("focal_relative_std", 0.01);
    settings_.principal_point_std_px = declare_parameter<double>("principal_point_std_px", 0.5);
    settings_.extrinsic_angle_std_rad = declare_parameter<double>("extrinsic_angle_std_rad", 0.01);
    settings_.lever_arm_std_m = declare_parameter<double>("lever_arm_std_m", 0.005);
    settings_.unobserved_variance = declare_parameter<double>("unobserved_variance", 1e6);
    settings_.max_speed_mps = declare_parameter<double>("max_speed_mps", 5.0);
    settings_.min_ray_cosine = declare_parameter<double>("min_ray_cosine", 0.2);
    grid_cfg.focal_relative_std = settings_.focal_relative_std;
    grid_cfg.min_ray_cosine = settings_.min_ray_cosine;
    if (use_grid_height_) {
      grid_height_.configure(grid_cfg);
    }
    joint_ = declare_parameter<bool>("joint_attitude", false);
    noise_.gyro_density = declare_parameter<double>("camera_gyro_density", 0.005);
    noise_.bias_std = declare_parameter<double>("camera_bias_std", 0.01225);
    noise_.correction_rate = declare_parameter<double>("camera_correction_rate", 0.01);
    for (double v : {noise_.gyro_density, noise_.bias_std, noise_.correction_rate}) {
      if (!std::isfinite(v) || v < 0) {throw std::runtime_error("Invalid camera noise");}
    }
    reset_pub_ = create_publisher<std_msgs::msg::Header>("/bottom/flow/reset", 10);
    diagnostics_ = create_publisher<std_msgs::msg::String>("/bottom/flow/diagnostics", 10);
    min_dt_ = declare_parameter<double>("min_dt_s", 0.005);
    max_dt_ = declare_parameter<double>("max_dt_s", 0.2);
    wait_ = declare_parameter<double>("orientation_wait_s", 0.15);
    const double orientation_gap = declare_parameter<double>("orientation_max_gap_s", 0.1);
    const int capacity = declare_parameter<int>("max_pending_images", 5);
    const int threads = declare_parameter<int>("opencv_threads", 0);
    if (reference_frame_.empty() || child_frame_.empty() || reference_frame_ == child_frame_ ||
      !std::isfinite(height_) || height_ < 0 || !std::isfinite(min_dt_) ||
      !std::isfinite(max_dt_) || !(0 < min_dt_ && min_dt_ < max_dt_) ||
      !std::isfinite(wait_) || wait_ <= 0 || capacity <= 0 || threads < 0)
    {
      throw std::runtime_error("Invalid frames, scale, timing, queue or threading configuration");
    }
    if (threads > 0) {cv::setNumThreads(threads);}
    capacity_ = static_cast<size_t>(capacity);
    orientations_ = std::make_unique<auv_flow::OrientationBuffer>(orientation_gap);
    const auto calibration_path = declare_parameter<std::string>("calibration_file",
      ament_index_cpp::get_package_share_directory("optical_flow") + "/config/bottom_camera.yaml");
    calibration_ = auv_flow::BottomCalibration::load(calibration_path);
    // A template/unknown scale is permitted at startup, but never produces odometry.
    try {
      calibration_.validate();
      settings_.validate();
      tracker_ = auv_flow::FlowTracker(settings_.min_tracks);
      if ((!use_grid_height_ && height_ <= 0) || calibration_.body_frame != child_frame_) {
        throw std::runtime_error("Body height unknown or calibration body frame mismatches child_frame");
      }
      ready_ = true;
    } catch (const std::exception & e) {
      RCLCPP_WARN(get_logger(), "Metric output disabled: %s", e.what());
    }
    odometry_ = create_publisher<nav_msgs::msg::Odometry>("/bottom/flow/odometry", 10);
    detected_ = create_publisher<Image>("/bottom/flow/image", rclcpp::QoS(5).reliable());
    valid_ = create_publisher<std_msgs::msg::Bool>("/bottom/flow/valid", 10);
    assumption_status_ = create_publisher<std_msgs::msg::Bool>(
      "/bottom/flow/assumed_orientation", rclcpp::QoS(1).reliable().transient_local());
    height_pub_ = create_publisher<std_msgs::msg::Float64>("/bottom/flow/height_m", 10);
    height_std_pub_ = create_publisher<std_msgs::msg::Float64>("/bottom/flow/height_std_m", 10);
    std_msgs::msg::Bool assumption;
    assumption.data = assume_fixed_orientation_;
    assumption_status_->publish(assumption);
    auto input_qos = rclcpp::QoS(rclcpp::SensorDataQoS());
    if (declare_parameter<bool>("input_reliable", false)) {input_qos.reliable();}
    image_sub_ = create_subscription<Image>("/bottom/image_rect", input_qos,
      [this](Image::SharedPtr image) {
        const auto time_ns = refreshInputClock();
        ++callbacks_;
        int64_t stamp;
        try {stamp = stampNs(image->header.stamp);}
        catch (const std::exception & e) {warn(e.what()); return;}
        if (stamp <= last_arrival_) {++stale_; return;}
        last_arrival_ = stamp;
        // Callback and acquisition are in ROS time. Measure queue residence
        // separately with the same clock even when Gazebo runs below 1x.
        trace_ << "in," << stamp << "," << now().nanoseconds()-stamp << "\n";
        if (pending_.size() >= capacity_) {
          ++overflow_;
          trace_ << "overflow," << rclcpp::Time(pending_.front().image->header.stamp).nanoseconds()
                 << ",0\n";
          // This image never entered the tracker. Let process() check the
          // retained image against the last processed stamp, grid and attitude.
          pending_.pop_front();
        }
        last_input_ns_ = time_ns;
        pending_.push_back({image, time_ns});
        drain(time_ns);
      });
    orientation_sub_ = create_subscription<geometry_msgs::msg::PoseWithCovarianceStamped>(
      "/bottom/orientation", rclcpp::SensorDataQoS(),
      [this](geometry_msgs::msg::PoseWithCovarianceStamped::SharedPtr msg) {
        if (assume_fixed_orientation_) {return;}
        try {
          if (msg->header.frame_id != reference_frame_) {
            throw std::runtime_error("Orientation reference frame mismatch");
          }
          cv::Matx33d covariance;
          for (int row = 0; row < 3; ++row) {
            for (int col = 0; col < 3; ++col) {
              covariance(row, col) = msg->pose.covariance[(row+3)*6+col+3];
            }
          }
          cv::Vec3d eigenvalues;
          if (!auv_flow::finite(covariance) ||
            cv::norm(covariance-covariance.t()) > 1e-8)
          {
            throw std::runtime_error("Invalid orientation covariance");
          }
          cv::eigen(covariance, eigenvalues);
          if (eigenvalues[2] <= 0) {
            throw std::runtime_error("Orientation covariance is unknown or nonpositive");
          }
          const auto & q = msg->pose.pose.orientation;
          const auto time_ns = refreshInputClock();
          orientations_->add({stampNs(msg->header.stamp), {q.x, q.y, q.z, q.w}, eigenvalues[0], covariance});
          drain(time_ns);
        } catch (const std::exception & e) {warn(e.what());}
      });
    timer_ = create_wall_timer(std::chrono::milliseconds(10), [this]() {
        const auto time_ns = refreshInputClock();
        drain(time_ns);
        if (time_ns-last_input_ns_ > 500000000 && metric_valid_) {
          reset();
          publishValidity(false);
        }
      });
    stats_timer_ = create_wall_timer(std::chrono::seconds(2), [this]() {
        const auto time = Clock::now();
        const double elapsed = std::chrono::duration<double>(time-stats_start_).count();
        RCLCPP_INFO(get_logger(), "Flow: %.1f images/s | %.1f metric odometry/s | %.1f ms/image",
          frames_/elapsed, outputs_/elapsed, frames_ ? total_ms_/frames_ : 0.0);
        RCLCPP_INFO(get_logger(),
          "Flow totals: callbacks=%zu processed=%zu valid=%zu overflow=%zu expired=%zu "
          "resets=%zu metric_rejected=%zu fallback=%zu stale=%zu",
          callbacks_, processed_, valid_count_, overflow_, expired_, resets_, rejected_, fallback_, stale_);
        std_msgs::msg::String summary;
        summary.data = trace_.str();
        if (!summary.data.empty()) {diagnostics_->publish(summary);}
        trace_.str("");
        stats_start_ = time;
        frames_ = outputs_ = 0;
        total_ms_ = 0;
      });
  }

private:
  int64_t refreshInputClock()
  {
    // Sensor arrivals slow down with /clock in simulation. Use wall time
    // only for hardware, processing statistics and warning throttling.
    const bool simulated = get_clock()->ros_time_is_active();
    const auto time_ns = simulated ? now().nanoseconds() :
      std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now().time_since_epoch()).count();
    if (simulated != using_sim_clock_ || time_ns < last_clock_ns_) {
      last_arrival_ = 0;
      previous_stamp_ = 0;
      pending_.clear();
      orientations_->clear();
      reset();
      last_input_ns_ = time_ns;
      publishValidity(false);
    }
    last_clock_ns_ = time_ns;
    using_sim_clock_ = simulated;
    return time_ns;
  }

  static int64_t stampNs(const builtin_interfaces::msg::Time & stamp)
  {
    if (stamp.sec < 0 || stamp.nanosec >= 1000000000U) {
      throw std::runtime_error("Invalid acquisition timestamp");
    }
    return static_cast<int64_t>(stamp.sec)*1000000000LL + stamp.nanosec;
  }
  void reset()
  {
    ++resets_;
    if (last_arrival_ > 0) {
      std_msgs::msg::Header header;
      header.stamp = rclcpp::Time(last_arrival_);
      header.frame_id = reference_frame_;
      reset_pub_->publish(header);
    }
    tracker_.reset();
    grid_height_.reset();
    previous_stamp_ = 0;
    previous_orientation_valid_ = false;
  }
  void warn(const std::string & reason)
  {
    if (Clock::now()-last_warning_ > std::chrono::seconds(2)) {
      RCLCPP_WARN(get_logger(), "Odometry withheld: %s", reason.c_str());
      last_warning_ = Clock::now();
    }
  }
  void publishValidity(bool value)
  {
    metric_valid_ = value;
    std_msgs::msg::Bool msg;
    msg.data = value;
    valid_->publish(msg);
  }
  void drain(int64_t time_ns)
  {
    while (!pending_.empty()) {
      auv_flow::Orientation orientation;
      if (ready_) {
        try {
          const auto stamp = stampNs(pending_.front().image->header.stamp);
          orientation = assume_fixed_orientation_ ?
            auv_flow::assumedLevelOrientation(stamp, fixed_orientation_std_rad_) :
            orientations_->sample(stamp);
        }
        catch (const std::exception & e) {
          if ((time_ns-pending_.front().received_ns)*1e-9 < wait_) {
            return;
          }
          ++expired_;
          warn(e.what());
          const auto image = pending_.front().image;
          const auto received = pending_.front().received_ns;
          pending_.pop_front();
          // Missing attitude invalidates metric motion, not the visual preview.
          process(image, nullptr, received);
          continue;
        }
      }
      const auto image = pending_.front().image;
      const auto received = pending_.front().received_ns;
      pending_.pop_front();
      process(image, ready_ ? &orientation : nullptr, received);
    }
  }
  void process(const Image::SharedPtr & image, const auv_flow::Orientation * orientation,
    int64_t received)
  {
    ++processed_;
    const auto queue_end = using_sim_clock_ ? now().nanoseconds() :
      std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now().time_since_epoch()).count();
    trace_ << "process," << rclcpp::Time(image->header.stamp).nanoseconds() << ","
           << queue_end-received << "\n";
    const auto started = Clock::now();
    bool valid = false;
    try {
      uint64_t raw_stamp;
      cv::Mat frame = auv_flow::unpackImage(*image, raw_stamp);
      const auto stamp = static_cast<int64_t>(raw_stamp);
      if (stamp <= 0 || frame.size() != calibration_.size ||
        image->header.frame_id != calibration_.camera_frame)
      {
        throw std::runtime_error("Image timestamp, dimensions or optical frame mismatches calibration");
      }
      const double dt = (stamp-previous_stamp_)*1e-9;
      if (previous_stamp_ && (dt < min_dt_ || dt > max_dt_)) {reset();}
      cv::Mat gray;
      cv::cvtColor(frame, gray, cv::COLOR_BGR2GRAY);
      const auto tracks = tracker_.update(gray);

      // Run strict grid-corner height estimator when enabled and orientation is available.
      auv_flow::GridHeightEstimate grid;
      double frame_height = height_;
      auv_flow::MetricSettings frame_settings = settings_;
      bool height_available = height_ > 0.0;

      if (use_grid_height_ && ready_ && orientation) {
        grid = grid_height_.update(gray, stamp, *orientation, calibration_);
        if (grid.valid) {
          frame_height = grid.body_height_m;
          frame_settings.height_std_m = grid.height_std_m;
          height_available = true;
        } else if (grid_fallback_to_fixed_ && height_ > 0.0) {
          frame_height = height_;
          frame_settings.height_std_m = std::max(settings_.height_std_m, fallback_height_std_m_);
          height_available = true;
        } else {
          height_available = false;
        }

        if (height_available) {
          std_msgs::msg::Float64 h_msg, s_msg;
          h_msg.data = frame_height;
          s_msg.data = frame_settings.height_std_m;
          height_pub_->publish(h_msg);
          height_std_pub_->publish(s_msg);
        }
      }

      std::string text = "Metric velocity unavailable";
      if (ready_ && !orientation) {text = "No orientation - tracking preview only";}
      if (ready_ && orientation && !height_available) {text = "Waiting for tile grid lock";}

      if (ready_ && height_available && previous_stamp_ &&
        previous_orientation_valid_ && orientation && !grid.relocked &&
        previous_grid_ == grid.valid)
      {
        try {
          // Skip a pair spanning a fixed/grid source change or a discontinuous re-lock.
          const double bound = previous_std_ * frame_settings.height_std_m;
          const double cross = grid.valid ? std::min(grid.previous_cov_m2, bound) : bound;
          const auto pair = joint_ && !assume_fixed_orientation_ ?
            orientations_->pair(previous_stamp_, stamp, noise_) : std::nullopt;
          if (!pair) {++fallback_;}
          const auto estimate = auv_flow::estimateMetric(tracks.from, tracks.to,
            dt, previous_orientation_, *orientation, previous_height_, frame_height,
            previous_std_, cross, calibration_, frame_settings, pair);
          nav_msgs::msg::Odometry odometry;
          odometry.header.stamp = image->header.stamp;
          odometry.header.frame_id = reference_frame_;
          odometry.child_frame_id = child_frame_;
          odometry.pose.pose.orientation.x = orientation->q[0];
          odometry.pose.pose.orientation.y = orientation->q[1];
          odometry.pose.pose.orientation.z = orientation->q[2];
          odometry.pose.pose.orientation.w = orientation->q[3];
          for (int axis = 0; axis < 6; ++axis) {
            odometry.pose.covariance[axis*6+axis] = frame_settings.unobserved_variance;
            odometry.twist.covariance[axis*6+axis] = frame_settings.unobserved_variance;
          }
          const auto & v = estimate.velocity_body;
          odometry.twist.twist.linear.x = v[0];
          odometry.twist.twist.linear.y = v[1];
          odometry.twist.twist.linear.z = v[2];
          for (int row = 0; row < 3; ++row) {
            for (int col = 0; col < 3; ++col) {
              odometry.twist.covariance[row*6+col] = estimate.covariance_body(row, col);
            }
          }
          odometry_->publish(odometry);
          ++valid_count_;
          trace_ << "out," << stamp << "," << now().nanoseconds()-stamp << "\n";
          ++outputs_;
          valid = true;
          text = cv::format("%s: vx %.3f vy %.3f m/s | h %.2f +/- %.2f m%s",
            child_frame_.c_str(), v[0], v[1], frame_height, frame_settings.height_std_m,
            use_grid_height_ ? (grid.fresh_lock ? " [GRID]" : (grid.valid ? " [COAST]" : " [FALLBACK]")) : "");
          if (assume_fixed_orientation_) {text = "TEST fixed attitude | " + text;}
          for (const auto i : estimate.inliers) {
            cv::arrowedLine(frame, tracks.from[i], tracks.to[i],
              cv::Scalar(0, 255, 0), 1);
          }
        } catch (const std::exception & e) {
          ++rejected_;
          trace_ << "reject," << stamp << ",0\n";
          warn(e.what());
        }
      }
      previous_stamp_ = stamp;
      previous_orientation_valid_ = orientation != nullptr && height_available;
      previous_height_ = frame_height;
      previous_std_ = frame_settings.height_std_m;
      previous_grid_ = grid.valid;
      if (orientation) {previous_orientation_ = *orientation;}
      for (const auto & p : grid.grid_corners) {
        cv::drawMarker(frame, p, cv::Scalar(255, 0, 255), cv::MARKER_CROSS, 9, 1);
      }
      for (const auto & p : tracks.corners) {cv::circle(frame, p, 2, cv::Scalar(0, 255, 255), -1);}
      cv::putText(frame, text, {10, 25}, cv::FONT_HERSHEY_SIMPLEX, 0.5,
        cv::Scalar(0, 0, 0), 3);
      cv::putText(frame, text, {10, 25}, cv::FONT_HERSHEY_SIMPLEX, 0.5,
        cv::Scalar(255, 255, 255), 1);
      auto annotated = auv_flow::packImage(frame, raw_stamp);
      annotated.header = image->header;
      detected_->publish(annotated);
    } catch (const std::exception & e) {reset(); warn(e.what());}
    publishValidity(valid);
    ++frames_;
    total_ms_ += std::chrono::duration<double, std::milli>(Clock::now()-started).count();
  }

  auv_flow::BottomCalibration calibration_;
  auv_flow::GridHeightEstimator grid_height_;
  bool use_grid_height_{false}, grid_fallback_to_fixed_{true};
  double fallback_height_std_m_{0.25};
  rclcpp::Publisher<std_msgs::msg::Float64>::SharedPtr height_pub_;
  rclcpp::Publisher<std_msgs::msg::Float64>::SharedPtr height_std_pub_;
  auv_flow::MetricSettings settings_;
  auv_flow::FlowTracker tracker_;
  std::unique_ptr<auv_flow::OrientationBuffer> orientations_;
  auv_flow::Orientation previous_orientation_;
  std::deque<Pending> pending_;
  std::string reference_frame_, child_frame_;
  double previous_height_{0}, previous_std_{0};
  bool previous_grid_{false};
  double height_, min_dt_, max_dt_, wait_, fixed_orientation_std_rad_;
  size_t capacity_;
  bool ready_{false}, metric_valid_{false}, previous_orientation_valid_{false};
  bool assume_fixed_orientation_{false}, using_sim_clock_{false};
  int64_t previous_stamp_{0}, last_clock_ns_{0}, last_input_ns_{0};
  Clock::time_point last_warning_{Clock::now()-std::chrono::seconds(3)};
  Clock::time_point stats_start_{Clock::now()};
  int64_t last_arrival_{0};
  size_t stale_{0};
  rclcpp::Publisher<std_msgs::msg::Header>::SharedPtr reset_pub_;
  auv_flow::CameraNoise noise_;
  bool joint_{false};
  rclcpp::Publisher<std_msgs::msg::String>::SharedPtr diagnostics_;
  std::ostringstream trace_;
  size_t callbacks_{0}, processed_{0}, valid_count_{0}, overflow_{0}, expired_{0};
  size_t resets_{0}, rejected_{0}, fallback_{0};
  size_t frames_{0}, outputs_{0};
  double total_ms_{0};
  rclcpp::Subscription<Image>::SharedPtr image_sub_;
  rclcpp::Subscription<geometry_msgs::msg::PoseWithCovarianceStamped>::SharedPtr orientation_sub_;
  rclcpp::Publisher<nav_msgs::msg::Odometry>::SharedPtr odometry_;
  rclcpp::Publisher<Image>::SharedPtr detected_;
  rclcpp::Publisher<std_msgs::msg::Bool>::SharedPtr valid_;
  rclcpp::Publisher<std_msgs::msg::Bool>::SharedPtr assumption_status_;
  rclcpp::TimerBase::SharedPtr timer_, stats_timer_;
};

int main(int argc, char ** argv)
{
  rclcpp::init(argc, argv);
  try {rclcpp::spin(std::make_shared<OpticalFlowNode>());}
  catch (const std::exception & e) {
    RCLCPP_FATAL(rclcpp::get_logger("optical_flow_node"), "%s", e.what());
    rclcpp::shutdown();
    return 1;
  }
  rclcpp::shutdown();
  return 0;
}
