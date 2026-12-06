#include <memory>
#include <control_toolbox/pid.hpp>
#include <Eigen/Dense>
#include <cmath>
#include <fmt/core.h>
#include <vector>
#include <array>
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

#define PID_FWD_LIMIT 5.25 * 2
#define PID_REV_LIMIT -4.1 * 2

class PIDController : public rclcpp::Node 
{
public:
    using MoveTo = custom_msgs::action::MoveTo;
    using GoalHandleMoveTo = rclcpp_action::ServerGoalHandle<MoveTo>;
    
    PIDController() : Node("PIDController")
    {     
        this->param_subscriber = std::make_shared<rclcpp::ParameterEventHandler>(this);

        this->declare_parameter("control_mode", "reference");        
        this->declare_parameter("tam_inv", this->defaultTamInverse);
        this->declare_parameter("max_thruster_force", 10.0);
        this->dist_for_reached = this->declare_parameter("dist_for_reached", this->dist_for_reached);
        for (int i = 0;i < 8; i++) {
            this->declare_parameter(fmt::format("thruster_{}_coefficient", i+1), 1.0);
        }                        


        //initializing and declaring callbacks for PID controller in the x, y, z and yaw direction
        this->strategy.type = control_toolbox::AntiWindupStrategy::CONDITIONAL_INTEGRATION;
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
        stateSubscriber = this->create_subscription<nav_msgs::msg::Odometry>(STATE_TOPIC, 10, 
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

        
        //for ROS action, currently untested and not sure if it works LOL
        auto handle_goal = [this](const rclcpp_action::GoalUUID & uuid, std::shared_ptr<const MoveTo::Goal> goal)
        {
            RCLCPP_INFO(this->get_logger(), "received target %.3f, %.3f, %.3f", 
                goal->target.position.x, goal->target.position.y, goal->target.position.z);
            (void)uuid;
            return rclcpp_action::GoalResponse::ACCEPT_AND_EXECUTE;
        };

        auto handle_cancel = [this](const std::shared_ptr<GoalHandleMoveTo> goal_handle)
        {
            RCLCPP_INFO(this->get_logger(), "Received request to cancel goal");
            (void)goal_handle;
            this->active_goal.reset();
            return rclcpp_action::CancelResponse::ACCEPT;
        };

        auto handle_accepted = [this](const std::shared_ptr<GoalHandleMoveTo> goal_handle)
        {            
            this->active_goal = goal_handle;
            const auto goal = goal_handle->get_goal();
            this->reference = goal->target;
            RCLCPP_INFO(this->get_logger(), "all good");
        };

        this->action_server_ = rclcpp_action::create_server<MoveTo>(
            this,
            "moveTo",
            handle_goal,
            handle_cancel,
            handle_accepted);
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
    control_toolbox::AntiWindupStrategy strategy;
    std::array<control_toolbox::Pid, 4> pids = {
        control_toolbox::Pid(0.0, 0.0, 0.0, 10.0, -10.0, this->strategy),
        control_toolbox::Pid(0.0, 0.0, 0.0, 10.0, -10.0, this->strategy),
        control_toolbox::Pid(0.0, 0.0, 0.0, 10.0, -10.0, this->strategy),
        control_toolbox::Pid(0.0, 0.0, 0.0, 10.0, -10.0, this->strategy),
    };
    double prev_timestamp;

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
    { this->reference = *msg; }

    //Twist control, scuffed HAHAHAHA
    void cmdCallback(const geometry_msgs::msg::Twist::ConstSharedPtr msg)
    {    
        if (this->get_parameter("control_mode").as_string() == "direct")
        {
            commandForce(msg->linear.x * 5, msg->linear.y * 5, msg->linear.z * 10, msg->angular.z * 0.2);
            return; 
        }
        //reference mode control TODO     
    }

    /*
    For reference control commanding
    */
    void stateCallback(const nav_msgs::msg::Odometry::ConstSharedPtr msg)
    {        
        if (this->get_parameter("control_mode").as_string() == "direct")
            return;

        double currentStamp = msg->header.stamp.sec + msg->header.stamp.nanosec/(1e9);
        //big jump in time, let the next time loop
        if (currentStamp - prev_timestamp > 0.1) {
            RCLCPP_WARN(this->get_logger(), "time jump of %.5fs!!", currentStamp - prev_timestamp);  
            prev_timestamp = currentStamp;
            return;
        }
        //compute xy-yaw pid effort
        geometry_msgs::msg::Pose state = msg->pose.pose;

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

        RCLCPP_INFO(this->get_logger(), "fwd: %f, lft: %f, dz: %f, dYaw: %f",
            errorForward, errorLeft, dz, yawError);        
        double forwardEffort = pids[0].compute_command(errorForward, currentStamp - prev_timestamp);
        double leftEffort    = pids[1].compute_command(errorLeft,    currentStamp - prev_timestamp);
        double zEffort       = pids[2].compute_command(dz,           currentStamp - prev_timestamp);
        double yawEffort     = pids[3].compute_command(yawError,     currentStamp - prev_timestamp);

        commandForce(forwardEffort, leftEffort, zEffort, yawEffort);

        // handle active actions
        if (this->active_goal != nullptr) {
            if (this->active_goal->is_canceling()) {
                this->reference = state;
                this->active_goal.reset();
            }

            auto feedback = std::make_shared<MoveTo::Feedback>();
            feedback->current = state;
            active_goal->publish_feedback(feedback);

            if (dist(state, this->reference) < this->get_parameter("dist_for_reached").as_double()) {
                auto result = std::make_shared<MoveTo::Result>();
                result->success = true;
                this->active_goal->succeed(result);
                this->active_goal.reset();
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

    void publishThrust(int idx, float value) {        
        auto msg = std_msgs::msg::Float64();
        double coefficient = this->get_parameter(fmt::format("thruster_{}_coefficient", idx+1)).as_double();
        msg.data = value * coefficient;        
        this->thrusterPub[idx]->publish(msg);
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