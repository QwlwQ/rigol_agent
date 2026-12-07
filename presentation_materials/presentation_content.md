# Rigol Visual Agent 阶段性科研汇报材料

> 面向 Rigol DHO804 数字示波器的知识驱动视觉操作 Agent
>
> 材料状态：阶段性汇报底稿
>
> 整理日期：2026-11-24

## 0. 汇报口径与证据范围

本材料根据以下内容整理。

- 原始总体计划：`new.md`
- 当前项目说明：`README.md`
- Phase 1 测试记录：`docs/PHASE1_TEST_COMMANDS.md`
- Phase 2 实现记录：`docs/PHASE2_MANUAL_KNOWLEDGE.md`
- Phase 3 当前文档：`docs/PHASE3_KNOWLEDGE_PERCEPTION.md`
- 当前 Python、ROS2 适配和视觉接口代码
- DHO804 说明书解析结果、知识记录和已有视觉结果
- 当前 `tests/` 中的自动化测试

`new.md` 是历史总体设计文件。它描述了目标系统、原定阶段和建议技术路线，不能直接作为当前完成情况的证明。当前实现情况以代码、现有数据文件和已记录的实机运行结果为准。

当前材料采用四种状态描述。

| 状态 | 含义 |
| --- | --- |
| 已完成 | 代码和现有数据能够直接证明功能已经实现 |
| 初步实现 | 主链路已经建立，但覆盖范围、稳定性或验收仍不足 |
| 正在调整 | 已有实现和实机问题，仍需要修改和复测 |
| 待确定 | 原计划提出过，但当前代码或实验记录尚不足以确认 |

## 1. 项目背景与总体需求？

### 1.1 项目要解决的问题

Rigol 示波器同时包含物理面板、触摸屏菜单、通道状态、测量分类和多级设置项。传统自动化流程通常依赖固定坐标、固定点击顺序或专用检测模型，设备画面发生变化、组件状态变化或动作未生效时，流程容易继续执行错误操作。

本项目希望构建一个面向专业仪器的视觉闭环 Agent，使系统能够根据用户的自然语言完成以下过程。

1. 理解用户希望完成的示波器任务。
2. 从 DHO804 说明书中检索设备功能和操作知识。
3. 根据当前屏幕或整机相机画面定位目标组件。
4. 判断目标当前状态和界面状态。
5. 规划下一步设备操作。
6. 调用现有视觉机械臂系统执行一次点击。
7. 获取动作完成后的新画面。
8. 判断操作是否真正生效。
9. 在状态不符合预期时重试或重新规划。
10. 在完成任务后返回观察结果或任务结果。

项目关注的研究问题是说明书知识、多模态视觉理解、动态操作规划和物理执行反馈如何组合成一个可验证的专业设备操作闭环。项目当前仍以真实 DHO804 的工程验证为主，没有声称已经形成通用示波器自动操作系统。

### 1.2 目标能力

最终目标可分为三层。

| 层次 | 目标能力 | 当前对应实现 |
| --- | --- | --- |
| 设备理解 | 识别通道、测量面板、垂直/水平分类和说明书操作关系 | 说明书 JSONL、关键词检索、DHO804 视觉知识 YAML |
| 视觉交互 | 在当前图像中定位目标、输出原图 bbox、识别状态 | Qwen3-VL、`ComponentLocator`、`KnowledgeDrivenObserver` |
| 物理闭环 | 点击、等待机械臂反馈、动作后再识别、失败时调整计划 | `Phase3Loop`、`Ros2ClickExecutor`、外部 ROS2/Piper 链路 |

### 1.3 原始技术路线

`new.md` 的原始方案采用云端模型和已有机器人系统组合。

- DeepSeek 负责自然语言理解、任务拆解、操作规划、知识提取和重规划。
- Qwen3-VL 负责图像理解、组件定位、bbox 输出和界面状态识别。
- Docling 与 PyMuPDF 负责 PDF 解析、页面结构、文本、表格和图片来源保留。
- PaddleOCR 计划用于文字和标签辅助定位。
- OpenCV 计划用于图像处理、透视校正和差异分析。
- Grounding DINO 作为视觉定位不稳定时的后备方案，原计划暂缓部署。
- 机械臂、ROS2、相机和原有视觉系统尽量复用，不在 Agent 中重新开发运动学。

### 1.4 当前实际系统架构

当前代码已经形成如下主链路。

```mermaid
flowchart LR
    U[自然语言任务] --> R[KnowledgeRetriever]
    R --> P[OperationPlanner]
    P --> D[DeepSeek OperationPlan]
    D --> O[KnowledgeDrivenObserver]
    O --> V[Qwen3-VL]
    V --> B[原始图像 bbox 与 observed_state]
    B --> C[CoordinateTransform / ActionDispatcher]
    C --> X[ROS2 ClickTask]
    X --> G[vision_test 与 grasp/Piper 链路]
    G --> F[movement_status=1]
    F --> N[获取新视觉帧]
    N --> S[StateValidator]
    S -->|通过| Next[下一步骤]
    S -->|失败或不确定| Retry[重试或 DeepSeek 重规划]
    Retry --> O
```

当前架构与原始计划的主要变化是，原计划把状态识别、动态规划和机械臂闭环分别放在 Phase 3、Phase 4 和 Phase 5。为了尽早验证端到端可行性，当前代码已经将它们部分整合到 Phase 3 入口中。该整合表示联调提前开始，不表示后续阶段已经完成。

## 2. 总体阶段规划

### 2.1 原定 Phase 划分

| 原定阶段 | 原始目标 | 当前对应情况 |
| --- | --- | --- |
| Phase 0 | 代码审查和迁移方案 | 已完成基础审查和项目结构调整，当前材料以现有实现为准 |
| Phase 1 | Qwen3-VL 视觉定位、bbox Schema、OCR 适配、定位测试 | VLM 定位 MVP 已实现，OCR 和正式三组对比实验未完成 |
| Phase 2 | PDF 解析、知识提取、来源追踪、知识检索 | 主流程已实现，记录核对和检索质量仍需完善 |
| Phase 3 | 状态 Schema、状态识别、状态转换和操作验证 | 已形成初步闭环框架，视觉质量和动作验证仍在调整 |
| Phase 4 | Task/Operation/Interaction Planner、Workflow、Replanner | 部分提前实现于 `planning/operation_planner.py` 和 Phase 3 闭环 |
| Phase 5 | Robot Adapter、Action Dispatcher、Feedback、State Validator | 屏幕一次点击链路已接入，稳定多步骤验收尚未完成 |
| Phase 6 | 综合测试、异常恢复、性能统计、文档和演示 | 尚未开始正式验收 |

### 2.2 当前汇报重点

当前阶段可以概括为“Phase 1 和 Phase 2 形成可用基础，Phase 3 完成端到端初步框架，正在进行真实设备联调”。

不应把以下内容写成已经完成。

- 不应把少量实机成功点击写成多任务完成率。
- 不应把 Qwen3-VL 返回的置信度写成准确率。
- 不应把说明书提取记录写成已经人工审核的知识库。
- 不应把当前闭环入口写成所有示波器操作都能执行。
- 不应把 `board` 物理面板识别写成已经具备物理按键执行能力。

## 3. Phase 1：视觉定位基础

### 3.1 阶段目标

原始 Phase 1 的目标是先验证视觉语言模型是否能够在真实示波器图像中理解自然语言目标并输出可执行 bbox，暂时不接入 ROS2 和机械臂。计划中的输入是当前图像、自然语言目标和可选设备知识，输出包括目标、bbox、图像尺寸、置信度和证据。

### 3.2 关键实现

| 模块 | 作用 | 证据路径 |
| --- | --- | --- |
| `Qwen3VLClient` | 通过 OpenAI 兼容 HTTP 接口提交图像和定位提示词，解析结构化 JSON | `perception/vlm_client.py` |
| `ComponentLocator` | 将逻辑目标解析为设备视觉描述，再调用 VLM | `perception/component_locator.py` |
| `TargetKnowledge` | 加载 DHO804 目标别名、视觉描述、状态规则和 prompt 约束 | `perception/target_knowledge.py`、`data/knowledge/DHO804/visual_knowledge.yaml` |
| `BoundingBox` / `LocateResult` | 对 bbox、图像尺寸、置信度和候选结果做 Pydantic 校验 | `models/perception.py` |
| 坐标转换逻辑 | 将模型常见的 0～1000 坐标映射回输入图像原始像素 | `perception/vlm_client.py`、`perception/coordinates.py` |
| 结果保存脚本 | 保存 JSON、推理时间和带框图片 | `scripts/locate_component.py`、`scripts/observe.py`、`scripts/inspect_agent.py` |
| 批量定性评估 | 对多张图片和多个目标保存结果，但不计算正式指标 | `scripts/evaluate_perception.py` |

当前 VLM 接口已经考虑了几类实际问题。

- 支持 `found=false` 和空候选框。
- 支持 `observed_state=on/off/unknown`。
- 对不合法 JSON 进行一次严格格式重试。
- 保存模型证据，便于检查“框对了但状态错了”的情况。
- 明确输入图片尺寸和坐标模式。
- HTTP 客户端设置 `trust_env=False`，避免系统代理变量影响模型请求。

### 3.3 已有实验结果

`docs/PHASE1_TEST_COMMANDS.md` 记录了真实 DHO804 图片上的定性测试。

- `000001.jpg` 上的 CH2 关闭状态定位。
- `000016.jpg` 上的 CH2 开启状态定位。
- `000016.jpg` 上的 Measure 入口定位。
- `000075.jpg` 上的 Vertical 分类定位。
- `000075.jpg` 上的 Maximum 测量项定位。

这些记录能够证明视觉定位 MVP 已经运行过，并且部分常见组件可以被 Qwen3-VL 直接框选。当前仓库中还保存了来自真实视觉话题的屏幕帧、JSON 感知结果和带框图片，说明 Phase 1 的定位能力已经进入真实相机输入，而不再只依赖离线示例图片。

### 3.4 尚未完成和技术问题

原始计划要求纯视觉、说明书辅助、参考图片辅助三组对比，并比较成功率、IoU 和推理时间。当前代码只具备批量定性记录能力，`scripts/evaluate_perception.py` 明确标注没有 Ground Truth，不计算正式 IoU、Precision 或 Recall。

以下功能仍待确定或实现。

- PaddleOCR 适配尚未接入当前主链路。
- 说明书参考图片尚未作为独立 VLM 输入模式完成对比。
- 没有系统化人工标注集，因此不能给出定位成功率。
- 当前相机图像存在反光、模糊、蓝色偏色和屏幕裁切质量波动。
- 通道开启颜色和选中高亮容易被 VLM 混淆。
- 单个 bbox 可能位置大致正确，但点击中心仍可能无法可靠触发目标。

因此 Phase 1 的实际结论是“视觉定位接口和定性验证基础已完成，正式评估体系和鲁棒视觉前处理尚未完成”。

## 4. Phase 2：说明书解析与知识提取

### 4.1 阶段目标

Phase 2 的目标是将 DHO804 官方说明书转换为可检索、可追溯的结构化知识，使 Agent 能够根据用户任务检索功能、操作、组件、状态、参数和流程关系。知识来源必须保留页码、章节、原文、表格、图片和来源引用。

### 4.2 实际处理流程

```text
DHO804.pdf
    -> PyMuPDF / Docling 原始解析
    -> 页面、文本块、表格、图片和 bbox
    -> clean_manual.py 过滤重复图像和重复行
    -> build_source_chunks.py 生成 source_chunks.jsonl
    -> 按章节分组
    -> DeepSeek 批量提取 KnowledgeRecord
    -> enrich_knowledge_records.py 补充来源元素和页面上下文图片
    -> ManualKnowledgeRepository / KnowledgeRetriever
```

### 4.3 当前已有产物

从当前数据文件统计得到的结果如下。

| 产物 | 当前情况 |
| --- | --- |
| 原始说明书 | `data/manuals/DHO804/DHO804.pdf` |
| 解析页面 | 234 页，位于 `data/parsed/DHO804` |
| 清洗结果 | 234 页，说明书图片总数 926，保留 232 张，过滤 694 张，移除重复行 2 条 |
| Source chunks | 235 条，位于 `data/index/DHO804/source_chunks.jsonl` |
| 章节范围 | `chapter_03` 至 `chapter_19` |
| 当前聚合知识 | `knowledge_records.jsonl` 共 1003 条 |
| 知识类型 | parameter 346、operation 275、component 146、function 123、state 55、relationship 38、workflow 20 |
| 来源补全 | 记录包含 source elements、source pages、source text、source tables、source images 和 page context images 字段 |

说明书知识已经不再只是普通 Markdown 摘要，而是以 JSONL 记录形式保留知识类型、稳定 id、名称、描述、数据、source_refs、页码、置信度和 verification_status。

当前运行时的检索方式仍然是文件式关键词检索。`ManualKnowledgeRepository` 对记录的名称、描述、数据和部分来源文本进行匹配，`KnowledgeRetriever` 将检索结果压缩为规划提示词，并把自然语言中的通道、测量参数和界面组件映射为 `ObservationTarget`。

### 4.4 已取得的实际成果

- 已完成 234 页 PDF 的原始解析和页面级数据保存。
- 已生成 source chunks，保留来源引用和页面信息。
- 已按章节调用 DeepSeek 生成结构化知识。
- 已将知识记录补充回 Docling 原始元素和页面图片。
- 已建立 operation、component、state、parameter 等记录类型。
- 已接入 Phase 3 的说明书检索入口。
- 已通过测试验证关键词检索能够返回来源记录，并能够从用户任务生成视觉目标。

### 4.5 需要在汇报中明确的限制

当前知识记录的 `verification_status` 主要为 `llm_extracted`，没有人工逐条审核的 verified 层。说明书提取结果可以作为规划依据，但不能自动等同于已在设备上验证过的操作流程。

当前数据中还存在需要整理的统计口径问题。

- 聚合 `knowledge_records.jsonl` 实际为 1003 行。
- `manual_extracted/knowledge_records.report.json` 的旧报告内容记录了 235 个输入 chunk、2620 条记录和 2 个 JSON 错误，和当前聚合文件及各章节报告不一致。
- 各章节报告显示当前章节输出没有错误，但每个报告只描述对应章节的分组处理。

这说明知识提取已经完成主要工程链路，但提取报告和最终聚合文件还需要一次可复现的清点，汇报中不能把 2620 或 1003 任意写成唯一最终数据规模。当前材料将 1003 条作为实际聚合文件行数，同时把报告不一致列为待处理问题。

### 4.6 原始计划与实际方案的调整

原始计划曾考虑让 DeepSeek 对 Docling 结构做进一步归一化。当前开发记录表明，归一化实验对这份 PDF 的改善不明显，并出现标题和内容错乱，因此暂时保留原始 Docling 结果，使用 PyMuPDF 和来源补全维护可追溯性。

原始计划还提出向量检索和复杂知识审核。当前实现先采用关键词检索和 JSONL 文件仓库，向量检索、知识审核工作流和 verified 中间层暂缓，以便优先验证设备操作闭环。

## 5. Phase 3：知识驱动视觉操作闭环

### 5.1 当前阶段目标

当前 Phase 3 的实际目标已经从单纯状态识别扩展为一条可观测的设备操作闭环。

```text
用户任务
  -> 说明书检索
  -> DeepSeek 生成步骤计划
  -> 当前帧获取
  -> Qwen3-VL 定位目标和状态
  -> 一次 ROS2 点击
  -> 等待机械臂动作反馈
  -> 获取动作后新帧
  -> 验证 expected_changes
  -> 下一步或重试/重规划
```

该扩展是为了尽早验证端到端可行性。它覆盖了原计划中的部分 Phase 3、Phase 4 和 Phase 5 内容，不能据此认为这些阶段都已经完成。

### 5.2 已搭建的整体框架

#### 规划层

`planning/operation_planner.py` 将说明书检索结果和用户任务转换为 `OperationPlan`。计划中的每一步包含 target、action、instruction、preconditions、condition 和 expected_changes。计划不包含图片坐标，坐标由后续 Qwen3-VL 根据新帧动态定位。

当前已经支持的规划目标包括：

- CH1～CH4 通道开关。
- Measure 入口。
- Vertical、Horizontal、Other 测量分类。
- Frequency、Period、Maximum、Minimum、Amplitude、Peak-to-Peak 等测量项。
- 触摸屏垂直档位和偏移入口的区分。
- 物理旋钮等尚未接入执行器的任务返回人工完成边界。

#### 观察层

`perception/knowledge_observer.py` 对当前单步目标进行观察，先判断界面状态，再调用组件定位器。它将 VLM 返回的 bbox、状态、置信度、证据和来源记录转换为 `Observation`。

当前视觉知识文件维护 DHO804 的别名、组件描述和状态规则。通道颜色规则已经根据实机观察补充了 CH1 黄色、CH2 浅蓝/青色、CH3 紫色和 CH4 深蓝色，并单独描述选中高亮。该配置用于提示和约束，不保存固定 bbox。

#### 执行层

`execution/action_dispatcher.py` 将原图 bbox 的中心点转换为目标坐标尺寸。`execution/ros2_click_executor.py` 向 `/vision_srv/click_task` 发布一次 `ClickTask`，设置 `is_used_cord=true`，然后等待 `/vision_srv/movement_status=1`。

Agent 本身没有重新实现机械臂运动学。实际点击之后的目标转换、MoveIt、Piper 驱动和动作反馈由外部 ROS2/机械臂工作空间承担。当前启动文档要求复用 `ws_siasun-1.3` 中的消息和接口支持，并从 `grasp_demo` 启动适配后的新型号 Piper 控制链路。

#### 闭环层

`agent/phase3_loop.py` 对每一个 click 步骤执行以下逻辑。

1. 获取执行前新帧。
2. 感知目标和前置状态。
3. 已满足预期时跳过点击。
4. 发送一次点击并等待机械臂反馈。
5. 获取执行后新帧。
6. 使用 `StateValidator` 检查动作结果。
7. 状态不满足时在当前步骤重试。
8. 多次失败后把最新反馈交给 DeepSeek 重规划。

每个闭环观察都会将 JSON 和带框图片保存到 `data/perception_results`，视觉帧保存到 `data/vision_frames`。当前帧源会获取少量候选帧，以边缘清晰度选择一帧作为输入，并记录 `vision_sharpness`。

### 5.3 当前已经实现的功能

| 功能 | 当前状态 | 证据 |
| --- | --- | --- |
| 从自然语言启动交互任务 | 已实现 | `scripts/interactive_agent.py` |
| DeepSeek 规划耗时和模型名输出 | 已实现 | Agent 终端日志和 JSON 结果 |
| 说明书检索接入计划和观察 | 已实现 | `KnowledgeRetriever`、`OperationPlanner` |
| Qwen3-VL 单步目标定位 | 已实现 | `ComponentLocator`、视觉结果 JSON |
| 屏幕帧从 ROS2 话题获取 | 已实现 | `integration/vision_frame_source.py` |
| 屏幕点击发布 | 已接入 | `Ros2ClickExecutor`、`/vision_srv/click_task` |
| 动作完成反馈等待 | 已接入 | `/vision_srv/movement_status` |
| 动作后视觉确认 | 已实现初步版本 | `Phase3Loop` 和 `StateValidator` |
| 失败重试和重规划 | 已实现初步版本 | `Phase3Loop` |
| 感知中间结果保存 | 已实现 | `data/perception_results` |
| Qt 查看视觉端画面 | 依赖外部客户端 | `docs/PHASE3_KNOWLEDGE_PERCEPTION.md` 的启动说明 |
| 物理按键和旋钮执行 | 未实现 | 当前只支持屏幕点击执行 |

### 5.4 现有实机联调证据

当前仓库中保存了来自 `screen` 话题的 13 个感知 JSON 和 13 张带框图片，结果覆盖 `main_screen` 和 `measurement_vertical` 两类界面状态。结果中已经出现 CH3、CH4 的 `off` 到 `on` 变化，说明视觉、一次点击、机械臂反馈和动作后观察已经在真实链路中发生过。

已有联调也暴露出真实问题。

- 屏幕画面受反光、模糊、偏蓝和光照变化影响。
- Qwen3-VL 会把通道开启颜色和选中高亮混淆。
- CH3、CH4 的灰色关闭状态有时被输出为 `unknown`。
- bbox 能够落在通道卡片附近，但点击中心仍可能偏移，导致第一次动作没有改变状态。
- 机械臂动作反馈可能已经返回，但动作后的视觉状态仍不满足预期。
- DeepSeek 曾把颜色说明文字填入 `screen_state` 字段，导致程序将自然语言错误地当作界面状态比较。
- 重规划初版会重新从计划第一步遍历，已完成步骤会重复感知。

最近的代码修正已经针对最后两个流程问题增加了计划字段清洗和已验证状态跨重规划保存。但这些修正需要用真实设备重新运行验证，当前不能写成已经完成稳定验收。

### 5.5 Phase 3 当前边界

Phase 3 当前完成的是“框架和真实链路初步打通”。以下内容仍属于部分完成或待确定。

- 稳定的屏幕裁切和固定光照条件尚未形成可重复实验环境。
- 通道颜色状态识别还需要真实帧数据上的系统性评估。
- 点击精度和机械臂末端触控笔的目标偏移仍需标定和验证。
- 测量任务的 Measure、Source、Horizontal、Period/Frequency 等完整流程尚未完成多任务验收。
- `rgbd_screen`、手眼矩阵、Piper 目标转换和动作反馈的组合需要继续确认，Agent 端只负责发布点击请求。
- OCR 尚未形成当前主链路中的独立校验结果。
- 尚无正式定位成功率、状态识别准确率、任务完成率和端到端平均时延统计。
- 物理面板按键、旋钮识别可以作为观察目标，但执行器尚未接入。

## 6. 当前问题与技术难点

### 6.1 视觉输入质量

当前屏幕图片不是示波器内部数字截图，而是相机经过视觉端处理后的图像。反光、焦点、光照、透视和白平衡会直接影响小尺寸文字、通道颜色和高亮边框的判断。当前代码已经用少量候选帧选择边缘清晰度较高的一帧，但这不能替代相机位置、曝光、对焦和 Qt 裁切的稳定设置。

后续需要把 Qt 页面确认、视觉端状态、屏幕帧尺寸和 Agent 实际拿到的帧放在同一条可追溯链路中，避免只看 Qt 画面而忽略 Agent 输入已经发生变化。

### 6.2 状态语义和颜色高亮

通道状态不是简单的“整张卡片亮或暗”。当前界面中需要分别判断：

- CH1～CH4 的专属开启颜色。
- 卡片编号和参数文字颜色。
- 卡片自身边框。
- 当前选中通道的额外高亮。
- 底部公共蓝色边线和相机反光。

这也是为什么 `visual_knowledge.yaml` 需要根据实机观察不断补充。说明书只能提供操作语义，不能完整描述相机视角下的颜色表现和选中态细节。

### 6.3 坐标和点击精度

当前链路包含至少三种坐标语义：模型返回的 normalized_1000、视觉帧原始像素坐标和机械臂目标坐标。客户端已将 VLM 坐标换算回原图，再由 `ActionDispatcher` 转换为目标尺寸，但仍需用带框图片、`image_size`、目标点击点和实际触控结果共同验证。

当前问题更接近“目标框包含了组件，但点击中心不一定落在有效触控区域”，需要通过视觉端裁切质量、bbox 收紧、触控笔 offset 和机械臂目标转换共同排查。

### 6.4 计划字段和重规划状态

LLM 的结构化输出虽然通过 Pydantic 验证，但字符串字段内部仍可能出现语义错位。当前已经增加对 `screen_state` 枚举的清洗，避免把自然语言说明当作状态值。

重规划还必须区分两类信息。

- 已经通过动作后视觉验证的状态，可以用于恢复执行位置。
- 仅在执行前看到的状态，不能当作动作完成证据。

这部分是闭环 Agent 区别于一次性计划执行器的关键工程问题。

### 6.5 知识的可信度和验证

说明书知识记录目前主要是 DeepSeek 提取结果，`verification_status` 不是人工审核结论。实机验证后形成的视觉状态规则和经过多次确认的操作步骤，应当与原始说明书事实分开保存，避免模型把实验观察误认为说明书原文。

## 7. 后续一至两周工作计划

### 第一阶段：建立可复现实验基线

1. 固定视觉节点、Qt、机械臂和 Agent 的启动顺序。
2. 记录 Qt 中的 RGB、RGB-D、`rgb_screen`、`rgbd_screen` 和 `split_success` 状态。
3. 在不执行机械臂的情况下采集主界面、测量面板和通道开关状态帧。
4. 确认每一帧的来源、尺寸、编码、清晰度和对应带框图。

### 第二阶段：补充小规模人工核对集

1. 为 CH1～CH4 建立开关和选中组合样本。
2. 为 Measure、Vertical、Horizontal、Period、Frequency 等目标建立界面状态样本。
3. 记录正确 bbox、正确状态和界面状态，形成最小 Ground Truth。
4. 将结果按纯视觉、知识辅助和图像增强方案分别记录。

### 第三阶段：优先解决屏幕点击闭环

1. 先用单目标 CH3 或 CH4 测试一次点击、动作反馈和动作后状态。
2. 核对 bbox 中心、触控笔 offset、手眼转换和实际触摸位置。
3. 再测试 CH3→CH4→CH1 这类多步骤任务。
4. 验证重规划发生后是否从第一个未完成步骤继续，并检查是否产生重复点击。
5. 保存每次 before/after 标注图，区分视觉误判、点击未生效和机械臂反馈异常。

### 第四阶段：验证一个完整测量流程

建议先选择一个界面变化较明确的任务，例如“测量通道 2 的周期”或“测量通道 2 的频率”。需要单独确认：

- 测量入口是否定位在屏幕右上角。
- Source 是否需要单独选择。
- Horizontal 分类是否正确。
- Period/Frequency 项是否定位准确。
- 每一步的 expected state 是否是有效枚举或目标状态。
- 动作后测量结果是否可以被观察或读取。

### 第五阶段：整理评估和知识库

1. 重新生成或核对 Phase 2 最终聚合报告。
2. 解决 1003 条聚合记录与旧报告 2620 条记录之间的统计口径差异。
3. 标记说明书提取、人工确认和实机验证三种来源状态。
4. 对关键词检索失败或返回无关操作的任务补充检索测试。
5. 暂不引入向量检索和 Grounding DINO，先完成当前链路的可重复验证。

## 8. 阶段性成果总结

### 8.1 已经形成的成果

- 建立了面向 DHO804 的自然语言任务入口。
- 建立了 Qwen3-VL 视觉定位和统一 bbox 数据结构。
- 建立了 DHO804 说明书解析、知识提取和来源补全流程。
- 建立了基于 JSONL 的知识仓库和关键词检索。
- 建立了由 DeepSeek 生成 OperationPlan 的规划入口。
- 建立了屏幕视觉帧获取、单步观察和感知结果留档机制。
- 接入了 ROS2 一次点击和机械臂动作反馈等待链路。
- 建立了动作后视觉验证、重试和初步重规划框架。
- 已经通过真实屏幕话题和机械臂链路开展多步骤联调。

### 8.2 当前阶段的准确表述

当前项目不是“所有 Phase 已完成”，而是：

> Phase 1 已完成视觉定位 MVP 和定性验证基础，Phase 2 已完成说明书解析与知识检索主流程，Phase 3 已完成知识驱动视觉操作闭环的初步框架，并已经进入真实相机、触摸屏和机械臂联调。接下来需要集中解决视觉质量、颜色状态识别、点击精度、知识记录核对和多步骤任务稳定性。

### 8.3 当前仍需确认的内容

- Phase 2 最终知识记录的权威总数和旧报告差异。
- 说明书提取记录是否需要人工审核后才能进入正式规划链路。
- 当前相机位置、光照和 Qt 裁切是否已经达到可重复实验条件。
- `rgbd_screen` 和新型号 Piper 目标转换链路的实机稳定性。
- 典型测量任务的真实完成率和动作后结果读取方式。
- 是否需要引入 OCR 或传统颜色/边缘校验作为 Qwen3-VL 的辅助感知模块。
- 物理面板按键和旋钮执行器的接入时间及接口。

## 9. 建议的科研组会 PPT 逻辑

建议采用“问题—方法—基础—闭环—证据—问题—计划”的叙事，不按代码目录逐页介绍。

1. **研究背景与问题**：专业仪器 GUI 状态复杂，固定流程难以处理状态变化和动作失败。
2. **总体目标**：说明书知识、VLM 感知、LLM 规划和机器人执行构成视觉闭环。
3. **总体架构**：展示知识检索、规划、感知、一次点击、动作反馈和重规划链路。
4. **Phase 1**：展示 Qwen3-VL bbox 输出、坐标统一和真实图片定性结果，同时明确没有正式 IoU 评估。
5. **Phase 2**：展示 PDF 到 JSONL 的来源可追溯知识流程和记录类型分布。
6. **Phase 3 当前框架**：展示单步 before/after 验证和机械臂反馈闭环。
7. **真实联调案例**：选择一组通道或测量任务，展示原图、标注图、终端计划和状态变化。
8. **失败案例与技术分析**：展示反光、模糊、颜色/选中态混淆、点击偏移和重规划问题。
9. **当前完成度**：用“已完成、初步实现、正在调整、待确定”矩阵表达，不使用未经验证的成功率。
10. **未来一至两周计划**：先完成可复现实验基线，再做定位/状态小规模评估和一个完整测量流程。
11. **阶段性总结**：强调当前贡献是把设备知识、VLM 和真实机械臂反馈组织成可调试的闭环原型。

适合放入 PPT 的图和数据来源包括：

- `new.md` 的总体架构和阶段关系，可重绘为简化系统图。
- `docs/PHASE3_KNOWLEDGE_PERCEPTION.md` 的 ROS2 话题和启动链路，可绘制为实际系统数据流。
- `data/perception_results/*_annotated.jpg` 的感知标注图，可作为真实失败案例和闭环案例。
- `data/vision_frames/` 中与 JSON 同名的原始帧，可与标注图并列展示。
- `data/knowledge/DHO804/manual_extracted/knowledge_records.jsonl` 的类型统计，可制作知识库构成图。
- `tests/test_phase3_operation.py` 的自动化测试结果，可作为工程验证证据，但不能替代真实设备成功率。

本材料没有生成 PPT，也没有修改 `new.md`、业务代码、配置或开发计划。
