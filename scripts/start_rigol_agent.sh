#!/usr/bin/env zsh
# Open a separate GNOME Terminal window for each Rigol Agent service.
set -e

script=${0:A}
project=${script:h:h}
vision_ws=/home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install
vision_bin=$vision_ws/vision_test/lib/vision_test
qt=/home/cjailab/Desktop/RIGOL/RIGOL_AITestClient-deploy/build/ai_test_client
titles=('视觉节点' 'rosbridge 数据流' '视频流' 'Qt 客户端' 'Piper 机械臂' '屏幕坐标诊断（只读）')
mode=${1:-}
if [[ $mode == --window ]]; then
    mode=${3:-}
fi
terminal6=(python3 scripts/trace_screen_point.py)
if [[ $mode == --execute ]]; then
    titles[6]='任务 Agent（真实点击）'
    terminal6=(python3 scripts/interactive_agent.py --source auto)
fi

# Each window sources its own environment and owns the program in the foreground.
if [[ $1 == --window ]]; then
    step=$2
    trap 'exit_code=$?; if (( exit_code != 0 && exit_code != 130 )); then
        echo "程序退出，退出码 $exit_code。按回车关闭窗口。"; read -r; fi' EXIT
    cd "$project"
    if [[ $step != 4 ]]; then
        source /opt/ros/humble/setup.zsh
        source "$vision_ws/setup.zsh"
        # Apply inside each window: an existing gnome-terminal server may not
        # inherit exports from the launching shell. Keep explicit DDS choices.
        if [[ -z ${FASTRTPS_DEFAULT_PROFILES_FILE:-} && -z ${FASTDDS_DEFAULT_PROFILES_FILE:-} ]] &&
           [[ -z ${RMW_IMPLEMENTATION:-} || ${RMW_IMPLEMENTATION:-} == rmw_fastrtps_cpp ||
              ${RMW_IMPLEMENTATION:-} == rmw_fastrtps_dynamic_cpp ]]; then
            export FASTRTPS_DEFAULT_PROFILES_FILE="$project/config/ros2_udp.xml"
        fi
    fi
    case $step in
        1) export LD_LIBRARY_PATH="${vision_bin}:$vision_ws/vision_test_msgs/lib:/usr/local/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
           "$vision_bin/vision_test_module" ;;
        2) ros2 launch rosbridge_server rosbridge_websocket_launch.xml port:=9090 ;;
        3) ros2 run web_video_server web_video_server --ros-args -p port:=9091 ;;
        4) "$qt" ;;
        5) source /home/cjailab/grasp_demo/install/setup.zsh
           ros2 launch grasp piper_control.launch.py can_port:=can0 ;;
        6) echo "${titles[6]}"
           # Use one long-lived Python for the Agent and its local RAG index.
           # Keep the system interpreter for installations with a different ROS ABI.
           probe='import cv2; from rclpy.type_support import check_for_type_support; from sensor_msgs.msg import Image; check_for_type_support(Image)'
           if [[ $mode == --execute ]]; then
               probe='from rclpy.type_support import check_for_type_support; from vision_test_msgs.msg import ClickTask; check_for_type_support(ClickTask)'
           fi
           if [[ -x "$project/.venv/bin/python3" ]] &&
               "$project/.venv/bin/python3" -c "$probe" >/dev/null 2>&1; then
               terminal6[1]="$project/.venv/bin/python3"
           fi
           "${terminal6[@]}" ;;
        *) exit 2 ;;
    esac
    exit
fi

usage() {
    echo "Rigol Agent 项目启动器"
    echo "用法：${script:t} [--execute | --vision-only]"
    echo '默认启动终端 1～6，包括 Piper；终端 6 只读诊断。'
    echo '--execute 启动终端 1～6，终端 6 运行可执行真实点击的交互 Agent。'
    echo '--vision-only 只启动终端 1～4，查看视觉端和 Qt。'
}
case "${1:-}" in
    ''|--execute) last=6 ;;
    --vision-only) last=4 ;;
    -h|--help) usage; exit ;;
    *) usage >&2; exit 2 ;;
esac
if (( $# > 1 )); then usage >&2; exit 2; fi

# Match the actual local process, including services started by hand.
interpreter='^([^ ]*/)?python3([.][0-9]+)? +'
# Group the optional Python interpreter separately from the ros2 executable.
ros='^(([^ ]*/)?python3([.][0-9]+)? +)?([^ ]*/)?ros2'
trace_pattern="${interpreter}([^ ]*/)?trace_screen_point[.]py$"
agent_pattern="${interpreter}([^ ]*/)?interactive_agent[.]py( --source auto)?$"
selected_pattern=$trace_pattern
other_pattern=$agent_pattern
if [[ $mode == --execute ]]; then
    selected_pattern=$agent_pattern
    other_pattern=$trace_pattern
fi
patterns=(
    '^([^ ]*/)?vision_test_module( |$)'
    "$ros launch rosbridge_server rosbridge_websocket_launch.xml( |$)"
    "$ros run web_video_server web_video_server( |$)"
    '^([^ ]*/)?ai_test_client( |$)'
    "$ros launch grasp piper_control.launch.py( |$)"
    "$selected_pattern"
)
running() { pgrep -u "$UID" -f -- "${patterns[$1]}" >/dev/null; }

exec 9>"${XDG_RUNTIME_DIR:-/tmp}/rigol-phase3-$UID.lock"
flock -n 9 || { echo '另一启动器正在打开终端。'; exit 1; }
if (( last == 6 )) && pgrep -u "$UID" -f -- "$other_pattern" >/dev/null; then
    echo '终端 6 正在使用另一模式。等当前任务结束，在输入提示处输入 q，再运行本命令。'
    exit 1
fi
for ((step=1; step<=last; step++)); do
    title="RIGOL $step · ${titles[step]}"
    if running "$step"; then
        echo "已有进程，沿用：$title"
        continue
    fi
    echo "打开：$title"
    gnome-terminal --window --title="$title" --working-directory="$project" -- \
        zsh -f "$script" --window "$step" "$mode" 9>&-
    # Wait for the program itself to appear before opening the next window.
    deadline=$((SECONDS + 15))
    until running "$step"; do
        if (( SECONDS >= deadline )); then
            echo "未检测到 $title 进程，请查看该窗口的输出。修正后可重新运行本脚本。" >&2
            exit 1
        fi
        sleep 0.15
    done
done
