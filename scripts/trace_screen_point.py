#!/usr/bin/env python3
"""Read-only diagnostic of the Phase 3 screen-click coordinate path."""
import argparse
from collections import deque
from contextlib import closing
from functools import partial
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sys
import time
from xml.etree import ElementTree

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageOps
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from execution.action_dispatcher import TouchPenActionDispatcher
from perception.component_locator import ComponentLocator
from perception.vlm_client import Qwen3VLClient
from scripts.perception_output import RESULTS_ROOT, create_run_dir
from scripts.render_screen_trace import render as render_walkthrough

# interactive_agent.py target_size and vision_test command_handler.hpp CORD_Y_OFFSET.
CLICK_SIZE = (1290, 810)
Y_OFFSET = -15
VIEWS = ("rgb", "rgbd")
VISION_INSTALL = ROOT.parent / "RIGOL/ws_siasun-1.3/ws_siasun-1.3/install"


def load_ros_environment():
    """Load the local ROS overlay in the diagnostic process, including native library paths."""
    if os.environ.get("RIGOL_TRACE_ROS_LOADED") or all(
        find_spec(pkg) is not None for pkg in ("rclpy", "vision_test_msgs")
    ):
        return
    setup = VISION_INSTALL / "setup.zsh"
    if not setup.is_file():
        setup = Path("/opt/ros/humble/setup.zsh")
    if setup.is_file():
        os.execvpe("zsh", ["zsh", "-f", "-c",
                            'setup=$1; shift; source "$setup" && exec "$@"',
                            "trace_screen_point", str(setup), sys.executable,
                            str(Path(__file__).resolve()), *sys.argv[1:]],
                   {**os.environ, "RIGOL_TRACE_ROS_LOADED": "1"})


def capture(timeout, warnings):
    import rclpy
    from sensor_msgs.msg import Image as RosImage
    from rosidl_runtime_py.convert import message_to_ordereddict
    from rclpy.type_support import check_for_type_support
    from rclpy.exceptions import NoTypeSupportImportedException
    from rosidl_generator_py.import_type_support_impl import UnsupportedTypeSupport

    param_types = ()
    try:
        from vision_test_msgs.msg import ScreenParam, ScreenReprojectParam
        for cls in (ScreenParam, ScreenReprojectParam):
            check_for_type_support(cls)
        param_types = (("param", ScreenParam), ("reproject_param", ScreenReprojectParam))
    except (ImportError, NoTypeSupportImportedException, UnsupportedTypeSupport) as exc:
        warning = f"自定义消息不可用，继续采集图像，裁切参数回退到 XML：{exc}"
        warnings.append(warning)
        print(warning, flush=True)

    rclpy.init()
    node = rclpy.create_node("screen_coordinate_trace")
    buffers = {}
    params = {}
    contributors = {}

    def image_cb(key, msg):
        stamp = msg.header.stamp
        buffers[key].append((stamp.sec + stamp.nanosec * 1e-9, msg))

    def param_cb(key, msg):
        params[key] = dict(message_to_ordereddict(msg))

    try:
        for view in VIEWS:
            for suffix in ("screen", "cam_raw"):
                key = f"{view}_{suffix}"
                buffers[key] = deque(maxlen=5)
                topic = "/vision_srv/camera/" + key
                node.create_subscription(RosImage, topic, partial(image_cb, key), 1)
            for suffix, cls in param_types:
                key = f"{view}_screen_{suffix}"
                node.create_subscription(cls, "/vision_srv/" + key, partial(param_cb, key), 1)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rclpy.spin_once(node, timeout_sec=0.1)
            if all(buffers.values()) and len(params) == len(param_types) * len(VIEWS):
                break
        if not buffers["rgb_screen"]:
            raise RuntimeError("未收到 /vision_srv/camera/rgb_screen。请在 Qt 打开屏幕图像发送并确认屏幕裁切成功。")
        anchor = buffers["rgb_screen"][-1][0]
        frames = {}
        for key, samples in buffers.items():
            if not samples:
                continue
            stamp, msg = min(samples, key=lambda pair: abs(pair[0] - anchor))
            # Match publisher times, not exposure times (no shared hardware frame ID).
            contributors[key] = {"topic": "/vision_srv/camera/" + key, "stamp": stamp,
                                 "delta_ms": round((stamp - anchor) * 1000, 2)}
            encoding = msg.encoding.lower()
            raw = Image.frombytes("RGB", (msg.width, msg.height), bytes(msg.data),
                                  "raw", {"rgb8": "RGB", "bgr8": "BGR"}[encoding], msg.step)
            frames[key] = raw
        return frames, params, contributors
    finally:
        node.destroy_node()
        rclpy.shutdown()


def quarter_turn(vector):
    return np.array([-vector[1], vector[0]])


def reproduce_warp(raw, detect, warp, view):
    """Reproduce Screen::findScreenGradient and expandQuadrilateral on saved pixels."""
    blur = max(1, detect["grad_blur"] | 1)
    image = cv2.GaussianBlur(np.asarray(raw), (blur, blur), 0)
    k = detect["grad_kernel_size"]
    k = k if k in (1, 3, 5, 7) else 3
    gx = cv2.Sobel(image, cv2.CV_32F, 1, 0, ksize=k)
    gy = cv2.Sobel(image, cv2.CV_32F, 0, 1, ksize=k)
    grad = cv2.magnitude(gx, gy).max(axis=2)
    mask = np.uint8(grad > detect["grad_threshold"]) * 255
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    corners = None
    largest = 0
    for contour in contours:
        area = cv2.contourArea(contour)
        if area < detect["grad_min_area"] or area <= largest:
            continue
        quad = cv2.approxPolyDP(contour, cv2.arcLength(contour, True) * 0.02, True)
        if len(quad) == 4 and cv2.isContourConvex(quad):
            corners, largest = quad.reshape(4, 2), area
    method = "gradient"
    if corners is None:
        if view != "rgbd":
            raise ValueError("工业原图未重现屏幕四边形")
        # Same fallback rectangle as vision_test/src/module/detector/screen.cpp.
        corners = np.array([(428, 250), (890, 250), (890, 510), (428, 510)])
        method = "rgbd_fixed_fallback"
    ordered = sorted(corners, key=lambda p: p[1])
    tl, tr = sorted(ordered[:2], key=lambda p: p[0])
    bl, br = sorted(ordered[2:], key=lambda p: p[0])
    top = -warp["top_scale"] * quarter_turn(tr - tl)
    bottom = warp["bottom_scale"] * quarter_turn(br - bl)
    left = warp["left_scale"] * quarter_turn(bl - tl)
    right = -warp["right_scale"] * quarter_turn(br - tr)
    src = np.float32([tl + top + left, tr + top + right, br + bottom + right, bl + bottom + left])
    w, h = warp["width"] - 1, warp["height"] - 1
    if min(w, h) <= 0:
        raise ValueError("无效的矫正图尺寸")
    matrix = cv2.getPerspectiveTransform(src, np.float32([(0, 0), (w, 0), (w, h), (0, h)]))
    return src, matrix, method


def marker(image, point, color, label):
    x, y = point
    draw = ImageDraw.Draw(image)
    draw.line([(x-7, y), (x+7, y)], fill=color, width=2)
    draw.line([(x, y-7), (x, y+7)], fill=color, width=2)
    draw.text((max(1, min(x+8, image.width-95)), max(1, min(y-13, image.height-15))),
              label, fill=color, stroke_width=1, stroke_fill="black")


def compare_target(crop, image_kind, locate, click, shifted, report, directory):
    """Compare with an independent detection, with no RGB bbox in the RGB-D prompt."""
    annotated = crop.copy()
    marker(annotated, click, "cyan", "as sent")
    marker(annotated, shifted, "yellow", "Y -15")
    comparison = {"image_kind": image_kind, "units": "rgbd_screen_px", "status": "unavailable"}
    report["comparison"] = comparison
    print("正在独立定位 D435i 上的同一组件（" + image_kind + "）…", flush=True)
    try:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "rgbd.png"
            crop.save(path)
            located = locate(path, report["target"])
        comparison["locate_result_pixels"] = located.model_dump(mode="json")
        if not located.found or len(located.candidates) != 1:
            raise ValueError("D435i 上未得到唯一目标框")
        box = located.candidates[0].bbox
        cx, cy = (box.x_min + box.x_max)/2, (box.y_min + box.y_max)/2
        comparison.update(status="compared", reference_center=[cx, cy])
        ImageDraw.Draw(annotated).rectangle([box.x_min, box.y_min, box.x_max, box.y_max],
                                            outline="magenta", width=3)
        marker(annotated, (cx, cy), "magenta", "D435i VLM")
        for key, (x, y) in (("before_offset", click), ("after_offset", shifted)):
            dx, dy = x - cx, y - cy
            comparison[key] = {"dx": dx, "dy": dy, "distance_px": float(np.hypot(dx, dy)),
                               "inside_reference_box": box.x_min <= x <= box.x_max and box.y_min <= y <= box.y_max}
        # A local enlargement makes small displacements legible on a full-screen overview.
        xs = [box.x_min, box.x_max, click[0], shifted[0]]
        ys = [box.y_min, box.y_max, click[1], shifted[1]]
        region = (max(0, int(min(xs))-40), max(0, int(min(ys))-32),
                  min(crop.width, int(max(xs))+41), min(crop.height, int(max(ys))+33))
        zoom = ImageOps.contain(annotated.crop(region), (820, 320))
        canvas = Image.new("RGB", (840, zoom.height + 98), "#20232a")
        canvas.paste(zoom, (10, 28))
        pen = ImageDraw.Draw(canvas)
        pen.text((10, 8), "D435i " + image_kind + " | magenta: independent VLM reference", fill="white")
        for i, (key, color) in enumerate((("before_offset", "cyan"), ("after_offset", "yellow"))):
            m = comparison[key]
            pen.text((10, zoom.height + 40 + 22*i),
                     f"{key}: dx={m['dx']:+.1f}  dy={m['dy']:+.1f}  distance={m['distance_px']:.1f}px  "
                     f"inside bbox={m['inside_reference_box']}", fill=color)
        canvas.save(directory / "target_comparison.png")
        print(f"D435i {image_kind} 独立框中心 ({cx:.1f}, {cy:.1f})，"
              f"补偿前后距中心 {comparison['before_offset']['distance_px']:.1f} → "
              f"{comparison['after_offset']['distance_px']:.1f} px，"
              f"补偿后在框内：{comparison['after_offset']['inside_reference_box']}。见 target_comparison.png")
    except (RuntimeError, ValueError, OSError) as exc:
        comparison["reason"] = str(exc)
        report["warnings"].append(f"D435i 独立定位未完成：{exc}")
    return annotated


def draw_trace(frames, params, result, report, directory, locate):
    candidate = max(result.candidates, key=lambda c: c.confidence)
    b = candidate.bbox
    box = [b.x_min, b.y_min, b.x_max, b.y_max]
    screen = frames["rgb_screen"].copy()
    ImageDraw.Draw(screen).rectangle(box, outline="lime", width=3)
    center = [(b.x_min+b.x_max)/2, (b.y_min+b.y_max)/2]
    marker(screen, center, "lime", "VLM center")
    action = TouchPenActionDispatcher().dispatch("click", b, image_size=screen.size, target_size=CLICK_SIZE)
    click = [round(action["point"][key]) for key in ("x", "y")]
    shifted = [click[0], max(0, click[1] + Y_OFFSET)]
    report.update(selected_candidate=candidate.model_dump(), bbox_center_input_px=center,
                  click_canvas_size=CLICK_SIZE, click_message_px=click,
                  vision_y_offset_px=Y_OFFSET, rgbd_screen_after_offset_px=shifted)
    panels = {"01_rgb_screen": screen}
    for view in VIEWS:
        crop = frames.get(view + "_screen")
        raw = frames.get(view + "_cam_raw")
        if view == "rgbd" and crop is not None:
            panels["02_rgbd_screen_live"] = compare_target(
                crop, "live", locate, click, shifted, report, directory)
            if crop.size != CLICK_SIZE:
                report["warnings"].append(f"RGB-D 屏幕尺寸 {crop.size} 与 Agent 点击画布不同，沿用实际点击坐标")
        if raw is None:
            report["warnings"].append(f"{view} 缺少原图，无法复算逆矩阵")
            continue
        detect = params.get(view + "_screen_param")
        warp = params.get(view + "_screen_reproject_param")
        try:
            if not detect or not warp:
                from ament_index_python.packages import PackageNotFoundError, get_package_share_directory
                try:
                    config_dir = Path(get_package_share_directory("vision_test")) / "configs"
                except PackageNotFoundError:
                    config_dir = VISION_INSTALL / "vision_test/share/vision_test/configs"
                prefix = "mv" if view == "rgb" else "rgbd"
                path = config_dir / f"{prefix}_screen_detect_config.xml"
                xml = ElementTree.parse(path).getroot()
                if not detect:
                    detect = {key: int(xml.findtext(key.upper())) for key in
                              ("grad_blur", "grad_kernel_size", "grad_min_area", "grad_threshold")}
                if not warp:
                    warp = {key: float(xml.findtext(key.upper())) for key in
                            ("left_scale", "right_scale", "top_scale", "bottom_scale")}
                    warp.update(width=int(xml.findtext("WIDTH")), height=int(xml.findtext("HEIGHT")))
                report["warnings"].append(f"{view} 缺失的实时参数采用 {path}，可能与 Qt 当前设置不同")
            size = (warp["width"], warp["height"])
            if crop is not None and crop.size != size:
                raise ValueError("裁切参数与收到的屏幕图尺寸不一致")
            src, matrix, method = reproduce_warp(raw, detect, warp, view)
            inverse = np.linalg.inv(matrix)
            points = [center] if view == "rgb" else [click, shifted]
            projected = cv2.perspectiveTransform(np.float64([points]), inverse)[0]
            if not np.isfinite(projected).all():
                raise ValueError("反投影无效")
        except (ValueError, TypeError, OSError, KeyError, ElementTree.ParseError, np.linalg.LinAlgError, cv2.error) as exc:
            report["warnings"].append(f"{view} 映射失败：{exc}")
            continue
        report[view + "_reconstruction"] = {
            "method": method, "detection_params": detect, "warp_params": warp,
            "raw_corners_tl_tr_br_bl": src.tolist(),
            "raw_to_screen": matrix.tolist(), "screen_to_raw": inverse.tolist(),
            "input_screen_points": points, "output_raw_points": projected.tolist()}
        if crop is not None:
            reconstructed = cv2.warpPerspective(np.asarray(raw), matrix, size)
            sharpen = np.float32([[0,-1,0],[-1,5,-1],[0,-1,0]])
            diff = cv2.absdiff(cv2.filter2D(reconstructed, -1, sharpen), np.asarray(crop))
            report[view + "_reconstruction"]["mean_abs_image_difference_0_255"] = float(diff.mean())
        annotated = raw.copy()
        ImageDraw.Draw(annotated).polygon([tuple(pt) for pt in src.tolist()], outline="white", width=2)
        labels = [("lime", "VLM center")] if view == "rgb" else [("cyan", "as sent"), ("yellow", "Y -15")]
        for point, (color, label) in zip(projected, labels):
            marker(annotated, point, color, label)
            if not (0 <= point[0] < raw.width and 0 <= point[1] < raw.height):
                report["warnings"].append(f"{view} 反投影点超出原图：{point.tolist()}")
        panels["03_rgb_raw" if view == "rgb" else "04_rgbd_raw"] = annotated

    overview = Image.new("RGB", (1040, 2 * 350), "#222222")
    for name, image in sorted(panels.items()):
        image.save(directory / (name + ".png"))
        i = int(name[:2]) - 1
        x, y = i % 2 * 520, i // 2 * 350
        overview.paste(ImageOps.contain(image, (515, 320)), (x, y+23))
        ImageDraw.Draw(overview).text((x+4, y+4), name, fill="white")
    overview.save(directory / "overview.jpg", quality=92)


def trace_target(target, output_dir):
    directory = create_run_dir(output_dir, "screen_trace")
    print("结果目录：", directory, flush=True)
    report = {"target": target, "status": "incomplete", "warnings": [],
              "scope": "只读推演。原图映射按抓取帧和实时参数复算。图像时间为发布时间，非硬同步曝光。"
                       "视觉端只发布彩色深度预览，米制深度、三维目标及笔尖实测落点未获取。"}
    try:
        frames, params, timing = capture(10, report["warnings"])
        report.update(frames=timing, crop_params=params)
        inputs = directory / "inputs"
        inputs.mkdir()
        if "rgbd_screen" not in frames:
            warning = "未收到 /vision_srv/camera/rgbd_screen，跳过 D435i 屏幕对照和第二次 VLM 定位。"
            report["warnings"].append(warning)
            print(warning, flush=True)
        for name, frame in frames.items():
            frame.save(inputs / (name + ".png"))
            timing[name]["size"] = frame.size
            if abs(timing[name]["delta_ms"]) > 200:
                report["warnings"].append(f"{name} 与 RGB 屏幕帧发布时间相差超过 200 ms")
        print(f"正在用 Qwen-VL 定位 {target} …", flush=True)
        with closing(Qwen3VLClient()) as client:
            report["vision_model"] = client.model
            report["configured_coordinate_mode"] = os.getenv("QWEN_VL_COORDINATE_MODE", "normalized_1000")
            # Keep model reply text for checking normalization. Never persist request headers/image payloads.
            def save_reply(response):
                if response.is_success:
                    response.read()
                    report.setdefault("vlm_replies", []).append(response.json()["choices"][0]["message"]["content"])
            client.http.event_hooks["response"].append(save_reply)
            locate = ComponentLocator(client).locate
            result = locate(inputs / "rgb_screen.png", target)
            report["locate_result_pixels"] = result.model_dump(mode="json")
            if not result.found:
                report["status"] = "not_found"
                print("未定位到组件：", result.reason)
                return 1
            draw_trace(frames, params, result, report, directory, locate)
        report["status"] = "partial" if report["warnings"] else "ok"
        print("查看 overview.jpg 和 trace.json。", *report["warnings"], sep="\n")
        return 0
    except (ImportError, RuntimeError, ValueError, OSError, cv2.error) as exc:
        report["error"] = str(exc)
        print("诊断失败：", exc, file=sys.stderr)
        return 1
    finally:
        (directory / "trace.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                                              encoding="utf-8")
        print("坐标流程讲稿：", render_walkthrough(directory))


def main():
    parser = argparse.ArgumentParser(description="只读验证 VLM 屏幕定位和双相机像素转换")
    parser.add_argument("--target", help="指定单次诊断的组件，如 CH2；省略时可连续输入")
    parser.add_argument("--output-dir", type=Path, default=RESULTS_ROOT)
    args = parser.parse_args()
    load_ros_environment()
    if args.target is not None:
        target = args.target.strip()
        if not target:
            parser.error("请输入组件名称")
        return trace_target(target, args.output_dir)

    try:
        while True:
            target = input("要观察的组件（如 CH1，输入 q 结束）：").strip()
            if target.lower() in {"q", "quit", "exit"}:
                break
            if target:
                trace_target(target, args.output_dir)
    except (EOFError, KeyboardInterrupt):
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
