#!/usr/bin/env bash
# MOVE_CAR 导航回归测试工具 —— 一键启动脚本
#
# 用法：
#   ./start.sh                     打开测试 GUI
#   ./start.sh --check-interfaces  只做接口自检（不运动）
#
# 说明：本脚本只加载环境并启动 GUI；不会启动/重启 Gazebo、Nav2，
#       不会发布导航目标或速度指令，也不会修改任何配置。

set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

ROS_SETUP="/opt/ros/humble/setup.bash"
WS_SETUP="${PROJECT_ROOT}/ros2_ws/install/setup.bash"
RUN_PY="${SCRIPT_DIR}/run.py"
TESTS_YAML="${SCRIPT_DIR}/tests.yaml"

fail() {
    echo "[错误] $*" >&2
    exit 1
}

info() {
    echo "[信息] $*"
}

# 1) 必要文件检查
[ -f "$RUN_PY" ] || fail "找不到 ${RUN_PY}"
[ -f "$TESTS_YAML" ] || fail "找不到 ${TESTS_YAML}"
[ -f "$ROS_SETUP" ] || fail "找不到 ROS 2 Humble 环境：${ROS_SETUP}（请先安装 ROS 2 Humble）"
[ -f "$WS_SETUP" ] || fail "找不到工作区环境：${WS_SETUP}（请先在 ros2_ws 下 colcon build）"
command -v python3 >/dev/null 2>&1 || fail "找不到 python3"

# 2) 加载 ROS 与工作区环境（ROS 脚本对未定义变量敏感，临时关闭 nounset）
set +u
# shellcheck disable=SC1090
source "$ROS_SETUP" || fail "加载 ${ROS_SETUP} 失败"
# shellcheck disable=SC1090
source "$WS_SETUP" || fail "加载 ${WS_SETUP} 失败"

python3 -c "import rclpy" >/dev/null 2>&1 || fail "rclpy 不可用，ROS 环境未正确加载"

# 3) 固定域与 Gazebo 地址（与项目现有仿真一致）
export ROS_DOMAIN_ID=42
export GAZEBO_MASTER_URI=http://127.0.0.1:11345

# 4) 提示信息
echo "=============================================="
echo " MOVE_CAR 导航回归测试工具"
echo "  项目根目录        : ${PROJECT_ROOT}"
echo "  ROS_DISTRO        : ${ROS_DISTRO:-<未设置>}"
echo "  ROS_DOMAIN_ID     : ${ROS_DOMAIN_ID}"
echo "  GAZEBO_MASTER_URI : ${GAZEBO_MASTER_URI}"
echo "=============================================="

if ! pgrep -f "gzserver" >/dev/null 2>&1; then
    info "未检测到 gzserver 进程：请先启动 MOVE_CAR 仿真与 Nav2。"
    info "本脚本不会自动启动或重启 Gazebo / Nav2。"
fi

# 4.5) 环境门禁：未通过“初始化验收”则禁止进入测试
#      判据见 scripts/testing/init_env.sh verify（五项门禁 + 残留目标）
#      需要跳过时显式设置 MOVE_CAR_SKIP_INIT=1
if [ -z "${MOVE_CAR_SKIP_INIT:-}" ]; then
    info "执行环境门禁：scripts/testing/init_env.sh verify"
    if ! "${PROJECT_ROOT}/scripts/testing/init_env.sh" verify; then
        fail "环境未通过初始化验收，已阻止进入测试（修好后重试；或 MOVE_CAR_SKIP_INIT=1 显式跳过）"
    fi
fi

# 5) 启动（参数透传，例如 --check-interfaces）
exec python3 "$RUN_PY" "$@"
