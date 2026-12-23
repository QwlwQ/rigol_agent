# Phase 3 · 现场启动、屏幕点击与逐步验证

当前已把手册检索、DeepSeek 规划、Qwen-VL 定位、ROS 2 点击和动作后验证接成闭环。12 月 15 日已有记录显示 CH3 开启并进入测量面板，随后停在信源值无法读清；这不能视为完整周期测量成功。本次规划与通用选择改动完成离线验证，仍需现场复测；夹爪旋转、插拔和接线未接入。[已有现场记录](../data/perception_results/2026-12-15_13-41-09_interactive/task_001/followup_01/)

## 一键选择工作模式

在本机图形桌面，从 `/home/cjailab/Desktop/rigol_agent` 运行：

| 场景 | 命令 | 终端 6 的输入及效果 |
|---|---|---|
| 正式操作 | `./scripts/start_rigol_agent.sh --execute` | 输入自然语言任务。读取任务只观察，可执行的屏幕设置任务会发送真实点击。 |
| 检查定位和坐标 | `./scripts/start_rigol_agent.sh` | 输入一个组件名，如 `CH3`，每次单独保存取帧和坐标对照；该模式也启动终端 5。 |
| 只调相机和裁切 | `./scripts/start_rigol_agent.sh --vision-only` | 仅启动终端 1～4。 |

启动顺序固定为 **1 视觉节点 → 2 rosbridge 数据流 → 3 视频流 → 4 Qt 客户端 → 5 Piper 机械臂 → 6 Agent 或坐标诊断**。各程序使用独立终端。脚本检测到本用户已有的同类进程时会沿用，发现进程后继续启动下一项；相机出帧和 CAN 通信仍需看各自窗口。由视觉模式补开后两项，直接运行完整命令即可；两个终端 6 模式互换时，先在当前输入提示处键入 `q`。选择 `--vision-only` 不会关闭已运行的终端。

## 六个终端分别运行什么

以下是需要单独启动或排查某个程序时使用的命令。已经通过启动器打开的服务可沿用，尤其应避免让两个视觉进程同时占用相机。

一键启动器会在各 ROS 终端中自动使用项目的 UDP 通信配置。若手动启动视觉、rosbridge、视频流或机械臂端，也请先在对应终端执行以下命令，避免本机默认 DDS 传输初始化阻塞；已有明确的自定义 DDS 配置时沿用该配置。

~~~zsh
export FASTRTPS_DEFAULT_PROFILES_FILE=/home/cjailab/Desktop/rigol_agent/config/ros2_udp.xml
~~~

### 终端 1 · 视觉节点

~~~zsh
zsh -f
source /opt/ros/humble/setup.zsh
vision_ws=/home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install
source "$vision_ws/setup.zsh"
vision_bin="$vision_ws/vision_test/lib/vision_test"
export LD_LIBRARY_PATH="$vision_bin:$vision_ws/vision_test_msgs/lib:/usr/local/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
"$vision_bin/vision_test_module"
~~~

### 终端 2 · rosbridge 数据流

~~~zsh
zsh -f
source /opt/ros/humble/setup.zsh
source /home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install/setup.zsh
ros2 launch rosbridge_server rosbridge_websocket_launch.xml port:=9090
~~~

### 终端 3 · 视频流

~~~zsh
zsh -f
source /opt/ros/humble/setup.zsh
source /home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install/setup.zsh
ros2 run web_video_server web_video_server --ros-args -p port:=9091
~~~

### 终端 4 · Qt 客户端

~~~zsh
/home/cjailab/Desktop/RIGOL/RIGOL_AITestClient-deploy/build/ai_test_client
~~~

视觉节点启动后默认发布两路成功裁切的屏幕帧。Qt 工作面板自动显示工业相机的屏幕画面，图像预览的下拉框默认选中“仪器屏幕”。Agent 直接订阅 `/vision_srv/camera/rgb_screen`。要比较两路裁切，进入 **屏幕重投影参数设置**，检查两边是否都包含顶部测量入口和底部通道栏。该页的“关闭屏幕分割重投影显示”会关闭独立屏幕图像发送；点击“屏幕分割重投影显示”可恢复（`/vision_srv/send_screen_image_status`）。工作面板的图像连接和整机面板发送分别使用 `/vision_srv/send_image_status` 和 `/vision_srv/send_board_image_status`。

### 终端 5 · Piper 机械臂

~~~zsh
zsh -f
source /opt/ros/humble/setup.zsh
source /home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install/setup.zsh
source /home/cjailab/grasp_demo/install/setup.zsh
ros2 launch grasp piper_control.launch.py can_port:=can0
~~~

先加载视觉工作空间提供的 `vision_test_msgs`，再加载 `grasp_demo` 的 Piper 驱动、手眼变换和 MoveIt 控制。该命令使用现有控制配置，触屏动作由控制端处理预接近、直线接触、撤离以及返回动作开始位姿。启动后等机械臂和画面稳定，在 Qt 再次核对两路裁切。[Piper 启动文件](/home/cjailab/grasp_demo/src/grasp/launch/piper_control.launch.py)

**RViz 手眼与笔尖对照。** 终端 5 暂时默认启动只读节点 `hand_eye_view`，现有 RViz 的 Displays 中会多出 **Hand-eye and pen TCP**。金色 `Flange` 是 Piper 上报的法兰原点，青色 `D435i optical` 是手眼矩阵推算的 D435i 光学原点，粉色 `Pen TCP` 是触摸笔配置推算的尖端。坐标轴红、绿、蓝分别表示局部 +X、+Y、+Z，连线仅表示原点之间的位置关系。反馈中断后标记会消失。可在机械臂静止时放大末端，从正面、侧面比较实物与模型的安装方向，再用尺量法兰参考面到笔尖的轴向距离。核对相机时以参与标定的镜头为参照。结束诊断后，启动命令末尾加 `show_hand_eye:=false` 即恢复原 RViz 视图。[可视化节点](/home/cjailab/grasp_demo/src/grasp/scripts/hand_eye_view.py)

在 `Hand-eye and pen TCP → Namespaces → End effector CAD` 可单独显示末端总成。`package://grasp/meshes/end_effort.stl` 是以 Piper 法兰为坐标系、单位为毫米的显示网格。它由原始 `/home/cjailab/end_effort.STL` 刚体变换得到。安装板外侧平面与 `link6.STL` 的 Z=0 端面贴合，两侧 6 个孔的节圆直径均为 27 mm。绕轴的六种装法中，采用参考 home 姿态下 D435i 外壳中点在腕部正上方的一种（约高 49.8 mm）。模型随法兰一起转动。核对见[六孔叠图与参考姿态侧视图](../data/diagnostics/end_effector/flange_fit.png)。这些是 CAD 几何关系，实际笔尖和光心仍以独立实测为准。

**在 RViz 查看示波器点云。** 保持 Fixed Frame 为 `base_link`，勾选 **D435i live scene** 和 **Hand-eye and pen TCP**。点云涵盖相机前方 1.5 m 内有深度和彩色覆盖的场景，包含外壳、旋钮和桌面。每隔 4 像素采一个原始深度值，转换到 D435i 彩色光学系并从同组彩色图取色。反光玻璃处可能缺点。实时话题 `/vision_srv/camera/scene_points` 使用 Best Effort，按需发布，上限 4 Hz。只有相机启动时，可将 Fixed Frame 设为 `d435i_rgb_optical` 单独观察。

需要复盘一次屏幕坐标点击时，关闭 **D435i live scene** 并勾选 **Click scene at capture**。此显示项通过 `/grasp/click_scene_points` 保留最近一次点击取深所用帧组在基座系下的点云。保持手眼显示节点运行，它使用采集进程接收图像与法兰反馈的 ROS 时间插值；缺少对应时刻的 TF 会报告并跳过该快照。静止时从正面看目标高度，从侧面看目标与屏面的距离。点云和目标共用手眼变换，单次重合不能独立验证标定精度。

**离线回放运动中的点云。** 对已有 `clouds/index.json`、逐帧 NPY 点云和 JPG 预览的诊断采集目录，可运行以下转换命令。它使用记录中每帧的相机位姿，将点云固定到 `base_link`，生成仅含 `/scene_replay/*` 可视化话题的 rosbag 和 RViz 配置。此工具不负责重新采集，也不适用于任意目录；已有 `visual_replay` 时直接播放即可。

~~~zsh
source /opt/ros/humble/setup.zsh
cd /home/cjailab/Desktop/rigol_agent
capture_dir="$PWD/data/perception_results/2026-12-11_18-29-17_ch3_restart_cloud"
# 上述本次记录已经转换。以后转换新采集目录时执行一次：
# /usr/bin/python3 -s scripts/vision/replay_scene_capture.py "$capture_dir"
ROS_DOMAIN_ID=79 rviz2 -d "$capture_dir/scene_replay.rviz" --ros-args -p use_sim_time:=true
~~~

另开终端播放同一目录，空格暂停/继续，Ctrl+C 结束；`--rate 0.5` 为半速。

~~~zsh
source /opt/ros/humble/setup.zsh
capture_dir=/home/cjailab/Desktop/rigol_agent/data/perception_results/2026-12-11_18-29-17_ch3_restart_cloud
ROS_DOMAIN_ID=79 ros2 bag play "$capture_dir/visual_replay" --clock --loop --rate 0.5
~~~

灰色是最初静止场景，彩色是各时刻记录的场景，图像窗口显示 D435i 彩色预览。观察同一外壳边角是否相对灰色参考移动，避免将视野变化、缺点或反光误判为整体平移。本次记录约 29 秒、104 帧点云；`motion_preview.mp4` 为方便观看而生成的固定视角点云与 RGB 对照视频。运动中有两帧独立保存的 RGB 预览与点云的接收时间差超过 100 ms，不能用于精确同步测量。原始 `rosbag/` 另含点击指令，离线查看应使用上述 `visual_replay/`。

当前点云时间戳在图像获取和处理返回后赋值，显示节点的法兰 TF 时间戳取反馈接收时间，尚未验证二者与曝光时刻的准确对应关系。运动期间场景漂移需先区分时间错配、手眼外参误差及深度/视野变化；返回原姿态后点云重合，并不能证明手眼标定准确。

**在 RViz 追踪一次正式点击。** 启动 `./scripts/start_rigol_agent.sh --execute`，在终端 6 输入 `打开模拟通道3`。若本次升级前已启动旧进程，先在空闲时关闭终端 1、5、6 中的旧程序，再运行启动器，其余窗口可沿用。依次查看：

| RViz 显示项 | 对照内容 |
|---|---|
| Agent observation | 当前步骤最新的 Qwen 标注帧，与终端打印的标注 JPG 相同。点击后更新为验证帧，前后两张原始标注都保留在本次任务目录。 |
| Click pixel mapping | 视觉端收到坐标时冻结四个视图：工业拉正像素 → 二维仿射后的 D435i 拉正像素 → 逆透视后的 D435i 原图像素 → 对齐深度的取样中心。十字和标题采用实际计算值。原图彩色底图为最近一帧，深度底图取自实际采样帧。右下方列出相机系 XYZ，单位 mm。 |
| Hand-eye and pen TCP（`/grasp/hand_eye_markers`） | 一个 MarkerArray 同时显示实时手眼几何和本次点击快照。青色 `C0` 是转换瞬间的 D435i 光心，绿色 `T` 是识别目标，紫色 `F` 是接触时的法兰目标，粉环中心是此法兰位姿对应的预定笔尖。实时粉球 `Pen TCP` 随法兰反馈移动。白字列出目标相机坐标、目标法兰的基座 XYZ 和四元数 xyzw、预定笔尖的基座 XYZ。 |

只看这三个三维目标时，将 RViz 的 Fixed Frame 设为 `base_link`，在 Displays 勾选 **Hand-eye and pen TCP**；手动添加时选 **MarkerArray** 和话题 `/grasp/hand_eye_markers`。绿色目标与粉环中心按工具补偿模型应重合。需要看 TF 树时再勾选 **Click TF**。也可以在已加载 ROS 环境的终端分别查询：

~~~zsh
ros2 run tf2_ros tf2_echo click_camera click_target
ros2 run tf2_ros tf2_echo base_link click_flange_goal
ros2 run tf2_ros tf2_echo base_link click_pen_goal
~~~

`click_camera` 是计算点击时冻结的光学坐标系。`click_target` 以它为父系，`click_pen_goal` 以目标法兰 `click_flange_goal` 为父系。各帧保留至下一次点击快照。RViz 白字用 mm，TF 平移用 m，每条查询用 Ctrl+C 退出。

触笔点击时，手眼矩阵将视觉目标点和屏幕法线转换到基座系。控制端从当前笔尖朝向出发，用最小旋转把笔尖 +Z 对准法线，再按工具偏移反算接触法兰位姿。核对时看绿色目标与粉环中心是否重合、两者的蓝轴是否同向；红绿轴允许不同。`F0 to F angle` 表示起始到目标法兰的姿态夹角。当笔轴原本接近垂直于屏幕时，该角也应很小。

CH3 已开启时，闭环可跳过点击，此时仅感知帧更新。几何快照在下一次有效计算前保留；按终端的本次点击记录、快照时间和相机 XYZ 识别对应事件。若视觉端拒绝拟合屏面，像素图可能已更新而三维快照仍是上一笔。计算出的接触位姿和运动完成反馈均不能直接测出笔尖的实际接触点。

### 终端 6 · 交互 Agent 或只读诊断

手动启动时先准备环境：

~~~zsh
zsh -f
source /opt/ros/humble/setup.zsh
source /home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install/setup.zsh
cd /home/cjailab/Desktop/rigol_agent
~~~

按目的选一条；下列手动命令使用本机项目虚拟环境。一键启动器会先探测所需 ROS 消息的 Python 类型支持。

| 想验证什么 | 命令 |
|---|---|
| 正式任务，例如「打开模拟通道3」 | `.venv/bin/python3 scripts/interactive_agent.py --source auto` |
| 同样的规划和观察，但只查看当前帧 | `.venv/bin/python3 scripts/interactive_agent.py --source auto --observe-only` |
| 输入组件名，查看它在两路相机上的位置 | `.venv/bin/python3 scripts/trace_screen_point.py` |

交互 Agent 每次处理一个任务，完成或失败后可以继续输入。`--source auto` 默认从 screen 观察当前界面，执行中的物理面板读取步骤按模型给出的 surface 使用 board；不会按整句关键词切换相机。当前动作支持触摸屏点击及由多次点击组成的下拉选择，夹爪旋转仅预留。

正式屏幕点击仍走双相机链路：工业相机屏幕帧 → Qwen-VL 定位 → 视觉端映射到 D435i 并取三维坐标 → Piper。`diagnose_d435i_target.py` 是独立单相机诊断入口，不会切换或替换正式 Agent。

一键启动器的 ROS 服务和 Agent 默认使用 [ROS2 UDP 配置](../config/ros2_udp.xml)，保留已有的 DDS 配置或中间件选择。Agent 在第一次实际点击时创建通信节点，纯读取任务不创建点击接口。每次点击前最多等待 5 秒，检查视觉端 `command_receiver` 和视觉、运动反馈话题。未连通时打印缺少的端点并停止，不发送点击。

终端 6 和任务目录 `audit/*click_progress.json` 会记录发布坐标、视觉定位回执和收到的目标提交消息。`action_requested` 表示执行器接到请求，实际发布以“已向 … 发布一次点击”为准。发布后最多等待 45 秒，需先收到坐标匹配的视觉回执，再收到 `movement_status=1`。等待期间不补发。控制端的完成消息不带请求编号，应避免其他程序同时发起动作。

## 从任务到动作与结果验证

1. **当前画面与手册。** 保留用户原始输入，先取当前屏幕识别界面，随后对原句和拆分的检索需求分别做 LlamaIndex 混合检索，附回原文及相关小节。DeepSeek 根据手册、观察和可用工具补全必要操作，依据不足时按[规划预算](AGENT_PLANNING.md#主动补查的边界)分组补查。原文不足不代表可以补造操作路径。
2. **明确目标。** 开启、关闭、选中、展开、显示值分别用结构化条件表达。`intent=ensure` 达成状态后跳过；`intent=act` 表示明确执行一次。不会自动补上“执行前必须处于相反状态”，也不会因菜单位置假设而替换目标按钮。
3. **逐步观察。** 每一步取新帧定位并核对实际状态。测量信源先核对当前值和展开状态。已收起且值正确时跳过。值不同时展开，在列表的新画面中点击目标选项，再验证收起后的真实值。信源不明时暂停。水平页首行使用局部放大和全屏对照，详见[局部定位与下拉选择](AGENT_PLANNING.md#水平页首行的局部定位)。
4. **执行。** Agent 把 bbox 中心换算成视觉接口使用的 `1290 × 810` 坐标，发送一次 `/vision_srv/click_task`（`is_used_cord=true`）。视觉端与机械臂继续使用现有坐标链和运动控制；本次 Agent 调整不修改它们。
5. **验证与读取。** `/vision_srv/movement_status=1` 仅代表运动完成，必须重新取帧验证效果。每步最多三轮；状态明确未达到目标可重试，状态不确定则复核后暂停，硬件异常不自动重发。明确失败最多两次重规划，并携带已完成记录。测量任务可混合点击和 observe，最后保存实际读数、单位与信源；计划级最终条件另外取帧核对。

本机测量面板重开默认回到垂直页，已添加的测量项会保留。分类由顶部下划线、参数网格与页面判断复核。子项绿框表示焦点，开启状态看底色和同信源的结果栏。详见[测量页复核](AGENT_PLANNING.md#测量面板切页如何确认)。状态未知时先观察，明确要求单击时用单次动作语义。夹爪 rotate 标为不可用，不会发送旋转动作。

完整的保留规则、字段、日志及本次知识修正见 [Agent 规划与执行约定](AGENT_PLANNING.md)。实现入口：[规划器](../planning/operation_planner.py) · [闭环](../agent/phase3_loop.py) · [ROS 点击接口](../execution/ros2_click_executor.py)。

## 坐标偏移从哪一层查

工业相机和 D435i 各自检测屏幕四边形、调整边界并拉正。即使两张裁切图尺寸相同，同一像素所指的物理位置仍取决于两路四角是否对齐。终端 1 的视觉节点在启动时读取 `vision_test/configs/screen_registration.xml`。每次指定坐标点击先用 2×3 仿射矩阵把工业屏幕点映射到 D435i 拉正图（两路均为 1290×810），再通过 D435i 逆透视、对齐深度及彩色内参得到三维点。工业原图上的标记仅供对照。[两路屏幕处理](/home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/src/vision_test/src/base/VisionModule.cpp) · [正式点击计算](/home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/src/vision_test/src/module/utils/command_handler.cpp)

更新视觉程序或 XML 后，等当前任务结束，在旧终端 1 按 Ctrl+C。然后在项目根目录运行 `./scripts/start_rigol_agent.sh --window 1` 单独重开视觉节点。真实坐标点击时，该窗口的 `Screen click: RGB (...) -> D435i rect (...) -> raw (...)` 记录这次实际使用的三组坐标。只读诊断单独读取磁盘上的 XML。要查看当前配置的剩余像素误差，可用已有标注离线复算，或另采新姿态验证。[双相机配准诊断操作说明](STEREO_REGISTRATION.md)

| 想查的位置 | 应看的证据 |
|---|---|
| 模型是否框对了组件 | 坐标诊断目录中的 `inputs/rgb_screen.png` 和 `01_rgb_screen.png`。用同一次取帧核对框、中心点和组件边界。工具栏测量入口用 `Measure`；整图没有得到唯一且位置相符的框时，放大同一帧右上工具栏复查一次，再将框换回原图坐标。通道设置菜单内部的入口用 `ChannelMenuMeasure`，单独检查菜单内容区。 |
| 两路屏幕是否指向同一处 | 对照 `inputs/rgbd_screen.png`、`02_rgbd_screen_live.png` 和 `target_comparison.png`。青色为发送点，黄色为二维仿射配准后的位置，紫色为对 D435i 屏幕图独立调用 VLM 得到的参考框及中心。缺少实时裁切帧时跳过该对照。历史文件名带 `reconstructed` 的图来自本地复算。 |
| 反投影和笔尖落点是否一致 | `03_rgb_raw.png`、`04_rgbd_raw.png` 是诊断复算，`trace.json` 记录帧时间、使用的参数和坐标。实际相机三维目标看点击期间的 `/vision_srv/movement_info`；笔尖是否接触目标还要核对机械臂反馈及现场落点。 |

每次坐标诊断保存到 `data/perception_results/<运行时间>_screen_trace/`，先看 `coordinate_flow.png` 获取全貌。交互任务的逐步结果在 `data/perception_results/<运行时间>_interactive/task_NNN/`，按 `round → step → attempt → before/after` 查看 JSON 和标注图；原始取帧在 `data/vision_frames/`。规划失败时看任务目录的 `planning_error.json`。新增 `request.json` 保存原始输入，`audit/` 依序记录检索依据、提示、模型计划、校验差异、动作反馈与实际读数。

## D435i 单相机点击诊断

排查手眼和触笔链路时，可使用 `scripts/vision/diagnose_d435i_target.py`。保持视觉节点、Piper 控制端运行，交互 Agent 留在输入提示处。此脚本只订阅 D435i 原图、点云、内参及机器人反馈，不使用工业相机图像、屏幕透视拉正、双相机仿射或 `y-15` 补偿；视觉进程本身仍可能同时打开两台相机。

~~~zsh
source /opt/ros/humble/setup.zsh
source /home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install/setup.zsh
cd /home/cjailab/Desktop/rigol_agent

# 只读：获取 D435i 新帧，定位目标并保存三维计算依据
/usr/bin/python3 -s scripts/vision/diagnose_d435i_target.py --target CH3

# 真实点击：重新取帧和识别，经现有机械臂控制端执行一次，不自动重试
/usr/bin/python3 -s scripts/vision/diagnose_d435i_target.py --target CH3 --execute
~~~

定位通过已登录的本机 **Codex CLI** 调用模型，默认沿用其配置（本次实测为 `gpt-6-astra`），可用 `--model` 指定。它是独立图像调用，不继承当前对话历史，也不调用 DeepSeek 或 Qwen。执行期间保持仪器位置和机械臂起始姿态不变；若位姿改变、图像停止、深度不足或屏面异常，会退出并保存原因。

本脚本做的是“一次目标点击”诊断，不承担通道开关任务规划，也不会根据 `on/off` 跳过点击。默认只读运行不会发布任何动作。`--execute` 将相机系 XYZ（米）和屏面 RPY（弧度，`Rz Ry Rx`）发布一次到 `/vision_srv/movement_info`，复用现有手眼矩阵、触控笔偏移、20 mm 预接近、接触、撤离和回原位逻辑。控制端仍发布原有 RViz 目标快照。完成反馈仅表示运动完成，真实落点和组件状态需现场核对。

结果目录为 `data/perception_results/<时间>_d435i_target/`：

| 文件 | 内容 |
|---|---|
| `d435i_rgb.png`、`target_annotated.png`、`target_zoom.png` | 原图、目标框与点击十字、局部放大；青色轮廓仅用于选屏面深度，不参与像素拉正。 |
| `localization.json`、`model_prompt.txt` | Codex 的原图像素定位及输入提示。 |
| `cloud.npy`、`capture.json` | 实际彩色光学系点云、内参、图像/点云时间和当帧 TF、法兰反馈。 |
| `geometry.json` | 点击原图像素、相机系 XYZ、基座系预测点、取深样本数、平面残差和法向。 |
| `controller_parameters.json` | 向运行中节点查询到的手眼文件、内容及 SHA256、触控笔参数。 |
| `execution.json` | 仅执行模式生成，记录实际发送目标、控制端反馈和匹配本次目标的变换快照。 |
| `error.json` | 未定位、无深度或连接失败等原因；不自动借用旧框或补发动作。 |

**如何解释对照结果：** 当前视觉端没有 D435i 原图像素直接取深的外部接口，所以该脚本采用已发布的原生深度点云（SDK 已转换到彩色光学系），投回原图后，在点击像素 15×15 邻域内取彩色系 Z 中位数（点云经过降采样，窗口需覆盖至少3个有效样本）并沿该像素射线求 XYZ。正式点击路径使用对齐深度图取样，二者取深方式不同。若单相机方案在多个位置都能命中，而双相机方案偏移，应优先比较双相机映射及两种深度取样；不能仅凭一次成功证明全部手眼参数正确。若两条路径都偏，则继续核查深度、手眼、TCP 和执行反馈。模型给出的屏面四角也需目视复核；非零畸变参数暂不支持，脚本会明确退出。

本次 Codex 已在上一轮保存的 D435i 原图中定位 CH3，输出点击像素 `(476, 628)`，见[离线框选图](../data/perception_results/2026-12-11_19-00-10_d435i_codex_offline/target_annotated.png)。该记录只验证了模型定位调用；测试时现场进程已关闭，未运行本脚本的真实点击，不能据此评价手眼准确性。

## 按现场现象排查

| 现象 | 首先看哪里 |
|---|---|
| 等待 `rgb_screen` 超时，或 Qt 右图只截到半块屏幕 | 在 Qt 核对两路原图和分割边界。可在已有 ROS 终端运行 `ros2 topic hz /vision_srv/camera/rgb_screen` 或查看 `/vision_srv/rgbd_screen_status`。若视觉日志提示使用标定四边形回退，即使显示分割成功也要以实际裁切为准。 |
| 已定位，但视觉端取消动作 | 查看终端 1 及 `/vision_srv/srv_info` 的原因，例如屏幕深度平面的法线超限。先检查 D435i 裁切和深度，再查手眼变换。 |
| 已发布点击，尚无本次坐标回执 | 看终端 1 是否收到 `click_task`。若正在定位，核对两路屏幕是否都更新。 |
| 视觉已定位，尚无目标提交或完成反馈 | 查看终端 1 的深度结果和终端 5 的相机目标转换日志。若出现拒绝相机目标，核对 `/end_pose` 等对应条件。 |
| 法兰目标已提交，仍无完成反馈 | 在终端 5 查看 MoveIt 执行和返回阶段。若 CAN 报 `Network is down`，用 `ip -details -statistics link show can0` 检查接口状态。 |
| 机械臂动了，但任务没推进 | 对照同一次尝试的 before/after JSON、标注图以及计划里的预期条件，区分状态误判、落点偏移和步骤条件不成立。单看完成反馈无法验证示波器状态。 |
