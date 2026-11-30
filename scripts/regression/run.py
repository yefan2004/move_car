#!/usr/bin/env python3
"""MOVE_CAR 导航回归测试工具（Tkinter GUI + ROS 2 Humble）。

用法（先加载 ROS 环境）：
    source /opt/ros/humble/setup.bash
    source ros2_ws/install/setup.bash
    export ROS_DOMAIN_ID=42
    export GAZEBO_MASTER_URI=http://127.0.0.1:11345
    python3 scripts/regression/run.py
    python3 scripts/regression/run.py --check-interfaces   # 仅接口自检，不运动

接口核对（2026-11-28 实测）：
- nav2_msgs/action/NavigateToPose 的 Result 就是 std_msgs/Empty，没有 error_code /
  navigation_time / number_of_recoveries；恢复次数只能取 feedback.number_of_recoveries。
- 本仿真没有 /gazebo/model_states（未加载 gazebo_ros_state），真值改用
  `gz model -m <model> -p` 读取。
- 本仿真没有 /set_entity_state，重置位置改用 `gz model -m <model> -x -y -z -R -P -Y`。
"""

import argparse
import csv
import math
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime

try:
    import yaml
except ImportError:  # pragma: no cover
    print('缺少 PyYAML（sudo apt install python3-yaml）')
    sys.exit(2)

CHAIN = ('/cmd_vel', '/cmd_vel_safe', '/cmd_vel_final')
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(HERE, 'tests.yaml')


def yaw_to_quat(yaw):
    return math.sin(yaw / 2.0), math.cos(yaw / 2.0)


def yaw_from_quat(q):
    return math.atan2(2.0 * (q.w * q.z + q.x * q.y),
                      1.0 - 2.0 * (q.y * q.y + q.z * q.z))


def norm_angle(a):
    return math.atan2(math.sin(a), math.cos(a))


def load_config(path):
    with open(path, 'r', encoding='utf-8') as fh:
        cfg = yaml.safe_load(fh)
    if not isinstance(cfg, dict) or 'tests' not in cfg:
        raise ValueError('tests.yaml 缺少 tests 列表')
    return cfg


def collect_cases(cfg):
    """展开所有 enabled 套件中的用例，返回 [(suite_name, type, case), ...]。"""
    out = []
    for suite in cfg.get('tests') or []:
        if not suite.get('enabled', True):
            continue
        stype = suite.get('type', 'navigation')
        for case in suite.get('cases') or []:
            out.append((suite.get('name', stype), stype, case))
    return out


# 用例执行器注册表：新增测试类型时，写一个 runner 并用装饰器注册即可。
CASE_RUNNERS = {}


def register_case_runner(type_name):
    def deco(fn):
        CASE_RUNNERS[type_name] = fn
        return fn
    return deco


class RosBridge:
    """封装 ROS 订阅、动作客户端与 Gazebo 真值/摆位。"""

    def __init__(self, cfg, log):
        import rclpy
        from rclpy.node import Node
        from rclpy.executors import SingleThreadedExecutor
        from rclpy.qos import QoSProfile, ReliabilityPolicy
        from rclpy.action import ActionClient
        from geometry_msgs.msg import Twist, PoseWithCovarianceStamped
        from nav_msgs.msg import OccupancyGrid, Odometry
        from nav2_msgs.action import NavigateToPose, ComputePathToPose
        from action_msgs.msg import GoalStatusArray
        import tf2_ros

        self._rclpy = rclpy
        self._log = log
        self.cfg = cfg
        rt = cfg.get('runtime', {})
        self.robot = rt.get('robot_model', 'move_car')
        self.master = rt.get('gazebo_master_uri', 'http://127.0.0.1:11345')
        self.map_frame = rt.get('map_frame', 'map')
        self.base_frame = rt.get('base_frame', 'base_footprint')
        self.sample_period = float(rt.get('sample_period', 0.05))

        self.lock = threading.Lock()
        self.amcl = None
        self.odom = None
        self.grid = None
        self.goal_active = False
        self.samples = []
        self.recording = False
        self.recoveries = 0
        self._last = {t: (0.0, 0.0) for t in CHAIN}
        self._active_handle = None
        self._stopping = False

        rclpy.init()
        self.node = Node('move_car_regression_tool')
        qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE)
        self.node.create_subscription(
            PoseWithCovarianceStamped, '/amcl_pose', self._on_amcl, 10)
        self.node.create_subscription(Odometry, '/odom', self._on_odom, 50)
        self.node.create_subscription(OccupancyGrid, '/global_costmap/costmap',
                                      self._on_grid, qos)
        for topic in CHAIN:
            self.node.create_subscription(
                Twist, topic, lambda m, t=topic: self._on_cmd(t, m), 50)
        self.node.create_subscription(GoalStatusArray,
                                      '/navigate_to_pose/_action/status',
                                      self._on_status, 10)
        self.tf_buffer = tf2_ros.Buffer()
        self.tf_listener = tf2_ros.TransformListener(self.tf_buffer, self.node)
        self.nav_cli = ActionClient(self.node, NavigateToPose,
                                    'navigate_to_pose')
        self.plan_cli = ActionClient(self.node, ComputePathToPose,
                                     'compute_path_to_pose')
        self.pose_pub = self.node.create_publisher(
            PoseWithCovarianceStamped, '/initialpose', qos)
        self.node.create_timer(self.sample_period, self._sample)
        self.executor = SingleThreadedExecutor()
        self.executor.add_node(self.node)
        self._spin_thread = threading.Thread(target=self.executor.spin,
                                             daemon=True)
        self._spin_thread.start()

    # ---------- 订阅回调 ----------
    def _on_amcl(self, msg):
        p = msg.pose.pose.position
        with self.lock:
            self.amcl = (p.x, p.y)

    def _on_odom(self, msg):
        p = msg.pose.pose.position
        with self.lock:
            self.odom = (p.x, p.y)

    def _on_grid(self, msg):
        with self.lock:
            self.grid = msg

    def _on_cmd(self, topic, msg):
        with self.lock:
            self._last[topic] = (msg.linear.x, msg.angular.z)

    def _on_status(self, msg):
        active = any(s.status in (0, 1) for s in msg.status_list)
        with self.lock:
            self.goal_active = active

    def _sample(self):
        if not self.recording:
            return
        with self.lock:
            row = [time.monotonic()]
            for t in CHAIN:
                v, w = self._last[t]
                row.extend([v, w])
            self.samples.append(row)

    # ---------- 查询与工具 ----------
    def start_recording(self):
        with self.lock:
            self.samples = []
            self.recoveries = 0
            self.recording = True

    def stop_recording(self):
        with self.lock:
            self.recording = False
            return list(self.samples)

    def map_pose(self):
        from rclpy.duration import Duration
        from rclpy.time import Time
        try:
            tr = self.tf_buffer.lookup_transform(
                self.map_frame, self.base_frame, Time(),
                Duration(seconds=0.5))
        except Exception:
            return None
        t = tr.transform.translation
        return (t.x, t.y, yaw_from_quat(tr.transform.rotation))

    def cost_at(self, x, y):
        with self.lock:
            g = self.grid
        if g is None:
            return None
        i = g.info
        cx = int((x - i.origin.position.x) / i.resolution)
        cy = int((y - i.origin.position.y) / i.resolution)
        if 0 <= cx < i.width and 0 <= cy < i.height:
            return g.data[cy * i.width + cx]
        return None

    def publishers(self, topic):
        return self.node.count_publishers(topic)

    def servers_ready(self, timeout):
        return (self.nav_cli.wait_for_server(timeout_sec=timeout) and
                self.plan_cli.wait_for_server(timeout_sec=timeout))

    # ---------- Gazebo ----------
    def _gz(self, args, timeout=10):
        env = {'GAZEBO_MASTER_URI': self.master,
               'PATH': '/usr/local/bin:/usr/bin:/bin'}
        return subprocess.run(['gz'] + args, env=env, timeout=timeout,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True)

    def gz_pose(self):
        try:
            out = self._gz(['model', '-m', self.robot, '-p']).stdout
            v = [float(a) for a in out.split()]
            return (v[0], v[1], v[5])
        except Exception as exc:  # noqa: BLE001
            self._log(f'[warn] 读取 Gazebo 真值失败: {exc}')
            return None

    def gz_teleport(self, x, y, yaw, z=0.016):
        try:
            r = self._gz(['model', '-m', self.robot,
                          '-x', f'{x:.4f}', '-y', f'{y:.4f}', '-z', f'{z}',
                          '-R', '0', '-P', '0', '-Y', f'{yaw:.6f}'])
            return r.returncode == 0
        except Exception as exc:  # noqa: BLE001
            self._log(f'[warn] Gazebo 摆位失败: {exc}')
            return False

    # ---------- 初始位姿 ----------
    def publish_initial_pose(self, x, y, yaw, repeat=6):
        from geometry_msgs.msg import PoseWithCovarianceStamped
        t0 = time.time()
        while self.pose_pub.get_subscription_count() < 1 and \
                time.time() - t0 < 10:
            time.sleep(0.1)
        msg = PoseWithCovarianceStamped()
        msg.header.frame_id = self.map_frame
        msg.header.stamp = self.node.get_clock().now().to_msg()
        msg.pose.pose.position.x = x
        msg.pose.pose.position.y = y
        qz, qw = yaw_to_quat(yaw)
        msg.pose.pose.orientation.z = qz
        msg.pose.pose.orientation.w = qw
        msg.pose.covariance[0] = 0.05
        msg.pose.covariance[7] = 0.05
        msg.pose.covariance[35] = 0.02
        for _ in range(repeat):
            self.pose_pub.publish(msg)
            time.sleep(0.1)

    # ---------- 动作 ----------
    def compute_path(self, start, goal, timeout=15.0):
        from geometry_msgs.msg import PoseStamped
        from nav2_msgs.action import ComputePathToPose
        g = ComputePathToPose.Goal()
        g.start = PoseStamped()
        g.start.header.frame_id = self.map_frame
        g.start.header.stamp = self.node.get_clock().now().to_msg()
        g.start.pose.position.x, g.start.pose.position.y = start[0], start[1]
        qz, qw = yaw_to_quat(start[2])
        g.start.pose.orientation.z, g.start.pose.orientation.w = qz, qw
        g.goal = PoseStamped()
        g.goal.header.frame_id = self.map_frame
        g.goal.header.stamp = g.start.header.stamp
        g.goal.pose.position.x, g.goal.pose.position.y = goal[0], goal[1]
        qz, qw = yaw_to_quat(goal[2])
        g.goal.pose.orientation.z, g.goal.pose.orientation.w = qz, qw
        fut = self.plan_cli.send_goal_async(g)
        t0 = time.monotonic()
        while not fut.done() and time.monotonic() - t0 < timeout:
            time.sleep(0.05)
        if not fut.done():
            return None, '路径请求超时'
        gh = fut.result()
        if gh is None or not gh.accepted:
            return None, '路径请求被拒绝'
        rf = gh.get_result_async()
        t0 = time.monotonic()
        while not rf.done() and time.monotonic() - t0 < timeout:
            time.sleep(0.05)
        if not rf.done():
            return None, '路径结果超时'
        return rf.result().result.path, None

    def navigate(self, goal, timeout, feedback_cb):
        from geometry_msgs.msg import PoseStamped
        from nav2_msgs.action import NavigateToPose
        g = NavigateToPose.Goal()
        g.pose = PoseStamped()
        g.pose.header.frame_id = self.map_frame
        g.pose.header.stamp = self.node.get_clock().now().to_msg()
        g.pose.pose.position.x, g.pose.pose.position.y = goal[0], goal[1]
        qz, qw = yaw_to_quat(goal[2])
        g.pose.pose.orientation.z, g.pose.pose.orientation.w = qz, qw
        fut = self.nav_cli.send_goal_async(g, feedback_callback=feedback_cb)
        t0 = time.monotonic()
        while not fut.done() and time.monotonic() - t0 < 20.0:
            time.sleep(0.05)
        if not fut.done():
            return None, '导航目标发送超时'
        gh = fut.result()
        if gh is None or not gh.accepted:
            return None, '导航目标被拒绝'
        self._active_handle = gh
        rf = gh.get_result_async()
        t0 = time.monotonic()
        while not rf.done() and time.monotonic() - t0 < timeout:
            if self._stopping:
                self.cancel_active()
            time.sleep(0.05)
        self._active_handle = None
        if not rf.done():
            return None, '导航结果超时'
        return rf.result().status, None

    def cancel_active(self):
        gh = self._active_handle
        if gh is None:
            return False
        try:
            cf = gh.cancel_goal_async()
            t0 = time.monotonic()
            while not cf.done() and time.monotonic() - t0 < 5.0:
                time.sleep(0.05)
            self._log('[stop] 已请求取消当前导航目标')
            return True
        except Exception as exc:  # noqa: BLE001
            self._log(f'[warn] 取消导航失败: {exc}')
            return False

    def wait_goal_idle(self, timeout=10.0):
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if not self.goal_active:
                return True
            time.sleep(0.2)
        return False

    def shutdown(self):
        try:
            self.executor.shutdown()
        except Exception:
            pass
        try:
            if self._spin_thread is not None:
                self._spin_thread.join(timeout=2.0)
        except Exception:
            pass
        try:
            self.node.destroy_node()
        except Exception:
            pass
        try:
            if self._rclpy.ok():
                self._rclpy.shutdown()
        except Exception:
            pass


class Runner:
    """执行测试套件并生成报告。"""

    def __init__(self, cfg, bridge, emit, stop_event, config_path):
        self.cfg = cfg
        self.bridge = bridge
        self.emit = emit
        self.stop_event = stop_event
        self.config_path = config_path
        rt = cfg.get('runtime', {})
        self.settle_time = float(rt.get('settle_time', 2.0))
        self.action_timeout = float(rt.get('action_timeout', 120.0))
        self.converge_timeout = float(rt.get('convergence_timeout', 12.0))
        self.start_tol = float(rt.get('start_tolerance', 0.10))
        pc = cfg.get('pass_criteria', {})
        self.goal_tol = float(pc.get('goal_tolerance', 0.25))
        self.yaw_tol = float(pc.get('yaw_tolerance', 0.30))
        self.require_chain = bool(pc.get('require_chain', True))
        sf = cfg.get('safety', {})
        self.lethal = int(sf.get('lethal_cost', 100))
        self.robot_r = float(sf.get('robot_radius', 0.15))
        self.obstacles = sf.get('obstacles') or []
        self.results = []
        self.log_lines = []
        self.progress_cb = None

    def log(self, text):
        stamp = datetime.now().strftime('%H:%M:%S')
        line = f'[{stamp}] {text}'
        self.log_lines.append(line)
        self.emit(line)

    # ---------- 预检 ----------
    def preflight(self):
        self.log('=== 预检：仿真 / Nav2 / 话题 ===')
        ok = True
        gp = self.bridge.gz_pose()
        if gp is None:
            self.log('[FAIL] 无法读取 Gazebo 真值（gz model -p）')
            ok = False
        else:
            self.log(f'Gazebo 真值: ({gp[0]:.3f}, {gp[1]:.3f}, yaw {gp[2]:.3f})')
        if not self.bridge.servers_ready(15.0):
            self.log('[FAIL] navigate_to_pose / compute_path_to_pose 不可用')
            ok = False
        else:
            self.log('动作服务可用: navigate_to_pose, compute_path_to_pose')
        for topic in ('/scan', '/amcl_pose', '/odom', '/cmd_vel_final'):
            n = self.bridge.publishers(topic)
            if n < 1:
                self.log(f'[FAIL] {topic} 没有 publisher')
                ok = False
            else:
                self.log(f'{topic}: {n} 个 publisher')
        # TF 可能受 DDS 发现延迟影响：最多重试 5 秒（每次 lookup 自带 0.5 s 超时）
        deadline = time.monotonic() + 5.0
        pose = None
        while time.monotonic() < deadline:
            pose = self.bridge.map_pose()
            if pose is not None:
                break
            time.sleep(0.1)
        if pose is None:
            self.log('[FAIL] map -> base_footprint TF 在 5 秒内不可用（AMCL 未定位）')
            ok = False
        else:
            self.log(f'[OK] map -> base_footprint TF 可用: '
                     f'({pose[0]:.3f}, {pose[1]:.3f})')
        if self.bridge.goal_active:
            self.log('[FAIL] 当前仍有活动的导航目标')
            ok = False
        self.log(f'预检结果: {"OK" if ok else "FAILED"}')
        return ok

    # ---------- 单次 ----------
    def wait_converged(self, x, y):
        t0 = time.monotonic()
        last = None
        while time.monotonic() - t0 < self.converge_timeout:
            p = self.bridge.map_pose()
            if p is not None:
                last = p
                if math.hypot(p[0] - x, p[1] - y) <= self.start_tol:
                    return p, True
            time.sleep(0.1)
        return last, False

    def path_check(self, start, goal):
        path, err = self.bridge.compute_path(start, goal)
        if path is None:
            return None, err
        worst_cost, worst_d = -1, float('inf')
        for ps in path.poses:
            px, py = ps.pose.position.x, ps.pose.position.y
            c = self.bridge.cost_at(px, py)
            if c is not None:
                worst_cost = max(worst_cost, c)
            for ob in self.obstacles:
                dx = max(ob['x'] - ob.get('size_x', 0.0) / 2 - px, 0.0,
                         px - (ob['x'] + ob.get('size_x', 0.0) / 2))
                dy = max(ob['y'] - ob.get('size_y', 0.0) / 2 - py, 0.0,
                         py - (ob['y'] + ob.get('size_y', 0.0) / 2))
                worst_d = min(worst_d, math.hypot(dx, dy))
        info = {'poses': len(path.poses), 'max_cost': worst_cost,
                'min_obstacle_dist': worst_d}
        if worst_cost >= self.lethal:
            return info, f'路径代价 {worst_cost} >= 致命阈值 {self.lethal}'
        if worst_d < self.robot_r:
            return info, f'路径离障碍 {worst_d:.3f} m < 机器人半径 {self.robot_r}'
        return info, None

    # ---------- 执行单次（按类型分发）----------
    def run_case(self, idx, total, ctype, case):
        runner = CASE_RUNNERS.get(ctype)
        if runner is None:
            cid = case.get('id', f'case-{idx}')
            self.log(f'[{idx}/{total}] {cid}: SKIP（未实现的测试类型: {ctype}）')
            return {'id': cid, 'name': case.get('name', ''), 'type': ctype,
                    'result': 'SKIP', 'reason': f'未实现的测试类型: {ctype}',
                    'chain': {}, 'path': {}, 'elapsed': 0.0,
                    'goal_err': None, 'yaw_err': None, 'amcl_gt': None,
                    'recoveries': 0}
        return runner(self, idx, total, case)

    @register_case_runner('navigation')
    def run_navigation_case(self, idx, total, case):
        cid = str(case.get('id', f'case-{idx}'))
        name = str(case.get('name', cid))
        rec = {'id': cid, 'name': name, 'type': 'navigation',
               'result': 'SKIP', 'reason': '', 'elapsed': 0.0,
               'goal_err': None, 'yaw_err': None, 'amcl_gt': None,
               'recoveries': 0, 'chain': {}, 'path': {}}
        if self.stop_event.is_set():
            rec['reason'] = '用户停止'
            return rec
        start = (float(case['start']['x']), float(case['start']['y']),
                 float(case['start'].get('yaw', 0.0)))
        goal = (float(case['goal']['x']), float(case['goal']['y']),
                float(case['goal'].get('yaw', 0.0)))
        self.log(f'[{idx}/{total}] {cid}: ({start[0]:.2f},{start[1]:.2f}) -> '
                 f'({goal[0]:.2f},{goal[1]:.2f})')

        # 1) 确认没有活动目标
        if not self.bridge.wait_goal_idle(5.0):
            rec['result'] = 'FAIL'
            rec['reason'] = '开始前仍有活动导航目标'
            self.log(f'  [FAIL] {rec["reason"]}')
            return rec

        # 2) 重置机器人位置
        if not self.bridge.gz_teleport(start[0], start[1], start[2]):
            rec['result'] = 'FAIL'
            rec['reason'] = 'Gazebo 摆位失败'
            self.log(f'  [FAIL] {rec["reason"]}')
            return rec
        time.sleep(1.0)

        # 3) 初始位姿 + 收敛
        self.bridge.publish_initial_pose(start[0], start[1], start[2])
        pose, ok = self.wait_converged(start[0], start[1])
        if not ok:
            rec['result'] = 'FAIL'
            rec['reason'] = (f'AMCL 未收敛到起点（当前 {pose}）'
                             if pose else 'AMCL 位姿不可用')
            self.log(f'  [FAIL] {rec["reason"]}')
            return rec
        rec['start_pose'] = (round(pose[0], 3), round(pose[1], 3),
                             round(pose[2], 3))
        self.log(f'  起点收敛: ({pose[0]:.3f}, {pose[1]:.3f})')

        # 4) 路径预检
        info, err = self.path_check(pose, goal)
        rec['path'] = info or {}
        if err:
            rec['result'] = 'SKIP'
            rec['reason'] = f'路径预检不通过: {err}'
            self.log(f'  [SKIP] {rec["reason"]}')
            return rec
        self.log(f'  路径预检: {info["poses"]} 点, max_cost={info["max_cost"]}, '
                 f'离障碍 {info["min_obstacle_dist"]:.3f} m')

        # 5) 导航
        self.bridge.start_recording()
        t0 = time.monotonic()

        def fb_cb(msg):
            n = msg.feedback.number_of_recoveries
            with self.bridge.lock:
                self.bridge.recoveries = max(self.bridge.recoveries, n)

        status, err = self.bridge.navigate(goal, self.action_timeout, fb_cb)
        rec['elapsed'] = round(time.monotonic() - t0, 2)
        samples = self.bridge.stop_recording()
        if self.stop_event.is_set():
            last = abs(samples[-1][5]) if samples else None
            self.log(f'  [stop] 机器人最终 |cmd_vel_final| = {last}')
        time.sleep(self.settle_time)
        end = self.bridge.map_pose()
        gt = self.bridge.gz_pose()
        rec['recoveries'] = int(self.bridge.recoveries)
        if end is not None:
            rec['end_pose'] = (round(end[0], 3), round(end[1], 3),
                               round(end[2], 3))
            rec['goal_err'] = round(math.hypot(end[0] - goal[0],
                                               end[1] - goal[1]), 3)
            rec['yaw_err'] = round(abs(norm_angle(end[2] - goal[2])), 3)
            if gt is not None:
                rec['amcl_gt'] = round(math.hypot(end[0] - gt[0],
                                                  end[1] - gt[1]), 3)
        rec['chain'] = self.analyse_chain(samples)

        # 6) 判定
        reasons = []
        if err:
            reasons.append(err)
        if status != 4:
            reasons.append(f'Action 状态 {status}（期望 4）')
        if rec['goal_err'] is None or rec['goal_err'] > self.goal_tol:
            reasons.append(f'终点误差 {rec["goal_err"]} m > {self.goal_tol}')
        if rec['yaw_err'] is None or rec['yaw_err'] > self.yaw_tol:
            reasons.append(f'朝向误差 {rec["yaw_err"]} rad > {self.yaw_tol}')
        if self.require_chain and (rec['chain'].get('samples', 0) == 0 or
                                   rec['chain'].get('final_nonzero', 0) == 0):
            reasons.append('速度链数据缺失')
        rec['result'] = 'PASS' if not reasons else 'FAIL'
        rec['reason'] = '; '.join(reasons)
        self.log(f'  → {rec["result"]} 状态={status} 误差={rec["goal_err"]} m '
                 f'耗时={rec["elapsed"]} s rec={rec["recoveries"]}'
                 + (f' 原因: {rec["reason"]}' if reasons else ''))
        return rec

    @staticmethod
    def analyse_chain(samples):
        n = len(samples)
        out = {'samples': n, 'slowdown': 0, 'stop_gating': 0,
               'final_zero_while_cmd': 0}
        for topic_i, topic in enumerate(CHAIN):
            v = [abs(r[1 + 2 * topic_i]) for r in samples]
            w = [abs(r[2 + 2 * topic_i]) for r in samples]
            nz = sum(1 for i in range(n) if v[i] > 1e-4 or w[i] > 1e-4)
            out[topic] = {'max_v': round(max(v), 3) if v else 0.0,
                          'max_w': round(max(w), 3) if w else 0.0,
                          'nonzero': nz}
        for r in samples:
            cmd, safe, final = abs(r[1]), abs(r[3]), abs(r[5])
            if cmd > 0.02 and safe < 1e-4:
                out['stop_gating'] += 1
            elif cmd > 0.02 and 1e-4 < safe < 0.95 * cmd:
                out['slowdown'] += 1
            if cmd > 0.02 and final < 1e-4:
                out['final_zero_while_cmd'] += 1
        for key in ('/cmd_vel', '/cmd_vel_safe', '/cmd_vel_final'):
            out.setdefault(key, {'max_v': 0.0, 'max_w': 0.0, 'nonzero': 0})
        out['final_nonzero'] = out['/cmd_vel_final']['nonzero']
        return out

    # ---------- 整体执行 ----------
    def run_all(self, cases, report_root):
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        outdir = os.path.join(report_root, stamp)
        os.makedirs(outdir, exist_ok=True)
        self.log(f'报告目录: {outdir}')
        pre_ok = self.preflight()
        results = []
        if not pre_ok:
            self.log('[FAIL] 预检未通过，终止本次回归')
            for i, (_suite, ctype, case) in enumerate(cases, 1):
                results.append({'id': case.get('id', f'case-{i}'),
                                'name': case.get('name', ''), 'type': ctype,
                                'result': 'SKIP', 'reason': '预检未通过',
                                'chain': {}, 'path': {}, 'elapsed': 0.0,
                                'goal_err': None, 'yaw_err': None,
                                'amcl_gt': None, 'recoveries': 0})
        else:
            for i, (_suite, ctype, case) in enumerate(cases, 1):
                if self.stop_event.is_set():
                    results.append({'id': case.get('id', f'case-{i}'),
                                    'name': case.get('name', ''),
                                    'type': ctype, 'result': 'SKIP',
                                    'reason': '用户停止', 'chain': {},
                                    'path': {}, 'elapsed': 0.0,
                                    'goal_err': None, 'yaw_err': None,
                                    'amcl_gt': None, 'recoveries': 0})
                else:
                    results.append(self.run_case(i, len(cases), ctype, case))
                if self.progress_cb:
                    passed = sum(1 for r in results if r['result'] == 'PASS')
                    failed = sum(1 for r in results if r['result'] == 'FAIL')
                    self.progress_cb(i, len(cases), passed, failed)
        self.results = results
        path = self.write_reports(outdir, cases, pre_ok)
        return path, results

    # ---------- 报告 ----------
    def write_reports(self, outdir, cases, pre_ok):
        os.makedirs(outdir, exist_ok=True)
        total = len(cases)
        passed = sum(1 for r in self.results if r['result'] == 'PASS')
        failed = sum(1 for r in self.results if r['result'] == 'FAIL')
        skipped = sum(1 for r in self.results if r['result'] == 'SKIP')
        overall = ('PASS' if (pre_ok and total > 0 and passed == total and
                              failed == 0 and skipped == 0) else 'FAIL')

        with open(os.path.join(outdir, 'results.csv'), 'w', newline='') as fh:
            w = csv.writer(fh)
            w.writerow(['id', 'name', 'type', 'start_x', 'start_y', 'start_yaw',
                        'goal_x', 'goal_y', 'goal_yaw', 'result', 'reason',
                        'elapsed_s', 'goal_err_m', 'yaw_err_rad',
                        'amcl_vs_gz_m', 'recoveries', 'path_poses',
                        'path_max_cost', 'path_min_obstacle_m',
                        'chain_samples', 'cmd_nonzero', 'safe_nonzero',
                        'final_nonzero', 'slowdown_samples',
                        'stop_gating_samples'])
            for (_s, ctype, case), r in zip(cases, self.results):
                st = case.get('start', {})
                go = case.get('goal', {})
                ch = r.get('chain', {})
                w.writerow([
                    r.get('id'), r.get('name'), ctype,
                    st.get('x'), st.get('y'), st.get('yaw'),
                    go.get('x'), go.get('y'), go.get('yaw'),
                    r['result'], r.get('reason', ''),
                    r.get('elapsed'), r.get('goal_err'), r.get('yaw_err'),
                    r.get('amcl_gt'), r.get('recoveries'),
                    r.get('path', {}).get('poses'),
                    r.get('path', {}).get('max_cost'),
                    r.get('path', {}).get('min_obstacle_dist'),
                    ch.get('samples'),
                    ch.get('/cmd_vel', {}).get('nonzero'),
                    ch.get('/cmd_vel_safe', {}).get('nonzero'),
                    ch.get('/cmd_vel_final', {}).get('nonzero'),
                    ch.get('slowdown'), ch.get('stop_gating')])

        with open(os.path.join(outdir, 'execution.log'), 'w',
                  encoding='utf-8') as fh:
            fh.write('\n'.join(self.log_lines) + '\n')
        return self._write_md(outdir, total, passed, failed, skipped, overall)

    def _write_md(self, outdir, total, passed, failed, skipped, overall):
        lines = [
            '# MOVE_CAR 导航回归测试报告',
            '',
            f'- 时间：{datetime.now().strftime("%Y-%m-%d %H:%M:%S")}',
            f'- 配置：`{os.path.relpath(self.config_path, os.getcwd())}`',
            f'- Gazebo master：`{self.bridge.master}`',
            f'- 机器人模型：`{self.bridge.robot}`',
            '',
            '## 汇总',
            '',
            '| 总数 | 通过 | 失败 | 跳过 | 结论 |',
            '|---|---|---|---|---|',
            f'| {total} | {passed} | {failed} | {skipped} | **{overall}** |',
            '',
            '## 用例结果',
            '',
            '| # | ID | 起点(实测) | 终点(实测) | 结果 | 耗时(s) | 误差(m) '
            '| yaw(rad) | AMCL-GT(m) | Recovery | 说明 |',
            '|---|---|---|---|---|---|---|---|---|---|---|',
        ]
        for i, r in enumerate(self.results, 1):
            st = r.get('start_pose')
            ep = r.get('end_pose')
            lines.append(
                f'| {i} | {r.get("id")} | {st if st else "-"} | '
                f'{ep if ep else "-"} | {r["result"]} | {r.get("elapsed")} | '
                f'{r.get("goal_err")} | {r.get("yaw_err")} | '
                f'{r.get("amcl_gt")} | {r.get("recoveries")} | '
                f'{r.get("reason") or "-"} |')
        lines += ['', '## 速度链统计', '',
                  '| ID | 采样 | cmd 非零 | safe 非零 | final 非零 | 减速样本 '
                  '| 停止闸门样本 |', '|---|---|---|---|---|---|---|']
        for r in self.results:
            ch = r.get('chain', {})
            lines.append(
                f'| {r.get("id")} | {ch.get("samples", 0)} | '
                f'{ch.get("/cmd_vel", {}).get("nonzero", 0)} | '
                f'{ch.get("/cmd_vel_safe", {}).get("nonzero", 0)} | '
                f'{ch.get("/cmd_vel_final", {}).get("nonzero", 0)} | '
                f'{ch.get("slowdown", 0)} | {ch.get("stop_gating", 0)} |')
        fails = [r for r in self.results if r['result'] != 'PASS']
        lines += ['', '## 失败 / 跳过详情', '']
        if not fails:
            lines.append('无。')
        else:
            for r in fails:
                lines.append(f'- **{r.get("id")}**（{r["result"]}）：'
                             f'{r.get("reason") or "未记录原因"}')
        lines += ['', '## 结论', '', f'**{overall}**', '',
                  ('全部用例通过。' if overall == 'PASS' else
                   '存在失败/跳过/预检未通过，本次不能判定为 PASS。'), '']
        path = os.path.join(outdir, 'report.md')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write('\n'.join(lines))
        return path


def check_interfaces(cfg, cfg_path):
    """非运动性接口自检：只读，不发目标、不移动机器人。"""
    ok = True
    try:
        bridge = RosBridge(cfg, lambda s: print(s))
    except Exception as exc:  # noqa: BLE001
        print(f'[FAIL] 无法初始化 ROS：{exc}')
        print('请先 source /opt/ros/humble/setup.bash 与工作区 install/setup.bash')
        return 1
    try:
        gp = bridge.gz_pose()
        print(f'Gazebo 真值: {gp}' if gp else '[FAIL] 无法读取 Gazebo 真值')
        ok = ok and gp is not None
        ready = bridge.servers_ready(10.0)
        print(f'动作服务: {"OK" if ready else "FAIL"}')
        ok = ok and ready
        for topic in ('/scan', '/amcl_pose', '/odom', '/cmd_vel',
                      '/cmd_vel_safe', '/cmd_vel_final', '/initialpose'):
            n = bridge.publishers(topic) if topic != '/initialpose' else \
                bridge.node.count_subscribers(topic)
            print(f'{topic}: {n}')
        print(f'活动导航目标: {bridge.goal_active}')
        t0 = time.monotonic()
        pose = None
        while pose is None and time.monotonic() - t0 < 5.0:
            pose = bridge.map_pose()
            time.sleep(0.2)
        print(f'map->{bridge.base_frame}: {pose}')
        ok = ok and pose is not None
        for suite in cfg.get('tests') or []:
            stype = suite.get('type', 'navigation')
            n = len(suite.get('cases') or [])
            flag = 'OK' if stype == 'navigation' else '未实现类型'
            print(f'套件 {suite.get("name")}: type={stype} cases={n} [{flag}]')
    finally:
        bridge.shutdown()
    print(f'接口自检结果: {"OK" if ok else "FAILED"}')
    return 0 if ok else 1


class App:
    """Tkinter 界面：启动/停止回归测试并显示进度。"""

    def __init__(self, cfg, cfg_path):
        import tkinter as tk
        from tkinter import ttk
        self.tk = tk
        self.ttk = ttk
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.cases = collect_cases(cfg)
        self.queue = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self.bridge = None
        self.runner = None
        self.running = False
        self.close_when_done = False

        self.root = tk.Tk()
        self.root.title(cfg.get('project', 'MOVE_CAR 回归测试'))
        self.root.geometry('900x560')

        title = tk.Label(self.root, text=cfg.get('project', 'MOVE_CAR 回归测试'),
                         font=('TkDefaultFont', 14, 'bold'))
        title.pack(anchor='w', padx=10, pady=(10, 2))

        self.lbl_total = ttk.Label(self.root, text=f'测试总数: {len(self.cases)}')
        self.lbl_total.pack(anchor='w', padx=12)

        self.lbl_progress = ttk.Label(self.root, text='进度: 0 / %d' % len(self.cases))
        self.lbl_progress.pack(anchor='w', padx=12)

        self.lbl_counts = ttk.Label(self.root, text='通过: 0    失败: 0')
        self.lbl_counts.pack(anchor='w', padx=12)

        frame = tk.Frame(self.root)
        frame.pack(fill='both', expand=True, padx=10, pady=6)
        self.log = tk.Text(frame, height=20, wrap='none')
        self.log.pack(side='left', fill='both', expand=True)
        sb = ttk.Scrollbar(frame, orient='vertical', command=self.log.yview)
        sb.pack(side='right', fill='y')
        self.log.configure(yscrollcommand=sb.set)

        btns = tk.Frame(self.root)
        btns.pack(fill='x', padx=10, pady=6)
        self.btn_start = ttk.Button(btns, text='开始测试', command=self.start)
        self.btn_start.pack(side='left')
        self.btn_stop = ttk.Button(btns, text='停止测试', command=self.stop,
                                   state='disabled')
        self.btn_stop.pack(side='left', padx=8)

        self.lbl_report = ttk.Label(self.root, text='报告: -')
        self.lbl_report.pack(anchor='w', padx=12, pady=(0, 8))

        self.root.protocol('WM_DELETE_WINDOW', self.on_close)
        self.root.after(100, self.pump)

    # ---------- 日志 / 进度 ----------
    def emit(self, line):
        self.queue.put(('log', line))

    def on_progress(self, idx, total, passed, failed):
        self.queue.put(('progress', idx, total, passed, failed))

    def pump(self):
        try:
            while True:
                item = self.queue.get_nowait()
                if item[0] == 'log':
                    self.log.insert('end', item[1] + '\n')
                    self.log.see('end')
                elif item[0] == 'progress':
                    _, idx, total, passed, failed = item
                    self.lbl_progress.config(text=f'进度: {idx} / {total}')
                    self.lbl_counts.config(
                        text=f'通过: {passed}    失败: {failed}')
                elif item[0] == 'done':
                    self.running = False
                    self.btn_start.config(state='normal')
                    self.btn_stop.config(state='disabled')
                    path = item[1]
                    self.lbl_report.config(
                        text=f'报告: {path}' if path else '报告: 未生成')
                    if self.close_when_done:
                        self.root.destroy()
                        return
        except queue.Empty:
            pass
        self.root.after(100, self.pump)

    # ---------- 控制 ----------
    def start(self):
        if self.running or not self.cases:
            return
        self.stop_event.clear()
        self.running = True
        self.close_when_done = False
        self.btn_start.config(state='disabled')
        self.btn_stop.config(state='normal')
        self.log.delete('1.0', 'end')
        self.lbl_progress.config(text=f'进度: 0 / {len(self.cases)}')
        self.lbl_counts.config(text='通过: 0    失败: 0')
        self.lbl_report.config(text='报告: -')
        self.worker = threading.Thread(target=self._worker, daemon=True)
        self.worker.start()

    def stop(self):
        if not self.running:
            return
        self.stop_event.set()
        if self.bridge is not None:
            self.bridge._stopping = True
        self.emit('[stop] 正在取消当前导航目标并等待机器人停止…')
        self.btn_stop.config(state='disabled')

    def _worker(self):
        path = None
        try:
            self.bridge = RosBridge(self.cfg, self.emit)
            self.bridge._stopping = False
            self.runner = Runner(self.cfg, self.bridge, self.emit,
                                 self.stop_event, self.cfg_path)
            self.runner.progress_cb = self.on_progress
            root = self.cfg.get('report_root', 'reports')
            if not os.path.isabs(root):
                root = os.path.join(HERE, root)
            path, _ = self.runner.run_all(self.cases, root)
        except Exception:
            self.emit(traceback.format_exc())
        finally:
            if self.bridge is not None:
                self.bridge.shutdown()
            self.queue.put(('done', path))

    def on_close(self):
        from tkinter import messagebox
        if self.running:
            if not messagebox.askokcancel(
                    '退出', '测试进行中。退出会先取消当前导航目标并等待机器人停止，'
                            '确定退出？'):
                return
            self.close_when_done = True
            self.stop()
            return
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def main(argv=None):
    ap = argparse.ArgumentParser(description='MOVE_CAR 导航回归测试工具')
    ap.add_argument('--config', default=DEFAULT_CONFIG)
    ap.add_argument('--check-interfaces', action='store_true',
                    help='仅做接口自检，不运动')
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    if args.check_interfaces:
        return check_interfaces(cfg, args.config)
    App(cfg, args.config).run()
    return 0


if __name__ == '__main__':
    sys.exit(main())
