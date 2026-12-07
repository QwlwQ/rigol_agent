# Rigol Agent 组会汇报｜从屏幕识别到触笔点击

**2026 年 12 月 5 日 · RIGOL DHO804 / Piper · Phase 3**

制作说明：共 6 页，16∶9。第 1 页兼作封面，第 1～5 页讲点击链路，第 6 页讲知识检索。各页的「讲解」和出处放入演讲者备注。第 5 页保留视频位置，由汇报人补录。

## 第 1 页　一次真实点击如何确认成功

**12 月 4 日，Agent 收到“打开模拟通道 3”，Piper 完成点击，执行后图像确认 CH3 从关闭变为开启。**

| 点击前 · 11:14:34 | 点击后 · 11:15:00 |
|---|---|
| ![执行前的工业相机图像，CH3 卡片关闭](../../data/perception_results/2026-12-04_11-14-01_interactive/task_002/interactive_002_round_01_step_01_attempt_01_before_01_annotated.jpg) | ![执行后重新取帧，CH3 卡片呈紫色](../../data/perception_results/2026-12-04_11-14-01_interactive/task_002/interactive_002_round_01_step_01_attempt_01_after_02_annotated.jpg) |

两图并排，按相同比例放大底部通道栏，保留 CH2、CH4 作参照。图下只放一行：**定位 CH3 → 触笔接触并撤离 → 重新取帧验证**。

**讲解**　此前观察到笔尖有时落在目标上方。排查时把问题拆成两段：视觉给出的三维目标在哪里？机械臂怎样把笔尖送到那里？本次有一次可追溯的通道状态变化。原运行随后因重复规划步骤又进入识别，后续已修正并做离线回放；点击精度和多次重复成功率仍待测量。[点击前记录](../../data/perception_results/2026-12-04_11-14-01_interactive/task_002/interactive_002_round_01_step_01_attempt_01_before_01.json) · [点击后记录](../../data/perception_results/2026-12-04_11-14-01_interactive/task_002/interactive_002_round_01_step_01_attempt_01_after_02.json)

## 第 2 页　CH3 的框中心怎样变成三维目标

![screen_trace 四视图：上排为两路屏幕图，下排为两台相机的原图](../../data/perception_results/2026-12-02_16-51-20_screen_trace/overview.jpg)

**读图顺序**　在四视图上叠加三个箭头，顺序为 **左下 → 左上 → 右上 → 右下**。另用细箭头从右下指向右上，表示 D435i 独立检测屏幕边界并生成自己的透视矩阵。

| 双路提取屏幕 | 工业相机选点 | D435i 取深度 |
|---|---|---|
| 各自检测边缘，按面积筛选凸四边形，调整四角后拉正到 1290 × 810 | Qwen-VL 在 RGB 屏幕图框出 CH3，框中心取整为 **(464, 745) px** | 复用到 D435i 屏幕图，Y 补偿 −15 px 得 **(464, 730)**；用 D435i 的逆透视矩阵复算到彩色原图 **(491, 624) px** |

**讲解**　深度已经对齐到 D435i 彩色原图。视觉节点在目标像素的 9 × 9 邻域取有效深度中位数 Z，用同一相机的彩色内参反投影得到相机系 (X, Y, Z)。图中像素来自 **12 月 2 日的诊断样例**：右上图是脚本本地重建，右下十字是复算点；该次追踪止于二维。第 4 页给出另一次真实执行记录中的三维值。[坐标追踪记录](../../data/perception_results/2026-12-02_16-51-20_screen_trace/coordinate_walkthrough.md) · [视觉节点点击计算](/home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/src/vision_test/src/module/utils/command_handler.cpp:477) · [深度取样与反投影](/home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/src/vision_test/src/devices/camera/d435i_video_capture.cpp:101)

## 第 3 页　两路图都拉正了，为什么同一像素仍会偏

| 细小偏差 · 同一组件的局部对照 | 大幅偏差 · 深度相机裁错了屏幕 |
|---|---|
| ![CH3 两路裁切图的局部放大与选点](../../data/perception_results/2026-12-02_16-51-20_screen_trace/target_comparison.png) | ![现场错误裁切，上部是墙面，底部通道栏缺失](../../data/perception_results/2026-12-04_10-55-38_interactive/task_001/diagnostic/rgbd_screen_full.png) |
| 青色为复用点，黄色为 Y 补偿点，紫色为 D435i 图上独立框选的中心。 | 旧检测器找不到四角时套用固定矩形，仍上报成功。墙面进入取样区后，本次平面倾角检查拒绝执行。 |

**已修正**　删除 D435i 固定矩形回退，默认边缘阈值由 68 调至 50。现场预览恢复了底部通道栏；新版检测器用原图回放得到屏幕轮廓，空白图返回分割失败。[阈值调整后的实拍裁切图](../../data/perception_results/2026-12-04_10-55-38_interactive/task_001/diagnostic/rgbd_after_threshold_50.jpg) · [裁切失败记录](../../data/perception_results/2026-12-04_10-55-38_interactive/task_001/diagnostic/events.log)

**讲解**　两台相机视角不同，跨图复用像素要求各自检测到的四角对应同一组物理位置。12 月 2 日局部图中，青点比紫框中心靠左约 46 px；这个差值混合了裁切误差和两次框选的差异。现有 −15 px 只沿屏幕图 Y 轴补偿。下一步用两路**实时**裁切图上的多个相同标志点测横纵残差，再用留出的点验证是否需要二维配准。[检测代码](/home/cjailab/Desktop/RIGOL/ws_siasun-1.3/ws_siasun-1.3/src/vision_test/src/module/detector/screen.cpp:258) · [局部对照数据](../../data/perception_results/2026-12-02_16-51-20_screen_trace/trace.json)

## 第 4 页　手眼平移微调，触笔从屏前沿法向接触

**定位**　相机系三维点 → 手眼变换与当前法兰位姿 → 基座系笔尖目标 → 扣除工具偏置，得到法兰目标。对比同一组 18 个样本的 PARK 标定存档，当前手眼平移在法兰坐标系中微调了 **(−10, +5, 0) mm**。[标定存档](/home/cjailab/grasp_demo/src/grasp/config/session_20261016_194343/hand_eye_transformer.yaml) · [执行配置](/home/cjailab/grasp_demo/src/grasp/config/hand_eye_transformer.yaml)

**运动示意**　画屏幕侧视图，标出屏幕法线、屏前点和接触点。用四段箭头表示：

**动作起点 → 屏前 20 mm → 沿法向直线接触 → 直线撤回屏前点 → 返回起点**

**速度与反馈**　直线段按行程速度倍率和笛卡尔速度设置缩放，默认请求速度 **0.10 m/s**。到达屏前点后以实机关节反馈确认，接触后随即撤离。实际笔尖瞬时速度及接触力仍待测量。[运动实现](/home/cjailab/grasp_demo/src/grasp/src/moveit_pose_goal_node.cpp:288) · [启动参数](/home/cjailab/grasp_demo/src/grasp/launch/piper_control.launch.py:56)

**讲解**　12 月 4 日 11:14 的 CH3 动作，相机系目标为 **(−54.0, 90.6, 316.0) mm**；基座系屏前法兰与接触法兰分别为 **(316.7, 87.4, 199.7)** 和 **(336.6, 88.2, 201.7) mm**。二者相距约 20 mm。日志依次确认屏前、接触、撤离和返回到位；对应屏幕在第 1 页显示为开启。手眼微调对落点精度的独立贡献还需多点对照试验量化。[同次坐标日志](/home/cjailab/.ros/log/camera_target_transform_node_35700_1796354012233.log:3) · [同次运动日志](/home/cjailab/.ros/log/moveit_pose_goal_node_35696_1796354012268.log:25)

## 第 5 页　实机演示｜打开模拟通道 3

> **视频占位 · 由汇报人录制后插入**  
> 页面中央预留 16∶9 视频区域，约占页面宽度的 80%。视频内左侧拍机械臂、笔尖和示波器，右侧同步显示 Agent 终端。占位框以外仅保留下方图注。

**图注**　输入“打开模拟通道 3” → Agent 识别 CH3 关闭 → 触笔单击、撤离 → Agent 重新取帧，确认 CH3 开启。

**录制提示（备注）**　从 CH3 已关闭的状态开始。接触和撤离时保留笔尖画面，结尾同时展示屏幕上已亮的紫色 CH3 标识与终端中的 `CH3=on`、步骤验证通过。机械臂完成反馈和屏幕状态验证是两个可分别观察的时刻。

## 第 6 页　下一步：让 DeepSeek 按说明书证据规划

**现状**　已有 **1,003 条结构化知识记录、235 个说明书原文块**。当前主要靠关键词、词频和人工加分选取摘要。用“测量通道 2 的周期”做离线查询，五条摘要中出现“单周期面积”和“周期有效值”，却漏掉了手册中已有的“水平测量参数”（第 132 页）和“选择测量源”（第 140 页）。口语“把第一路波形往上挪一点”没有召回摘要。[当前检索器](../../knowledge/retrieval/knowledge_retriever.py) · [结构化记录](../../data/knowledge/DHO804/manual_extracted/knowledge_records.jsonl) · [手册原文块](../../data/index/DHO804/source_chunks.jsonl)

**拟议流程 · 检索增强生成（RAG）**  
用户任务 → **关键词与语义向量并行检索** → **融合候选，按页码和来源回取原文上下文** → **DeepSeek 结合证据生成可验证的操作步骤**。

**验收与后续**　对“通道 2 的周期”和“第二路波形重复一次要多久”共用一组验收证据：能否同时找到测量入口、周期所属分类和信源选择。先离线对比新旧检索，再根据漏项增加 Agent 针对缺失证据主动补查的能力。

**讲解**　关键词适合保留 CH2、Period 等精确标识，语义检索用于把口语与手册术语联系起来。参考 Datawhale 将 RAG 分为检索和生成两个环节的示意，本页把两者具体落实到 DHO804 手册和 DeepSeek 规划。混合检索和主动补查为下一阶段工作。[Datawhale《RAG 简介》及图 1-1](https://github.com/datawhalechina/all-in-rag/blob/main/docs/chapter1/01_RAG_intro.md)
