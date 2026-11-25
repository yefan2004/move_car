# 官方项目分析

分析来源：/home/leo/Documents/fishbot/src

## 1. 仿真启动链

正式入口：fishbot_description/launch/gazebo.launch.py

启动组成：

gazebo.launch.py
├── 启动Gazebo并加载fishbot.world
├── spawn_entity.py读取fishbot_gazebo.urdf并生成机器人
└── robot_state_publisher读取URDF并发布机器人TF

使用的URDF：fishbot_gazebo.urdf

使用的World：fishbot.world

入口安装证据：

`fishbot_description/setup.py` 将 `launch/*.launch.py` 安装到
`share/fishbot_description/launch/`，因此构建并source工作空间后，
可以通过 `ros2 launch fishbot_description gazebo.launch.py` 启动。

启动动作：

- `ExecuteProcess` 启动Gazebo并加载 `fishbot.world`；
- `spawn_entity.py` 读取 `fishbot_gazebo.urdf` 并生成机器人；
- `robot_state_publisher` 读取URDF并发布机器人TF。

package='gazebo_ros',
executable='spawn_entity.py'

package='robot_state_publisher',
executable='robot_state_publisher'

## 2. 底盘数据链

/cmd_vel
→ libgazebo_ros_diff_drive.so
→ left_wheel_joint和right_wheel_joint
→ Gazebo物理引擎驱动机器人运动
→ 发布/odom
→ 发布odom → base_footprint TF

差速插件库：`libgazebo_ros_diff_drive.so`

插件实例名：`diff_drive`

左右轮关节：

- `left_wheel_joint`
- `right_wheel_joint`

里程计Topic：`/odom`

里程计TF：`odom → base_footprint`

## 3. 激光数据链

Gazebo ray传感器
→ libgazebo_ros_ray_sensor.so
→ /scan
→ sensor_msgs/msg/LaserScan
→ frame_id=laser_link

Topic：`/scan`

消息类型：`sensor_msgs/msg/LaserScan`

消息Frame：`laser_link`

## 4. TF关系


| **父Frame**       | **子Frame**       | **发布者**                 |
| ---------------- | ---------------- | ----------------------- |
| `odom`           | `base_footprint` | 差速插件                    |
| `base_footprint` | `base_link`      | `robot_state_publisher` |
| `base_link`      | `laser_link`     | `robot_state_publisher` |
| `base_link`      | `imu_link`       | `robot_state_publisher` |


## 5. 关键参数

- 几何轮距：0.20 m
- 插件轮距：0.20 m
- 几何轮径：0.064 m
- 插件轮径：0.065 m
- 激光频率：10 Hz
- 激光范围：0.12～3.5 m
- 激光采样数：360



## 6. 真实故障场景



### 小车直行正常，但旋转角度持续不准确

可能原因：
轮距、轮径配置不正确
URDF几何与插件参数是否一致
轮胎打滑

检查证据：看urdf里面的这两行

0.2
0.065

最小验证方法：
让机器人原地旋转固定时间
→ 记录Gazebo实际朝向
→ 记录/odom朝向
→ 比较误差是否稳定重复

Gazebo和 /odom 都少转：优先怀疑运动学参数或控制效果；

Gazebo转得正确，但 /odom 不正确：优先检查里程计计算和Frame；

每次误差随机变化：考虑打滑、物理接触或仿真时间稳定性。

可能影响：
旋转里程计持续不准
→ SLAM匹配困难和地图重影
→ AMCL定位修正压力增加
→ Nav2转弯及目标朝向误差
→ 现场需要人工接管或重复调试

## 7. 值得思考的问题

1. 几何轮径与插件轮径不一致会产生什么影响？

小车直行正常，但旋转角度持续不准确
2. laser_joint与传感器内部pose都有Z偏移，实际测量原点在哪里？
根据URDF配置推导：

- `base_link → laser_link` 的Z偏移为 `0.075 m`；
- 激光传感器相对 `laser_link` 的内部Pose又有 `0.075 m`；
- 因此传感器射线原点相对 `base_link` 的配置推导高度约为 `0.15 m`；
- 但激光消息的 `frame_id` 仍配置为 `laser_link`。

这只是根据URDF的配置推导，尚未通过Gazebo坐标或实际测量验证。
需要后续确认传感器采样原点与 `laser_link` Frame之间是否存在偏移影响。
3. 官方IMU发布/imu，项目目标是/imu/data，应该在哪一层统一接口？
官方配置输出 /imu；当前项目目标接口是 /imu/data。
后续应在项目集成层通过remap或接口配置统一，而不是直接改写官方参考文件。

## 8. 参考与自行维护边界

参考官方项目：

- Gazebo启动方式；
- 差速、IMU和激光插件配置思路；
- Topic、TF及模型参数组织方式。

当前项目自行维护：

- `move_car_description` 中的机器人模型和TF；
- `move_car_simulation` 中的仿真Launch、World和安全控制链；
- 当前项目的接口统一、参数调整和测试记录。

官方参考功能不能直接表述为个人从零开发的功能。
