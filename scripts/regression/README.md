# MOVE_CAR 导航回归测试工具

一个带简单窗口的小工具：点一下“开始测试”，就会按顺序跑完 11 条导航用例，
显示进度和结果，并在 `reports/` 下生成一份独立报告。

> 只用于 Gazebo 仿真，不控制真实机器人。

## 1. 这个工具能做什么

- 自动跑 **11 次导航回归**：
  - 第一阶段：固定起点→固定目标，3 次；
  - 第二阶段：多起点、多目标，8 次。
- 每条用例自动完成：摆位 → 设置初始位姿 → 路径预检 → 导航 → 记录结果。
- 记录：Action 状态、耗时、终点误差、朝向误差、定位误差、Recovery、
  三段速度（`/cmd_vel` → `/cmd_vel_safe` → `/cmd_vel_final`）统计。
- 每次运行生成独立报告，**不会覆盖**以前的报告。

## 2. 一键启动

```bash
cd <项目根目录>/scripts/regression
./start.sh
```

`start.sh` 会自动：定位项目根目录、加载 `/opt/ros/humble/setup.bash`、
加载 `ros2_ws/install/setup.bash`、设置 `ROS_DOMAIN_ID=42` 与
`GAZEBO_MASTER_URI=http://127.0.0.1:11345`，然后打开窗口。

脚本用自身位置定位文件，**在哪个目录执行都可以**，例如：

```bash
/home/leo/Documents/move_car/scripts/regression/start.sh
```

前提（脚本不会替你启动）：

1. MOVE_CAR 仿真已启动（Gazebo + Nav2），例如：
   ```bash
   cd <项目根目录>/ros2_ws
   source install/setup.bash
   ros2 launch move_car_navigation sim_navigation.launch.py gui:=false rviz:=true
   ```
2. 机器人已定位（`map` 帧存在，AMCL 正常）。

## 3. 开始和停止测试

- 点 **开始测试**：按用例顺序执行，窗口实时显示日志、`进度 n/11`、通过/失败数。
- 点 **停止测试**：会**先取消当前导航目标**并等待机器人停下（日志里会记录
  `|cmd_vel_final|`），未执行的用例记为“跳过”。
- 测试进行中关闭窗口会弹确认框，同样先取消目标再退出。

一次运行结束后，“报告:” 一行会显示本次报告路径。

## 4. 查看测试报告

每次运行会在 `scripts/regression/reports/<时间戳>/` 下生成：

| 文件 | 内容 |
|---|---|
| `report.md` | 汇总、逐条结果、速度链统计、失败/跳过原因、最终 PASS/FAIL |
| `results.csv` | 每条用例的结构化结果（便于表格软件打开） |
| `execution.log` | 本次运行的完整日志 |

判定规则：**只要有一条失败、跳过或预检不通过，报告就是 FAIL。**

## 5. 接口自检（不动机器人）

先确认环境与接口都正常，再跑正式测试：

```bash
cd <项目根目录>/scripts/regression
./start.sh --check-interfaces
```

（等价于 `python3 run.py --check-interfaces`，需先自行 `source` 两个 setup.bash。）

会检查：Gazebo 真值是否可读、两个 Action 服务是否可用、
`/scan` `/amcl_pose` `/odom` `/cmd_vel*` 是否有发布者、`map→base_footprint` 是否可用、
当前是否有活动导航目标，以及用例条数。**全程只读，不移动机器人。**

## 6. 增加新的测试用例

编辑 `tests.yaml`，在对应套件的 `cases:` 下追加一条即可：

```yaml
      - id: G4-a
        name: 新增用例示例
        start: {x: 0.70, y: 0.00, yaw: 0.0}
        goal:  {x: 1.20, y: 0.60, yaw: 0.0}
```

注意事项：

- 坐标必须落在自由空间，并给机器人（半径 0.15 m）留足余量；
- **不要**使用历史已判定不安全的目标：(1.50, 0.00)、(1.30, 0.30)、(1.40, -0.30)；
- 新用例会自动计入总数与报告；工具开始前会做路径预检，
  路径穿障或贴得太近的用例会被记为 SKIP，不会强行执行。

## 7. 扩展新的测试类型

目前只实现了 `navigation`。新增类型（例如动态障碍、急停、限速、定位）
不需要改窗口，按两步做：

1. 在 `run.py` 里写一个执行函数，并用注册表登记类型名：

   ```python
   @register_case_runner('dynamic_obstacle')
   def run_dynamic_obstacle_case(self, idx, total, case):
       ...
       return {'id': ..., 'result': 'PASS' | 'FAIL' | 'SKIP',
               'reason': ..., 'chain': {}, 'path': {}}
   ```

2. 在 `tests.yaml` 里加一个套件：

   ```yaml
   tests:
     - name: dynamic_obstacle_regression
       enabled: true
       type: dynamic_obstacle
       cases:
         - id: D1
           ...
   ```

未登记的类型不会被误执行，会显示 `SKIP（未实现的测试类型: xxx）`。

## 8. 常见问题

| 现象 | 处理 |
|---|---|
| `[错误] 找不到 .../install/setup.bash` | 先在 `ros2_ws` 下 `colcon build` |
| `[错误] rclpy 不可用` | 检查 `/opt/ros/humble/setup.bash` 是否存在、是否安装 ROS 2 Humble |
| 提示“未检测到 gzserver 进程” | 先启动 MOVE_CAR 仿真与 Nav2（脚本不会自动启动） |
| 预检失败 / 用例 SKIP | 看窗口日志与 `execution.log`，常见原因是 AMCL 未定位或路径预检不通过 |
| 预检提示 “/scan 没有 publisher” | 多半是仿真刚启动、DDS 发现还没完成：等几秒重试；可先跑一次 `./start.sh --check-interfaces` 预热 |
| 报告是 FAIL | 打开 `report.md` 的“失败 / 跳过详情”一节 |
