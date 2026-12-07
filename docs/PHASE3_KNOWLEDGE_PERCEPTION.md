# Phase 3 知识驱动视觉操作

## 1. 当前目标

Phase 3 的正式入口接收一条自然语言任务，完成说明书检索、任务规划、视觉定位、机械臂点击和动作后的状态确认。

```text
用户任务
  -> 检索说明书 JSONL
  -> DeepSeek 生成 OperationPlan
  -> Qwen3-VL 获取当前图像并定位当前步骤
  -> ROS2 发送一次屏幕点击
  -> 机械臂完成目标动作并返回 movement_status=1
  -> Qwen3-VL 获取新图像确认预期状态
  -> 进入下一步，或根据反馈重试、重规划
```

当前仓库已经接入真实视觉话题和正式机械臂点击链路。四通道开启只是当前的闭环验收任务，不能把它写成固定的通道专用逻辑。

## 2. 计划、观察和工具的职责

### 2.1 计划

DeepSeek 读取用户任务和说明书检索摘要，生成 `OperationPlan`。计划包含目标、动作顺序、前置状态和动作后的预期状态，不包含图片坐标。

例如，任务“先后打开模拟通道 CH1 到 CH4”应形成四个有序步骤。

```text
CH1  click  预期 CH1=on
CH2  click  预期 CH2=on
CH3  click  预期 CH3=on
CH4  click  预期 CH4=on
```

DeepSeek 可能根据当前反馈调整步骤顺序、前置条件或目标。它不能替代动作后的视觉确认。

### 2.2 观察

Qwen3-VL 只处理当前图像和当前步骤，返回组件 bbox、状态和置信度。每次点击前和点击后都获取新帧，上一帧的 bbox 不会直接用于下一步。

读取任务会进入观察路径，例如“查看四个模拟通道的位置和状态”。观察路径会调用 Qwen3-VL 并输出结果，不发送机械臂点击。

### 2.3 工具

- 说明书检索工具提供操作步骤和术语依据。
- DeepSeek 负责任务拆解和反馈后的重规划。
- Qwen3-VL 负责图像中的组件定位和状态判断。
- `Ros2ClickExecutor` 向 `/vision_srv/click_task` 发布一次点击并等待动作完成。
- `Phase3Loop` 负责单步执行、动作后验证、重试和重规划。

这些工具不从 `visual_knowledge.yaml` 读取固定 bbox。视觉知识只提供别名、状态描述和识别约束。

## 3. 视觉输入

| 名称 | ROS2 话题 | 用途 |
| --- | --- | --- |
| `screen` | `/vision_srv/camera/rgb_screen` | 视觉端处理后的触摸屏图像，供屏幕组件定位和点击使用 |
| `rgbd_screen` | `/vision_srv/camera/rgbd_screen` | RGB-D 屏幕图像，供视觉端和机械臂目标转换链路使用 |
| `board` | `/vision_srv/camera/board` | 物理面板图像，供物理按键和旋钮识别使用 |
| `rgb_raw` | `/vision_srv/camera/rgb_cam_raw` | 整机 RGB 原始图像，供 Qt 检查相机视角使用 |

当前 Agent 的屏幕点击使用 `rgb_screen`。机械臂目标转换还需要 RGB-D 图像、手眼矩阵和持续的末端位姿，因此只有 `rgbd_screen` 有帧时不能开始屏幕点击。

视觉端负责屏幕检测、裁切、透视校正和输出尺寸处理。Agent 不重复裁切。

屏幕帧的目标尺寸是 `1290×810`。Qwen3-VL 当前按 `normalized_1000` 返回坐标，客户端在 `perception/vlm_client.py` 中换算回当前输入帧的像素坐标。点击适配器再把当前帧坐标转换为 `1290×810` 的机械臂视觉坐标。

检查框选结果时必须同时查看原始输入帧、`image_size`、`coordinate_mode` 和带框图片。不能用知识文件中的布局描述代替当前图像定位。

## 4. Qt 和视觉端

当前 Qt 客户端使用以下状态接口。

```text
/vision_srv/send_image_status
/vision_srv/send_screen_image_status
/vision_srv/send_board_image_status
```

旧接口 `/vision_srv/send_screen_image` 不属于当前客户端接口，不要使用。

Qt 页面中确认以下内容。

- RGB 原始画面完整包含示波器。
- RGB-D 原始画面可以看到屏幕和深度相机范围。
- RGB 屏幕图像已打开。
- RGB-D 屏幕图像已打开。
- 需要识别物理面板时再打开 board 图像。
- RGB 屏幕状态中的 `split_success` 为 `true`。

可以在已有 ROS2 终端中查看状态，不需要新增检查终端。

```zsh
ros2 topic echo /vision_srv/rgb_screen_status --once
ros2 topic echo /vision_srv/rgbd_screen_status --once
ros2 topic hz /vision_srv/camera/rgb_screen
ros2 topic hz /vision_srv/camera/rgbd_screen
```

Agent 端 HTTP 客户端已经设置 `trust_env=False`，不会读取系统的 HTTP、HTTPS 或 SOCKS 代理变量。启动 Agent 不需要再执行 `unset ALL_PROXY` 一类命令。ROS2、Qt 和视觉节点仍使用各自的环境设置。

## 5. 正式启动顺序

在本机图形桌面打开一个终端，执行以下命令即可依次打开六个独立的 GNOME Terminal 窗口。每个窗口运行一个程序，可以分别看日志或按 Ctrl+C 结束。

```zsh
cd /home/cjailab/Desktop/rigol_agent
./scripts/start_phase3.sh
```

| 使用场景 | 项目根目录下的命令 | 终端 6 输入示例 |
|---|---|---|
| 观察组件及坐标转换 | `./scripts/start_phase3.sh` | `CH2` |
| 正式测试机械臂点击 | `./scripts/start_phase3.sh --execute` | `打开模拟通道 CH2` |
| 只启动视觉、数据流、视频流和 Qt | `./scripts/start_phase3.sh --vision-only` | 仅开终端 1～4 |

切换观察和执行模式时，等当前任务结束，在终端 6 的输入提示处输入 `q`，然后在启动器所在终端运行目标模式的命令。启动器复用终端 1～5，只补开新的终端 6。两种六窗口模式都会启动 Piper 控制端；真实执行模式下，确认 Qt 画面和机械臂就绪后再输入任务。

各窗口使用 `zsh -f`，ROS 环境通过对应工作空间的 `setup.zsh` 加载。启动器检测到上一个程序进程后才打开下一个窗口。

做 CH1～CH4 等视觉测试时，运行 `./scripts/start_phase3.sh --vision-only` 只开终端 1～4。之后再运行完整命令即可补开终端 5 和 6。各窗口对应的手动命令见下文。

必须按以下顺序启动。终端编号就是实际使用的终端。

```text
终端 1  视觉节点
  -> 终端 2  rosbridge
  -> 终端 3  视频流
  -> 终端 4  Qt 客户端
  -> 终端 5  机械臂正式控制
  -> 终端 6  屏幕坐标诊断（默认）或任务 Agent（--execute）
```

在 Qt 中确认 RGB 和屏幕裁切画面正常后，在终端 6 按所选模式输入组件名或任务。

### 5.1 终端 1 视觉节点

```zsh
zsh -f
source /opt/ros/humble/setup.zsh
source /home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install/setup.zsh
export LD_LIBRARY_PATH=/home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install/vision_test/lib/vision_test:/home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install/vision_test_msgs/lib:/usr/local/lib:$LD_LIBRARY_PATH
/home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install/vision_test/lib/vision_test/vision_test_module
```

如果 ROS2 中已经存在 `/image_publisher`、`/command_receiver` 等视觉节点，不要重复启动第二个 `vision_test` 实例。相机只能由一个视觉进程占用。

### 5.2 终端 2 rosbridge 数据流

```zsh
zsh -f
source /opt/ros/humble/setup.zsh
source /home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install/setup.zsh
ros2 launch rosbridge_server rosbridge_websocket_launch.xml port:=9090
```

### 5.3 终端 3 视频流

```zsh
zsh -f
source /opt/ros/humble/setup.zsh
source /home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install/setup.zsh
ros2 run web_video_server web_video_server --ros-args -p port:=9091
```

### 5.4 终端 4 Qt 客户端

```zsh
/home/cjailab/Desktop/RIGOL/RIGOL_AITestClient-deploy/build/ai_test_client
```

Qt 只用于查看和调整视觉端画面。Agent 的 bbox 来自 Qwen3-VL 对当前 `rgb_screen` 或 `board` 帧的识别。

### 5.5 终端 5 机械臂正式控制

```zsh
zsh -f
source /opt/ros/humble/setup.zsh
source /home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install/setup.zsh
source /home/cjailab/grasp_demo/install/setup.zsh
ros2 launch grasp piper_control.launch.py can_port:=can0
```

终端 5 需要先 source `ws_siasun-1.3`，因为 `grasp` 的相机目标转换节点使用其中的 `vision_test_msgs` 消息定义和类型支持库，再 source `grasp_demo` 启动新型号 Piper 链路。这里只复用消息和接口，不启动 `ws_siasun` 中旧的 Duco、`aivt` 或 `robot_control` 节点。

这条命令启动正式 Piper、MoveIt、手眼目标转换和动作反馈节点。启动命令只指定 CAN 端口，不增加独立的使能、自动回零、位姿桥接或归位命令。

正式控制程序的现有行为如下。

- Piper 驱动按启动配置完成设备初始化。
- 每次收到一个有效视觉目标时记录动作开始位姿。
- 机械臂到达目标后按现有程序返回该动作开始位姿。
- 返回完成后发布 `/vision_srv/movement_status=1`。
- 相机目标转换使用配置文件中的触控笔 offset，不再要求额外的 `tool_offset_configured` 使能参数。
- 手眼矩阵、末端位姿新鲜度、目标距离和相邻目标位移仍由控制节点检查，这些是目标转换和运动安全条件。

等待机械臂到达动作开始位置后，再确认 Qt 中的 RGB 和屏幕裁切画面正常。

如果修改了 `/home/cjailab/grasp_demo/src/grasp` 的源码，需要先重新构建 `grasp` 包，再使用上面的 `install` 工作空间启动。

### 5.6 终端 6 屏幕坐标诊断（默认）

一键启动时这个窗口运行以下命令，只采集画面和调用 Qwen-VL 定位组件。

```zsh
zsh -f
source /opt/ros/humble/setup.zsh
source /home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install/setup.zsh
cd /home/cjailab/Desktop/rigol_agent
python3 scripts/trace_screen_point.py
```

每次输入一个组件名，例如 `CH1`。查看本次结果后，可继续输入 `CH2` 或输入 `q` 结束。每个组件都会重新取帧，结果单独保存。定位成功后先看 `coordinate_flow.png`，需要核对精确坐标、图像来源时看 `trace.json`。直接查看正式视觉节点见第 6.1 节；诊断脚本的图例见第 6.2 节。

### 终端 6 任务 Agent（真实执行）

启动器加 `--execute` 会在终端 6 运行下面的命令。手动启动时使用同一工作目录及 zsh 环境。

```zsh
python3 scripts/interactive_agent.py --source auto
```

输入任务后，Agent 会显示 DeepSeek 计划，然后按步骤调用 Qwen3-VL。设置任务每一步都会等待机械臂完成，再重新识别当前画面。终端会显示当前轮次、步骤、识别阶段、bbox、置信度和机械臂反馈等待时间。任务完成或失败后回到输入提示，可以继续输入新任务。输入 `q`、`quit` 或 `exit` 结束。

交互 Agent 每次启动后，在首个任务开始时按本机时间创建运行目录，例如 `data/perception_results/2026-11-27_14-30-05_interactive/`。同一终端连续输入的任务依次保存到 `task_001/`、`task_002/`，终端会打印当前任务的保存路径。只读观察和闭环观察都将 JSON 与对应的 `_annotated.jpg` 放在同一个任务目录中。

每次闭环观察完成时立即保存。视觉帧源会连续获取少量候选帧，按边缘清晰度选择其中最好的一帧再交给 Qwen3-VL。文件名包含轮次、步骤、尝试次数和 `before` 或 `after` 阶段。JSON 保存当前图像、目标组件、状态、置信度、bbox 和 `vision_sharpness`。标注图会在框旁显示目标名称、感知状态和置信度。即使闭环失败，已经完成的观察也会保存，便于判断是没有找到目标、状态没有改变，还是机械臂反馈超时。原始帧仍保存在 `data/vision_frames`，用于追溯视觉端输出。

只检查相机和框选结果时使用观察模式。

```zsh
python3 scripts/interactive_agent.py --source auto --observe-only
```

`--source auto` 会根据任务选择视觉输入。屏幕、菜单和触摸屏任务使用 `screen`。物理按键和旋钮任务使用 `board`。当前物理面板执行器尚未接入，因此物理按键和旋钮任务可以观察，旋钮旋转、插拔和接线仍需要人工完成。

## 6. 一次点击的实际链路

```text
当前帧
  -> Qwen3-VL bbox
  -> bbox 中心点
  -> /vision_srv/click_task
  -> vision_test 生成 /vision_srv/movement_info
  -> camera_target_transform_node 生成 /target_pose
  -> moveit_pose_goal_node
  -> Piper
  -> /vision_srv/movement_status=1
```

Agent 对每个目标只发布一次 `ClickTask`，其中 `is_used_cord=true`。它不持续发布相同位姿，因此不会因为点击消息频率造成机械臂来回抖动。

### 6.1 直接查看正式视觉节点的输出

**看两路现场裁切。** 在项目目录运行 `./scripts/start_phase3.sh --vision-only` 启动视觉端与 Qt。Qt 连上 rosbridge 后，打开工作面板的图像“连接”（`/vision_srv/send_image_status`）。普通预览会在各路裁切成功后发布工业相机的 `/vision_srv/camera/rgb_screen` 和 D435i 彩色相机的 `/vision_srv/camera/rgbd_screen`。要在 Qt 并排查看，进入 **屏幕重投影参数设置**，点击 **屏幕分割重投影显示**（`/vision_srv/send_screen_image_status`），该页的两个视频框显示这两个话题。

如需定位缺图原因，在已加载 ROS 的 zsh 中逐条执行。检查按钮时先运行第一行，随后点击 Qt 按钮；后两行读取实际图像消息中的宽度。

```zsh
source /opt/ros/humble/setup.zsh
source /home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/install/setup.zsh
ros2 topic echo /vision_srv/send_screen_image_status --once
timeout 5s ros2 topic echo /vision_srv/camera/rgb_screen --once --field width
timeout 5s ros2 topic echo /vision_srv/camera/rgbd_screen --once --field width
```

若只收到 RGB，先看 `/vision_srv/camera/rgbd_cam_raw` 是否有新帧，再看 `/vision_srv/rgbd_screen_status` 是否有新消息以及 `split_success` 的值。终端 1 若打印 `Using calibrated RGB-D screen fallback`，该轮使用了预设四边形，此时分割仍可报告成功。应对照实际屏幕边界。等待超时只表示该时段未收到消息。

**对照同一个物理点。** 示波器和相机静止时，选 CH2 高亮卡片的同一个角，再选屏幕另一侧的清晰交点。在两张节点裁切图中读取各点原始像素，核对图像尺寸，比较对应点的 x、y 差值。工作面板和重投影页的控件缩放会改变显示尺寸。需要读像素时可通过本机视频服务器直接取这两个 ROS 话题的快照，用图像查看器按原图坐标读取；两次快照时间不同。

```zsh
snapshot_dir=$(mktemp -d)
for topic in rgb_screen rgbd_screen; do
    curl --noproxy localhost -fsS --max-time 6 "http://localhost:9091/snapshot?topic=/vision_srv/camera/$topic&type=png" -o "$snapshot_dir/$topic.png"
done
file "$snapshot_dir"/*.png
echo "$snapshot_dir"
```

**看执行时真正采用的点。** 空闲状态下开启工作面板图像“连接”后，`ros2 topic echo /vision_srv/detected_components --once` 可读原生 NanoDet 的 `screen_center`、`rgbd_pixel`、`depth_valid` 和 `camera_point`，这一分支的 Y 补偿为 −8 px。正式坐标点击使用 `ClickTask.is_used_cord=true` 分支，Y 补偿为 −15 px。它直接用 D435i 裁切矩阵的逆矩阵，把补偿后的屏幕点映到 D435i 彩色原图，按对齐深度取三维点。工业相机原图上的反投影点仅用于辅助对照。

2026-12-01 现场只读样例（原生预览消息，时间戳 `1796109001.581680297`）：`CH2_select` 的 `screen_center=(325,760)`、`rgbd_pixel=(438,626)`、`depth_valid=true`、`camera_point=(-0.07238,0.09068,0.31400) m`。可在相机和屏幕静止时，分别在 `rgb_screen` 与 `rgbd_cam_raw` 两张原尺寸快照上查看这两个像素落在卡片何处。对于新采样请使用新消息中的数值。

在下一次计划内的真实点击**之前**运行以下命令，点击结束后按 Ctrl+C。它只记录 ROS 消息，可用 `ros2 bag info <记录目录>` 查看各话题消息数。第 6 窗口的只读诊断本身不会产生这些点击和运动消息。

```zsh
ros2 bag record /vision_srv/click_task /vision_srv/movement_info /vision_srv/srv_info
```

`click_task.pt` 是视觉端收到的整数屏幕点；有效深度与屏幕平面检查通过后，`movement_info.pos` 是视觉端发出的相机系 XYZ（米）。现有“已定位屏幕坐标”日志打印的是输入点。坐标点击分支中的逆映射像素 `result_pts[0]` 没有写入 `net_result_pts`，而 Qt 的 `camera/localize` 红十字来自后者，因此不能据此核实该次点击的原图像素。若需要精确核实，观测位置在视觉节点 `CommandHandler::handleClick()` 中 `perspectiveTransform` 与 `get3DPointProcess` 所在处；可在此记录同次输入、补偿点、逆映射像素和 XYZ。

代码入口见 [Qt 显示开关](/home/cjailab/Desktop/RIGOL/RIGOL_AITestClient-deploy/mainwindow.cpp:2677)、[两路裁切与矩阵缓存](/home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/src/vision_test/src/base/VisionModule.cpp:179)、[正式坐标点击](/home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/src/vision_test/src/module/utils/command_handler.cpp:472) 和[原生预览与红十字绘制](/home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/src/vision_test/src/module/utils/command_handler.cpp:1011)。

### 6.2 用 Agent 诊断脚本辅助核对（只读复算）

在 Qt 中打开屏幕图像发送，保持页面与相机静止。从项目根目录直接执行下列命令。脚本按需在自身进程中加载本机的视觉工作空间。若自定义消息包不可用，脚本仍通过标准 ROS 图像消息采集画面，并在结果中记录裁切参数的来源。

```zsh
python3 scripts/trace_screen_point.py --target CH2
```

也可省略 `--target` 在终端输入组件名。脚本从现场抓图，调用当前配置的 Qwen-VL，并在 `data/perception_results/<时间>_screen_trace/` 保存本次结果。它只订阅 ROS 话题，不发送点击或运动指令。

优先看 `target_comparison.png`。脚本在 D435i 屏幕图上单独调用一次 VLM，仅传入图片和目标名称。如果得到唯一候选框，图中用紫色标出该框及中心，青色表示 Agent 的整数点击点，黄色表示应用 Y 方向 −15 像素补偿后的位置。图下的 dx、dy 表示点击点减去紫色中心的像素差（右、下为正），同时列出两点各自是否落在框内。该差值包含两次模型框选的不确定性。缺少唯一参考框时，原因记录在 `trace.json`。

要逐像素核对视觉端实际发布的裁切，请看 `inputs/rgb_screen.png` 和 `inputs/rgbd_screen.png`。收到 D435i 屏幕帧且工业图定位成功时，脚本生成带标注的 `02_rgbd_screen_live.png`。缺少该话题时，脚本记录缺帧并跳过这张图和 D435i 独立定位。历史目录中的 `02_rgbd_screen_reconstructed.png` 来自旧脚本的本地复算。`03_rgb_raw.png` 和 `04_rgbd_raw.png` 中的反投影标记仍是诊断脚本估算的位置。

`trace.json` 保存各帧的话题、发布时间差、模型回复、解析后的像素框、点击点、实际采用的参数和复算矩阵。原图与屏幕图按发布时间近似配对，复算结果可能与视觉节点内部该帧的矩阵有差异。实时裁切参数缺失时，脚本记录所用的 XML 路径；目标未找到时保留原图和模型理由。当前视觉端公开的是彩色深度预览，米制深度、三维目标和笔尖落点需要独立取证。

定位成功后打开结果目录中的 `coordinate_flow.png`，可沿箭头查看整条坐标流程。目录中的 `coordinate_walkthrough.md` 按顺序串起本次图片、像素坐标、逆矩阵和三维环节的数据来源。已有结果可用 `python3 scripts/render_screen_trace.py <结果目录>` 离线生成讲稿。组会单图示例见[屏幕坐标演示材料](../presentation_materials/screen_coordinate_demo.md)。

## 7. 通用闭环规则

`agent/phase3_loop.py` 对测量、通道控制和其它多步屏幕任务使用同一套闭环。

1. 执行当前步骤前获取新图像。
2. Qwen3-VL 重新定位当前目标并判断前置状态。
3. 前置状态不满足时不发送点击。
4. 发送一次点击并等待 `/vision_srv/movement_status=1`。
5. 动作完成后再次获取新图像。
6. 使用 `expected_changes` 验证当前步骤。
7. 当前步骤未达成时停在当前步骤，不能直接进入下一步。若目标组件已经找到但状态为 `unknown`，先重新获取画面确认，不能立即发送下一次点击。
8. 当前反馈无法满足计划时，将反馈和原计划交给 DeepSeek 重新规划。

重规划时，非观察任务中的屏幕点击步骤仍保持 `click` 动作。模型如果把这类步骤误写成 `observe`，规划器会恢复为原计划中的可执行点击步骤，避免重规划后出现没有执行步骤的空转。

已确认的通道状态会在同一轮重规划中作为反馈使用。它用于保留已经完成的步骤，不代表固定保存 CH1 到 CH4 的答案。

置信度阈值、动作后的状态验证和目标位移范围属于系统内部的闭环与运动安全逻辑，不需要用户为每个任务增加 enable 或 executable 参数。

## 8. 代码入口

| 功能 | 文件 |
| --- | --- |
| 说明书检索 | `knowledge/manual_repository.py`、`knowledge/retrieval/knowledge_retriever.py` |
| 目标解析 | `knowledge/retrieval/observation_targets.py` |
| DeepSeek 规划 | `planning/operation_planner.py`、`agent/llm.py` |
| Qwen3-VL | `perception/vlm_client.py` |
| 单步观察 | `perception/knowledge_observer.py` |
| 坐标转换 | `perception/coordinates.py`、`execution/action_dispatcher.py` |
| Phase 3 闭环 | `agent/phase3_loop.py` |
| ROS2 点击执行 | `execution/ros2_click_executor.py` |
| 交互入口 | `scripts/interactive_agent.py` |
| 视觉知识 | `data/knowledge/DHO804/visual_knowledge.yaml` |
| 正式机械臂启动 | `/home/cjailab/grasp_demo/src/grasp/launch/piper_control.launch.py` |

## 9. 知识文件的使用边界

`data/knowledge/DHO804/visual_knowledge.yaml` 维护别名、视觉描述、状态规则和界面约束。说明书解析 JSONL 维护操作步骤和证据。两者都不保存当前图片的固定 bbox，也不保存某一次任务的固定答案。

如果同一组件在真实画面中反复误识别，先检查当前帧尺寸、裁切质量和模型坐标模式，再补充视觉知识中的描述或状态规则。只有新增任务类型、动作类型或数据结构时才修改 Python 规划代码。

## 10. 当前状态和检查项

- Phase 3 已接入 DeepSeek、Qwen3-VL、ROS2 图像帧和一次性屏幕点击。
- `rgb_screen` 需要有持续帧，RGB 屏幕状态需要 `split_success=true`。
- 机械臂启动入口是 `grasp piper_control.launch.py`。
- 动作完成反馈是 `/vision_srv/movement_status`。
- 闭环只有在当前步骤的动作反馈和动作后视觉状态都满足时才进入下一步。若第一步动作完成后状态没有被确认，Agent 会停在当前步骤并重规划，不会直接继续点击后续组件。CH1 到 CH4 的完整连续成功需要在稳定画面下重新验证。

出现问题时优先查看以下内容。

```zsh
ros2 topic info /vision_srv/click_task
ros2 topic echo /vision_srv/movement_status --once
ros2 topic echo /vision_srv/rgb_screen_status --once
ros2 topic hz /vision_srv/camera/rgb_screen
```

如果屏幕没有帧，先在 Qt 中调整裁切并确认 `split_success`。如果点击框偏移，检查 `image_size`、`coordinate_mode` 和带框图片是否来自同一帧。不要启动第二个视觉实例，也不要把固定坐标写入 `visual_knowledge.yaml`。
