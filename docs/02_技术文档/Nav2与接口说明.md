# Nav2 与接口说明

- 状态：active（接口/配置说明）
- 更新时间：2026-11-25
- 说明：本页记录当前仿真配置和已知风险；是否为运行事实以 `03_测试记录/` 为准。

## 1. 仿真话题链

```text
Nav2 controller_server
  └─ /cmd_vel_nav
      └─ velocity_smoother
          └─ /cmd_vel
              ├─ collision_monitor
              │     └─ /cmd_vel_safe
              └─ topic_tools relay（Collision Monitor 关闭时）
                    └─ /cmd_vel_safe
                        └─ Gazebo diff_drive
```

| 接口 | 类型 | 当前配置/发布者 | 说明 |
|---|---|---|---|
| `/cmd_vel` | `geometry_msgs/msg/Twist` | velocity_smoother、behavior_server、teleop/脚本 | 仿真中不是底盘直接订阅 |
| `/cmd_vel_nav` | `Twist` | controller_server | Humble bringup remap |
| `/cmd_vel_safe` | `Twist` | collision_monitor（或 relay） | 差速插件通过 remap 订阅 |
| `/odom` | `nav_msgs/msg/Odometry` | Gazebo diff_drive | 配置 30 Hz；`odom`→`base_footprint`；来源参数未显式设置 |
| `/scan` | `sensor_msgs/msg/LaserScan` | Gazebo ray | 配置 10 Hz、`laser_link`、0.12–8.0 m；历史记录实测约 9.98 Hz |
| `/imu/data` | `sensor_msgs/msg/Imu` | Gazebo IMU | 当前无导航消费者；frame 代码/记录存在不一致 |
| `/map` | `nav_msgs/msg/OccupancyGrid` | map_server | 当前地图入口 `room_manual_v1.yaml` |
| `/local_costmap/costmap` | `OccupancyGrid` | local_costmap | frame 应为 `odom` |
| `/global_costmap/costmap` | `OccupancyGrid` | global_costmap | frame 应为 `map` |
| `/plan` / `/local_plan` | `nav_msgs/msg/Path` | planner/controller | 有导航任务时才有实际路径 |
| `/amcl_pose` | `PoseWithCovarianceStamped` | AMCL | 需要初始位姿和定位收敛 |

## 2. TF 结构

```text
map → odom → base_footprint → base_link → laser_link
                                      ├── imu_link
                                      ├── caster_link
                                      └── left/right_wheel_link
```

- `map→odom`：AMCL 或 SLAM Toolbox；不应同时运行两个发布者。
- `odom→base_footprint`：仿真 Gazebo diff_drive；实车应由底盘驱动发布，不能重复。
- `base_footprint→base_link`、`base_link→laser_link`：`robot_state_publisher`。
- 当前仿真没有 `joint_state_publisher`；轮子 TF 由 Gazebo diff_drive 发布。加入 joint_state_publisher 时要检查轮子 TF 是否重复。
- 运行态重复风险必须用 `tf2_monitor`/`view_frames` 再确认；历史阶段 0 只做了 `tf2_echo`。

## 3. 当前 Nav2 配置要点

以下为配置文件的**当前值**，不是运行通过结论。修改前先看 `03_测试记录/` 和 `04_问题与决策/问题跟踪.md`。

| 组件 | 当前配置 | 已知风险/待确认 |
|---|---|---|
| Planner | `nav2_navfn_planner/NavfnPlanner`，tolerance 0.5，allow_unknown true | 动态障碍是否被全局代价地图标记未重验 |
| Controller | 20 Hz，failure_tolerance 0.3，goal 0.05 m / 0.05 rad | 目标容差偏紧；与 AMCL 1.0 s 容差矛盾 |
| DWB | 0.20 m/s，1.0 rad/s；vx/vtheta 10/10；sim_time 1.5；`trans_stopped_velocity 0.25` | 0.25 > 0.20；采样/预测时间偏小；与底盘加速能力不一致 |
| Global costmap | rolling=false，static+obstacle+inflation；robot_radius 0.15；inflation 0.30/3.0 | 箱子/动态障碍标记需运行确认 |
| Local costmap | 5×5 m，obstacle+inflation；robot_radius 0.15；inflation 0.22/1.0 | 与全局膨胀不一致；无 static layer |
| AMCL | `base_footprint`/`odom`/`map`，max_beams 60，laser_max_range 100，transform_tolerance 1.0 | 100 m 对 8 m 雷达偏大；1.0 s 容差偏大 |
| Velocity smoother | 0.20/1.0，max_accel 2.5，timeout 1.0 | 与底盘 `max_wheel_acceleration 1.0` 不一致 |
| Collision Monitor | Slow 0.35–0.70 m、ratio 0.6；Approach ±0.11/±0.12、1.0 s | 减速/停车覆盖存在间隙；会静默修改 `/cmd_vel_safe` |
| Map server | 当前 launch 指向 `room_manual_v1.yaml` | 旧 `room.yaml` 仍存在，需确认不误用 |

### 已记录的配置风险（不是已确认根因）

- 目标容差 0.05 m/0.05 rad 过紧；
- `trans_stopped_velocity 0.25` 大于 `max_vel_x 0.20`；
- 全局/局部膨胀不一致（0.30 vs 0.22）；
- AMCL `transform_tolerance 1.0` 与 0.05 m 目标容差矛盾；
- Collision Monitor 的 Slow/Approach 覆盖不连续；
- 底盘没有命令超时/看门狗；
- `robot_radius 0.15` 与实际矩形足迹/外接圆的关系未重新实测。

这些问题必须在测试记录中逐项验证，不能凭本页直接改参数。

## 4. 实车接口（历史线索，待实车复核）

| 项 | 历史记录 | 当前处理 |
|---|---|---|
| 实车节点 | `/fishbot_motion_control` 在 domain 0，声明 `/odom`、`/imu` | 待实车确认 |
| IMU | 实车是 `/imu`，方案目标是 `/imu/data` | 待确认 remap 或驱动改名 |
| `/scan` | 当时没有 | 待安装/驱动确认 |
| `/cmd_vel` | 实车节点订阅 `/cmd_vel` | 待确认与 Nav2 输出对接 |
| domain | 仿真 42，实车 0 | 启动前必须确认 |
| 轮径/轮距/雷达 | 教学模型/发货资料/固件默认多套值 | 待实测；见问题跟踪 |

## 5. 安全层

- Collision Monitor 当前位于 `cmd_vel` 与底盘之间；Nav2 不知道它是否把速度置零。
- 如果 `/cmd_vel` 有输出而 `/cmd_vel_safe` 为零，优先检查安全层；不要先归因于 DWB。
- 底盘没有独立命令超时；导航/安全节点异常时的“自动停车”尚未在底盘层验证。
- 实车必须有物理急停，视觉不能替代雷达安全层。

## 6. 相关链接

- [系统架构](系统架构.md)
- [启动与操作指南](启动与操作指南.md)
- [当前状态](../01_项目管理/当前状态.md)
- [测试记录索引](../03_测试记录/README.md)
- [问题跟踪](../04_问题与决策/问题跟踪.md)
- [第一轮运行验证清单](../05_测试方法/第一轮运行验证清单.md)
