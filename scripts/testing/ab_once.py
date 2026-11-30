#!/usr/bin/env python3
"""按 2026-11-29 19:55:32 成功的人工 A→B 流程，自动执行同一操作序列。

忠实复现的人工步骤（原样，不新增条件）：
  1. 启动：ros2 launch move_car_navigation sim_navigation.launch.py gui:=false rviz:=true
  2. 等 AMCL / map_server / controller_server 装载、controller_server active
  3. Collision Monitor 未激活时激活（成功那次的实际情况；已激活则跳过）
  4. 发 /initialpose 一次：frame=map，(0.70, 0.00, yaw 0.00)，w=1.0，RELIABLE depth=1，stamp=仿真当前时间
  5. 等 map->odom 出现（成功那次发布后立即可用）
  6. 发 1 次 NavigateToPose：frame=map，(1.20, 0.60)，z=sin(0.876/2)=0.4240，w=cos(0.876/2)=0.9056
  7. 等结果；核对停车（/cmd_vel_final 为 0、Gazebo 真值 2 次采样不动）

用法：python3 scripts/testing/ab_once.py
"""
import json
import math
import os
import subprocess
import sys
import time

import rclpy
import tf2_ros
from action_msgs.msg import GoalStatusArray
from geometry_msgs.msg import PoseWithCovarianceStamped, Pose, Point, Quaternion, Twist
from nav2_msgs.action import NavigateToPose
from rclpy.action import ActionClient
from rclpy.duration import Duration
from rclpy.node import Node
from rclpy.parameter import Parameter
from rclpy.qos import QoSProfile, ReliabilityPolicy
from rclpy.time import Time

START = (0.70, 0.00, 0.00)
GOAL = (1.20, 0.60, 0.876)
GOAL_TIMEOUT = 90.0
LOG = f"/tmp/move_car_ab_once_{time.strftime('%Y%m%d_%H%M%S')}.log"
ENV = dict(os.environ, ROS_DOMAIN_ID='42',
           GAZEBO_MASTER_URI='http://127.0.0.1:11345',
           DISPLAY=os.environ.get('DISPLAY', ':1'))


def sh(cmd, timeout=15):
    try:
        return subprocess.run(cmd, env=ENV, capture_output=True, text=True,
                              timeout=timeout).stdout.strip()
    except Exception:  # noqa: BLE001
        return ''


def gz_pose():
    out = sh(['gz', 'model', '-m', 'move_car', '-p'], timeout=10).split()
    return tuple(round(float(v), 4) for v in out[:6]) if len(out) >= 6 else None


def main():
    rclpy.init()
    node = Node('move_car_ab_once',
                parameter_overrides=[Parameter('use_sim_time', Parameter.Type.BOOL, True)])
    rel1 = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE)
    state = {'active': 0, 'final': (0.0, 0.0)}
    node.create_subscription(
        GoalStatusArray, '/navigate_to_pose/_action/status',
        lambda m: state.__setitem__(
            'active', sum(1 for s in m.status_list if s.status in (0, 1))), 10)
    node.create_subscription(
        Twist, '/cmd_vel_final',
        lambda m: state.__setitem__(
            'final', (round(m.linear.x, 4), round(m.angular.z, 4))), rel1)
    pub = node.create_publisher(PoseWithCovarianceStamped, '/initialpose', rel1)
    tf = tf2_ros.Buffer()
    listener = tf2_ros.TransformListener(tf, node)   # noqa: F841
    nav = ActionClient(node, NavigateToPose, 'navigate_to_pose')
    res = {'log': LOG}

    def spin(sec):
        end = time.monotonic() + sec
        while time.monotonic() < end:
            rclpy.spin_once(node, timeout_sec=0.05)

    def map_base():
        try:
            tr = tf.lookup_transform('map', 'base_footprint', Time(), Duration(seconds=0.3))
            q = tr.transform.rotation
            yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
            return (tr.transform.translation.x, tr.transform.translation.y, yaw)
        except Exception:  # noqa: BLE001
            return None

    # ---- 1/2. 启动并等待组件与 active ----
    if sh(['pgrep', '-x', 'gzserver']):
        res['abort'] = '检测到已运行的 gzserver：本脚本按成功流程自行启动，请先停止旧环境'
        print(json.dumps(res, ensure_ascii=False))
        return 1
    fh = open(LOG, 'w')  # noqa: SIM115
    proc = subprocess.Popen(
        ['ros2', 'launch', 'move_car_navigation', 'sim_navigation.launch.py',
         'gui:=false', 'rviz:=true'],
        env=ENV, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
    res['launch_pid'] = proc.pid
    t_launch = time.monotonic()
    deadline = t_launch + 90
    while time.monotonic() < deadline:
        if {'amcl', 'map_server', 'controller_server'} <= set(node.get_node_names()):
            break
        spin(0.5)
    else:
        res['abort'] = 'Nav2 组件未在 90 s 内装载'
        print(json.dumps(res, ensure_ascii=False))
        return 1
    res['components_loaded_s'] = round(time.monotonic() - t_launch, 1)

    deadline = time.monotonic() + 90
    cs = ''
    while time.monotonic() < deadline:
        cs = sh(['ros2', 'lifecycle', 'get', '/controller_server'])
        if cs.startswith('active'):
            break
        spin(1.0)
    res['controller_server'] = cs
    if not cs.startswith('active'):
        res['abort'] = 'controller_server 未 active'
        print(json.dumps(res, ensure_ascii=False))
        return 1

    # ---- 3. Collision Monitor（成功那次的复位动作；已激活则跳过）----
    cm = sh(['ros2', 'lifecycle', 'get', '/collision_monitor'])
    res['collision_monitor_before'] = cm
    if not cm.startswith('active'):
        res['collision_monitor_activate'] = sh(
            ['ros2', 'lifecycle', 'set', '/collision_monitor', 'activate'], timeout=20)
        cm = sh(['ros2', 'lifecycle', 'get', '/collision_monitor'])
    res['collision_monitor'] = cm
    if not cm.startswith('active'):
        res['abort'] = 'collision_monitor 无法激活'
        print(json.dumps(res, ensure_ascii=False))
        return 1

    # ---- 4. 初始位姿（一次）----
    spin(2.0)
    m = PoseWithCovarianceStamped()
    m.header.frame_id = 'map'
    m.header.stamp = node.get_clock().now().to_msg()
    m.pose.pose = Pose(position=Point(x=START[0], y=START[1], z=0.0),
                       orientation=Quaternion(x=0.0, y=0.0, z=0.0, w=1.0))
    pub.publish(m)
    spin(1.0)
    res['initial_pose'] = {'frame': 'map', 'x': START[0], 'y': START[1],
                           'yaw': 0.0, 'count': 1}

    # ---- 5. 等 map->odom ----
    t0 = time.monotonic()
    ready = False
    while time.monotonic() - t0 < 12:
        spin(0.2)
        try:
            tf.lookup_transform('map', 'odom', Time(), Duration(seconds=0.2))
            ready = True
            break
        except Exception:  # noqa: BLE001
            pass
    res['map_odom_ready_s'] = round(time.monotonic() - t0, 2) if ready else None
    if not ready:
        res['abort'] = 'map->odom 在 12 s 内未出现'
        print(json.dumps(res, ensure_ascii=False))
        return 1
    p = map_base()
    res['start_pose'] = None if p is None else [round(v, 3) for v in p]
    if state['active']:
        res['abort'] = '已存在活动导航目标'
        print(json.dumps(res, ensure_ascii=False))
        return 1

    # ---- 6/7. 单次目标 + 结果 ----
    if not nav.wait_for_server(timeout_sec=15.0):
        res['abort'] = 'navigate_to_pose 服务不可用'
        print(json.dumps(res, ensure_ascii=False))
        return 1
    g = NavigateToPose.Goal()
    g.pose.header.frame_id = 'map'
    g.pose.header.stamp = node.get_clock().now().to_msg()
    g.pose.pose.position.x, g.pose.pose.position.y = GOAL[0], GOAL[1]
    g.pose.pose.orientation.z = math.sin(GOAL[2] / 2.0)
    g.pose.pose.orientation.w = math.cos(GOAL[2] / 2.0)
    fb = {'rec': 0}
    sent = nav.send_goal_async(
        g, feedback_callback=lambda x: fb.__setitem__(
            'rec', x.feedback.number_of_recoveries))
    t0 = time.monotonic()
    while not sent.done() and time.monotonic() - t0 < 20:
        spin(0.05)
    handle = sent.result()
    res['accepted'] = bool(handle and handle.accepted)
    status = None
    if res['accepted']:
        t_start = time.monotonic()
        rf = handle.get_result_async()
        while not rf.done() and time.monotonic() - t_start < GOAL_TIMEOUT:
            spin(0.05)
        res['elapsed_s'] = round(time.monotonic() - t_start, 2)
        if rf.done():
            status = rf.result().status
        else:
            res['timeout'] = True
            handle.cancel_goal_async()
            spin(4.0)
            status = 'CANCELED_BY_TIMEOUT'
    res['status'] = status
    res['recoveries'] = fb['rec']
    end = map_base()
    res['end_pose'] = None if end is None else [round(v, 3) for v in end]
    if end:
        res['err_xy'] = round(math.hypot(end[0] - GOAL[0], end[1] - GOAL[1]), 3)
        res['err_yaw'] = round(abs(math.atan2(math.sin(end[2] - GOAL[2]),
                                             math.cos(end[2] - GOAL[2]))), 3)

    spin(1.5)
    res['cmd_vel_final'] = list(state['final'])
    p1 = gz_pose()
    spin(1.0)
    p2 = gz_pose()
    res['gz_moved_mm'] = None if not (p1 and p2) else round(
        1000 * math.hypot(p2[0] - p1[0], p2[1] - p1[1]), 1)
    ok = (status == 4 and res.get('err_xy', 9) <= 0.25
          and res.get('err_yaw', 9) <= 0.3
          and res['cmd_vel_final'] == [0.0, 0.0]
          and res.get('gz_moved_mm') is not None and res['gz_moved_mm'] <= 5.0)
    res['result'] = 'PASS' if ok else 'FAIL'
    print(json.dumps(res, ensure_ascii=False))
    fh.flush()
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())

