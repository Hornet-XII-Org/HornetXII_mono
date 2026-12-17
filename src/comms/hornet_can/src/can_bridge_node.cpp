#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <iomanip>
#include <memory>
#include <mutex>
#include <optional>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

#include "ament_index_cpp/get_package_share_directory.hpp"
#include "rclcpp/rclcpp.hpp"
#include "sensor_msgs/msg/fluid_pressure.hpp"
#include "sensor_msgs/msg/imu.hpp"
#include "sensor_msgs/msg/magnetic_field.hpp"
#include "std_msgs/msg/float64.hpp"
#include "std_msgs/msg/float64_multi_array.hpp"
#include "std_msgs/msg/string.hpp"
#include "std_srvs/srv/trigger.hpp"

#include "hornet_can/controller.hpp"
#include "hornet_can/imu_assembler.hpp"
#include "hornet_can/protocol.hpp"
#include "hornet_can/socketcan.hpp"
#include "hornet_can/thrust_map.hpp"

namespace {

using SteadyClock = std::chrono::steady_clock;

double steady_seconds() {
  return std::chrono::duration<double>(SteadyClock::now().time_since_epoch()).count();
}

int64_t wall_nanoseconds() {
  return std::chrono::duration_cast<std::chrono::nanoseconds>(
      std::chrono::system_clock::now().time_since_epoch()).count();
}

std::string json_escape(const std::string& s) {
  std::string out;
  out.reserve(s.size() + 4);
  for (char c : s) {
    if (c == '\\') out += "\\\\";
    else if (c == '"') out += "\\\"";
    else if (c == '\n') out += "\\n";
    else if (c == '\r') out += "\\r";
    else out += c;
  }
  return out;
}

void append_opt_double(std::ostringstream& os, const std::optional<double>& val, int prec = 3) {
  if (!val.has_value() || !std::isfinite(*val)) {
    os << "null";
  } else {
    os << std::fixed << std::setprecision(prec) << *val;
  }
}

struct TelemetryState {
  std::optional<double> leak_pa;
  std::optional<double> leak_rx_s;

  std::optional<double> batt1_v;
  std::optional<double> batt2_v;
  std::optional<double> power_rx_s;

  std::optional<double> main_v;
  std::optional<double> main_a;

  std::optional<double> depth_pa;
  std::optional<double> surface_pa;
  std::optional<double> mprls_pa;

  std::optional<double> sns_hb_rx_s;
  hornet_can::SensorHeartbeat sns_hb{};

  uint64_t rx_frames = 0;
  uint64_t tx_frames = 0;
  uint64_t rx_errors = 0;
  uint64_t tx_errors = 0;
  uint64_t imu_pub = 0;
  uint64_t depth_pub = 0;
  uint64_t mag_pub = 0;
  uint64_t mprls_pub = 0;
};

class CanBridgeNode : public rclcpp::Node {
 public:
  CanBridgeNode() : Node("can_vehicle_bridge") {
    channel_ = declare_parameter<std::string>("channel", "can0");
    enable_tx_ = declare_parameter<bool>("enable_tx", false);
    imu_frame_id_ = declare_parameter<std::string>("imu_frame_id", "imu_link");
    mag_frame_id_ = declare_parameter<std::string>("mag_frame_id", "mag_link");
    pressure_frame_id_ = declare_parameter<std::string>("pressure_frame_id", "pressure_sensor");
    mprls_frame_id_ = declare_parameter<std::string>("mprls_frame_id", "mprls_sensor");

    const double voltage = declare_parameter<double>("thruster_voltage_v", 16.0);
    const auto limits_vec = declare_parameter<std::vector<double>>(
        "thrust_limits_n", {16.25, 16.25, 16.25, 16.25, 16.25, 16.25, 16.25, 16.25});
    const auto signs_vec = declare_parameter<std::vector<int64_t>>(
        "thrust_signs", {1, 1, 1, 1, 1, 1, 1, 1});
    const auto slots_vec = declare_parameter<std::vector<int64_t>>(
        "esc_slot_for_thruster", {0, 1, 2, 3, 4, 5, 6, 7});
    const int64_t pwm_min = declare_parameter<int64_t>("pwm_min_us", 1250);
    const int64_t pwm_max = declare_parameter<int64_t>("pwm_max_us", 1750);

    hornet_can::ControllerConfig cfg;
    if (limits_vec.size() != 8 || signs_vec.size() != 8 || slots_vec.size() != 8) {
      throw std::invalid_argument(
          "thrust_limits_n, thrust_signs and esc_slot_for_thruster must each have 8 elements");
    }
    for (size_t i = 0; i < 8; ++i) {
      cfg.esc_slot[i] = static_cast<int>(slots_vec[i]);
      cfg.thrust_limits_n[i] = limits_vec[i];
      cfg.thrust_signs[i] = static_cast<int>(signs_vec[i]);
    }
    cfg.command_timeout_s = declare_parameter<double>("command_timeout_s", 0.5);
    cfg.heartbeat_timeout_s = declare_parameter<double>("heartbeat_timeout_s", 1.0);
    cfg.arm_timeout_s = declare_parameter<double>("arm_timeout_s", 2.0);
    cfg.fault_recovery_s = declare_parameter<double>("fault_recovery_s", 0.5);
    cfg.ignore_servo_stale = declare_parameter<bool>("ignore_servo_stale", true);

    if (enable_tx_) {
      const std::string data_dir =
          ament_index_cpp::get_package_share_directory("hornet_can") + "/data/t200";
      thrust_map_ = std::make_unique<hornet_can::T200ThrustMap>(
          static_cast<int>(std::lround(voltage)),
          static_cast<uint16_t>(pwm_min),
          static_cast<uint16_t>(pwm_max),
          data_dir);
      controller_ = std::make_unique<hornet_can::VehicleController>(
          cfg, *thrust_map_, steady_seconds());
    }

    // Sensor publishers (SensorDataQoS for compatibility with bad_localization and EKF)
    const auto sensor_qos = rclcpp::SensorDataQoS();
    imu_pub_ = create_publisher<sensor_msgs::msg::Imu>("/sensors/imu", sensor_qos);
    mag_pub_ = create_publisher<sensor_msgs::msg::MagneticField>("/sensors/magnetic_field", sensor_qos);
    depth_pub_ = create_publisher<sensor_msgs::msg::FluidPressure>("/sensors/depth", sensor_qos);
    surface_pub_ = create_publisher<sensor_msgs::msg::FluidPressure>(
        "/sensors/depth/surface_pressure", sensor_qos);
    mprls_pub_ = create_publisher<sensor_msgs::msg::FluidPressure>("/sensors/mprls", sensor_qos);
    status_pub_ = create_publisher<std_msgs::msg::String>("/comms/can/status", 1);

    // Thruster command subscriptions (8 per-channel Float64 + optional 8-element array)
    for (int i = 0; i < 8; ++i) {
      const std::string topic = "/hornet/thruster" + std::to_string(i + 1) + "/cmd_thrust";
      thruster_subs_[i] = create_subscription<std_msgs::msg::Float64>(
          topic, 10,
          [this, i](const std_msgs::msg::Float64::SharedPtr msg) {
            if (!controller_) return;
            std::lock_guard<std::mutex> lock(ctrl_mutex_);
            controller_->set_command(i, msg->data, steady_seconds());
          });
    }
    array_sub_ = create_subscription<std_msgs::msg::Float64MultiArray>(
        "/hornet/thrusters/cmd_thrust", 10,
        [this](const std_msgs::msg::Float64MultiArray::SharedPtr msg) {
          if (!controller_ || msg->data.size() != 8) return;
          const double now = steady_seconds();
          std::lock_guard<std::mutex> lock(ctrl_mutex_);
          for (int i = 0; i < 8; ++i) {
            controller_->set_command(i, msg->data[i], now);
          }
        });

    // Control services
    arm_srv_ = create_service<std_srvs::srv::Trigger>(
        "/comms/can/arm",
        [this](const std_srvs::srv::Trigger::Request::SharedPtr,
               std_srvs::srv::Trigger::Response::SharedPtr res) {
          if (!controller_) {
            res->success = false;
            res->message = "TX disabled (bridge running in receive-only mode)";
            return;
          }
          std::lock_guard<std::mutex> lock(ctrl_mutex_);
          auto [ok, msg] = controller_->arm(steady_seconds());
          res->success = ok;
          res->message = msg;
          RCLCPP_INFO(get_logger(), "Service /comms/can/arm -> %s: %s",
                      ok ? "ACCEPTED" : "REJECTED", msg.c_str());
        });

    auto make_disarm_handler = [this](const std::string& label) {
      return [this, label](const std_srvs::srv::Trigger::Request::SharedPtr,
                           std_srvs::srv::Trigger::Response::SharedPtr res) {
        if (!controller_) {
          res->success = true;
          res->message = "TX disabled (already receive-only)";
          return;
        }
        std::vector<hornet_can::CanFrame> stop_frames;
        {
          std::lock_guard<std::mutex> lock(ctrl_mutex_);
          const double now = steady_seconds();
          controller_->disarm(now, label);
          stop_frames = controller_->tick(now);
        }
        send_frames(stop_frames);
        res->success = true;
        res->message = "disarmed (neutral + TSTOP sent; re-armable without restart)";
        RCLCPP_INFO(get_logger(), "Service %s -> DISARMED", label.c_str());
      };
    };

    disarm_srv_ = create_service<std_srvs::srv::Trigger>(
        "/comms/can/disarm", make_disarm_handler("operator disarm"));
    stop_srv_ = create_service<std_srvs::srv::Trigger>(
        "/comms/can/stop", make_disarm_handler("operator stop"));

    // Start dedicated SocketCAN RX thread
    running_.store(true);
    rx_thread_ = std::thread([this]() { rx_loop(); });

    // 50 Hz TX timer (only when TX enabled)
    if (enable_tx_) {
      tx_timer_ = create_wall_timer(
          std::chrono::milliseconds(20),
          [this]() { tx_tick(); });
    }

    // 2 Hz JSON status publisher (drives operators + Python LED node)
    status_timer_ = create_wall_timer(
        std::chrono::milliseconds(500),
        [this]() { publish_status(); });

    RCLCPP_INFO(get_logger(),
                "hornet_can C++ bridge started on '%s' (TX=%s, voltage=%.0fV, pwm=[%ld,%ld], "
                "limit=%.2fN, ignore_servo_stale=%s). Startup state: DISARMED.",
                channel_.c_str(),
                enable_tx_ ? "ENABLED" : "RX-ONLY",
                voltage, pwm_min, pwm_max, cfg.thrust_limits_n[0],
                cfg.ignore_servo_stale ? "true" : "false");
  }

  ~CanBridgeNode() override {
    shutdown_bridge();
  }

  void shutdown_bridge() {
    if (!running_.exchange(false)) {
      return;
    }
    if (tx_timer_) tx_timer_->cancel();
    if (status_timer_) status_timer_->cancel();

    // Send one best-effort stop batch before closing SocketCAN.
    if (controller_ && can_connected_.load()) {
      std::vector<hornet_can::CanFrame> stop_frames;
      {
        std::lock_guard<std::mutex> lock(ctrl_mutex_);
        const double now = steady_seconds();
        controller_->disarm(now, "node shutdown");
        stop_frames = controller_->tick(now);
      }
      send_frames(stop_frames);
    }

    if (rx_thread_.joinable()) {
      rx_thread_.join();
    }
    std::lock_guard<std::mutex> lock(can_mutex_);
    can_.close();
    can_connected_.store(false);
  }

 private:
  void send_frames(const std::vector<hornet_can::CanFrame>& frames) {
    if (!can_connected_.load()) return;
    std::string err;
    uint64_t sent = 0;
    {
      std::lock_guard<std::mutex> lock(can_mutex_);
      if (!can_.is_open()) return;
      for (const auto& f : frames) {
        if (!can_.send(f, err)) {
          can_connected_.store(false);
          tx_reconnect_requested_.store(true);
          {
            std::lock_guard<std::mutex> tlock(telemetry_mutex_);
            telemetry_.tx_errors++;
          }
          if (controller_) {
            std::lock_guard<std::mutex> clock(ctrl_mutex_);
            controller_->on_bus_error("TX failed: " + err, steady_seconds());
          }
          RCLCPP_ERROR_THROTTLE(get_logger(), *get_clock(), 2000,
                                "CAN TX error on '%s': %s (will reconnect)",
                                channel_.c_str(), err.c_str());
          return;
        }
        sent++;
      }
    }
    std::lock_guard<std::mutex> tlock(telemetry_mutex_);
    telemetry_.tx_frames += sent;
  }

  void tx_tick() {
    if (!controller_) return;

    std::vector<hornet_can::CanFrame> frames;
    hornet_can::ControlState cur_state;
    std::string cur_reason;
    {
      std::lock_guard<std::mutex> lock(ctrl_mutex_);
      const double now = steady_seconds();
      frames = controller_->tick(now);
      const auto st = controller_->status(now);
      cur_state = st.state;
      cur_reason = st.reason;
    }

    if (!last_logged_state_.has_value() || *last_logged_state_ != cur_state ||
        cur_reason != last_logged_reason_) {
      last_logged_state_ = cur_state;
      last_logged_reason_ = cur_reason;
      if (cur_state == hornet_can::ControlState::FAULT) {
        RCLCPP_ERROR(get_logger(), "Vehicle %s: %s",
                     hornet_can::state_name(cur_state), cur_reason.c_str());
      } else {
        RCLCPP_INFO(get_logger(), "Vehicle %s: %s",
                    hornet_can::state_name(cur_state), cur_reason.c_str());
      }
    }

    if (can_connected_.load()) {
      send_frames(frames);
    }
  }

  void rx_loop() {
    while (running_.load()) {
      if (tx_reconnect_requested_.exchange(false)) {
        std::lock_guard<std::mutex> lock(can_mutex_);
        can_.close();
        can_connected_.store(false);
      }
      if (!can_connected_.load()) {
        std::string err;
        bool opened = false;
        {
          std::lock_guard<std::mutex> lock(can_mutex_);
          opened = can_.open(channel_, err);
        }
        if (opened) {
          can_connected_.store(true);
          if (controller_) {
            std::lock_guard<std::mutex> clock(ctrl_mutex_);
            controller_->clear_bus_error();
          }
          RCLCPP_INFO(get_logger(), "Opened SocketCAN interface '%s'", channel_.c_str());
        } else {
          if (controller_) {
            std::lock_guard<std::mutex> clock(ctrl_mutex_);
            controller_->on_bus_error(err, steady_seconds());
          }
          RCLCPP_WARN_THROTTLE(get_logger(), *get_clock(), 5000,
                               "Waiting for SocketCAN '%s': %s",
                               channel_.c_str(), err.c_str());
          for (int i = 0; i < 10 && running_.load(); ++i) {
            std::this_thread::sleep_for(std::chrono::milliseconds(100));
          }
          continue;
        }
      }

      hornet_can::CanFrame frame;
      std::string err;
      int rc = 0;
      {
        // Note: recv() polls with 20ms timeout; socketcan send() is thread-safe on Linux
        // for concurrent read/write on the same raw socket fd, so we only lock can_mutex_
        // for open/close/send, keeping RX non-blocking against TX.
        rc = can_.recv(frame, 20, err);
      }

      if (rc == 0) {
        continue;  // poll timeout, loop checks running_
      }
      if (rc < 0) {
        {
          std::lock_guard<std::mutex> tlock(telemetry_mutex_);
          telemetry_.rx_errors++;
        }
        if (controller_) {
          std::lock_guard<std::mutex> clock(ctrl_mutex_);
          controller_->on_bus_error("RX failed: " + err, steady_seconds());
        }
        RCLCPP_ERROR_THROTTLE(get_logger(), *get_clock(), 2000,
                              "CAN RX error on '%s': %s (reconnecting)",
                              channel_.c_str(), err.c_str());
        std::lock_guard<std::mutex> lock(can_mutex_);
        can_.close();
        can_connected_.store(false);
        continue;
      }

      handle_rx_frame(frame);
    }
  }

  void handle_rx_frame(const hornet_can::CanFrame& frame) {
    const double now_s = steady_seconds();
    const int64_t now_wall_ns = wall_nanoseconds();
    const rclcpp::Time stamp(now_wall_ns, RCL_SYSTEM_TIME);

    {
      std::lock_guard<std::mutex> tlock(telemetry_mutex_);
      telemetry_.rx_frames++;
    }

    if (frame.is_error) {
      RCLCPP_WARN_THROTTLE(get_logger(), *get_clock(), 2000,
                           "CAN error frame received (mask=0x%03x)", frame.id);
      // Only trigger fault on severe bus errors (bus-off 0x40, controller 0x04, transceiver 0x10).
      if ((frame.id & (0x40u | 0x04u | 0x10u)) != 0 && controller_) {
        std::lock_guard<std::mutex> clock(ctrl_mutex_);
        controller_->on_bus_error("CAN error frame", now_s);
      }
      return;
    }

    switch (frame.id) {
      case hornet_can::can_id::ACCEL:
      case hornet_can::can_id::GYRO:
      case hornet_can::can_id::IMU_TIME: {
        auto sample = imu_assembler_.feed(frame, now_s, now_wall_ns);
        if (sample) {
          sensor_msgs::msg::Imu msg;
          msg.header.stamp = rclcpp::Time(sample->receive_wall_ns, RCL_SYSTEM_TIME);
          msg.header.frame_id = imu_frame_id_;
          msg.orientation_covariance[0] = -1.0;  // orientation not estimated
          msg.linear_acceleration.x = sample->ax_mps2;
          msg.linear_acceleration.y = sample->ay_mps2;
          msg.linear_acceleration.z = sample->az_mps2;
          msg.angular_velocity.x = sample->gx_rads;
          msg.angular_velocity.y = sample->gy_rads;
          msg.angular_velocity.z = sample->gz_rads;
          imu_pub_->publish(msg);
          std::lock_guard<std::mutex> tlock(telemetry_mutex_);
          telemetry_.imu_pub++;
        }
        break;
      }

      case hornet_can::can_id::DEPTH: {
        auto depth = hornet_can::decode_depth(frame);
        if (depth && depth->pressure_pa && depth->surface_pressure_pa &&
            *depth->pressure_pa > 0.0 && *depth->surface_pressure_pa > 0.0) {
          sensor_msgs::msg::FluidPressure p_msg;
          p_msg.header.stamp = stamp;
          p_msg.header.frame_id = pressure_frame_id_;
          p_msg.fluid_pressure = *depth->pressure_pa;
          p_msg.variance = 0.0;

          sensor_msgs::msg::FluidPressure s_msg;
          s_msg.header.stamp = stamp;  // identical stamp for bad_localization TimeSynchronizer
          s_msg.header.frame_id = pressure_frame_id_;
          s_msg.fluid_pressure = *depth->surface_pressure_pa;
          s_msg.variance = 0.0;

          depth_pub_->publish(p_msg);
          surface_pub_->publish(s_msg);

          std::lock_guard<std::mutex> tlock(telemetry_mutex_);
          telemetry_.depth_pa = *depth->pressure_pa;
          telemetry_.surface_pa = *depth->surface_pressure_pa;
          telemetry_.depth_pub++;
        }
        break;
      }

      case hornet_can::can_id::MAG: {
        auto mag = hornet_can::decode_mag(frame);
        if (mag && !mag->all_zero) {
          sensor_msgs::msg::MagneticField msg;
          msg.header.stamp = stamp;
          msg.header.frame_id = mag_frame_id_;
          msg.magnetic_field.x = mag->mx_tesla;
          msg.magnetic_field.y = mag->my_tesla;
          msg.magnetic_field.z = mag->mz_tesla;
          mag_pub_->publish(msg);
          std::lock_guard<std::mutex> tlock(telemetry_mutex_);
          telemetry_.mag_pub++;
        }
        break;
      }

      case hornet_can::can_id::MPRLS: {
        auto mprls = hornet_can::decode_mprls(frame);
        if (mprls && mprls->pressure_pa && *mprls->pressure_pa > 0.0) {
          sensor_msgs::msg::FluidPressure msg;
          msg.header.stamp = stamp;
          msg.header.frame_id = mprls_frame_id_;
          msg.fluid_pressure = *mprls->pressure_pa;
          msg.variance = 0.0;
          mprls_pub_->publish(msg);
          std::lock_guard<std::mutex> tlock(telemetry_mutex_);
          telemetry_.mprls_pa = *mprls->pressure_pa;
          telemetry_.mprls_pub++;
        }
        break;
      }

      case hornet_can::can_id::LEAK: {
        auto leak = hornet_can::decode_leak(frame);
        if (leak) {
          std::lock_guard<std::mutex> tlock(telemetry_mutex_);
          telemetry_.leak_pa = leak->pressure_pa;
          telemetry_.leak_rx_s = now_s;
        }
        break;
      }

      case hornet_can::can_id::POWER_VI1: {
        auto pwr = hornet_can::decode_power_vi1(frame);
        if (pwr) {
          std::lock_guard<std::mutex> tlock(telemetry_mutex_);
          telemetry_.batt1_v = pwr->batt1_v;
          telemetry_.batt2_v = pwr->batt2_v;
          telemetry_.power_rx_s = now_s;
        }
        break;
      }

      case hornet_can::can_id::POWER_VI2: {
        auto pwr = hornet_can::decode_power_vi2(frame);
        if (pwr) {
          std::lock_guard<std::mutex> tlock(telemetry_mutex_);
          telemetry_.main_v = pwr->main_v;
          telemetry_.main_a = pwr->main_a;
        }
        break;
      }

      case hornet_can::can_id::HB_THR: {
        auto hb = hornet_can::decode_thr_heartbeat(frame);
        if (hb && controller_) {
          std::lock_guard<std::mutex> clock(ctrl_mutex_);
          controller_->on_thr_heartbeat(*hb, now_s);
        }
        break;
      }

      case hornet_can::can_id::HB_SNS: {
        auto hb = hornet_can::decode_sensor_heartbeat(frame);
        if (hb) {
          std::lock_guard<std::mutex> tlock(telemetry_mutex_);
          telemetry_.sns_hb = *hb;
          telemetry_.sns_hb_rx_s = now_s;
        }
        break;
      }

      default:
        break;
    }
  }

  void publish_status() {
    const double now_s = steady_seconds();
    const bool connected = can_connected_.load();

    hornet_can::ControllerStatus cst;
    bool bridge_healthy = connected;
    if (controller_) {
      std::lock_guard<std::mutex> lock(ctrl_mutex_);
      cst = controller_->status(now_s);
      bridge_healthy = connected && cst.healthy;
    } else {
      cst.reason = connected ? "receive-only" : "waiting for SocketCAN";
    }

    TelemetryState tel;
    {
      std::lock_guard<std::mutex> lock(telemetry_mutex_);
      tel = telemetry_;
    }

    auto age_of = [now_s](const std::optional<double>& t) -> std::optional<double> {
      if (!t.has_value()) return std::nullopt;
      return std::max(0.0, now_s - *t);
    };

    std::ostringstream os;
    os << "{";
    os << "\"channel\":\"" << json_escape(channel_) << "\",";
    os << "\"tx_enabled\":" << (enable_tx_ ? "true" : "false") << ",";
    os << "\"can_connected\":" << (connected ? "true" : "false") << ",";
    os << "\"state\":\"" << (controller_ ? hornet_can::state_name(cst.state) : "RX_ONLY") << "\",";
    os << "\"reason\":\"" << json_escape(cst.reason) << "\",";
    os << "\"ready_to_arm\":" << (cst.ready_to_arm ? "true" : "false") << ",";
    os << "\"bridge_healthy\":" << (bridge_healthy ? "true" : "false") << ",";
    os << "\"output_pwm_us\":[";
    for (size_t i = 0; i < 8; ++i) {
      if (i > 0) os << ",";
      os << cst.output_pwm_us[i];
    }
    os << "],";
    os << "\"mcu_thr\":{";
    os << "\"fresh\":" << (cst.mcu_hb_fresh ? "true" : "false") << ",";
    os << "\"age_s\":";
    append_opt_double(os, cst.mcu_hb_age_s >= 0.0 ? std::optional<double>(cst.mcu_hb_age_s) : std::nullopt);
    os << ",\"state\":" << static_cast<int>(cst.mcu_state) << ",";
    os << "\"error_mask\":" << static_cast<int>(cst.mcu_error_mask) << ",";
    os << "\"applied_seq\":" << cst.mcu_applied_seq << ",";
    os << "\"running\":" << (cst.mcu_running ? "true" : "false");
    os << "},";
    os << "\"mcu_sns\":{";
    os << "\"age_s\":";
    append_opt_double(os, age_of(tel.sns_hb_rx_s));
    os << ",\"state\":" << static_cast<int>(tel.sns_hb.state) << ",";
    os << "\"error_mask\":" << static_cast<int>(tel.sns_hb.error_mask) << ",";
    os << "\"uptime_s\":" << tel.sns_hb.uptime_s;
    os << "},";
    os << "\"telemetry\":{";
    os << "\"leak_pa\":"; append_opt_double(os, tel.leak_pa, 1);
    os << ",\"leak_age_s\":"; append_opt_double(os, age_of(tel.leak_rx_s));
    os << ",\"batt1_v\":"; append_opt_double(os, tel.batt1_v);
    os << ",\"batt2_v\":"; append_opt_double(os, tel.batt2_v);
    os << ",\"power_age_s\":"; append_opt_double(os, age_of(tel.power_rx_s));
    os << ",\"main_v\":"; append_opt_double(os, tel.main_v);
    os << ",\"main_a\":"; append_opt_double(os, tel.main_a);
    os << ",\"depth_pa\":"; append_opt_double(os, tel.depth_pa, 1);
    os << ",\"surface_pa\":"; append_opt_double(os, tel.surface_pa, 1);
    os << ",\"mprls_pa\":"; append_opt_double(os, tel.mprls_pa, 1);
    os << "},";
    os << "\"counters\":{";
    os << "\"rx_frames\":" << tel.rx_frames << ",";
    os << "\"tx_frames\":" << tel.tx_frames << ",";
    os << "\"rx_errors\":" << tel.rx_errors << ",";
    os << "\"tx_errors\":" << tel.tx_errors << ",";
    os << "\"imu_pub\":" << tel.imu_pub << ",";
    os << "\"depth_pub\":" << tel.depth_pub << ",";
    os << "\"mag_pub\":" << tel.mag_pub << ",";
    os << "\"mprls_pub\":" << tel.mprls_pub;
    os << "}}";

    std_msgs::msg::String msg;
    msg.data = os.str();
    status_pub_->publish(msg);
  }

  std::string channel_;
  bool enable_tx_ = false;
  std::string imu_frame_id_;
  std::string mag_frame_id_;
  std::string pressure_frame_id_;
  std::string mprls_frame_id_;

  hornet_can::SocketCan can_;
  std::mutex can_mutex_;
  std::atomic<bool> can_connected_{false};
  std::atomic<bool> tx_reconnect_requested_{false};
  std::atomic<bool> running_{false};
  std::thread rx_thread_;

  hornet_can::ImuAssembler imu_assembler_;
  std::unique_ptr<hornet_can::T200ThrustMap> thrust_map_;
  std::unique_ptr<hornet_can::VehicleController> controller_;
  std::mutex ctrl_mutex_;
  std::optional<hornet_can::ControlState> last_logged_state_;
  std::string last_logged_reason_;

  TelemetryState telemetry_;
  std::mutex telemetry_mutex_;

  rclcpp::Publisher<sensor_msgs::msg::Imu>::SharedPtr imu_pub_;
  rclcpp::Publisher<sensor_msgs::msg::MagneticField>::SharedPtr mag_pub_;
  rclcpp::Publisher<sensor_msgs::msg::FluidPressure>::SharedPtr depth_pub_;
  rclcpp::Publisher<sensor_msgs::msg::FluidPressure>::SharedPtr surface_pub_;
  rclcpp::Publisher<sensor_msgs::msg::FluidPressure>::SharedPtr mprls_pub_;
  rclcpp::Publisher<std_msgs::msg::String>::SharedPtr status_pub_;

  std::array<rclcpp::Subscription<std_msgs::msg::Float64>::SharedPtr, 8> thruster_subs_;
  rclcpp::Subscription<std_msgs::msg::Float64MultiArray>::SharedPtr array_sub_;
  rclcpp::Service<std_srvs::srv::Trigger>::SharedPtr arm_srv_;
  rclcpp::Service<std_srvs::srv::Trigger>::SharedPtr disarm_srv_;
  rclcpp::Service<std_srvs::srv::Trigger>::SharedPtr stop_srv_;

  rclcpp::TimerBase::SharedPtr tx_timer_;
  rclcpp::TimerBase::SharedPtr status_timer_;
};

}  // namespace

int main(int argc, char* argv[]) {
  rclcpp::init(argc, argv);
  auto node = std::make_shared<CanBridgeNode>();
  rclcpp::spin(node);
  node->shutdown_bridge();
  rclcpp::shutdown();
  return 0;
}
