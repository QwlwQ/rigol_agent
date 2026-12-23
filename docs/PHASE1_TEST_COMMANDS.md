# Phase 1 · 在屏幕图像中定位组件

这个阶段解决两个可分别检查的问题：目标是否出现在给定图片中，找到后能否判断它的状态。输入是一张已经裁切的屏幕 ROI 和组件名，输出是候选框、状态、模型置信度和标注图。现场闭环复用这项能力。用保存的图片复测只需要视觉模型服务，无需相机、ROS 或机械臂。

## 复测一个目标

在项目根目录配置好 [Qwen 环境变量](../README.md)，用本机数据集的一张图开始：

~~~zsh
images=/home/cjailab/Desktop/RIGOL/datasets/images
.venv/bin/python scripts/vision/locate_component.py --image "$images/000001.jpg" --target CH2 --state any
~~~

`--state any` 适合首次观察。`on`、`off` 可用于寻找指定状态的目标。核对 JSON 中实际返回的 `observed_state`，以及同目录的标注图。通道卡片可以在关闭时仍然可见；`found=true` 只表示找到了组件。反光、失焦或色彩不足时可能得到 `unknown`。

闭环观察统一使用 `state=any`，独立读取 `enabled`（启用）、`selected`（选中）、`expanded`（展开）、`visible`（可见），以及 `displayed_value`、`unit`、`source`。不确定或不适用填 null，不从模型的期望目标补全答案。旧 on/off 字段仍兼容。测量网格内的绿色框记录为 `focused`。核对 `selected` 时应查看子项底色及右侧同信源的结果。详见[分类与测量项的复核规则](AGENT_PLANNING.md#测量面板切页如何确认)。

## 哪些例图值得比较

以下是已有测试记录，便于更换模型或提示词后在同图对照。

| 本机样例 | 当时找到的目标 | 看图时核对什么 |
|---|---|---|
| `000001.jpg` → `000016.jpg` | CH2 从关闭样例到开启样例 | 看编号、读数颜色和波形标记。CH1 黄、CH2 青、CH3 紫、CH4 蓝；关闭显示灰色，当前选中的通道还会额外高亮。 |
| `000016.jpg` | Measure | 框应落在屏幕右上角测量入口。打开面板后还可能出现同名标题。 |
| `000075.jpg` | Vertical、Maximum | 垂直分类看顶部绿色下划线，最大值项目看底色与结果栏。绿色外框仅表示焦点。 |

[定位客户端](../perception/vlm_client.py) 默认要求模型返回 0～1000 归一化坐标，按实际输入宽高还原为像素。例如横坐标 500 表示图像宽度的一半。先确认框和原图属于同一次调用，再查状态和坐标。设备的名称、视觉线索见 [visual_knowledge.yaml](../data/knowledge/DHO804/visual_knowledge.yaml)。

## 查看结果与批量复测

单次结果默认放在 `data/perception_results/<运行时间>_locate/`，包含 `locate_result.json` 及对应标注图。批量测试可在同一批图片上观察漏检和误框：

~~~zsh
.venv/bin/python scripts/vision/evaluate_perception.py --images "$images" --targets CH2 Measure Vertical Maximum --limit 20
~~~

查看 `data/perception_eval/results.jsonl`、`summary.json` 和 `annotated/`。脚本做无真值的定性评估；模型置信度无法直接换算成定位准确率。需要从自然语言找观察目标时用 `scripts/vision/inspect_agent.py --image <图片> --query <任务>`，该入口会用到 [Phase 2 手册检索](PHASE2_MANUAL_KNOWLEDGE.md)。现场屏幕裁切、坐标映射和点击验证见 [Phase 3](PHASE3_KNOWLEDGE_PERCEPTION.md)。
