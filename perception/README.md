# Perception · 组件定位和状态观察

`component_locator.py` 接收一张图、一个目标名和可选状态，调用 `vlm_client.py` 请求 Qwen-VL，并返回输入图像坐标系中的候选框。`knowledge_observer.py` 组合界面判断、目标定位和状态证据，生成交互 Agent 使用的观察结果。设备别名和视觉提示由 [visual_knowledge.yaml](../data/knowledge/DHO804/visual_knowledge.yaml) 提供。

| 输入和目的 | 入口 |
|---|---|
| 已知组件名和图片，定位单个组件 | `scripts/vision/locate_component.py` |
| 自然语言任务，检查一张图片或一帧现场画面 | `scripts/vision/inspect_agent.py` |
| 在多张现有图片上复核定位结果 | `scripts/vision/evaluate_perception.py` |
| 对照两路现场相机，追踪某个组件的坐标 | `scripts/trace_screen_point.py` |

观察字段区分 enabled、selected、expanded、visible，以及 displayed_value、unit、source。不会把可见直接当作选中，也不会按页面硬编码裁去 Measure 可能出现的位置。下拉框只读到标签时会做同帧局部复查；该局部坐标不用于点击，点击保留全图框。逐步观察 JSON 保存 VLM 输出与复查范围，详见 [规划与执行约定](../docs/AGENT_PLANNING.md)。

单图测试、通道状态含义和标注结果见 [Phase 1](../docs/PHASE1_TEST_COMMANDS.md)。现场话题、屏幕配准和诊断图例见 [Phase 3](../docs/PHASE3_KNOWLEDGE_PERCEPTION.md)。
