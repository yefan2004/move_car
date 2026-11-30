#!/usr/bin/env python3
"""MOVE_CAR 初始化就绪探针（只读；不发布任何消息）。

边界：只做“就绪检查”，不解析业务参数、不启停服务、不发位姿/目标/速度。
由 scripts/testing/init_env.sh 的 gate_ready() 调用。退出码：
  0 = 完成且所有 GATE 项 OK
  2 = 完成但有 GATE 项 FAIL
  3 = 预热失败
  4 = 内部异常
  124 = 外层 timeout（shell 判定，非本脚本产生）

输出（供 shell 严格解析，每行单一定义）：
  WARMUP ok=<0|1> elapsed=<s>
  GATE <key> <OK|FAIL> <detail>
  GOALS <UNKNOWN|IDLE|ACTIVE|TERMINAL> status_msgs=<n> empty=<n> nonterminal=<list> terminal=<n> unknown=<n>
        UNKNOWN = 未收到任何 status，或含 STATUS_UNKNOWN(0)；一律不得视为 IDLE
  DIAG <key> rate=<pct>% fails=<n> consecutive_max=<n> classes=<A:n,...>
  TF_RAW tf_msgs=<n> map_odom_msgs=<n> clock_msgs=<n>
  PROBE DONE rc=<n>
"""
import argparse
import math
import sys
import threading
import time

import rclpy
import tf2_ros
from action_msgs.msg import GoalStatusArray
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.duration import Duration
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from rclpy.parameter import Parameter
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from rclpy.time import Time
from rosgraph_msgs.msg import Clock
from tf2_msgs.msg import TFMessage

# action_msgs/msg/GoalStatus.msg:7-26
NONTERMINAL = (0, 1, 2, 3)   # UNKNOWN/ACCEPTED/EXECUTING/CANCELING
TERMINAL = (4, 5, 6)         # SUCCEEDED/CANCELED/ABORTED
TARGET_XY = (0.70, 0.00)
AGE_LIMIT_ODOM_BASE = (-1.0, 1.0)
AGE_LIMIT_MAP_ODOM = (-1.5, 1.0)   # AMCL transform_tolerance=1.0 → age 常为 -0.9x（未来外推）
DEV_LIMIT = 0.20


def stamp_of(tr):
    return tr.header.stamp.sec + tr.header.stamp.nanosec * 1e-9


def classify(exc):
    txt = str(exc)
    low = txt.lower()
    if 'does not exist' in low or 'invalid frame id' in low:
        return 'FRAME_MISSING'
    if 'extrapolation' in low and 'past' in low:
        return 'EXTRAP_PAST'
    if 'extrapolation' in low and 'future' in low:
        return 'EXTRAP_FUTURE'
    if 'connectivity' in low or 'could not find' in low:
        return 'CONNECTIVITY'
    if 'timeout' in low or 'timed out' in low:
        return 'TIMEOUT_EXC'
    return 'OTHER'


def goals_line(msgs, empty, last):
    """把 action status 观测归类为一行 GOALS 输出（纯函数，便于离线测试）。

    保守规则（绝不把“不知道”写成 IDLE）：
      msgs == 0 → UNKNOWN：本会话没收到任何 status 消息，无法确认
      last == [] → IDLE：确实收到了 status 消息，且 status_list 为空
      含 1/2/3 → ACTIVE：存在未结束目标
      只含 0（STATUS_UNKNOWN）而无 1/2/3 → UNKNOWN：状态未知，不得视为已结束
      只含 4/5/6 → TERMINAL：已收到状态且全部结束
    """
    if msgs == 0:
        return 'GOALS UNKNOWN status_msgs=0 empty=0 nonterminal=[] terminal=0 unknown=0'
    if not last:
        return ('GOALS IDLE status_msgs=%d empty=%d nonterminal=[] terminal=0 unknown=0'
                % (msgs, empty))
    nonterm = sorted({s for s in last if s in NONTERMINAL})
    active = [s for s in nonterm if s in (1, 2, 3)]
    term = sum(1 for s in last if s in TERMINAL)
    unk = sum(1 for s in last if s == 0)
    if active:
        state = 'ACTIVE'
    elif unk:
        state = 'UNKNOWN'
    else:
        state = 'TERMINAL'
    return ('GOALS %s status_msgs=%d empty=%d nonterminal=%s terminal=%d unknown=%d'
            % (state, msgs, empty, nonterm, term, unk))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--warmup', type=float, default=10.0)
    ap.add_argument('--sample-sec', type=float, default=10.0)
    ap.add_argument('--hz', type=float, default=10.0)
    args = ap.parse_args()

    rclpy.init()
    node = Node('move_car_readiness_probe',
                parameter_overrides=[Parameter('use_sim_time', Parameter.Type.BOOL, True)])
    group = ReentrantCallbackGroup()
    buf = tf2_ros.Buffer()
    listener = tf2_ros.TransformListener(buf, node)  # noqa: F841

    raw = {'tf': 0, 'map_odom': 0, 'clock': 0}
    goals = {'msgs': 0, 'empty': 0, 'last': None}

    def on_tf(msg):
        raw['tf'] += 1
        for t in msg.transforms:
            if t.header.frame_id == 'map' and t.child_frame_id == 'odom':
                raw['map_odom'] += 1

    def on_goals(msg):
        goals['msgs'] += 1
        goals['last'] = [s.status for s in msg.status_list]
        if not msg.status_list:
            goals['empty'] += 1

    node.create_subscription(TFMessage, '/tf', on_tf,
                             QoSProfile(depth=100, reliability=ReliabilityPolicy.RELIABLE),
                             callback_group=group)
    # 实测：/clock 的发布端是 BEST_EFFORT，订阅须匹配才收得到
    node.create_subscription(Clock, '/clock',
                             lambda m: raw.__setitem__('clock', raw['clock'] + 1),
                             QoSProfile(depth=10, reliability=ReliabilityPolicy.BEST_EFFORT),
                             callback_group=group)
    # 实测：action status 的发布端是 RELIABLE + TRANSIENT_LOCAL
    node.create_subscription(GoalStatusArray, '/navigate_to_pose/_action/status', on_goals,
                             QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE,
                                        durability=DurabilityPolicy.TRANSIENT_LOCAL),
                             callback_group=group)

    ex = MultiThreadedExecutor(num_threads=3)
    ex.add_node(node)
    spin_thread = threading.Thread(target=ex.spin, daemon=True)
    spin_thread.start()

    def now_s():
        return node.get_clock().now().nanoseconds / 1e9

    def look(a, b):
        # 非阻塞查询：timeout=0，避免阻塞执行器线程
        return buf.lookup_transform(a, b, Time(), Duration(seconds=0.0))

    def frames_txt():
        try:
            return buf.all_frames_as_string()
        except Exception:  # noqa: BLE001
            return ''

    gate_fails = []

    def gate(name, ok, detail):
        if not ok:
            gate_fails.append(name)
        print('GATE %s %s %s' % (name, 'OK' if ok else 'FAIL', detail))

    try:
        # ---------- 预热（真实时间预算） ----------
        t0 = time.monotonic()
        warm = False
        while time.monotonic() - t0 < args.warmup:
            try:
                look('map', 'odom')
                look('odom', 'base_footprint')
                f = frames_txt()
                if 'base_link' in f and 'laser_link' in f:
                    warm = True
                    break
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.1)
        print('WARMUP ok=%d elapsed=%.2f' % (1 if warm else 0, time.monotonic() - t0))
        if not warm:
            print('PROBE DONE rc=3')
            return 3

        # ---------- monotonic 采样（不按循环次数近似秒数） ----------
        n = max(2, int(round(args.sample_sec * args.hz)))
        period = 1.0 / args.hz
        samples = []
        t_start = time.monotonic()
        for i in range(n):
            target = t_start + i * period
            delay = target - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            snap = {'t': time.monotonic() - t_start, 'wall': time.time(), 'sim': now_s()}
            for pair, key in ((('map', 'odom'), 'map->odom'),
                              (('odom', 'base_footprint'), 'odom->base_footprint'),
                              (('map', 'base_footprint'), 'map->base_footprint')):
                try:
                    tr = look(pair[0], pair[1])
                    st = stamp_of(tr)
                    snap[key] = {'ok': True, 'stamp': st, 'age': snap['sim'] - st,
                                 'dev': math.hypot(tr.transform.translation.x - TARGET_XY[0],
                                                   tr.transform.translation.y - TARGET_XY[1])
                                 if key == 'map->base_footprint' else None}
                except Exception as exc:  # noqa: BLE001
                    snap[key] = {'ok': False, 'cls': classify(exc)}
            samples.append(snap)

        # ---------- 诊断统计（不参与门禁） ----------
        def diag(key, label):
            ok = fails = consec = worst = 0
            classes = {}
            for s in samples:
                r = s[key]
                if r['ok']:
                    ok += 1
                    consec = 0
                else:
                    fails += 1
                    consec += 1
                    worst = max(worst, consec)
                    classes[r['cls']] = classes.get(r['cls'], 0) + 1
            print('DIAG %s rate=%.1f%% fails=%d consecutive_max=%d classes=%s'
                  % (label, (100.0 * ok / len(samples)) if samples else 0.0,
                     fails, worst,
                     ','.join('%s:%d' % (k, v) for k, v in sorted(classes.items())) or '-'))

        diag('map->odom', 'map_odom')
        diag('odom->base_footprint', 'odom_base')
        diag('map->base_footprint', 'map_base')

        # ---------- 门禁（沿用原语义，阈值不变） ----------
        f0 = samples[0]

        r = f0['odom->base_footprint']
        if r['ok'] and AGE_LIMIT_ODOM_BASE[0] <= r['age'] <= AGE_LIMIT_ODOM_BASE[1]:
            gate('odom_base', True, 'age=%.2f' % r['age'])
        else:
            gate('odom_base', False, ('age=%.2f' % r['age']) if r['ok'] else r['cls'])

        for a, b, key in (('base_footprint', 'base_link', 'fixed_base_link'),
                          ('base_link', 'laser_link', 'fixed_laser_link')):
            try:
                look(a, b)
                gate(key, True, 'lookup=ok')
            except Exception as exc:  # noqa: BLE001
                gate(key, False, classify(exc))

        # map_odom：沿用旧语义（旧实现为 60 次循环内取一次成功）
        hits = [s['map->odom'] for s in samples
                if s['map->odom']['ok']
                and AGE_LIMIT_MAP_ODOM[0] <= s['map->odom']['age'] <= AGE_LIMIT_MAP_ODOM[1]]
        if hits:
            gate('map_odom', True, 'age=%.2f' % hits[0]['age'])
        else:
            r = f0['map->odom']
            gate('map_odom', False, ('age=%.2f' % r['age']) if r['ok'] else r['cls'])

        # map_base：沿用旧语义（旧实现最多 30 次重试取一次成功，dev<=0.20）
        good = [s['map->base_footprint'] for s in samples
                if s['map->base_footprint']['ok']
                and s['map->base_footprint']['dev'] <= DEV_LIMIT]
        if good:
            gate('map_base', True, 'dev=%.2fm' % good[0]['dev'])
        else:
            bad = [s['map->base_footprint'] for s in samples if s['map->base_footprint']['ok']]
            if bad:
                gate('map_base', False, 'dev=%.2fm>%.2f' % (bad[0]['dev'], DEV_LIMIT))
            else:
                gate('map_base', False, f0['map->base_footprint']['cls'])

        # map_odom_persist：真实 2 s 间隔（monotonic）
        idx2 = min(range(len(samples)), key=lambda i: abs(samples[i]['t'] - 2.0))
        a1, a2 = samples[0]['map->odom'], samples[idx2]['map->odom']
        gap = samples[idx2]['t'] - samples[0]['t']
        ok = (a1['ok'] and a2['ok']
              and AGE_LIMIT_MAP_ODOM[0] <= a1['age'] <= AGE_LIMIT_MAP_ODOM[1]
              and AGE_LIMIT_MAP_ODOM[0] <= a2['age'] <= AGE_LIMIT_MAP_ODOM[1])
        gate('map_odom_persist', ok,
             'ages=[%s, %s] gap=%.2fs'
             % ('%.2f' % a1['age'] if a1['ok'] else a1['cls'],
                '%.2f' % a2['age'] if a2['ok'] else a2['cls'], gap))

        print(goals_line(goals['msgs'], goals['empty'], goals['last']))

        # ---------- 指定 stamp 查询：仅诊断（min(两最新 stamp) 不等于已验证共同时间） ----------
        try:
            t_map = stamp_of(look('map', 'odom'))
            t_odom = stamp_of(look('odom', 'base_footprint'))
            t_mid = min(t_map, t_odom) - 0.05
            sec = int(math.floor(t_mid))
            nanosec = int(round((t_mid - sec) * 1e9))
            try:
                tr = buf.lookup_transform('map', 'base_footprint',
                                          Time(seconds=sec, nanoseconds=nanosec))
                print('DIAG stamp_query OK t=%.2f dev=%.2fm note=diagnostic_only'
                      % (t_mid, math.hypot(tr.transform.translation.x - TARGET_XY[0],
                                           tr.transform.translation.y - TARGET_XY[1])))
            except Exception as exc:  # noqa: BLE001
                print('DIAG stamp_query FAIL t=%.2f %s note=diagnostic_only'
                      % (t_mid, classify(exc)))
        except Exception as exc:  # noqa: BLE001
            print('DIAG stamp_query SKIP %s note=diagnostic_only' % classify(exc))

        print('TF_RAW tf_msgs=%d map_odom_msgs=%d clock_msgs=%d'
              % (raw['tf'], raw['map_odom'], raw['clock']))
        rc = 2 if gate_fails else 0
        print('PROBE DONE rc=%d' % rc)
        return rc
    except Exception as exc:  # noqa: BLE001
        print('PROBE ERROR %s: %s' % (type(exc).__name__, str(exc)[:80]))
        print('PROBE DONE rc=4')
        return 4
    finally:
        try:
            ex.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            spin_thread.join(timeout=2.0)
        except Exception:  # noqa: BLE001
            pass
        try:
            node.destroy_node()
        except Exception:  # noqa: BLE001
            pass
        try:
            if rclpy.ok():
                rclpy.shutdown()
        except Exception:  # noqa: BLE001
            pass


if __name__ == '__main__':
    sys.exit(main())

