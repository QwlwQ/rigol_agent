# 从屏幕组件到触笔目标

![CH1 从屏幕识别到深度采样的坐标流程](../data/perception_results/2026-11-28_14-26-08_screen_trace/coordinate_flow.png)

汇报时从上往下沿箭头读。先看工业相机选了哪个点，再看该点移到 D435i 屏幕图后与紫色参考框的位置关系，最后看深度从原图的哪个像素取。底部单独标明三维计算需要的数据。PPT Master 可直接使用整张 PNG。

替换为其他组件时，运行 `python3 scripts/trace_screen_point.py --target Measure`。定位成功后，结果目录中会生成 `coordinate_flow.png`。已有采样可用 `python3 scripts/render_screen_trace.py <结果目录>` 重新制图。精确坐标、矩阵与原图保存在同一目录的 `trace.json` 和 `coordinate_walkthrough.md`。
