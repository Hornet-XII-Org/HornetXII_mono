#include <memory>
#include <control_toolbox/pid.hpp>
#include <Eigen/Dense>
#include <cmath>
#include <fmt/core.h>
#include <vector>
#include <array>
#include <algorithm>
#include <chrono>
#include <limits>
#include <stdexcept>
#include "rclcpp/rclcpp.hpp"
#include "geometry_msgs/msg/pose.hpp"
#include "geometry_msgs/msg/twist.hpp"
#include "nav_msgs/msg/odometry.hpp"
#include "std_msgs/msg/float64.hpp"
#include <tf2/utils.hpp>
#include <tf2_ros/buffer.h>
#include <tf2_ros/transform_listener.h>
#include <tf2_geometry_msgs/tf2_geometry_msgs.hpp>
#include <tf2/LinearMath/Quaternion.h>
#include "rclcpp_action/rclcpp_action.hpp"
#include "custom_msgs/action/move_to.hpp"

#define STATE_TOPIC "/localization/odometry"
#define REFERENCE_TOPIC "/reference"
#define THRUSTER_COMMAND "hornet/thruster{}/cmd_thrust"
#define CMD_TOPIC "/cmd_vel"

#define PID_FWD_LIMIT 17 * 4 * 0.707
#define PID_REV_LIMIT -13 * 4 * 0.707

class PIDController : public rclcpp::Node 
{
public:
    using MoveTo = custom_msgs::action::MoveTo;
    using GoalHandleMoveTo = rclcpp_action::ServerGoalHandle<MoveTo>;
    
    PIDController() : Node("PIDController")
    {     
        this->param_subscriber = std::make_shared<rclcpp::ParameterEventHandler>(this);
        
        this->declare_parameter("control_mode", "reference");
        this->declare_parameter("state_topic", STATE_TOPIC);
        this->declare_parameter("accept_cmd_vel", true);
        // state_timeout and command_timeout are retained for launch compatibility;
        // neither expires outputs while the separate watchdog is disabled.
        this->declare_parameter("state_timeout", 0.5);
        this->declare_parameter("reference_timeout", 0.0);
        this->declare_parameter("command_timeout", 0.0);
        this->declare_parameter("use_velocity_derivative", false);
        this->declare_parameter("heave_feedforward", 0.0);
        this->declare_parameter("state_frame", "");
        this->declare_parameter("yaw_for_reached", 0.1);
        this->declare_parameter("speed_for_reached", 0.08);
        this->declare_parameter("settle_time", 0.7);
        this->declare_parameter("tam_inv", this->defaultTamInverse);
        this->declare_parameter("max_thruster_force", 12.0);
        // Seconds a /cmd_vel stays in effect for surge/sway and manual yaw;
        // 0 holds it until the next command.
        this->declare_parameter("xy_command_hold", 0.0);
        this->dist_for_reached = this->declare_parameter("dist_for_reached", this->dist_for_reached);
        const auto tam = this->get_parameter("tam_inv").as_double_array();
        if (tam.size() != 12 || !std::all_of(tam.begin(), tam.end(), [](double v) { return std::isfinite(v); }) ||
            !std::isfinite(this->get_parameter("max_thruster_force").as_double()) ||
            this->get_parameter("max_thruster_force").as_double() <= 0.0) {
            throw std::invalid_argument("Expected 12 finite TAM entries and a positive thrust limit");
        }
        for (int i = 0;i < 8; i++) {
            this->declare_parameter(fmt::format("thruster_{}_coefficient", i+1), 1.0);
        }                        


        // Retain the existing gain parameters; the yaw and z PIDs are computed
        // below, while teleop supplies surge/sway.
        this->strategy.type = control_toolbox::AntiWindupStrategy::CONDITIONAL_INTEGRATION;
        this->strategy.error_deadband = 0.10;
        const std::array<std::string, 4> dirs{"x", "y", "z", "yaw"};        
        for (int i = 0;i < 4; i++) {        
            const std::string direction = dirs[i];

            double P = this->declare_parameter(direction + "_p", 20.0);             
            double I = this->declare_parameter(direction + "_i", 4.5);            
            double D = this->declare_parameter(direction + "_d", 1.5);
            //p, i, d, bounded max out, bounded min out        
            pids[i].initialize(P, I, D, PID_FWD_LIMIT, PID_REV_LIMIT, this->strategy);  
            
            // callback for when a PID controller has been updated
            auto pidCallback = [this, i, direction](const rclcpp::Parameter & p) {                   
                double P = this->get_parameter(direction + "_p").as_double();
                double I = this->get_parameter(direction + "_i").as_double();
                double D = this->get_parameter(direction + "_d").as_double();
                //p, i, d, bounded max out, bounded min out        
                pids[i].initialize(P, I, D, PID_FWD_LIMIT, PID_REV_LIMIT, this->strategy);  
                
                RCLCPP_INFO(this->get_logger(), "%s, PID parameter updated", p.get_name().c_str());      
            };
            
            pid_callback_handles_.push_back(param_subscriber->add_parameter_callback(direction + "_p", pidCallback));
            pid_callback_handles_.push_back(param_subscriber->add_parameter_callback(direction + "_i", pidCallback)); 
            pid_callback_handles_.push_back(param_subscriber->add_parameter_callback(direction + "_d", pidCallback));
        }
        

        //subscribe to current state, where the robot is based on Odom
        stateSubscriber = this->create_subscription<nav_msgs::msg::Odometry>(
            this->get_parameter("state_topic").as_string(), rclcpp::SensorDataQoS(),
            [this](nav_msgs::msg::Odometry::ConstSharedPtr msg) {
                stateCallback(msg);
            });
        
        //subscribe to desired reference, where we want the robot to be 
        referenceSubscriber = this->create_subscription<geometry_msgs::msg::Pose>(REFERENCE_TOPIC, 10, 
            [this](geometry_msgs::msg::Pose::ConstSharedPtr msg) {
                referenceCallback(msg);
            });
        
        //teleop topic
        cmdSubscriber = this->create_subscription<geometry_msgs::msg::Twist>(CMD_TOPIC, 10, 
            [this](geometry_msgs::msg::Twist::ConstSharedPtr msg) {
                cmdCallback(msg);
            });
    
        for (int i = 0; i < 8; i++) {
            std::string str = fmt::format(THRUSTER_COMMAND, i+1);            
            thrusterPub[i] = this->create_publisher<std_msgs::msg::Float64>(str.c_str(), 10);            
        }       

        
        // Pose action; the qualification executor uses /reference directly.
        auto handle_goal = [this](const rclcpp_action::GoalUUID & uuid, std::shared_ptr<const MoveTo::Goal> goal)
        {
            if (this->get_parameter("control_mode").as_string() != "reference" ||
                !validPose(goal->target) || this->active_goal) {
                return rclcpp_action::GoalResponse::REJECT;
            }
            RCLCPP_INFO(this->get_logger(), "received target %.3f, %.3f, %.3f", 
                goal->target.position.x, goal->target.position.y, goal->target.position.z);
            (void)uuid;
            return rclcpp_action::GoalResponse::ACCEPT_AND_EXECUTE;
        };

        auto handle_cancel = [this](const std::shared_ptr<GoalHandleMoveTo> goal_handle)
        {
            RCLCPP_INFO(this->get_logger(), "Received request to cancel goal");
            (void)goal_handle;
            return rclcpp_action::CancelResponse::ACCEPT;
        };

        auto handle_accepted = [this](const std::shared_ptr<GoalHandleMoveTo> goal_handle)
        {            
            this->active_goal = goal_handle;
            const auto goal = goal_handle->get_goal();
            this->reference = goal->target;
            this->has_reference = true;
            this->settled_since = std::numeric_limits<double>::quiet_NaN();
            resetPids();
            RCLCPP_INFO(this->get_logger(), "all good");
        };

        this->action_server_ = rclcpp_action::create_server<MoveTo>(
            this,
            "moveTo",
            handle_goal,
            handle_cancel,
            handle_accepted);
        // Callbacks only update their own cached outputs. Publish all eight channels
        // on every 20 ms tick, even when no new command or odometry has arrived.
        publish_timer_ = this->create_wall_timer(std::chrono::milliseconds(20), [this]() {
            publishThrusters();
        });
    }

    std::shared_ptr<rclcpp::ParameterEventHandler> param_subscriber;
    std::vector<std::shared_ptr<rclcpp::ParameterCallbackHandle>> pid_callback_handles_;

    //subscribes to the current state from localization
    rclcpp::Subscription<nav_msgs::msg::Odometry>::SharedPtr stateSubscriber;
    //subscribes to the targetPosition, aka reference
    rclcpp::Subscription<geometry_msgs::msg::Pose>::SharedPtr referenceSubscriber;
    geometry_msgs::msg::Pose reference;

    rclcpp::Subscription<geometry_msgs::msg::Twist>::SharedPtr cmdSubscriber;

    rclcpp_action::Server<MoveTo>::SharedPtr action_server_;   
    std::shared_ptr<GoalHandleMoveTo> active_goal; 

    double dist_for_reached = 0.1;

    // dummy values, reinitialized in constructor so we can take in parameter values
    control_toolbox::AntiWindupStrategy strategy = [] {
        control_toolbox::AntiWindupStrategy value;
        value.type = control_toolbox::AntiWindupStrategy::CONDITIONAL_INTEGRATION;
        value.error_deadband = 0.06;
        return value;
    }();    
    std::array<control_toolbox::Pid, 4> pids = {
        control_toolbox::Pid(0.0, 0.0, 0.0, 10.0, -10.0, this->strategy),
        control_toolbox::Pid(0.0, 0.0, 0.0, 10.0, -10.0, this->strategy),
        control_toolbox::Pid(0.0, 0.0, 0.0, 10.0, -10.0, this->strategy),
        control_toolbox::Pid(0.0, 0.0, 0.0, 10.0, -10.0, this->strategy),
    };
    double prev_timestamp = std::numeric_limits<double>::quiet_NaN();
    double settled_since = std::numeric_limits<double>::quiet_NaN();
    bool has_reference = false;
    rclcpp::TimerBase::SharedPtr publish_timer_;
    // Teleop supplies surge/sway and optional manual yaw; the yaw and depth
    // PIDs own indices 0-3 and 4-7 together with teleop. Only
    // publishThrusters() sends messages, on the shared 50 Hz timer.
    std::array<double, 8> thrust_out{};
    double cmd_x = 0.0;
    double cmd_y = 0.0;
    double cmd_yaw = 0.0;
    bool manual_yaw_active = false;
    double prev_yaw_error = 0.0;
    bool yaw_pid_primed = false;
    std::chrono::steady_clock::time_point last_state{}, last_reference{}, last_command{};

    rclcpp::Publisher<std_msgs::msg::Float64>::SharedPtr thrusterPub[8];    

    //calculated TAM Moore-Penrose psuedo inverse, use online calculator
    // Eigen::MatrixXd 
    std::vector<double> defaultTamInverse  = {
         0.353553281186581,  0.353553281186581,   0.920132499079868,
         0.353553281186581, -0.353553281186581,  -0.920132499079868,
        -0.353553281186581,  0.353553281186581,  -0.920132499079868,
        -0.353553281186581, -0.353553281186581,   0.920132499079868
    };

    void referenceCallback(const geometry_msgs::msg::Pose::ConstSharedPtr msg)
    {
        if (!validPose(*msg) || active_goal) { return; }
        this->reference = *msg;
        has_reference = true;
        last_reference = std::chrono::steady_clock::now();
    }

    bool validPose(const geometry_msgs::msg::Pose& pose) const
    {
        const auto& q = pose.orientation;
        const double norm = q.x*q.x + q.y*q.y + q.z*q.z + q.w*q.w;
        return std::isfinite(pose.position.x) && std::isfinite(pose.position.y) &&
            std::isfinite(pose.position.z) && std::isfinite(norm) && std::abs(norm-1.0) < 0.02;
    }

    void resetPids()
    {
        for (auto& pid : pids) { pid.reset(); }
        manual_yaw_active = false;
        yaw_pid_primed = false;
        settled_since = std::numeric_limits<double>::quiet_NaN();
    }

    // Teleop supplies surge/sway and optional manual yaw. The latest command is
    // combined with the closed-loop yaw PID in stateCallback().
    void cmdCallback(const geometry_msgs::msg::Twist::ConstSharedPtr msg)
    {
        if (!this->get_parameter("accept_cmd_vel").as_bool()) { return; }
        if (!std::isfinite(msg->linear.x) || !std::isfinite(msg->linear.y) ||
            !std::isfinite(msg->angular.z)) {
            return;
        }
        last_command = std::chrono::steady_clock::now();
        cmd_x = msg->linear.x;
        cmd_y = msg->linear.y;
        cmd_yaw = msg->angular.z;
        // linear.z is intentionally ignored: vertical thrust comes from the PID.
    }

    /*
    For reference control commanding
    */
    void stateCallback(const nav_msgs::msg::Odometry::ConstSharedPtr msg)
    {        
        const auto& v = msg->twist.twist;
        const auto frame = this->get_parameter("state_frame").as_string();
        if (!validPose(msg->pose.pose) || (!frame.empty() && frame != msg->header.frame_id) ||
            !std::isfinite(v.linear.x) || !std::isfinite(v.linear.y) || !std::isfinite(v.linear.z) ||
            !std::isfinite(v.angular.x) || !std::isfinite(v.angular.y) || !std::isfinite(v.angular.z)) {
            commandForceZ(0);
            RCLCPP_INFO(this->get_logger(), "numero 2");
            resetPids();
            return;
        }
        last_state = std::chrono::steady_clock::now();

        double currentStamp = msg->header.stamp.sec + msg->header.stamp.nanosec/(1e9);
        //big jump in time, let the next time loop
        if (!has_reference) {
            reference = msg->pose.pose;
            has_reference = true;
            last_reference = last_state;
        }
        const double reference_timeout = this->get_parameter("reference_timeout").as_double();
        if (reference_timeout > 0.0 && !active_goal &&
            std::chrono::duration<double>(last_state-last_reference).count() > reference_timeout) {
            commandForceZ(0);
            RCLCPP_INFO(this->get_logger(), "numero 3");
            resetPids();
            prev_timestamp = currentStamp;
            return;
        }
        if (!std::isfinite(prev_timestamp) || currentStamp <= prev_timestamp || currentStamp - prev_timestamp > 0.5) {
            prev_timestamp = currentStamp;
            commandForceZ(0);
            RCLCPP_INFO(this->get_logger(), "numero 4");
            resetPids();
            return;
        }
        // Depth and yaw are closed-loop; surge/sway come from the latest teleop command.
        geometry_msgs::msg::Pose state = msg->pose.pose;
        if (active_goal && active_goal->is_canceling()) {
            reference = state;
            last_reference = last_state;
            auto result = std::make_shared<MoveTo::Result>();
            result->success = false;
            active_goal->canceled(result);
            active_goal.reset();
            resetPids();
            commandForceZ(0);
            RCLCPP_INFO(this->get_logger(), "numero 5");
            prev_timestamp = currentStamp;
            return;
        }

        double stateYaw = tf2::getYaw(state.orientation);
        double refYaw = tf2::getYaw(reference.orientation);

        double dz = reference.position.z - state.position.z;    
        
        double yawError = std::atan2(
            std::sin(refYaw - stateYaw),
            std::cos(refYaw - stateYaw));

        const double dt = currentStamp-prev_timestamp;
        const bool use_velocity_derivative =
            this->get_parameter("use_velocity_derivative").as_bool();
        double zEffort;
        if (use_velocity_derivative) {
            const auto& q = state.orientation;
            const tf2::Vector3 world_velocity = tf2::quatRotate(
                tf2::Quaternion(q.x, q.y, q.z, q.w), tf2::Vector3(v.linear.x, v.linear.y, v.linear.z));
            zEffort = pids[2].compute_command(dz, -world_velocity.z(), dt);
        } else {
            zEffort = pids[2].compute_command(dz, dt);
        }
        zEffort += this->get_parameter("heave_feedforward").as_double();

        const double xy_hold = this->get_parameter("xy_command_hold").as_double();
        const bool teleop_fresh = xy_hold <= 0.0 ||
            std::chrono::duration<double>(last_state - last_command).count() <= xy_hold;
        const double teleop_x = teleop_fresh ? cmd_x : 0.0;
        const double teleop_y = teleop_fresh ? cmd_y : 0.0;
        const bool manual_yaw = teleop_fresh && cmd_yaw != 0.0;

        double yawEffort;
        if (manual_yaw) {
            if (!manual_yaw_active) {
                pids[3].reset();
                yaw_pid_primed = false;
            }
            // Latch the reference heading to the measured heading while teleop
            // yaw is active so releasing it holds the new heading.
            reference.orientation = state.orientation;
            yawError = 0.0;
            yawEffort = cmd_yaw;
        } else {
            if (manual_yaw_active) {
                pids[3].reset();
                yaw_pid_primed = false;
            }
            // Supply the derivative explicitly so the first sample and manual
            // handoff do not kick from a stale previous error.
            const double yawErrorDot = use_velocity_derivative
                ? -v.angular.z
                : (yaw_pid_primed ? (yawError - prev_yaw_error) / dt : 0.0);
            yawEffort = pids[3].compute_command(yawError, yawErrorDot, dt);
            prev_yaw_error = yawError;
            yaw_pid_primed = true;
        }
        manual_yaw_active = manual_yaw;

        commandForceXY(teleop_x, teleop_y, yawEffort);
        commandForceZ(zEffort);

        // handle active actions
        if (this->active_goal != nullptr) {
            auto feedback = std::make_shared<MoveTo::Feedback>();
            feedback->current = state;
            active_goal->publish_feedback(feedback);

            const bool reached = dist(state, reference) < this->get_parameter("dist_for_reached").as_double() &&
                std::abs(yawError) < this->get_parameter("yaw_for_reached").as_double() &&
                std::hypot(std::hypot(v.linear.x, v.linear.y), v.linear.z) < this->get_parameter("speed_for_reached").as_double() &&
                std::abs(v.angular.z) < this->get_parameter("speed_for_reached").as_double();
            if (!reached) { settled_since = std::numeric_limits<double>::quiet_NaN(); }
            else if (!std::isfinite(settled_since)) { settled_since = currentStamp; }
            else if (currentStamp-settled_since >= this->get_parameter("settle_time").as_double()) {
                auto result = std::make_shared<MoveTo::Result>();
                result->success = true;
                this->active_goal->succeed(result);
                this->active_goal.reset();
                last_reference = last_state;
            }
        }

        prev_timestamp = currentStamp;
    }
    
    void commandForceXY(float x, float y, float yaw) {
        Eigen::VectorXd effort(3);
        effort << x, y, yaw;

        std::vector<double> tamInvValues;
        this->get_parameter("tam_inv", tamInvValues);
        if (tamInvValues.size() != 12) { return; }
        Eigen::Map<Eigen::Matrix<double, 4, 3, Eigen::RowMajor>> tamInverse(tamInvValues.data());

        Eigen::VectorXd allocation(4);
        allocation = tamInverse * effort;        
        
        //thruster1 to thruster4        
        setThrust(0, allocation(0));
        setThrust(1, allocation(1));
        setThrust(2, allocation(2));
        setThrust(3, allocation(3));
    }

    void commandForceZ(float z) {
        double individualZEffort = -z/4;

        //thruster5 to thruster8        
        setThrust(4, individualZEffort);
        setThrust(5, individualZEffort);
        setThrust(6, individualZEffort);
        setThrust(7, individualZEffort);
    }

    // Store and clamp a command without publishing from the input callbacks.
    void setThrust(int idx, float value) {        
        double coefficient = this->get_parameter(fmt::format("thruster_{}_coefficient", idx+1)).as_double();
        const double limit = this->get_parameter("max_thruster_force").as_double();
        const double command = value * coefficient;
        thrust_out[idx] = std::isfinite(command) && std::isfinite(limit) && limit > 0.0 ?
            std::clamp(command, -limit, limit) : 0.0;
    }

    // This is the only publishing path. It runs even while input topics are idle.
    void publishThrusters()
    {
        // Optional expiry affects only teleop. By default, retain the last command
        // until another Twist arrives; a zero Twist explicitly stops thrusters 1-4.
        const double hold = this->get_parameter("xy_command_hold").as_double();
        if (hold > 0.0 && std::chrono::duration<double>(
                std::chrono::steady_clock::now()-last_command).count() > hold) {
            for (int i = 0; i < 4; ++i) { thrust_out[i] = 0.0; }
        }

        const auto outputs = thrust_out;
        for (int i = 0; i < 8; ++i) {
            std_msgs::msg::Float64 msg;
            msg.data = outputs[i];
            thrusterPub[i]->publish(msg);
            RCLCPP_INFO(this->get_logger(), "t%d: %.3f", i+1, outputs[i]);
        }
    }

    double dist(const geometry_msgs::msg::Pose& a, const geometry_msgs::msg::Pose& b)
    {
        const double dx = a.position.x - b.position.x;
        const double dy = a.position.y - b.position.y;
        const double dz = a.position.z - b.position.z;

        return std::hypot(std::hypot(dx, dy), dz);
    }

};

int main(int argc, char* argv[]) 
{
    rclcpp::init(argc, argv);
    rclcpp::spin(std::make_shared<PIDController>());
    rclcpp::shutdown();
    return 0;
}
