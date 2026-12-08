import rclpy
import math
import time
from nav_msgs.msg import Odometry
from geometry_msgs.msg import Pose, Twist

'''
- run badLocalization, which publishes only z and yaw with 
ros2 run hornet_localization bad_localization

- run controller with ros2 run auv_controls PIDController

- run the python script python3 scripts/navigation/POR.py
'''


"""
0: dive down
1: swim forward 2s
2: 180
3: swim back 2s
4: surface
"""
stage = 0
swimForwardDuration = 4 #s
delayBetweenStages = 1 #s
depth = -0.5
swimSpeed = 3.0


# Determined on script start
forwardHeading = None
timer = time.perf_counter()
localization = None

def main():   
    global stage, timer, forwardHeading
    rclpy.init()
    node = rclpy.create_node("POR_script")

    def onLocalizationReceive(msg):
        global localization
        localization = msg

    subscription = node.create_subscription(
        Odometry,
        '/localization/odometry',
        onLocalizationReceive,
        10
    )

    zPublisher = node.create_publisher(Pose, '/reference', 10)
    twistPublisher = node.create_publisher(Twist, '/cmd_vel', 10)

    print("starting dive")

    try:
        while rclpy.ok():            
            rclpy.spin_once(node, timeout_sec=0.1)
            if (localization == None):
                continue

            q = localization.pose.pose.orientation
            siny_cosp = 2.0 * (q.w * q.z + q.x * q.y)
            cosy_cosp = 1.0 - 2.0 * (q.y * q.y + q.z * q.z)
            yawHeading = math.atan2(siny_cosp, cosy_cosp)
            if (forwardHeading == None):
                forwardHeading = yawHeading

            # Dive down
            if (stage == 0):
                pose = Pose()                            
                pose.position.z = depth

                zPublisher.publish(pose)

                if (abs(localization.pose.pose.position.z - depth) < 0.1):
                    print("swimming forward")                    
                    twistPublisher.publish(Twist())
                    time.sleep(delayBetweenStages)
                    stage += 1
                    timer = time.perf_counter()

            #swim forward
            elif (stage == 1):                  
                twist = Twist()
                twist.linear.x = swimSpeed

                twistPublisher.publish(twist)  
                if (time.perf_counter() - timer > swimForwardDuration):
                    print("doing 180")
                    twistPublisher.publish(Twist())
                    time.sleep(delayBetweenStages)
                    stage += 1
                    timer = time.perf_counter() 

            #180
            elif (stage == 2):
                twist = Twist()
                twist.angular.z = swimSpeed

                twistPublisher.publish(twist)
                reverseHeading = math.atan2(math.sin(forwardHeading + math.pi), math.cos(forwardHeading + math.pi))
                headingError = math.atan2(math.sin(reverseHeading - yawHeading), math.cos(reverseHeading - yawHeading))
                if (abs(headingError) < 0.1):
                    print("swimming back")       
                    twistPublisher.publish(Twist())
                    time.sleep(delayBetweenStages)                                        
                    stage += 1
                    timer = time.perf_counter() 


            # swim back
            elif (stage == 3):
                twist = Twist()
                twist.linear.x = swimSpeed

                twistPublisher.publish(twist)  
                if (time.perf_counter() - timer > swimForwardDuration):
                    print("surfacing")      
                    twistPublisher.publish(Twist())
                    time.sleep(delayBetweenStages)
                    stage += 1
                    timer = time.perf_counter()

            # surface
            elif (stage == 4):
                pose = Pose()                            
                pose.position.z = 0.0

                zPublisher.publish(pose)

                if (abs(localization.pose.pose.position.z - 0.0) < 0.1):
                    print("POR script completed")
                    break
                
                                

    except:
        node.destroy_node()
        rclpy.shutdown()

if __name__ == "__main__":
    main()