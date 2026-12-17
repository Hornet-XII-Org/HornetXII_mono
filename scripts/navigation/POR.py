import rclpy
from rclpy.signals import SignalHandlerOptions
import math
import time
from nav_msgs.msg import Odometry
from geometry_msgs.msg import Pose, Twist


"""
0: dive down
1: swim forward 2s
2: 180
3: swim back 2s
4: surface
"""
stage = 0
swimForwardDuration = 2 #s
delayBetweenStages = 1 #s
depth = -0.5
swimSpeedLinear = 30.0
swimSpeedAngular = 20.0
# End the open-loop turn this far short of 180 deg; the yaw PID finishes it
turnAngle = math.pi - math.radians(10)
# Give up on the open-loop turn after this long and surface instead
turnTimeout = 8 #s  (expected turn ~2-3 s at full yaw thrust)
# Extra pause after the turn so the yaw PID can settle on 180 before swimming back
turnSettleExtra = 1 #s


# Determined on script start
forwardHeading = None
# Heading for the swim back: forwardHeading + 180 deg; set when the turn stops
backHeading = None
# Heading held while surfacing; set when stage 4 starts
surfaceHeading = None
# Rotation accumulated during the 180, robust to drift and heading wrap-around
turnedAngle = 0.0
lastTurnYaw = None
timer = time.perf_counter()
localization = None


def wrapAngle(angle):
    return math.atan2(math.sin(angle), math.cos(angle))


def makeReference(z, yaw):
    # The controller closes yaw on /reference, so it must carry the heading to
    # hold; an identity quaternion would steer the vehicle to yaw 0.
    pose = Pose()
    pose.position.z = z
    pose.orientation.z = math.sin(yaw / 2.0)
    pose.orientation.w = math.cos(yaw / 2.0)
    return pose


def main():
    global stage, timer, forwardHeading, backHeading, surfaceHeading, turnedAngle, lastTurnYaw
    # Handle Ctrl+C ourselves so the context is still valid for the stop command.
    rclpy.init(signal_handler_options=SignalHandlerOptions.NO)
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
                zPublisher.publish(makeReference(depth, forwardHeading))

                if (abs(localization.pose.pose.position.z - depth) < 0.1):
                    print("swimming forward")                    
                    twistPublisher.publish(Twist())
                    time.sleep(delayBetweenStages)
                    stage += 1
                    timer = time.perf_counter()

            #swim forward
            elif (stage == 1):                  
                twist = Twist()
                twist.linear.x = swimSpeedLinear

                twistPublisher.publish(twist)  
                
                if (time.perf_counter() - timer > swimForwardDuration):
                    print("doing 180")
                    twistPublisher.publish(Twist())
                    time.sleep(delayBetweenStages)
                    stage += 1
                    timer = time.perf_counter()
                    turnedAngle = 0.0
                    lastTurnYaw = None

            #180
            elif (stage == 2):
                twist = Twist()
                twist.angular.z = swimSpeedAngular

                twistPublisher.publish(twist)
                # Measure how far we have actually turned since the stage began,
                # rather than comparing against an absolute heading: drift before
                # the turn would otherwise make it end immediately.
                if (lastTurnYaw is not None):
                    turnedAngle += wrapAngle(yawHeading - lastTurnYaw)
                lastTurnYaw = yawHeading
                if (abs(turnedAngle) >= turnAngle):
                    print("swimming back")       
                    # Zero angular.z ends the open-loop turn; the yaw PID then
                    # closes the last few degrees to exactly 180 from the start
                    # heading, in the direction we turned.
                    twistPublisher.publish(Twist())
                    backHeading = wrapAngle(forwardHeading + math.copysign(math.pi, turnedAngle))
                    zPublisher.publish(makeReference(depth, backHeading))
                    time.sleep(delayBetweenStages + turnSettleExtra)
                    stage += 1
                    timer = time.perf_counter() 
                elif (time.perf_counter() - timer > turnTimeout):
                    print(f"turn timed out after {turnTimeout:.0f}s at "
                          f"{math.degrees(turnedAngle):.0f} deg; surfacing")
                    twistPublisher.publish(Twist())
                    time.sleep(delayBetweenStages)
                    stage = 4
                    surfaceHeading = None


            # swim back
            elif (stage == 3):
                # Re-send every loop: if this /reference reached the controller
                # before the zero /cmd_vel, the turn override would have
                # replaced its heading.
                zPublisher.publish(makeReference(depth, backHeading))
                twist = Twist()
                twist.linear.x = swimSpeedLinear

                twistPublisher.publish(twist)  
                if (time.perf_counter() - timer > swimForwardDuration):
                    print("surfacing")
                    twistPublisher.publish(Twist())
                    time.sleep(delayBetweenStages)
                    stage += 1
                    timer = time.perf_counter()
                    surfaceHeading = None

            # surface
            elif (stage == 4):
                if (surfaceHeading is None):
                    surfaceHeading = yawHeading
                zPublisher.publish(makeReference(0.0, surfaceHeading))

                if (abs(localization.pose.pose.position.z - 0.0) < 0.1):
                    print("POR script completed")
                    break

    except KeyboardInterrupt:
        print("POR script interrupted")
    finally:
        # The controller holds the last /cmd_vel indefinitely, so always leave
        # it with a zero command; otherwise an abort mid-swim keeps thrusting.
        twistPublisher.publish(Twist())
        time.sleep(0.2)
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()

if __name__ == "__main__":
    main()