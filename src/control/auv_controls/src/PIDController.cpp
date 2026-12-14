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
#include "rclcpp/rclcpp.hpp"
#include "geometry_msgs/msg/pose_array.hpp"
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

#define PID_FWD_LIMIT 5.25 * 2 * 9.80665 // in Kg f
#define PID_REV_LIMIT -4.1 * 2 * 9.80665 // in Kg f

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
        this->declare_parameter("max_thruster_force", 10.0);
        // Seconds a /cmd_vel stays in effect for thrusters 1-4; 0 holds it until the next one.
        this->declare_parameter("xy_command_hold", 0.5);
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


        //initializing and declaring callbacks for PID controller in the x, y, z and yaw direction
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
        // Publish all eight thrusters together at a fixed 50 Hz. The CAN vehicle bridge
        // faults unless every channel is fresh (< 0.25 s) and the eight arrive within 50 ms
        // of each other; odometry and /cmd_vel alone each update only half of them.
        publish_timer_ = this->create_wall_timer(std::chrono::milliseconds(20), [this]() {
            const double hold = this->get_parameter("xy_command_hold").as_double();
            if (hold > 0.0 && std::chrono::duration<double>(
                    std::chrono::steady_clock::now()-last_command).count() > hold) {
                for (int i = 0; i < 4; i++) { thrust_out[i] = 0.0; }
            }
            for (int i = 0; i < 8; i++) {
                auto msg = std_msgs::msg::Float64();
                msg.data = thrust_out[i];
                this->thrusterPub[i]->publish(msg);
            }
        });

        watchdog_ = this->create_wall_timer(std::chrono::milliseconds(100), [this]() {
            const auto now = std::chrono::steady_clock::now();
            const bool direct = this->get_parameter("control_mode").as_string() == "direct";
            const double command_timeout = this->get_parameter("command_timeout").as_double();
            const bool stale_state = !direct &&
                std::chrono::duration<double>(now-last_state).count() > this->get_parameter("state_timeout").as_double();
            const bool stale_command = direct && command_timeout > 0.0 &&
                std::chrono::duration<double>(now-last_command).count() > command_timeout;
            const double reference_timeout = this->get_parameter("reference_timeout").as_double();
            const bool stale_reference = !direct && !active_goal && reference_timeout > 0.0 &&
                std::chrono::duration<double>(now-last_reference).count() > reference_timeout;
            if (stale_state || stale_command || stale_reference) {
                commandForce(0, 0, 0, 0);
                resetPids();
                prev_timestamp = std::numeric_limits<double>::quiet_NaN();
                if (active_goal) {
                    auto result = std::make_shared<MoveTo::Result>();
                    result->success = false;
                    if (active_goal->is_canceling()) { active_goal->canceled(result); }
                    else { active_goal->abort(result); }
                    active_goal.reset();
                }
            }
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
    rclcpp::TimerBase::SharedPtr watchdog_, publish_timer_;
    // Latest clamped force per thruster, published together by publish_timer_.
    std::array<double, 8> thrust_out{};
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
        settled_since = std::numeric_limits<double>::quiet_NaN();
    }

    //Twist control, scuffed HAHAHAHA
    void cmdCallback(const geometry_msgs::msg::Twist::ConstSharedPtr msg)
    {    
        last_command = std::chrono::steady_clock::now();
        // if (this->get_parameter("control_mode").as_string() == "direct")
        // {
        // commandForce(msg->linear.x, msg->linear.y, msg->linear.z, msg->angular.z);
        commandForceXY(msg->linear.x, msg->linear.y, msg->angular.z);
            // return; 
        // }        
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
            commandForce(0, 0, 0, 0);
            resetPids();
            return;
        }
        last_state = std::chrono::steady_clock::now();
        // if (this->get_parameter("control_mode").as_string() == "direct")
            // return;

        double currentStamp = msg->header.stamp.sec + msg->header.stamp.nanosec/(1e9);
        //big jump in time, let the next time loop
        if (!has_reference) { reference = msg->pose.pose; has_reference = true; }
        const double reference_timeout = this->get_parameter("reference_timeout").as_double();
        if (reference_timeout > 0.0 && !active_goal &&
            std::chrono::duration<double>(last_state-last_reference).count() > reference_timeout) {
            commandForce(0, 0, 0, 0);
            resetPids();
            prev_timestamp = currentStamp;
            return;
        }
        if (!std::isfinite(prev_timestamp) || currentStamp <= prev_timestamp || currentStamp - prev_timestamp > 0.5) {
            prev_timestamp = currentStamp;
            commandForce(0, 0, 0, 0);
            resetPids();
            return;
        }
        //compute xy-yaw pid effort
        geometry_msgs::msg::Pose state = msg->pose.pose;
        if (active_goal && active_goal->is_canceling()) {
            reference = state;
            last_reference = last_state;
            auto result = std::make_shared<MoveTo::Result>();
            result->success = false;
            active_goal->canceled(result);
            active_goal.reset();
            resetPids();
            commandForce(0, 0, 0, 0);
            prev_timestamp = currentStamp;
            return;
        }

        double stateYaw = tf2::getYaw(state.orientation);
        double refYaw = tf2::getYaw(reference.orientation);

        double dx = reference.position.x - state.position.x;
        double dy = reference.position.y - state.position.y;
        double dz = reference.position.z - state.position.z;    

        //error in the AUV reference
        const double c = std::cos(stateYaw);
        const double s = std::sin(stateYaw);
        const double errorForward =  c * dx + s * dy;
        const double errorLeft    = -s * dx + c * dy;
        
        const double yawError = std::atan2(
            std::sin(refYaw - stateYaw),
            std::cos(refYaw - stateYaw));

        const double dt = currentStamp-prev_timestamp;
        double forwardEffort, leftEffort, zEffort, yawEffort;
        if (this->get_parameter("use_velocity_derivative").as_bool()) {
            const auto& q = state.orientation;
            const tf2::Vector3 world_velocity = tf2::quatRotate(
                tf2::Quaternion(q.x, q.y, q.z, q.w), tf2::Vector3(v.linear.x, v.linear.y, v.linear.z));
            forwardEffort = pids[0].compute_command(errorForward, -v.linear.x, dt);
            leftEffort = pids[1].compute_command(errorLeft, -v.linear.y, dt);
            zEffort = pids[2].compute_command(dz, -world_velocity.z(), dt);
            yawEffort = pids[3].compute_command(yawError, -v.angular.z, dt);
        } else {
            forwardEffort = pids[0].compute_command(errorForward, dt);
            leftEffort = pids[1].compute_command(errorLeft, dt);
            zEffort = pids[2].compute_command(dz, dt);
            yawEffort = pids[3].compute_command(yawError, dt);
        }
        zEffort += this->get_parameter("heave_feedforward").as_double();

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
    
    void commandForce(float x, float y, float z, float yaw) {
        Eigen::VectorXd effort(3);
        effort << x, y, yaw;
        
        double individualZEffort = -z/4;

        std::vector<double> tamInvValues;
        this->get_parameter("tam_inv", tamInvValues);
        if (tamInvValues.size() != 12) { return; }
        Eigen::Map<Eigen::Matrix<double, 4, 3, Eigen::RowMajor>> tamInverse(tamInvValues.data());

        Eigen::VectorXd allocation(4);
        allocation = tamInverse * effort;        
        
        //thruster1 to thruster4
        publishThrust(0, allocation(0));
        publishThrust(1, allocation(1));
        publishThrust(2, allocation(2));
        publishThrust(3, allocation(3));
        
        //thruster5 to thruster8
        publishThrust(4, individualZEffort);
        publishThrust(5, individualZEffort);
        publishThrust(6, individualZEffort);
        publishThrust(7, individualZEffort);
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
        publishThrust(0, allocation(0));
        publishThrust(1, allocation(1));
        publishThrust(2, allocation(2));
        publishThrust(3, allocation(3));
    }

    void commandForceZ(float z) {
        double individualZEffort = -z/4;

        //thruster5 to thruster8        
        publishThrust(4, individualZEffort);
        publishThrust(5, individualZEffort);
        publishThrust(6, individualZEffort);
        publishThrust(7, individualZEffort);
    }

    // Stores the command; publish_timer_ sends all eight together.
    void publishThrust(int idx, float value) {        
        double coefficient = this->get_parameter(fmt::format("thruster_{}_coefficient", idx+1)).as_double();
        const double limit = this->get_parameter("max_thruster_force").as_double();
        const double command = value * coefficient;
        thrust_out[idx] = std::isfinite(command) && std::isfinite(limit) && limit > 0.0 ?
            std::clamp(command, -limit, limit) : 0.0;

        RCLCPP_INFO(this->get_logger(), "t%d: %.3f", idx, command);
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
