#!/usr/bin/env bash
#
# MOVE_CAR 仿真服务的启动包装脚本。
#
# 只做三件事：
#   1. 加载 ROS 2 Humble 与工作空间安装环境；
#   2. 强制仿真 domain 42 / Gazebo 11345，避免与实车 domain 0 混用；
#   3. exec 现有 sim_navigation.launch.py，不复制 launch 逻辑。
#
# 本脚本不负责杀进程、不按进程名清理；停止由 systemd 服务控制组完成。

set -e

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROS_SETUP="${ROS_SETUP:-/opt/ros/humble/setup.bash}"
WS_SETUP="${WS_SETUP:-${REPO_ROOT}/ros2_ws/install/setup.bash}"

if [[ ! -r "${ROS_SETUP}" ]]; then
    echo "ERROR: ROS setup not found or not readable: ${ROS_SETUP}" >&2
    exit 1
fi

if [[ ! -r "${WS_SETUP}" ]]; then
    echo "ERROR: workspace setup not found or not readable: ${WS_SETUP}" >&2
    echo "       Build the workspace first: cd ${REPO_ROOT}/ros2_ws && colcon build --symlink-install" >&2
    exit 1
fi

# shellcheck disable=SC1090
source "${ROS_SETUP}"
# shellcheck disable=SC1090
source "${WS_SETUP}"

# 仿真固定使用 domain 42；launch 内部也会再次 SetEnvironmentVariable。
# 不允许继承实车 domain 0 的 ROS_DOMAIN_ID。
export ROS_DOMAIN_ID=42
export GAZEBO_MASTER_URI="${GAZEBO_MASTER_URI:-http://127.0.0.1:11345}"
export ROS_LOG_DIR="${ROS_LOG_DIR:-${HOME}/.ros/log}"
mkdir -p "${ROS_LOG_DIR}"

cd "${REPO_ROOT}/ros2_ws"

# exec 让 ros2 launch 成为服务主进程，systemd 的 SIGINT/超时清理直接作用于它。
exec ros2 launch move_car_navigation sim_navigation.launch.py "$@"
