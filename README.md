# Rigol Agent

用自然语言操作 Rigol DHO804 示波器。Agent 检索说明书，请 DeepSeek 生成可验证的步骤，通过 Qwen-VL 在当前画面定位控件，再通过 ROS 2 和 Piper 执行屏幕点击。每步的动作反馈和画面验证都保存在运行记录中或显示在终端。当前已跑通单通道开启实例，多步任务的可靠性仍需现场验证。

## 在设备上启动

在本机 GNOME 桌面打开 zsh，进入项目目录：

~~~zsh
cd /home/cjailab/Desktop/rigol_agent
./scripts/start_rigol_agent.sh --execute
~~~

| 想做什么 | 在项目根目录运行 | 接下来怎么用 |
|---|---|---|
| 通过 Agent 运行真实任务 | `./scripts/start_rigol_agent.sh --execute` | 终端 6 输入「打开模拟通道3」等任务 |
| 对照相机画面、追踪单个组件坐标 | `./scripts/start_rigol_agent.sh` | 也启动 Piper，终端 6 输入 `CH3`，诊断脚本只采图和定位 |
| 只开视觉端和 Qt | `./scripts/start_rigol_agent.sh --vision-only` | 启动终端 1～4，在 Qt 检查两路屏幕裁切 |

完整模式依次打开六个独立窗口：视觉节点 → rosbridge 数据流 → 视频流 → Qt 客户端 → Piper 机械臂 → Agent 或坐标诊断。启动器会沿用已检测到的进程。切换终端 6 的模式时，等当前任务结束，在输入提示处键入 `q`，再运行对应命令。启动器只负责拉起服务；是否已经切出完整屏幕，要在 Qt 中确认。[现场启动、手动命令及故障定位](docs/PHASE3_KNOWLEDGE_PERCEPTION.md)

## 环境和手册索引

本机使用 ROS 2 Humble、视觉工作空间 `ws_siasun-1.3` 和 Piper 工作空间 `grasp_demo`。各终端各自加载 zsh 环境。终端 6 优先使用通过 ROS 消息类型检查的项目 Python，否则尝试系统 Python。在新环境中，先用与 ROS 兼容的 Python 创建 `.venv`，再安装项目依赖：

~~~zsh
.venv/bin/python -m pip install -e '.[rag,trace]'
.venv/bin/python scripts/manual/build_rag_index.py
~~~

按 [.env.example](.env.example) 在本地 `.env` 配置 `RIGOL_API_KEY / RIGOL_BASE_URL / RIGOL_MODEL`（DeepSeek）和 `QWEN_VL_API_KEY / QWEN_VL_BASE_URL / QWEN_VL_MODEL`（视觉）。默认搜索和离线预览使用本地索引，首次构建需取得中文 BGE 模型。已有兼容索引和模型缓存时，可直接使用。

## 不启动设备时如何检查

~~~zsh
q='打开模拟通道3，然后测量它的峰峰值'
.venv/bin/python scripts/search_knowledge.py "$q" --limit 5 --full
.venv/bin/python scripts/plan_operation.py --groups "$q" --need '打开模拟通道' --need '测量峰峰值'
.venv/bin/python scripts/plan_operation.py --prompt "$q" --need '打开模拟通道' --need '测量峰峰值'
.venv/bin/python scripts/plan_operation.py "$q"
~~~

前三条分别查看原句检索、手动分组的证据和离线提示。最后一条会调用 DeepSeek 自动拆分需求、规划及按需补查，只输出计划。预览时也可以把全部 `--need` 参数换成 `--auto-needs`，单独查看模型拆分后的检索效果。详见[分组检索说明](docs/PHASE2_MANUAL_KNOWLEDGE.md)。要检查 Qwen 的框选，可以用已保存的屏幕图片运行 Phase 1 的单图命令。

## 按问题阅读开发文档

| 关心的问题 | 对应实现 | 文档 |
|---|---|---|
| 规划由什么依据决定，哪些规则仍固定，如何查看日志？ | `planning/`、`agent/`、`execution/` | [Agent 规划与执行约定](docs/AGENT_PLANNING.md) |
| 给定目标，框在哪里、观察到什么状态？ | `perception/`、`scripts/vision/` | [Phase 1 · 单图定位和评估](docs/PHASE1_TEST_COMMANDS.md) |
| 操作依据来自手册哪一页，DeepSeek 看到了什么？ | `scripts/manual/`、`knowledge/retrieval/`、`planning/` | [Phase 2 · 手册语料和混合检索](docs/PHASE2_MANUAL_KNOWLEDGE.md) |
| 怎样启动设备、追踪坐标、逐步点击和验证？ | `integration/`、`agent/`、`execution/`、外部 ROS 工作空间 | [Phase 3 · 现场运行与闭环](docs/PHASE3_KNOWLEDGE_PERCEPTION.md) |

数据结构在 `models/`，可调用工具封装在 `tools/`。原始需求见 [new.md](new.md)；历史组会材料按日期保存在 `presentation_materials/`。
