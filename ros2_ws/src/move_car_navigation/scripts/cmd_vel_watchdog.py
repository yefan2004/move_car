#!/usr/bin/env python3
"""Final safety gate for the Gazebo cmd_vel path.

The node owns /cmd_vel_final.  It forwards /cmd_vel_safe only while:
  * bt_navigator is explicitly active,
  * the scan timestamp and map->odom/map->base_footprint TF are fresh,
  * the input command is fresh.

This node is self-contained: it does not initialise AMCL or drive lifecycle
transitions.
"""

import time

import rclpy
from geometry_msgs.msg import Twist
from lifecycle_msgs.msg import TransitionEvent
from lifecycle_msgs.srv import GetState
from rclpy.clock import Clock, ClockType
from rclpy.duration import Duration
from rclpy.node import Node
from rclpy.parameter import Parameter
from rclpy.qos import (
    DurabilityPolicy,
    HistoryPolicy,
    QoSProfile,
    ReliabilityPolicy,
    qos_profile_sensor_data,
)
from rclpy.time import Time
from sensor_msgs.msg import LaserScan
from tf2_ros import Buffer, TransformListener

CMD_IN = "/cmd_vel_safe"
CMD_OUT = "/cmd_vel_final"
BT_STATE = "/bt_navigator/get_state"
BT_TRANSITION = "/bt_navigator/transition_event"
BT_ACTIVE = 3


def reliable_qos(depth=1):
    return QoSProfile(
        depth=depth,
        history=HistoryPolicy.KEEP_LAST,
        reliability=ReliabilityPolicy.RELIABLE,
        durability=DurabilityPolicy.VOLATILE,
    )


class CmdVelWatchdog(Node):
    def __init__(self):
        super().__init__(
            "cmd_vel_watchdog",
            parameter_overrides=[Parameter("use_sim_time", Parameter.Type.BOOL, True)],
        )
        self.declare_parameter("scan_timeout", 0.50)
        self.declare_parameter("tf_timeout", 2.0)
        self.declare_parameter("tf_future_tolerance", 1.1)
        self.declare_parameter("cmd_timeout", 0.50)
        self.declare_parameter("state_timeout", 0.75)
        self.declare_parameter("state_poll_period", 0.50)
        self.declare_parameter("clock_pause_timeout", 0.30)
        self.declare_parameter("publish_rate", 10.0)

        self.scan_timeout = float(self.get_parameter("scan_timeout").value)
        self.tf_timeout = float(self.get_parameter("tf_timeout").value)
        self.tf_future_tolerance = float(
            self.get_parameter("tf_future_tolerance").value
        )
        self.cmd_timeout = float(self.get_parameter("cmd_timeout").value)
        self.state_timeout = float(self.get_parameter("state_timeout").value)
        state_poll = max(0.1, float(self.get_parameter("state_poll_period").value))
        self.clock_pause_timeout = float(
            self.get_parameter("clock_pause_timeout").value
        )
        rate = max(1.0, float(self.get_parameter("publish_rate").value))

        self.bt_active = False
        self.state_future = None
        self.state_seq = 0
        self.pending_seq = -1
        self.state_deadline = 0.0

        self.last_cmd = Twist()
        self.last_cmd_time = 0.0
        self.cmd_required_after = 0.0
        self.health_ok = False
        self.last_scan_stamp_ns = 0
        self.resume_after_ns = 0

        self.clock_started = False
        self.last_sim_ns = 0
        self.last_sim_progress_wall = time.monotonic()
        self.sim_paused = False

        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, self)

        self.cmd_pub = self.create_publisher(Twist, CMD_OUT, reliable_qos(1))
        self.create_subscription(Twist, CMD_IN, self.on_cmd, reliable_qos(10))
        self.create_subscription(
            LaserScan, "/scan", self.on_scan, qos_profile_sensor_data
        )
        self.state_client = self.create_client(GetState, BT_STATE)
        self.create_subscription(
            TransitionEvent, BT_TRANSITION, self.on_bt_transition, reliable_qos(10)
        )

        self.wall_clock = Clock(clock_type=ClockType.SYSTEM_TIME)
        self.state_timer = self.create_timer(
            state_poll, self.poll_bt_state, clock=self.wall_clock
        )
        self.gate_timer = self.create_timer(
            1.0 / rate, self.gate_tick, clock=self.wall_clock
        )
        self.get_logger().info(
            f"Final gate: {CMD_IN} -> {CMD_OUT}; watching {BT_STATE}"
        )

    def clear_command(self):
        self.last_cmd = Twist()
        self.last_cmd_time = 0.0

    def publish_zero(self):
        self.cmd_pub.publish(Twist())

    def set_bt_active(self, active):
        if active:
            if not self.bt_active:
                self.clear_command()
            self.bt_active = True
        else:
            self.bt_active = False
            self.clear_command()
            self.publish_zero()

    def on_cmd(self, msg):
        if not self.bt_active or self.sim_paused:
            self.clear_command()
            return
        self.last_cmd = msg
        self.last_cmd_time = time.monotonic()

    def on_scan(self, msg):
        try:
            self.last_scan_stamp_ns = Time.from_msg(msg.header.stamp).nanoseconds
        except Exception:
            self.last_scan_stamp_ns = 0

    def on_bt_transition(self, msg):
        # Invalidate any older in-flight query; a late response must not
        # override a newer transition.
        self.state_seq += 1
        self.set_bt_active(msg.goal_state.id == BT_ACTIVE)

    def on_state_response(self, seq, future):
        if seq != self.state_seq:
            if self.state_future is future:
                self.state_future = None
                self.pending_seq = -1
            return
        self.state_future = None
        self.pending_seq = -1
        active = False
        try:
            response = future.result()
            active = response.current_state.id == BT_ACTIVE
        except Exception:
            active = False
        self.set_bt_active(active)

    def poll_bt_state(self):
        now = time.monotonic()
        if self.state_future is not None:
            if now > self.state_deadline:
                # A query timeout is a gate failure regardless of any older
                # transition.  Close, cancel/clear the one outstanding query,
                # and retry on a later timer tick.
                self.state_seq += 1
                self.set_bt_active(False)
                future = self.state_future
                self.state_future = None
                self.pending_seq = -1
                try:
                    future.cancel()
                except Exception:
                    pass
            return
        if not self.state_client.service_is_ready():
            self.set_bt_active(False)
            return
        self.state_seq += 1
        seq = self.state_seq
        try:
            future = self.state_client.call_async(GetState.Request())
        except Exception:
            self.set_bt_active(False)
            return
        self.state_future = future
        self.pending_seq = seq
        self.state_deadline = now + self.state_timeout
        future.add_done_callback(lambda f: self.on_state_response(seq, f))

    def now_ns(self):
        return int(self.get_clock().now().nanoseconds)

    def cmd_fresh(self):
        return (
            self.last_cmd_time > self.cmd_required_after
            and (time.monotonic() - self.last_cmd_time) <= self.cmd_timeout
        )

    def scan_fresh(self):
        if self.sim_paused:
            return False
        stamp_ns = self.last_scan_stamp_ns
        now_ns = self.now_ns()
        if stamp_ns <= 0 or now_ns <= 0:
            return False
        if stamp_ns < self.resume_after_ns:
            return False
        age = (now_ns - stamp_ns) / 1e9
        return -0.1 <= age <= self.scan_timeout

    def tf_fresh(self, target, source):
        if self.sim_paused:
            return False
        try:
            transform = self.tf_buffer.lookup_transform(
                target, source, Time(), Duration(seconds=0.10)
            )
        except Exception:
            return False
        stamp_ns = Time.from_msg(transform.header.stamp).nanoseconds
        if stamp_ns <= 0 or stamp_ns < self.resume_after_ns:
            return False
        age = (self.now_ns() - stamp_ns) / 1e9
        return -self.tf_future_tolerance <= age <= self.tf_timeout

    def check_clock(self):
        sim_ns = self.now_ns()
        wall_now = time.monotonic()
        if sim_ns <= 0:
            return
        if not self.clock_started:
            self.clock_started = True
            self.last_sim_ns = sim_ns
            self.last_sim_progress_wall = wall_now
            return
        if sim_ns > self.last_sim_ns:
            if self.sim_paused:
                self.sim_paused = False
                self.resume_after_ns = sim_ns
                self.last_scan_stamp_ns = 0
                self.clear_command()
                self.get_logger().info(
                    "Simulation clock resumed; waiting for new scan/TF/command"
                )
            self.last_sim_ns = sim_ns
            self.last_sim_progress_wall = wall_now
        elif sim_ns == self.last_sim_ns:
            if (
                not self.sim_paused
                and (wall_now - self.last_sim_progress_wall)
                > self.clock_pause_timeout
            ):
                self.sim_paused = True
                self.resume_after_ns = 0
                self.clear_command()
                self.publish_zero()
                self.get_logger().warn(
                    "Simulation clock paused; final gate closed"
                )
        else:
            # Clock reset or moved backwards: treat as a pause until new data.
            self.sim_paused = True
            self.resume_after_ns = 0
            self.clear_command()
            self.publish_zero()
            self.last_sim_ns = sim_ns
            self.last_sim_progress_wall = wall_now

    def gate_tick(self):
        self.check_clock()
        healthy = (
            self.bt_active
            and not self.sim_paused
            and self.scan_fresh()
            and self.tf_fresh("map", "odom")
            and self.tf_fresh("map", "base_footprint")
        )
        now = time.monotonic()
        if not healthy:
            self.health_ok = False
            self.cmd_required_after = now
            self.clear_command()
            self.publish_zero()
            return
        if not self.health_ok:
            # Healthy again: require a command received after recovery.
            self.health_ok = True
            self.cmd_required_after = now
            self.clear_command()
            self.publish_zero()
            return
        if self.cmd_fresh():
            self.resume_after_ns = 0
            self.cmd_pub.publish(self.last_cmd)
        else:
            self.clear_command()
            self.publish_zero()


def main():
    rclpy.init()
    node = CmdVelWatchdog()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            node.cmd_pub.publish(Twist())
        except Exception:
            pass
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()

