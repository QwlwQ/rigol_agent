#!/usr/bin/env python3
"""Render a portable, slide-oriented Markdown walkthrough from a saved trace."""
import argparse
import json
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps


def coords(values):
    return "(" + ", ".join(f"{v:.3f}".rstrip("0").rstrip(".") for v in values) + ")"


def registration_label(trace):
    if "vision_y_offset_px" in trace:
        return f"Y 偏置 {trace['vision_y_offset_px']:+} px"
    return "二维仿射配准"


def draw_flow(directory, trace):
    """Lay out the saved evidence in acquisition order on a single canvas."""
    sheet = Image.new("RGB", (1080, 1390), "#f4f6f5")
    pen = ImageDraw.Draw(sheet)
    ink, teal, muted = "#172d35", "#006b64", "#475e62"
    fonts = {size: ImageFont.truetype(
        "NotoSansCJK-Bold.ttc" if size >= 30 else "NotoSansCJK-Regular.ttc",
        size, index=2) for size in (22, 26, 32, 48)}

    def label(x, y, value, size=26, color=ink):
        pen.text((x, y), value, font=fonts[size], fill=color, anchor="lt")

    def panel(y, title, filename, notes, crop=None):
        pen.rounded_rectangle((44, y, 1036, y + 260), 18, fill="white")
        label(65, y + 18, title, 32)
        rect = (66, y + 65, 426, y + 246)
        pen.rectangle(rect, fill="#e4eae9")
        if filename and (directory / filename).is_file():
            with Image.open(directory / filename) as im:
                tile = im.crop(crop) if crop else im
                tile = ImageOps.contain(tile, (360, 181))
                sheet.paste(tile, (rect[0] + (360-tile.width)//2, rect[1] + (181-tile.height)//2))
        else:
            label(112, y + 137, "本次缺少对应图像", 22, muted)
        for i, note in enumerate(notes):
            label(456, y + 78 + 44*i, note, 26 if i == 0 else 22, teal if i == 0 else muted)

    def arrow(y, caption):
        pen.line((245, y + 4, 245, y + 51), fill=teal, width=4)
        pen.polygon([(237, y+45), (253, y+45), (245, y+57)], fill=teal)
        label(271, y + 18, caption, 22, muted)

    label(44, 36, "屏幕上的点，怎样传到触笔？", 48)
    label(46, 108, f"{trace['target']}    ·    {directory.name}", 22, muted)
    panel(163, "工业相机   /   在拉正的屏幕图上定位", "01_rgb_screen.png", [
        f"绿框中心  {coords(trace['bbox_center_input_px'])} px",
        "Qwen-VL 框选目标，Agent 取框中心。",
        f"换算到点击画布并取整 → {coords(trace['click_message_px'])} px"])
    arrow(423, "工业屏幕坐标 → D435i 屏幕坐标")

    comparison = trace.get("comparison", {})
    kind = comparison.get("image_kind")
    filename = f"02_rgbd_screen_{kind}.png"
    notes = [f"青点 {coords(trace['click_message_px'])} → 黄点 {coords(trace['rgbd_screen_after_offset_px'])}",
             f"在屏幕画布应用{registration_label(trace)}。"]
    crop = None
    if comparison.get("status") == "compared":
        ref = comparison["reference_center"]
        notes.append(f"紫点 {coords(ref)} px 来自 D435i 独立框选。")
        # Enlarge the area containing the reference box and both control points.
        box = comparison["locate_result_pixels"]["candidates"][0]["bbox"]
        p, q = trace["click_message_px"], trace["rgbd_screen_after_offset_px"]
        crop = (int(min(box["x_min"], p[0], q[0]))-32, int(min(box["y_min"], p[1], q[1]))-24,
                math.ceil(max(box["x_max"], p[0], q[0]))+32, math.ceil(max(box["y_max"], p[1], q[1]))+24)
    if kind:
        notes.append("图像来源：视觉端实时裁切" if kind == "live" else "图像来源：D435i 原图与裁切参数本地重建")
    panel(487, "D435i   /   核对同一组件与补偿方向", filename, notes, crop)
    arrow(747, "沿黄点，用 D435i 的裁切逆矩阵映回原图")

    notes = ["本次未取得有效的原图映射。"]
    mapping = trace.get("rgbd_reconstruction")
    if mapping:
        uv = mapping["output_raw_points"][-1]
        notes = [f"黄点在原图  {coords(uv)} px"]
        dims = trace.get("frames", {}).get("rgbd_cam_raw", {}).get("size")
        pixel = [math.floor(v + 0.5) for v in uv]
        if dims and all(0 <= v < size for v, size in zip(pixel, dims)):
            notes.append(f"以整数像素 {coords(pixel)} 为中心取邻域深度。")
        else:
            notes.append("深度采样像素尚未通过图像边界核对。")
        notes.append("工业相机原图仅用于核对其自身裁切。")
    panel(811, "D435i   /   确定深度采样位置", "04_rgbd_raw.png", notes)
    arrow(1071, "结合米制深度和相机内参，像素才可换算成米")
    pen.rounded_rectangle((44, 1135, 1036, 1350), 18, fill="#dfedeb")
    label(70, 1161, "从相机三维点到法兰目标", 32)
    label(70, 1220, "相机 XYZ → 手眼变换与当前法兰位姿 → 基座系笔尖目标 → 工具偏置换算法兰目标", 22)
    label(70, 1282, "本次只读采样止于二维，三维目标与实际笔尖落点需同次动作记录。", 22, muted)
    sheet.save(directory / "coordinate_flow.png")


def render(directory):
    trace = json.loads((directory / "trace.json").read_text(encoding="utf-8"))
    lines = [f"# 从屏幕组件到触笔目标 · {trace['target']}", "",
             f"运行记录 `{directory.name}`，状态 `{trace['status']}`。[原始数据](trace.json)", ""]

    def figure(filename, caption):
        if (directory / filename).is_file():
            lines.extend([f"![{caption}]({filename})", "", caption, ""])

    if trace.get("selected_candidate"):
        draw_flow(directory, trace)
        lines.extend(["[查看单张坐标流程长图](coordinate_flow.png)", ""])

    lines.extend(["## 1. 坐标经过哪几张图", "",
                  "```mermaid", "flowchart LR",
                  '  A["工业相机原图"] -->|透视拉正| B["工业相机屏幕图"]',
                  '  B -->|VLM 框中心、缩放、取整| C["点击画布"]',
                  f'  C -->|{registration_label(trace)}| D["D435i 屏幕图上的点"]',
                  '  D -->|裁切逆矩阵| E["D435i 彩色原图上的像素"]',
                  '  E -->|对齐深度和相机内参| F["相机三维点 · m"]',
                  '  F -->|当前法兰位姿、手眼矩阵、工具偏置| G["基座系法兰目标"]',
                  '  D -. 独立 VLM 对照 .-> Q["紫色框中心"]', "```", "",
                  "两台相机分别将仪器屏幕拉正，黄色点用于 D435i 逆透视。", ""])
    figure("overview.jpg", "两台相机的裁切图与原图。下排白线给出本地复算的屏幕边界。")
    lines.extend(["## 2. 工业相机选点", ""])
    candidate = trace.get("selected_candidate")
    if candidate:
        box = candidate["bbox"]
        lines.extend([f"模型 `{trace.get('vision_model', '未知')}`，目标 {candidate['target']}，"
                      f"状态 {candidate['observed_state']}，模型置信度 {candidate['confidence']:.2f}。", "",
                      "| 步骤 | 坐标系 | 数值 |", "|---|---|---|",
                      f"| 选中框（左、上、右、下） | 工业相机屏幕图 px | {coords([box[k] for k in ('x_min','y_min','x_max','y_max')])} |",
                      f"| 框中心 | 同图 px | {coords(trace['bbox_center_input_px'])} |",
                      f"| 点击点（缩放、取整） | {coords(trace['click_canvas_size'])} 画布 px | {coords(trace['click_message_px'])} |",
                      f"| {registration_label(trace)} | D435i 屏幕图 px | {coords(trace['rgbd_screen_after_offset_px'])} |", "",
                      "图像左上为原点，向右为 +x，向下为 +y。模型原始回复及客户端坐标模式见 trace.json。", ""])
    else:
        lines.extend(["此次未取得可转换的组件框。", ""])
    figure("01_rgb_screen.png", "工业相机拉正图。绿色矩形是候选框，十字是框中心。")
    lines.extend(["## 3. 两台相机指向同一个控件吗", ""])
    comparison = trace.get("comparison", {})
    for suffix, label in (("live", "视觉端发布"), ("reconstructed", "诊断脚本本地重建")):
        figure(f"02_rgbd_screen_{suffix}.png", f"D435i 屏幕图（{label}）。青色为原点击坐标，黄色为{registration_label(trace)}后的点。")
    if comparison.get("status") == "compared":
        kind = "实时裁切图" if comparison["image_kind"] == "live" else "本地重建图"
        lines.extend([f"D435i 输入为**{kind}**。紫色独立框中心为 {coords(comparison['reference_center'])} px。",
                      "", "| 点击位置 | 相对紫色中心 (dx, dy) px | 距中心 px | 落在紫框内 |", "|---|---|---:|---|"])
        for key, label in (("before_offset", "补偿前（青色）"), ("after_offset", "补偿后（黄色）")):
            m = comparison[key]
            inside = "是" if m["inside_reference_box"] else "否"
            lines.append(f"| {label} | {coords([m['dx'], m['dy']])} | {m['distance_px']:.2f} | {inside} |")
        lines.extend(["", "先核对紫框是否贴合组件，再解读差值。两次框选的误差都计入此距离，笔尖接触误差需另行观测。", ""])
        figure("target_comparison.png", "同一控件的局部对照，黄色点进入正式反投影链路。")
    else:
        lines.extend([comparison.get("reason", "此次没有独立参考框。"), ""])
    lines.extend(["## 4. 从拉正图回到相机原图", "",
                  "对每台相机分别使用其裁切逆矩阵。若 (a,b,c) = H⁻¹ · (x,y,1)，则原图像素为 (a/c,b/c)。下列矩阵与坐标由本地采样和裁切参数复算。", ""])
    for view, title, filename in (("rgb", "工业相机", "03_rgb_raw.png"), ("rgbd", "D435i", "04_rgbd_raw.png")):
        rec = trace.get(view + "_reconstruction")
        if not rec:
            lines.extend([f"{title}原图逆映射缺少数据。", ""])
            continue
        labels = ["框中心"] if view == "rgb" else ["补偿前", "补偿后"]
        lines.extend([f"### {title}", ""])
        for label, inp, out in zip(labels, rec["input_screen_points"], rec["output_raw_points"]):
            lines.append(f"- {label}：拉正图 {coords(inp)} px → 原图 {coords(out)} px。")
        if view == "rgbd":
            uv = rec["output_raw_points"][-1]
            dims = trace.get("frames", {}).get("rgbd_cam_raw", {}).get("size")
            pixel = [math.floor(v + 0.5) if v >= 0 else math.ceil(v - 0.5) for v in uv]
            if dims and all(0 <= v < size for v, size in zip(pixel, dims)):
                lines.append(f"- 正式算法按最近整数像素取深度，此次对应 **{coords(pixel)} px**，邻域最大为 9×9。")
            else:
                lines.append("- 取深度像素未通过本次图像边界核对。")
        lines.extend(["", "本次 H⁻¹：", "", "```text",
                      *[" ".join(f"{v: .8g}" for v in row) for row in rec["screen_to_raw"]], "```", ""])
        figure(filename, f"{title}原图上的反投影位置。")
    lines.extend(["## 5. 像素之后，正式链路怎样得到法兰目标", "",
                  "D435i 从深度帧取有效邻域深度的中值 Z，再用彩色相机内参和该像素反投影得到 (X,Y,Z)，单位为米。屏幕平面拟合提供目标朝向。",
                  "", "记 T(A←B) 为将 B 系坐标变换到 A 系的位姿。", "",
                  "```text", "基座系笔尖目标 = T(基座←当前法兰) × T(法兰←相机) × T(相机←目标)",
                  "基座系法兰目标 = 基座系笔尖目标 × inverse(T(法兰←工具))", "```", "",
                  "| 下游结果 | 本次证据 |", "|---|---|",
                  "| 相机 XYZ（m） | 诊断未采集该点的米制深度或同次 movement_info |",
                  "| 法兰目标（基座系，m 和四元数） | 诊断未触发动作，未关联同次 computed_flange_pose |",
                  "| 实际笔尖落点 | 需要接触时的独立观测 |", "",
                  "正式执行时可关联同一次动作的 `/vision_srv/movement_info`、`/grasp/computed_flange_pose` 与接触画面，分别补齐以上三行。", ""])
    for name, frame in trace.get("frames", {}).items():
        size = coords(frame["size"]) if "size" in frame else "未知"
        lines.append(f"- {name}：{size} px，相对工业屏幕图发布时间 {frame['delta_ms']:+.2f} ms。")
    for warning in trace.get("warnings", []):
        lines.append(f"- {warning}")
    if trace.get("error"):
        lines.append(f"- 采样或推理错误：{trace['error']}")
    output = directory / "coordinate_walkthrough.md"
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="将已有 trace.json 和图片整理为 PPT Master 可使用的分步讲稿")
    parser.add_argument("directory", type=Path, help="包含 trace.json 的运行目录")
    print(render(parser.parse_args().directory))
