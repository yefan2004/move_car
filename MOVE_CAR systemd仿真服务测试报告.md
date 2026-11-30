# MOVE_CAR 仿真导航基准与 systemd 服务测试报告

- 日期：2026-11-30
- 任务：把已验证的完整仿真导航版本定为项目基准；新增 `systemd --user` 服务统一管理 `sim_navigation.launch.py`（仅仿真 `ROS_DOMAIN_ID=42`）
- 测试对象：导航基准（2026-11-28 SIM-S5、2026-11-30 新鲜环境 A→B）与 `move-car-sim.service` 服务专项
- 测试时间：导航证据 2026-11-28、2026-11-30 14:35/14:37；服务专项 2026-11-30 18:27–18:31 CST
- 结论：**导航基准：SIM-S5 11/11 SUCCEEDED；2026-11-30 新鲜环境 A→B 2/2 PASS。NAV-10R 未通过/未完成（T01/T02 FAIL，T03–T10 NOT_RUN）。systemd 服务专项 4/4 PASS。**
- 安全约束：服务专项全程未使用 `pkill`/`killall`；未停止 VS Code scope；未操作 domain 0；未发送导航目标或速度指令。导航证据来自独立测试记录，不混写。

## 0. 仿真导航基准验收（独立于服务测试）

本报告把两类结论分开：

| 类别 | 结论 | 证据 |
|---|---|---|
| A. 仿真导航验收 | **通过（限已记录场景）**：2026-11-28 SIM-S5 11/11；2026-11-30 新鲜环境 A→B 2/2 | SIM-S5 报告、A→B 两轮复现报告 |
| B. systemd 服务专项 | **4/4 PASS**：启动、重复 start、stop 清理、主进程异常退出恢复 | 本报告第 3–8 节 |
| C. 长运行 10R | **未通过/未完成**：T01/T02 FAIL，T03–T10 NOT_RUN | NAV-10R 记录 |

### 0.1 通过的导航验收

- **2026-11-28 SIM-S5**：固定 A→B×3 + 多起点多目标×8，共 **11/11 SUCCEEDED**；0 失败、0 Recovery、0 ERROR；验证单个静止障碍箱绕行与速度链路。详见 [SIM-S5 报告](docs/03_测试记录/仿真测试/2026-11-28_SIM-S5-多起点多目标导航验证.md)。
- **2026-11-30 新鲜环境 A→B 2 轮**：每轮全新启动 Gazebo/Nav2；R1 7.10 s、终点误差 0.045 m；R2 5.77 s、终点误差 0.047 m；两轮均 `SUCCEEDED (4)`、Recovery 0，`/cmd_vel_final=0`。详见 [A→B 两轮复现报告](docs/03_测试记录/仿真测试/2026-11-30_SIM-AB-新鲜环境复现2轮/2026-11-30_SIM-AB-新鲜环境复现2轮.md)。
- 这两项是**导航通过证据**；其中 2026-11-30 2 轮只证明“新鲜启动环境”的 A→B，不证明长运行/多次 teleport 环境。

### 0.2 未通过/未完成的导航场景

- **2026-11-30 NAV-10R**：在已连续运行约 1 h 40 min 的实例上只发出 T01/T02，两轮均 120 s 超时、无 `SUCCEEDED`，终点误差 0.717 / 0.775 m，Recovery 6 / 5；T03–T10 **未发送目标**。日志中 `Transform data too old` 5506 条。详见 [NAV-10R 记录](docs/03_测试记录/仿真测试/2026-11-30_SIM-NAV-10R-两轮中断与安全区现象/2026-11-30_SIM-NAV-10R-两轮中断与安全区现象.md)。
- **不能**把 2 轮新鲜环境通过当成 10R 通过；也不能把 SIM-S5 的单个静止障碍箱结果扩展为动态障碍/封路/实车通过。

### 0.3 服务专项与导航验收的边界

- 第 3–8 节的四项测试只覆盖 systemd 生命周期（启动、重复 start、stop 清理、主进程异常退出恢复），**没有发送导航目标**。
- 导航验收证据来自独立运行和独立报告；服务测试通过不等于导航通过，导航通过也不等于服务异常恢复已覆盖。

## 1. 改动文件

| 文件 | 状态 | 说明 |
|---|---|---|
| `README.md` | 修改 | 导航基准、未通过/未完成、标准 systemd 启停、文档索引 |
| `docs/01_项目管理/当前状态.md` | 修改 | 2026-11-28 SIM-S5 + 2026-11-30 A→B 2/2；10R FAIL/NOT_RUN；服务专项 |
| `docs/02_技术文档/启动与操作指南.md` | 修改 | 完整仿真标准启停改为 systemd；补充导航验收/服务专项边界、日志、异常恢复、RViz 说明 |
| `docs/03_测试记录/README.md` | 修改 | 测试记录索引；区分导航通过、10R 未通过/未完成、服务专项 |
| `docs/03_测试记录/仿真测试/2026-11-28_SIM-S5-多起点多目标导航验证.md` | 恢复 | 原始导航基线报告（11/11 SUCCEEDED） |
| `docs/03_测试记录/仿真测试/2026-11-30_SIM-AB-新鲜环境复现2轮/2026-11-30_SIM-AB-新鲜环境复现2轮.md` | 新增 | 新鲜环境 A→B 2/2 PASS |
| `docs/03_测试记录/仿真测试/2026-11-30_SIM-NAV-10R-两轮中断与安全区现象/2026-11-30_SIM-NAV-10R-两轮中断与安全区现象.md` | 新增 | T01/T02 FAIL、T03–T10 NOT_RUN |
| `scripts/testing/init_env.sh`、`scripts/testing/ab_once.py`、`scripts/testing/readiness_probe.py` | 恢复 | 环境启停/验收与单次 A→B 复现工具 |
| `scripts/regression/README.md`、`run.py`、`start.sh`、`tests.yaml` | 恢复 | 导航回归测试工具 |
| `systemd/user/move-car-sim.service` | 新增 | systemd --user unit；仅 domain 42；控制组管理；`Restart=no` |
| `systemd/move-car-sim-run.sh` | 新增（可执行） | 加载 Humble/工作空间环境，强制 domain 42，`exec ros2 launch move_car_navigation sim_navigation.launch.py` |
| `MOVE_CAR systemd仿真服务测试报告.md` | 新增 | 本报告 |
| `~/.config/systemd/user/move-car-sim.service` | 已安装（仓库外副本） | 与仓库 unit 相同；测试后保持 `inactive`/`disabled`，未设置开机自启 |

**未在本次调整**：工作区已跑通的导航参数（`nav2_params.yaml`、`collision_monitor.yaml`、launch、URDF、world、地图）按现状提交，不再修改；服务专项测试没有发送导航目标，没有修改 `/local_plan` 时间戳。基准提交还包含 `ros2_ws/src` 下这些已跑通的代码/配置和地图文件，详见 Git 提交差异。

## 2. 服务设计

| 项 | 值 |
|---|---|
| 服务名 | `move-car-sim.service` |
| 启动入口 | `%h/Documents/move_car/systemd/move-car-sim-run.sh` |
| 实际 launch | `ros2 launch move_car_navigation sim_navigation.launch.py`（复用现有 launch） |
| ROS domain | `ROS_DOMAIN_ID=42`（unit 环境 + 包装脚本双重强制） |
| Gazebo | `GAZEBO_MASTER_URI=http://127.0.0.1:11345` |
| 进程管理 | `KillMode=control-group`，所有子进程在服务 cgroup 内 |
| 停止信号 | `KillSignal=SIGINT`，先给 launch/子进程正常收尾 |
| 停止超时 | `TimeoutStopSec=30`，超时后 systemd 对整个 cgroup 发 `SIGKILL` |
| 自动重启 | `Restart=no` |
| 进程名清理 | 不使用 `pkill`/`killall`；无 `ExecStopPost` 批量杀进程 |
| 默认自启 | 未 `enable`；需要时由用户显式 `systemctl --user enable` |

## 3. 测试前旧实例处置（PID 1515662）

### 3.1 身份复核（防止 PID 复用）

复核时间：2026-11-30 18:27:13 CST。

```text
PID 1515662, PPID 2100, user leo
STARTED: Mon Nov 30 14:37:55 2026
CMD: /usr/bin/python3 /opt/ros/humble/bin/ros2 launch move_car_navigation sim_navigation.launch.py gui:=false rviz:=true
CGROUP: /user.slice/user-1000.slice/user@1000.service/app.slice/app-code-1445177.scope
STDOUT: /tmp/move_car_ab_once_20261130_143756.log
ENV: ROS_DOMAIN_ID=42, PWD=/home/leo/Documents/move_car, USER=leo, DISPLAY=:1,
     GAZEBO_MASTER_URI=http://127.0.0.1:11345
LOG FIRST LINE: All log files ... /home/leo/.ros/log/2026-11-30-14-37-56-990870-leozhang-1515662
CHILDREN: 1515686 gzserver, 1515688 robot_state_publisher, 1515692 collision_monitor,
          1515694 lifecycle_manager, 1515696 nav2_container, 1515698 cmd_vel_watchdog
```

启动时间、完整命令、cgroup、stdout、环境变量和日志首行 PID 均与报告一致；不是 PID 复用。该实例对应 2026-11-30 A→B 两轮复现的 Round 2（14:37:56 启动，见 [A→B 两轮复现报告](docs/03_测试记录/仿真测试/2026-11-30_SIM-AB-新鲜环境复现2轮/2026-11-30_SIM-AB-新鲜环境复现2轮.md)），是测试结束后的遗留实例；用户确认不再使用后，本次只发送 SIGINT。复核时服务 `inactive`，11345 由旧 `gzserver 1515686` 监听，`/clock` 发布者为 1。

### 3.2 只向旧主进程发送 SIGINT

```bash
kill -INT 1515662
```

- 发送时间：18:27:20
- 主进程在 **12 s** 后退出（18:27:32 前）
- 6 个子进程全部退出；没有对 VS Code scope、shell 或进程组发送信号
- 未使用 `pkill`/`killall`

### 3.3 旧实例退出后的清理

```text
ROS_DOMAIN_ID=42 ros2 node list  -> 空
ROS_DOMAIN_ID=42 ros2 topic info /clock -> Unknown topic '/clock'
ss -ltnp | grep 11345 -> 空（11345 free）
```

旧日志最后写入时间为 18:27:30，大小 5,494,812 字节；之后不再增长。

### 3.4 VS Code scope 与 domain 0

- 未执行 `systemctl --user stop app-code-1445177.scope` 或任何 scope 级停止命令。
- 该 scope 只承载旧 launch 进程树，进程退出后自然变为 `inactive`/`not-found`；Cursor 主进程仍在运行（PID 421324，`app-cursor-421324.scope` 为 active）。
- 未执行任何 `ROS_DOMAIN_ID=0` 命令；服务 unit 与包装脚本均强制 42。

## 4. 执行命令

### 4.1 旧实例身份复核与退出

```bash
ps -o pid,ppid,user,lstart,etime,stat,args -p 1515662
tr '\0' ' ' < /proc/1515662/cmdline
cat /proc/1515662/cgroup
readlink /proc/1515662/fd/1
tr '\0' '\n' < /proc/1515662/environ | grep -E '^(ROS_DOMAIN_ID|PWD|USER|DISPLAY|GAZEBO_MASTER_URI)='
head -1 /tmp/move_car_ab_once_20261130_143756.log
kill -INT 1515662
ps -o pid,ppid,stat,args -p 1515662,1515686,1515688,1515692,1515694,1515696,1515698
ROS_DOMAIN_ID=42 ros2 node list
ROS_DOMAIN_ID=42 ros2 topic info /clock
ss -ltnp | grep 11345
```

### 4.2 四项服务测试

```bash
systemctl --user start move-car-sim.service
systemctl --no-pager --user status move-car-sim.service
systemctl --no-pager --user show -p ActiveState -p SubState -p MainPID -p ControlGroup move-car-sim.service
systemd-cgls --no-pager --user-unit move-car-sim.service

ROS_DOMAIN_ID=42 ros2 node list
ROS_DOMAIN_ID=42 ros2 lifecycle get /amcl
ROS_DOMAIN_ID=42 ros2 lifecycle get /controller_server
ROS_DOMAIN_ID=42 ros2 lifecycle get /planner_server
ROS_DOMAIN_ID=42 ros2 lifecycle get /bt_navigator
ROS_DOMAIN_ID=42 ros2 lifecycle get /collision_monitor
ROS_DOMAIN_ID=42 ros2 lifecycle get /map_server
ROS_DOMAIN_ID=42 ros2 topic info /clock
ss -ltnp | grep 11345

# 测试 ②：服务已 active 时重复 start
systemctl --user start move-car-sim.service
systemctl --no-pager --user show -p MainPID -p ActiveEnterTimestamp -p ExecMainStartTimestamp move-car-sim.service

# 测试 ③：正常 stop
systemctl --user stop move-car-sim.service
systemctl --no-pager --user show -p ActiveState -p SubState -p MainPID -p ControlGroup -p Result move-car-sim.service
systemd-cgls --no-pager --user-unit move-car-sim.service
ROS_DOMAIN_ID=42 ros2 node list
ROS_DOMAIN_ID=42 ros2 topic info /clock
ss -ltnp | grep 11345

# 测试 ④：重启后只对服务主进程注入 SIGKILL
systemctl --user start move-car-sim.service
kill -KILL 1624228
systemctl --no-pager --user show -p ActiveState -p SubState -p MainPID -p ControlGroup -p Result -p ExecMainCode -p ExecMainStatus move-car-sim.service
ROS_DOMAIN_ID=42 ros2 node list
ROS_DOMAIN_ID=42 ros2 topic info /clock
ss -ltnp | grep 11345

# 测试 ④：清理 failed 后重启，并验证后停止
systemctl --user reset-failed move-car-sim.service
systemctl --user start move-car-sim.service
systemctl --user stop move-car-sim.service
```

实际测试 ④ 使用的 MainPID 是 `1624228`；信号只发往该 PID，没有对进程组或服务 cgroup 直接发信号。

### 4.3 未执行的破坏性操作

- 未执行 `pkill`、`killall` 或按进程名批量杀进程。
- 未执行 `systemctl --user stop app-code-1445177.scope` 或其它 scope 级停止命令。
- 未执行任何 `ROS_DOMAIN_ID=0` 命令。
- 未发送导航目标、`/cmd_vel` 速度指令或 `/initialpose`。
- 未修改 AMCL 初始位姿或 `/local_plan` 时间戳。

### 4.4 安装与静态检查

```bash
install -m 0644 /home/leo/Documents/move_car/systemd/user/move-car-sim.service \
  /home/leo/.config/systemd/user/move-car-sim.service
chmod +x /home/leo/Documents/move_car/systemd/move-car-sim-run.sh
systemctl --user daemon-reload
systemctl --no-pager --user cat move-car-sim.service
bash -n /home/leo/Documents/move_car/systemd/move-car-sim-run.sh
systemd-analyze --user verify /home/leo/Documents/move_car/systemd/user/move-car-sim.service
```

## 5. 四项运行验证结果

| # | 验证项 | 结果 | 证据摘要 |
|---|---|---|---|
| ① | 服务正常启动 | **通过** | 18:27:46 `start` 返回 0；`active/running`；MainPID 1622196；cgroup 为 `move-car-sim.service`；10 s 内出现 `/amcl`、`/controller_server`、`/map_server`、`/planner_server`、`/bt_navigator`、`/gazebo`、`/rviz2`；6 个生命周期节点均 `active [3]`；`/clock` 发布者 1；11345 由本服务 `gzserver 1622255` 监听；日志出现三个 `Managed nodes are active` |
| ② | 重复 `start` 不会拉起第二套 | **通过** | 18:28:15 重复 `start` 返回 0；MainPID 仍为 1622196；`ExecMainStartTimestamp` 仍为 18:27:46；cgroup 进程数 9→9；`ros2 launch` 进程数 1→1；11345 gzserver 数 1→1；`/clock` 发布者仍为 1 |
| ③ | `stop` 后控制组无残留；再次启动前看不到本轮 `/amcl`、`/controller_server`、`/clock` 发布者 | **通过** | 18:28:29 `stop` 返回 0，耗时 11 s；`inactive/dead`、`Result=success`、MainPID 0、ControlGroup 空；9 个服务 PID 全部消失；11345 释放；DDS 刷新后 domain 42 节点为空，`/amcl`/`/controller_server` 不存在，`/clock` 为 Unknown topic |
| ④ | 仅对本服务模拟主进程异常退出，子进程被清理且可重新启动 | **通过** | 18:29:47 只对 MainPID 1624228 发 SIGKILL；2 s 内 `failed`、MainPID 0、ControlGroup 空、8 个子进程全部消失；`Result=signal`、`ExecMainCode=2`、`ExecMainStatus=9`；未自动重启；`/clock` 发布者 0、11345 释放；`reset-failed` 后 18:30:12 重启成功，MainPID 1625376，`/amcl` 与 `/controller_server` active，`/clock` 发布者 1；最终 stop 后再次无残留 |

**汇总：四项运行验证 4 项通过、0 项失败、0 项未验证。**

## 6. 各测试详情与关键日志

### 6.1 测试 ①：服务正常启动（通过）

```text
18:27:46  systemctl --user start move-car-sim.service  -> exit 0
ActiveState=active, SubState=running
MainPID=1622196
ControlGroup=/user.slice/user-1000.slice/user@1000.service/app.slice/move-car-sim.service
```

cgroup 内共 9 个进程（含主进程）：`ros2 launch 1622196`、`gzserver 1622255`、`gzclient 1622257`、`robot_state_publisher 1622259`、`collision_monitor 1622263`、`lifecycle_manager 1622265`、`nav2_container 1622267`、`cmd_vel_watchdog 1622269`、`rviz2 1622550`。

启动后 10 s 内已出现 `/amcl`、`/controller_server`、`/map_server`、`/planner_server`、`/bt_navigator`、`/behavior_server`、`/smoother_server`、`/velocity_smoother`、`/waypoint_follower`、`/gazebo`、`/rviz2` 等节点。生命周期检查：

```text
/amcl              active [3]
/controller_server active [3]
/planner_server    active [3]
/bt_navigator      active [3]
/collision_monitor active [3]
/map_server        active [3]
```

```text
ROS_DOMAIN_ID=42 ros2 topic info /clock -> Publisher count: 1
ss -ltnp | grep 11345 -> LISTEN ... gzserver,pid=1622255
```

journal 中出现 `lifecycle_manager_safety: Managed nodes are active`、`lifecycle_manager_localization: Managed nodes are active`、`lifecycle_manager_navigation: Managed nodes are active`；按 ERROR/CRITICAL 过滤无输出。

### 6.2 测试 ②：重复 start（通过）

```text
18:28:15  systemctl --user start move-car-sim.service  -> exit 0（服务已 active）
MainPID:                 1622196 -> 1622196
ExecMainStartTimestamp:  18:27:46 -> 18:27:46
cgroup 进程数:           9 -> 9
ros2 launch 进程数:      1 -> 1
11345 gzserver 数:       1 -> 1
/clock Publisher count:  1 -> 1
```

systemd 对已 active 的 `start` 是 no-op，没有创建第二个 `ros2 launch` 或第二个 `gzserver`。

### 6.3 测试 ③：stop 清理（通过）

```text
18:28:29  systemctl --user stop move-car-sim.service
exit=0, duration=11s
ActiveState=inactive, SubState=dead, Result=success
MainPID=0, ControlGroup=（空）
```

- 9 个服务 PID 全部消失；`systemd-cgls --user-unit move-car-sim.service` 返回 `Unit move-car-sim.service not found`。
- 11345 立即释放。
- `/clock` 先显示 `Publisher count: 0`，DDS 刷新后为 `Unknown topic '/clock'`。
- domain 42 节点列表在进程退出后短暂保留 Nav2 名称的 DDS 缓存，等待 10–20 s 后为空；`/amcl`、`/controller_server` 不再出现。

关键日志：

```text
18:28:29 [WARNING] [launch]: user interrupted with ctrl-c (SIGINT)
18:28:34 [ERROR] [component_container_isolated-7]: process failed to terminate '5' seconds
         after receiving 'SIGINT', escalating to 'SIGTERM'
18:28:39 [ERROR] [component_container_isolated-7]: process failed to terminate '10.0' seconds
         after receiving 'SIGTERM', escalating to 'SIGKILL'
18:28:39 [ERROR] [component_container_isolated-7]: process has died [pid 1622267, exit code -9]
18:28:40 systemd[2100]: Stopped MOVE_CAR simulation (sim_navigation.launch.py, ROS_DOMAIN_ID=42).
```

说明：对 `component_container_isolated` 的 SIGKILL 是 `ros2 launch` 在收到 SIGINT 后按自身 5 s/10 s 超时策略执行的，不是我手动发送的；全程没有 `pkill`。服务 unit 的 `TimeoutStopSec=30` 未触发，正常 stop 在 11 s 内完成。

### 6.4 测试 ④：主进程异常退出与重启（通过）

```text
18:29:19  systemctl --user start move-car-sim.service
18:29:19–18:29:39  就绪：MainPID=1624228，/amcl、/controller_server active [3]，
                   /clock Publisher count: 1，11345 gzserver 1624296
```

复核主进程：`/usr/bin/python3 /opt/ros/humble/bin/ros2 launch move_car_navigation sim_navigation.launch.py`，cgroup 为 `.../move-car-sim.service`。

```text
18:29:47  kill -KILL 1624228（只发该 PID）
t+2s:     ActiveState=failed, SubState=failed
          MainPID=0, ControlGroup=（空），8 个子进程全部消失
          Result=signal, ExecMainCode=2, ExecMainStatus=9
          /clock Publisher count: 0
          11345 free
```

journal 关键行：

```text
18:29:47 systemd[2100]: move-car-sim.service: Main process exited, code=killed, status=9/KILL
```

服务保持 `failed`，没有自动重启（`Restart=no`）。等待 DDS 刷新后 domain 42 节点为空、`/clock` 为 Unknown topic。

```text
18:30:12  systemctl --user reset-failed move-car-sim.service  -> exit 0
18:30:12  systemctl --user start move-car-sim.service         -> exit 0
18:30:32  重启就绪：MainPID=1625376，ActiveState=active
          /amcl active [3]，/controller_server active [3]
          /clock Publisher count: 1
          11345 gzserver 1625457
```

最终停止：

```text
18:30:38  systemctl --user stop move-car-sim.service
exit=0, duration=11s
ActiveState=inactive, SubState=dead, Result=success
MainPID=0, ControlGroup=（空）
9 个服务 PID 全部消失；11345 free；/clock Unknown topic；domain 42 节点为空
```

## 7. 静态验证

| 项目 | 命令 | 结果 |
|---|---|---|
| 包装脚本语法 | `bash -n systemd/move-car-sim-run.sh` | 通过（`bash -n: OK`） |
| unit 语法 | `systemd-analyze --user verify systemd/user/move-car-sim.service` | 通过（exit 0） |
| unit 加载 | `systemctl --no-pager --user show ...` | `LoadState=loaded`、`ActiveState=inactive`、`UnitFileState=disabled` |
| 关键 unit 属性 | `systemctl --no-pager --user show ...` | `KillMode=control-group`、`KillSignal=2`（SIGINT）、`TimeoutStopUSec=30s`、`Restart=no` |
| launch 参数解析 | `ros2 launch ... --show-args` | 通过（`gui`、`use_collision_monitor`、`map`、`rviz`） |
| 指南格式 | `git diff --check -- docs/02_技术文档/启动与操作指南.md` | 通过（exit 0） |

## 8. 关键日志与日志位置

| 日志 | 位置/命令 |
|---|---|
| systemd 服务日志 | `journalctl --user -u move-car-sim.service -b --no-pager` |
| 旧实例 stdout | `/tmp/move_car_ab_once_20261130_143756.log` |
| ROS 节点日志 | `~/.ros/log/latest/` |
| 服务状态/cgroup | `systemctl --no-pager --user status move-car-sim.service`；`systemd-cgls --no-pager --user-unit move-car-sim.service` |

### 8.1 旧实例身份与退出

```text
LOG FIRST LINE:
[INFO] [launch]: All log files can be found below
/home/leo/.ros/log/2026-11-30-14-37-56-990870-leozhang-1515662

ps: PID 1515662 STARTED Mon Nov 30 14:37:55 2026
    CMD /usr/bin/python3 /opt/ros/humble/bin/ros2 launch move_car_navigation
        sim_navigation.launch.py gui:=false rviz:=true

last write before exit:
2026-11-30 18:27:30.567239697 +0800 5494812 bytes
```

`kill -INT 1515662` 后主进程 12 s 内退出，6 个子进程全部消失；未对 scope 或进程组发送信号。

### 8.2 本服务启动

```text
18:27:47 [lifecycle_manager_safety]: Managed nodes are active
18:27:47 [lifecycle_manager_localization]: Managed nodes are active
18:27:53 [lifecycle_manager_navigation]: Managed nodes are active
```

### 8.3 正常停止的 launch 升级行为

```text
18:28:29 [WARNING] [launch]: user interrupted with ctrl-c (SIGINT)
18:28:34 [ERROR] [component_container_isolated-7]: process failed to terminate '5' seconds
         after receiving 'SIGINT', escalating to 'SIGTERM'
18:28:39 [ERROR] [component_container_isolated-7]: process failed to terminate '10.0' seconds
         after receiving 'SIGTERM', escalating to 'SIGKILL'
18:28:39 [ERROR] [component_container_isolated-7]: process has died [pid 1622267, exit code -9]
18:28:40 systemd[2100]: Stopped MOVE_CAR simulation (sim_navigation.launch.py, ROS_DOMAIN_ID=42).
```

这些 SIGTERM/SIGKILL 由 `ros2 launch` 自己发出，不是本次测试手动发送，也不是 `pkill`。

### 8.4 主进程异常退出

```text
18:29:47 systemd[2100]: move-car-sim.service:
         Main process exited, code=killed, status=9/KILL
```

2 s 后服务 `failed`、MainPID=0、ControlGroup 为空、8 个子进程全部消失；`Restart=no` 使其保持 failed，直到手动 `reset-failed` 后重新启动。

## 9. 注意事项与未覆盖项

1. **systemd 30 s 超时路径未单独注入。** 正常 stop 在 11 s 内完成，`TimeoutStopSec=30`/`SendSIGKILL=yes` 配置存在，但本次没有人为制造超过 30 s 的停止；第 ③ 项验证的是正常 stop 后无残留。
2. **关闭 RViz 窗口未单独做注入测试。** 服务默认启动 `gzclient` 与 `rviz2`，它们在同一 cgroup；文档已明确关闭 RViz 不等于停止服务。本次只验证了服务启动/停止时 RViz 随 cgroup 一起创建和清理，没有在运行中单独关闭 RViz 窗口后再发导航目标。
3. **DDS 节点列表有缓存延迟。** 服务 stop 后，`ros2 node list` 可能短时间仍显示 Nav2 名称；`/clock` 发布者、11345 端口和实际 PID 已先归零。判断清理以 `/clock` + 11345 + 进程/cgroup 为准，等待 10–20 s 后再看节点列表。
4. **本报告 B 部分（服务专项）未发送导航目标。** 导航验收见第 0 节及两份独立报告；服务专项测试没有发送 `/cmd_vel` 速度指令或 `/initialpose`。本次提交不再调整已跑通的导航参数，`nav2_params.yaml` 中的现有初始位姿配置按工作区原样提交；没有修改 `/local_plan` 时间戳。
5. **服务保持 disabled。** 测试结束后已停止服务，未 `enable`，登录不会自动启动；需要时按指南执行 `systemctl --user start`，或显式 `enable`。
6. **domain 0 未操作。** 所有 ROS 命令均带 `ROS_DOMAIN_ID=42`，未运行 domain 0 命令，未触碰实车相关进程。
7. **导航验收边界。** 2026-11-30 新鲜环境 A→B 2/2 只代表该场景；NAV-10R 的 T01/T02 FAIL、T03–T10 NOT_RUN 不得写成通过；动态障碍、封路、超时/异常停车、RViz2 显示验收、实车和视觉均未完成。

## 10. 结论

- **导航基准：** 2026-11-28 SIM-S5 11/11 SUCCEEDED；2026-11-30 新鲜环境 A→B 2/2 PASS。2026-11-30 NAV-10R 未通过/未完成（T01/T02 FAIL，T03–T10 NOT_RUN），不能写成导航通过。
- **服务专项四项全部通过：** ① 服务正常启动；② 重复 `start` 不拉起第二套；③ `stop` 后控制组无残留且 domain 42 无 `/amcl`、`/controller_server`、`/clock` 发布者；④ 仅对本服务主进程注入异常退出后子进程被清理且可重新启动。
- 旧实例按授权处理：先复核 PID 1515662 的启动时间、完整命令、cgroup、stdout、环境和日志首行 PID，确认不是 PID 复用；只发送一次 SIGINT，主进程 12 s 内退出，未停止 VS Code scope，未使用 `pkill`，未影响 domain 0。
- 测试结束后服务已停止：`inactive`/`disabled`，MainPID=0，ControlGroup 为空；domain 42 节点为空、`/clock` 为 Unknown topic、11345 空闲，无本服务残留进程。
- 本次未再调整已跑通的导航参数；工作区现有 `nav2_params.yaml`（含初始位姿配置）按原样提交，未修改 `/local_plan` 时间戳。



