#!/usr/bin/env bash
# MOVE_CAR 环境初始化与验收脚本（只处理 ROS_DOMAIN_ID=42）
#
# 用法：
#   scripts/testing/init_env.sh stop      停止旧环境（仅域 42；归属无法确认则中止，不误杀）
#   scripts/testing/init_env.sh check     只读盘点（进程 / 节点 / 端口 / 共享内存段归属）
#   scripts/testing/init_env.sh start     gui:=true rviz:=true 启动，等容器/节点就绪，并自动设置初始位姿
#   scripts/testing/init_env.sh pose      单独执行初始位姿“发-验闭环”（最多 5 次，命中即停）
#   scripts/testing/init_env.sh verify    五项门禁 + 残留目标检查（退出码：0=完整通过；1=检查失败；3=检查未完成）
#   scripts/testing/init_env.sh all       stop + start（含自动初始位姿），随后可直接 verify
#
# 选项：
#   --headless          跳过 Gazebo GUI 窗口检查（无图形环境时使用）
#   --no-pose           start 时不自动发布初始位姿（改为人工发布）
#   --clean-orphan-shm  仅删除“没有任何进程映射”的 /dev/shm/fastrtps_* 段（默认只报告，不删除）
#
# 约定：本脚本不会发送导航目标或速度指令；不会终止归属不明或非本域进程。
#       stop 的收尾顺序是 SIGINT → SIGTERM → SIGKILL；SIGKILL 仅作用于已通过归属校验
#       （ROS_DOMAIN_ID=42 且工作空间/命令行含 move_car）的进程，归属不明一律只报告。
#       start/pose 会向 /initialpose 发布 (0.70, 0.00, yaw 0)，并以“接收证据(L1)+生效证据(L2)”验收。
set -uo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ROS_SETUP="/opt/ros/humble/setup.bash"
WS_SETUP="${PROJECT_ROOT}/ros2_ws/install/setup.bash"
DOMAIN=42
MASTER_URI="http://127.0.0.1:11345"
LAUNCH_ARGS=(move_car_navigation sim_navigation.launch.py gui:=true rviz:=true)
HEADLESS=0
CLEAN_SHM=0
WITH_POSE=1          # start 后自动设置初始位姿（--no-pose 关闭）
POSE_X=0.70          # 与 nav2_params.yaml 中 amcl.initial_pose 一致
POSE_Y=0.00
POSE_YAW=0.00
LOG_FILE="/tmp/move_car_nav_$(date +%Y%m%d_%H%M%S).log"
CAND_PATTERNS=(
  "sim_navigation.launch.py" "gzserver" "gzclient" "rviz2"
  "component_container_isolated" "nav2_lifecycle_manager/lifecycle_manager"
  "collision_monitor" "cmd_vel_watchdog" "robot_state_publisher" "spawn_entity.py"
)

info() { printf '[信息] %s\n' "$*"; }
warn() { printf '[警告] %s\n' "$*"; }
err()  { printf '[错误] %s\n' "$*" >&2; }
die()  { err "$*"; exit 1; }

parse_args() {
  for a in "$@"; do
    case "$a" in
      --headless) HEADLESS=1 ;;
      --clean-orphan-shm) CLEAN_SHM=1 ;;
      --no-pose) WITH_POSE=0 ;;
    esac
  done
}

ros_env() {
  export ROS_DOMAIN_ID="$DOMAIN"
  export GAZEBO_MASTER_URI="$MASTER_URI"
  # ROS 2 的 setup.bash 会引用未定义变量，临时关闭 nounset（与 scripts/regression/start.sh 一致）
  set +u
  [ -f "$ROS_SETUP" ] && . "$ROS_SETUP" >/dev/null 2>&1
  [ -f "$WS_SETUP" ] && . "$WS_SETUP" >/dev/null 2>&1
  set -u
  return 0
}

# 归属判定：0=本项目(域42)  1=非本项目(跳过)  2=无法确认(必须中止)
classify_pid() {
  local pid="$1" env cmd
  [ -r "/proc/$pid/environ" ] && [ -r "/proc/$pid/cmdline" ] || return 2
  env="$(tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null)" || return 2
  cmd="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null)" || return 2
  [ -n "$env" ] || return 2

  # 明确的其它项目：FishBot（域 77）绝不触碰
  case "$env" in *ROS_DOMAIN_ID=77*|*fishbot*) return 1 ;; esac
  case "$cmd" in *fishbot*) return 1 ;; esac

  # 本项目证明：域 42（或本项目 launch 进程）+ 工作空间/命令行含 move_car
  case "$env$cmd" in
    *move_car*)
      case "$env" in
        *ROS_DOMAIN_ID=$DOMAIN*) return 0 ;;
      esac
      case "$cmd" in
        *sim_navigation.launch.py*) return 0 ;;
      esac
      ;;
  esac

  # 域 0 等其它域：不是我们要处理的
  case "$env" in *ROS_DOMAIN_ID=*) return 1 ;; esac
  # 域未设置但带有本项目路径：视为域 0 的其它进程，跳过
  case "$env$cmd" in *move_car*) return 1 ;; esac
  return 1
}

# 扫描候选进程 PID（排除自身与父 shell）
scan_pids() {
  local d p cmd pat
  for d in /proc/[0-9]*; do
    p="${d#/proc/}"
    [ "$p" = "$$" ] && continue
    [ "$p" = "${PPID:-0}" ] && continue
    [ -r "$d/cmdline" ] || continue
    cmd="$(tr '\0' ' ' < "$d/cmdline" 2>/dev/null)"
    case "$cmd" in *init_env.sh*) continue ;; esac
    for pat in "${CAND_PATTERNS[@]}"; do
      case "$cmd" in *"$pat"*) echo "$p"; break ;; esac
    done
  done
}

port_owner() {
  # 输出监听 11345 的 pid（取不到则为空）
  ss -ltnp 2>/dev/null | awk '/:11345 /{print}' | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2
}


alive_owned() {
  # 仍存活的“本项目（域 42）”进程 PID
  local p rc
  while read -r p; do
    [ -n "$p" ] || continue
    classify_pid "$p"; rc=$?
    [ "$rc" -eq 0 ] && echo "$p"
  done < <(scan_pids)
}

wait_no_owned() {  # $1=超时秒；返回 0 表示已无本项目进程
  local limit="$1" t=0
  while [ "$t" -lt "$limit" ]; do
    [ -z "$(alive_owned)" ] && return 0
    sleep 1
    t=$((t + 1))
  done
  [ -z "$(alive_owned)" ]
}

cmd_stop() {
  info "=== 停止 MOVE_CAR 旧环境（仅 ROS_DOMAIN_ID=$DOMAIN）==="
  local p rc
  local -a own=() unknown=() foreign=()

  while read -r p; do
    [ -n "$p" ] || continue
    classify_pid "$p"; rc=$?
    case "$rc" in
      0) own+=("$p") ;;
      2) unknown+=("$p") ;;
      *) foreign+=("$p") ;;
    esac
  done < <(scan_pids)

  for p in "${foreign[@]:-}"; do
    [ -n "$p" ] || continue
    info "跳过（非本域/其它项目）: pid=$p $(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | cut -c1-70)"
  done

  if [ "${#unknown[@]}" -gt 0 ]; then
    err "以下进程无法确认归属，按规则不终止："
    for p in "${unknown[@]}"; do
      printf '  pid=%s  %s\n' "$p" "$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | cut -c1-110)"
    done
    die "已停止清理（不允许为清理 MOVE_CAR 而误杀其它 ROS 进程）。请人工确认归属后重试。"
  fi

  if [ "${#own[@]}" -eq 0 ]; then
    info "没有发现本项目进程。"
  else
    info "识别到本项目进程 ${#own[@]} 个："
    for p in "${own[@]}"; do
      printf '  pid=%s  %s\n' "$p" "$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | cut -c1-95)"
    done
    local launch_pid=""
    for p in "${own[@]}"; do
      case "$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null)" in
        *sim_navigation.launch.py*) launch_pid="$p" ;;
      esac
    done
    if [ -n "$launch_pid" ]; then
      info "SIGINT -> launch pid=$launch_pid（等待其自行收尾）"
      kill -INT "$launch_pid" 2>/dev/null
    fi
    if wait_no_owned 30; then
      info "本项目进程已全部退出。"
    else
      for p in $(alive_owned); do
        info "SIGTERM -> pid=$p"
        kill -TERM "$p" 2>/dev/null
      done
      if wait_no_owned 10; then
        info "本项目进程已全部退出（TERM 阶段）。"
      else
        # 最后一级：INT/TERM 均无效时，仅对“已确认归属本项目”的进程强制结束
        for p in $(alive_owned); do
          warn "SIGKILL -> pid=$p（INT/TERM 无效，且已通过归属校验：域 42 + move_car）"
          kill -KILL "$p" 2>/dev/null
        done
        if wait_no_owned 10; then
          info "本项目进程已全部退出（SIGKILL 阶段）。"
        else
          err "仍有本项目进程未退出："
          for p in $(alive_owned); do
            printf '  pid=%s  %s\n' "$p" "$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | cut -c1-95)"
          done
          die "停止失败：即使 SIGKILL 后仍有残留，请人工处理后再启动。"
        fi
      fi
    fi
  fi

  local po
  po="$(port_owner)"
  if [ -n "$po" ]; then
    classify_pid "$po"; rc=$?
    if [ "$rc" -eq 0 ]; then
      die "Gazebo master 11345 仍被本项目进程占用（pid=$po），旧环境未清理干净。"
    else
      warn "Gazebo master 11345 被非本项目进程占用（pid=$po）；未触碰该进程，启动可能冲突。"
    fi
  else
    info "Gazebo master 11345 已释放。"
  fi

  ros_env
  # 注意：必须区分“查询成功且为空”与“查询失败（daemon/超时）”。
  # 旧写法把失败当成空列表，会误判为清理完成。
  local i nodes="" verified=0 qfail=0
  for i in $(seq 1 10); do
    if nodes="$(timeout 10 ros2 node list 2>/dev/null)"; then
      if [ -z "$nodes" ]; then verified=1; break; fi
    else
      qfail=$((qfail + 1))
    fi
    sleep 1
  done
  if [ "$verified" -ne 1 ]; then
    if [ -n "$nodes" ]; then
      err "ROS_DOMAIN_ID=$DOMAIN 仍有节点存活："
      printf '%s\n' "$nodes" | sed 's/^/  /'
      die "旧环境未清理干净（若为发现延迟，请稍后重试 stop）。"
    fi
    die "ros2 node list 连续失败 ${qfail} 次：无法确认域内是否还有节点，不能当作“已清空”"
  fi
  info "ROS_DOMAIN_ID=$DOMAIN 已无节点（查询成功且为空）；活动导航目标随 action 服务停止而消失。"
  info "=== stop 完成 ==="
}

shm_report() {
  info "--- /dev/shm fastrtps 段归属（只读；默认不删除）---"
  declare -A owners=()
  local d p line b
  for d in /proc/[0-9]*; do
    p="${d#/proc/}"
    [ -r "$d/maps" ] || continue
    while IFS= read -r line; do
      b="$(printf '%s' "$line" | grep -oE 'fastrtps_[A-Za-z0-9_]+' | head -1)"
      [ -n "$b" ] && owners["$b"]="${owners[$b]:-} $p"
    done < <(grep -F 'fastrtps_' "$d/maps" 2>/dev/null)
  done
  local f base n=0 orphan=0
  shopt -s nullglob
  for f in /dev/shm/fastrtps_*; do
    n=$((n + 1))
    base="$(basename "$f")"
    if [ -n "${owners[$base]:-}" ]; then
      info "  $base -> 映射进程:${owners[$base]}"
    else
      orphan=$((orphan + 1))
      if [ "$CLEAN_SHM" -eq 1 ]; then
        rm -f "$f" && info "  $base -> 无进程映射，已删除（--clean-orphan-shm）"
      else
        info "  $base -> 无进程映射（默认保留；如确认为孤儿可加 --clean-orphan-shm）"
      fi
    fi
  done
  info "  合计 $n 段，无映射 $orphan 段"
}

cmd_check() {
  info "=== 只读盘点（ROS_DOMAIN_ID=$DOMAIN）==="
  local p rc own=0 unk=0 frn=0
  while read -r p; do
    [ -n "$p" ] || continue
    classify_pid "$p"; rc=$?
    case "$rc" in
      0) own=$((own + 1))
         printf '  [本项目]   pid=%s  %s\n' "$p" "$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | cut -c1-80)" ;;
      2) unk=$((unk + 1))
         printf '  [归属不明] pid=%s  %s\n' "$p" "$(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | cut -c1-80)" ;;
      *) frn=$((frn + 1)) ;;
    esac
  done < <(scan_pids)
  info "进程统计：本项目=$own，归属不明=$unk，其它项目跳过=$frn"

  local po
  po="$(port_owner)"
  if [ -n "$po" ]; then
    info "Gazebo master 11345 占用 pid=$po ($(tr '\0' ' ' < "/proc/$po/cmdline" 2>/dev/null | cut -c1-60))"
  else
    info "Gazebo master 11345 空闲"
  fi

  ros_env
  info "域内节点数：$(timeout 15 ros2 node list 2>/dev/null | wc -l)"
  local nodes
  nodes="$(timeout 15 ros2 node list 2>/dev/null)" || true
  if has_node /amcl "$nodes" && has_node /controller_server "$nodes"; then
    info "Nav2 组件节点：已装入（amcl / controller_server 存在）"
  else
    info "Nav2 组件节点：未装入（缺 amcl 或 controller_server）"
  fi
  local n
  for n in /controller_server /collision_monitor; do
    printf '  %-22s %s\n' "$n" "$(timeout 8 ros2 lifecycle get "$n" 2>/dev/null | head -1)"
  done
  shm_report
}

has_node() {  # $1=节点名 $2=节点列表文本
  local line
  while IFS= read -r line; do
    [ "$line" = "$1" ] && return 0
  done <<< "$2"
  return 1
}

wait_for_components() {  # $1=超时秒：等待 amcl/map_server/controller_server 出现
  local limit="$1" t=0 nodes
  while [ "$t" -lt "$limit" ]; do
    # 注意：本环境的 component_container_isolated 不提供 /nav2_container/_container/load_node 服务
    #（健康状态下也没有），因此判据用“组件节点是否已实例化”。
    nodes="$(timeout 8 ros2 node list 2>/dev/null)" || true
    if has_node /amcl "$nodes" && has_node /map_server "$nodes" && has_node /controller_server "$nodes"; then
      return 0
    fi
    sleep 2
    t=$((t + 2))
  done
  return 1
}

gate_gui() {
  if [ "$HEADLESS" -eq 1 ]; then
    info "[跳过] Gazebo GUI（--headless）"
    return 0
  fi
  local disp="${DISPLAY:-:1}" tree win state
  tree="$(DISPLAY="$disp" xwininfo -root -tree 2>/dev/null)"
  win="$(printf '%s\n' "$tree" | grep -E '"Gazebo"' | grep -oE '0x[0-9a-f]+' | head -1)"
  if [ -z "$win" ]; then
    err "未找到标题为 Gazebo 的窗口（DISPLAY=$disp）"
    return 1
  fi
  state="$(DISPLAY="$disp" xwininfo -id "$win" 2>/dev/null | grep 'Map State')"
  case "$state" in
    *IsViewable*)
      info "Gazebo GUI：窗口 $win 已显示（$state）"
      return 0 ;;
  esac
  err "Gazebo 窗口存在但未显示：$state"
  return 1
}

gate_components() {
  local nodes missing="" n
  nodes="$(timeout 15 ros2 node list 2>/dev/null)" || true
  for n in /amcl /map_server /controller_server /planner_server /bt_navigator; do
    has_node "$n" "$nodes" || missing="$missing $n"
  done
  if [ -n "$missing" ]; then
    err "Nav2 组件未装入，缺少节点:$missing"
    return 1
  fi
  info "Nav2 组件已装入：amcl / map_server / controller_server / planner_server / bt_navigator 均存在"
  return 0
}

gate_lifecycle() {  # $1=节点名
  local st
  st="$(timeout 10 ros2 lifecycle get "$1" 2>/dev/null | head -1)"
  case "$st" in
    active*) info "$1：$st"; return 0 ;;
  esac
  err "$1 状态为 '${st:-无响应}'（期望 active [3]）"
  return 1
}

# 就绪探针：调用外部 readiness_probe.py（只读，不发布任何消息）；退出码原样返回
probe_ready() {
  local out rc
  out="$(timeout 60 python3 "${PROJECT_ROOT}/scripts/testing/readiness_probe.py" \
        --warmup 10 --sample-sec 10 --hz 10 2>&1)"
  rc=$?
  printf '%s\n' "$out"
  return "$rc"
}

READY_OUT=""
READY_RC=-1
PARSE_FAIL=0
PARSE_INCOMPLETE=0
PARSE_MSG=""

REQUIRED_GATES=(odom_base fixed_base_link fixed_laser_link map_odom map_base map_odom_persist)

# 严格解析就绪探针输出：退出码 / 必需行 / 必需检查项 / 重复 / 未知 / 格式错误
parse_ready() {   # $1=探针 stdout  $2=退出码
  local out="$1" rc="$2" ln key status detail k
  local warmup=0 goals=0 done=0 malformed=0 unknown=0 dup=0 fails_n=0 done_rc="" goals_state=""
  local -A seen=()
  PARSE_FAIL=0
  PARSE_INCOMPLETE=0
  PARSE_MSG=""

  case "$rc" in
    0|2) : ;;
    3)   PARSE_FAIL=1; PARSE_MSG="探针预热失败（WARMUP_FAILED, rc=3）"; return 1 ;;
    4)   PARSE_FAIL=1; PARSE_MSG="探针内部异常（PROBE_CRASH, rc=4）"; return 1 ;;
    124) PARSE_FAIL=1; PARSE_MSG="探针外层超时（PROBE_TIMEOUT, rc=124）"; return 1 ;;
    *)   PARSE_FAIL=1; PARSE_MSG="探针异常退出（PROBE_ERROR, rc=${rc}）"; return 1 ;;
  esac

  while IFS= read -r ln; do
    [ -n "$ln" ] || continue
    case "$ln" in
      "WARMUP "*)
        warmup=$((warmup + 1))
        case "$ln" in *"ok=1"*) : ;; *) PARSE_FAIL=1; PARSE_MSG="$PARSE_MSG 预热未成功;" ;; esac ;;
      "GATE "*)
        key="$(awk '{print $2}' <<< "$ln")"
        status="$(awk '{print $3}' <<< "$ln")"
        detail="$(cut -d' ' -f4- <<< "$ln")"
        case "$status" in
          OK|FAIL) : ;;
          *) malformed=$((malformed + 1)); continue ;;
        esac
        case " ${REQUIRED_GATES[*]} " in
          *" ${key} "*) : ;;
          *) unknown=$((unknown + 1)); PARSE_MSG="$PARSE_MSG 未知检查项:${key};" ;;
        esac
        seen[$key]=$(( ${seen[$key]:-0} + 1 ))
        if [ "${seen[$key]}" -gt 1 ]; then
          dup=$((dup + 1)); PARSE_MSG="$PARSE_MSG 重复检查项:${key};"
        fi
        if [ "$status" = "OK" ]; then
          info "就绪检查通过：${key} ${detail}"
        else
          fails_n=$((fails_n + 1))
          PARSE_FAIL=1
          err "就绪检查失败：${key} ${detail}"
        fi
        ;;
      "GOALS "*)
        goals=$((goals + 1))
        goals_state="$(awk '{print $2}' <<< "$ln")"
        case "$goals_state" in
          IDLE)     info "导航目标状态：IDLE（$(cut -d' ' -f3- <<< "$ln")）" ;;
          TERMINAL) info "导航目标状态：TERMINAL（历史目标均已结束）" ;;
          ACTIVE)   PARSE_FAIL=1; err "存在未结束的导航目标：${ln}" ;;
          UNKNOWN)  PARSE_INCOMPLETE=1
                    local sm unk
                    sm="$(sed -n 's/.*status_msgs=\([0-9]*\).*/\1/p' <<< "$ln")"
                    unk="$(sed -n 's/.*unknown=\([0-9]*\).*/\1/p' <<< "$ln")"
                    if [ "${sm:-0}" -eq 0 ]; then
                      warn "残留目标检查未完成：本会话未收到任何 action status（bt_navigator 在无目标时不发布），无法确认是否存在残留目标；不写作 IDLE"
                    else
                      warn "残留目标检查未完成：status 中存在 STATUS_UNKNOWN(0)×${unk:-?}，无法确认其是否已结束；不写作 IDLE"
                    fi ;;
          *)        malformed=$((malformed + 1)); PARSE_FAIL=1
                    PARSE_MSG="$PARSE_MSG GOALS 状态非法:${goals_state};" ;;
        esac
        ;;
      "PROBE DONE rc="*) done=$((done + 1)); done_rc="${ln#PROBE DONE rc=}" ;;
      "PROBE ERROR "*)   PARSE_FAIL=1; PARSE_MSG="$PARSE_MSG ${ln};" ;;
      "DIAG "*|"TF_RAW "*) : ;;          # 诊断行，不参与门禁
      *) malformed=$((malformed + 1)); PARSE_MSG="$PARSE_MSG 无法识别行:${ln:0:40};" ;;
    esac
  done <<< "$out"

  [ "$warmup" -eq 1 ] || { PARSE_FAIL=1; PARSE_MSG="$PARSE_MSG WARMUP 行数=${warmup}(应为1);"; }
  [ "$goals" -eq 1 ]  || { PARSE_FAIL=1; PARSE_MSG="$PARSE_MSG GOALS 行数=${goals}(应为1);"; }
  [ "$done" -eq 1 ]   || { PARSE_FAIL=1; PARSE_MSG="$PARSE_MSG PROBE DONE 行数=${done}(应为1);"; }
  if [ -n "$done_rc" ] && [ "$done_rc" != "$rc" ]; then
    PARSE_FAIL=1; PARSE_MSG="$PARSE_MSG PROBE DONE rc=${done_rc} 与退出码 ${rc} 不一致;"
  fi
  # 退出码与实际 GATE 结论必须自洽（rc=0 不得含 FAIL；rc=2 必须含 FAIL）
  if [ "$rc" -eq 0 ] && [ "$fails_n" -ne 0 ]; then
    PARSE_FAIL=1; PARSE_MSG="$PARSE_MSG 退出码0但含${fails_n}项GATE FAIL（结论不一致）;"
  fi
  if [ "$rc" -eq 2 ] && [ "$fails_n" -eq 0 ]; then
    PARSE_FAIL=1; PARSE_MSG="$PARSE_MSG 退出码2但无任何GATE FAIL（结论不一致）;"
  fi
  for k in "${REQUIRED_GATES[@]}"; do
    [ "${seen[$k]:-0}" -eq 1 ] || { PARSE_FAIL=1; PARSE_MSG="$PARSE_MSG 缺少检查项:${k};"; }
  done
  [ "$malformed" -eq 0 ] || PARSE_FAIL=1
  [ "$unknown" -eq 0 ]   || PARSE_FAIL=1
  [ "$dup" -eq 0 ]       || PARSE_FAIL=1
  if [ "$PARSE_FAIL" -ne 0 ]; then
    err "就绪探针结果不合格：${PARSE_MSG}"
  fi
  return "$PARSE_FAIL"
}

gate_ready() {
  local rc
  READY_OUT="$(probe_ready)"
  rc=$?
  READY_RC="$rc"
  parse_ready "$READY_OUT" "$rc"
}

report_goals() {
  local ln state
  ln="$(printf '%s\n' "$READY_OUT" | grep '^GOALS ' | head -1)"
  state="$(awk '{print $2}' <<< "$ln")"
  case "$state" in
    IDLE)     info "残留导航目标：无（GOALS IDLE，已收到 status 空数组）"; return 0 ;;
    TERMINAL) info "残留导航目标：无（GOALS TERMINAL，已收到 status 且历史目标均已结束）"; return 0 ;;
    ACTIVE)   err "残留导航目标：有（${ln}）"; return 1 ;;
    UNKNOWN)  warn "残留目标检查未完成：GOALS UNKNOWN（${ln}）；未判定为无目标"; return 3 ;;
  esac
  warn "残留目标检查未完成：缺少 GOALS 行；未判定为无目标"
  return 3
}

clock_sec() {
  timeout 8 ros2 topic echo /clock --once 2>/dev/null | awk '/sec:/{print $2; exit}'
}

topic_alive() {  # $1=话题；6 s 内收到至少一条即成功
  timeout 6 ros2 topic echo "$1" --once >/dev/null 2>&1
}

cmd_pose() {
  # 初始位姿“发-验闭环”：就绪闸 → 最多 5 次（0.3 s 间隔，命中即停）→ 分级验收
  ros_env
  local log="${LAST_LOG:-}"
  if [ -z "$log" ] || [ ! -f "$log" ]; then
    log="$(ls -t /tmp/move_car_nav_*.log 2>/dev/null | head -1)"
  fi
  if [ -z "$log" ] || [ ! -f "$log" ]; then
    err "找不到 launch 日志，无法做接收验收（L1）"
    log=""
  else
    info "接收验收日志：$log"
  fi
  local py out
  py="$(mktemp /tmp/move_car_pose_XXXXXX.py)"
  cat >"$py" <<'PY'
import math
import sys
import time

import rclpy
import tf2_ros
from geometry_msgs.msg import Pose, PoseWithCovarianceStamped, Point, Quaternion
from rclpy.duration import Duration
from rclpy.node import Node
from rclpy.parameter import Parameter
from rclpy.qos import QoSProfile, ReliabilityPolicy
from rclpy.time import Time

LOG = sys.argv[1] if len(sys.argv) > 1 else ''
PX, PY_, PYAW = 0.70, 0.00, 0.00
MAX_TX, GAP = 5, 0.3
NEED = '0.700 0.000 0.000'


def count_pose(path):
    if not path:
        return None, ''
    try:
        with open(path, 'r', errors='ignore') as fh:
            lines = [ln for ln in fh if 'Setting pose (' in ln]
    except Exception:  # noqa: BLE001
        return None, ''
    return len(lines), (lines[-1].strip() if lines else '')


rclpy.init()
node = Node('move_car_init_pose',
            parameter_overrides=[Parameter('use_sim_time', Parameter.Type.BOOL, True)])
tf = tf2_ros.Buffer()
_listener = tf2_ros.TransformListener(tf, node)
pub = node.create_publisher(
    PoseWithCovarianceStamped, '/initialpose',
    QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE))


def spin(sec):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        rclpy.spin_once(node, timeout_sec=0.02)


def now_s():
    return node.get_clock().now().nanoseconds / 1e9


def effect_ok():
    """返回 (是否生效, age)；生效=map->odom 新鲜且 map->base 在 0.15 m 内。"""
    try:
        tr = tf.lookup_transform('map', 'odom', Time(), Duration(seconds=0.2))
        age = now_s() - (tr.header.stamp.sec + tr.header.stamp.nanosec * 1e-9)
        b = tf.lookup_transform('map', 'base_footprint', Time(), Duration(seconds=0.2))
        near = math.hypot(b.transform.translation.x - PX,
                          b.transform.translation.y - PY_) <= 0.15
        return (-1.5 <= age <= 1.0 and near), age
    except Exception:  # noqa: BLE001
        return False, None


t0 = time.monotonic()
while time.monotonic() - t0 < 15 and now_s() <= 0:
    spin(0.1)
if now_s() <= 0:
    print('POSE FAIL CLOCK_NOT_READY')
    rclpy.shutdown()
    sys.exit(3)

t0 = time.monotonic()
while time.monotonic() - t0 < 15 and pub.get_subscription_count() == 0:
    spin(0.1)
if pub.get_subscription_count() == 0:
    print('POSE FAIL NO_SUBSCRIBER')
    rclpy.shutdown()
    sys.exit(3)

base, _ = count_pose(LOG)
got_l1 = False
for i in range(MAX_TX):
    m = PoseWithCovarianceStamped()
    m.header.frame_id = 'map'
    m.header.stamp = node.get_clock().now().to_msg()
    m.pose.pose = Pose(position=Point(x=PX, y=PY_, z=0.0),
                       orientation=Quaternion(x=0.0, y=0.0,
                                              z=math.sin(PYAW / 2.0),
                                              w=math.cos(PYAW / 2.0)))
    pub.publish(m)
    spin(GAP)
    if base is not None:
        cnt, last = count_pose(LOG)
        if cnt is not None and cnt > base and NEED in last:
            got_l1 = True
    ok, age = effect_ok()
    if ok:
        print('POSE PASS %s age=%.2f tries=%d'
              % ('RECEIVED' if got_l1 else 'EFFECT_ONLY', age, i + 1))
        rclpy.shutdown()
        sys.exit(0)
    if got_l1:  # 已确认被 AMCL 收到，但 TF 还没出来：最多再等 12 s
        t0 = time.monotonic()
        while time.monotonic() - t0 < 12:
            spin(0.2)
            ok, age = effect_ok()
            if ok:
                print('POSE PASS RECEIVED age=%.2f tries=%d' % (age, i + 1))
                rclpy.shutdown()
                sys.exit(0)
        print('POSE FAIL RECEIVED_NO_TF tries=%d' % (i + 1))
        rclpy.shutdown()
        sys.exit(4)

print('POSE FAIL NOT_RECEIVED tries=%d' % MAX_TX)
rclpy.shutdown()
sys.exit(5)
PY
  out="$(timeout 75 python3 "$py" "$log" 2>&1 | grep '^POSE ' | head -1)"
  rm -f "$py"
  case "$out" in
    "POSE PASS "*) info "初始位姿生效：${out#POSE PASS }"; return 0 ;;
  esac
  err "初始位姿失败：${out#POSE FAIL }"
  case "$out" in
    *CLOCK_NOT_READY*) err "  原因：/clock 未就绪" ;;
    *NO_SUBSCRIBER*) err "  原因：/initialpose 无订阅方（AMCL 未就绪）" ;;
    *NOT_RECEIVED*) err "  原因：已发送 5 次但 AMCL 未处理（投递层）" ;;
    *RECEIVED_NO_TF*) err "  原因：AMCL 已收到，但未发出 map→odom" ;;
  esac
  return 1
}

cmd_start() {
  info "=== 启动 MOVE_CAR（gui:=true rviz:=true，域 $DOMAIN）==="
  ros_env
  if [ -n "$(alive_owned)" ]; then
    die "检测到本项目进程仍在运行：请先执行 '$0 stop'。"
  fi
  info "日志文件：$LOG_FILE"
  LAST_LOG="$LOG_FILE"
  setsid nohup ros2 launch "${LAUNCH_ARGS[@]}" >"$LOG_FILE" 2>&1 &
  info "launch 已提交（pid=$!），等待 Nav2 组件节点（amcl/map_server/controller_server，最多 90 s）"
  if ! wait_for_components 90; then
    err "Nav2 组件未装入（amcl/map_server/controller_server 未出现）"
    err "本次启动判定失败，禁止继续测试。日志：$LOG_FILE"
    return 1
  fi
  info "等待必要组件 active（map_server/amcl/planner_server/controller_server/bt_navigator，最多 90 s）"
  local t=0 missing="" n st
  while [ "$t" -lt 90 ]; do
    missing=""
    for n in /map_server /amcl /planner_server /controller_server /bt_navigator; do
      st="$(timeout 2 ros2 lifecycle get "$n" 2>/dev/null | head -1)"
      case "$st" in
        active*) : ;;
        *) missing="$missing $n" ;;
      esac
    done
    [ -z "$missing" ] && break
    sleep 2
    t=$((t + 2))
  done
  if [ -n "$missing" ]; then
    err "以下组件在 90 s 内未 active:$missing（本次启动判定失败，禁止继续）"
    return 1
  fi
  info "必要组件已全部 active"
  if [ "$WITH_POSE" -eq 1 ]; then
    info "=== 自动设置初始位姿（发-验闭环，最多 5 次）==="
    if ! cmd_pose; then
      err "初始位姿未能生效：本次启动判定失败（可用 --no-pose 跳过，但需人工处理）"
      return 1
    fi
  else
    info "已按 --no-pose 跳过初始位姿：请手工发布后执行 '$0 verify'"
  fi
  info "=== start 完成。下一步执行 '$0 verify' ==="
}

# 验收结论 → 退出码：0=完整通过；1=检查失败；3=检查未完成（非 0 一律不得进入测试）
verify_verdict() {   # $1=fail  $2=incomplete
  if [ "$1" -ne 0 ]; then
    err "初始化验收未通过：不允许发送导航目标 / 执行测试。"
    return 1
  fi
  if [ "$2" -ne 0 ]; then
    warn "初始化验收未完成：残留导航目标检查无法确认（未收到 status 消息，或存在 STATUS_UNKNOWN(0)）。"
    warn "未完成不等于通过：不得宣称“验收通过”，不得进入测试（退出码 3）。"
    return 3
  fi
  info "初始化就绪检查全部通过：可以执行导航测试。"
  return 0
}

cmd_verify() {
  info "=== 初始化验收（ROS_DOMAIN_ID=$DOMAIN）==="
  ros_env
  local fail=0 inc=0 gp c1 c2 n

  # 1) Gazebo Server
  if pgrep -x gzserver >/dev/null 2>&1; then
    info "Gazebo Server：运行中（pid=$(pgrep -x gzserver | head -1)）"
  else
    err "Gazebo Server 未运行"
    fail=1
  fi

  # 2) /clock 正常推进
  c1="$(clock_sec)"
  sleep 1
  c2="$(clock_sec)"
  if [ -n "$c1" ] && [ -n "$c2" ] && [ "$c2" -gt "$c1" ] 2>/dev/null; then
    info "/clock：正常（${c1}s -> ${c2}s）"
  else
    err "/clock 未正常推进（c1='${c1}' c2='${c2}'）"
    fail=1
  fi

  # 3) 机器人已生成
  gp="$(timeout 10 gz model -m move_car -p 2>/dev/null | head -1)"
  if [ -n "$gp" ]; then
    info "机器人已生成：$gp"
  else
    err "Gazebo 中未找到 move_car 模型"
    fail=1
  fi

  # 4) /scan、/odom 有数据
  if topic_alive /scan; then info "/scan：有数据"; else err "/scan：6 s 内没有消息"; fail=1; fi
  if topic_alive /odom; then info "/odom：有数据"; else err "/odom：6 s 内没有消息"; fail=1; fi

  # 5) 组件节点已装入
  gate_components || fail=1

  # 6) odom→base / 固定 TF / 初始位姿偏差 / map→base / map→odom 持续性（一次性探针）
  gate_ready || fail=1
  if [ "${PARSE_INCOMPLETE:-0}" -ne 0 ]; then inc=1; fi

  # 7) 必要组件 active
  for n in /map_server /amcl /planner_server /controller_server /bt_navigator /collision_monitor; do
    gate_lifecycle "$n" || fail=1
  done

  # 8) 残留导航目标（0=已确认无；1=确有/检查失败；3=检查未完成）
  report_goals
  case $? in
    0) : ;;
    3) inc=1 ;;
    *) fail=1 ;;
  esac

  # Gazebo GUI 仅提示（本任务范围外，不作为门禁）
  gate_gui >/dev/null 2>&1 || warn "Gazebo GUI 未确认（不作为初始化门禁）"

  verify_verdict "$fail" "$inc"
}

usage() {
  cat <<EOF
用法: $(basename "$0") <stop|check|start|pose|verify|all> [--headless] [--no-pose] [--clean-orphan-shm]
  stop    停止本项目（域 42）环境；归属不明则中止，不误杀
  check   只读盘点（进程/节点/端口/共享内存段）
  start   gui:=true rviz:=true 启动，等容器就绪，并自动设置初始位姿（--no-pose 关闭）
  pose    单独执行初始位姿“发-验闭环”（最多 5 次，命中即停）
  verify  五项门禁 + 残留目标检查
          退出码 0=完整通过（门禁全 OK 且残留目标检查完成）
                 1=检查失败（任一 GATE FAIL / ACTIVE / 探针异常 / 组件异常）
                 3=检查未完成（门禁 OK，但残留目标无法确认，如本会话无 action status）
          非 0 一律不得进入测试
  all     stop + start（含自动初始位姿），随后可直接 verify
EOF
}

main() {
  parse_args "$@"
  local cmd="${1:-}"
  case "$cmd" in
    stop)   cmd_stop ;;
    check)  cmd_check ;;
    start)  cmd_start ;;
    pose)   cmd_pose ;;
    verify) cmd_verify ;;
    all)
      cmd_stop || exit 1
      cmd_start || exit 1
      info "环境已启动并已设置初始位姿；下一步执行：$0 verify"
      ;;
    *) usage; exit 2 ;;
  esac
}

main "$@"
