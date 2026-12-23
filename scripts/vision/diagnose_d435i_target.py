#!/usr/bin/env python3
"""Locate a target with Codex in D435i RGB; preview or issue one diagnostic touch.

This deliberately bypasses industrial-camera rectification and registration.
Depth comes from the existing native-depth -> color-optical scene cloud, not
the formal click path's aligned-depth median. Keep the rig stationary during
model inference. Only --execute publishes a Movement to the live controller.
"""
from __future__ import annotations

import argparse
from collections import deque
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageOps
from scipy.spatial.transform import Rotation

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from integration.vision_frame_source import Ros2VisionFrameSource
from scripts.vision.perception_output import create_run_dir

RGB_TOPIC = "/vision_srv/camera/rgbd_cam_raw"
CLOUD_TOPIC = "/vision_srv/camera/scene_points"
CAMERA_FRAME = "d435i_rgb_optical"


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def stamp(message):
    return message.header.stamp.sec + message.header.stamp.nanosec * 1e-9


def pose_parts(pose):
    p, q = pose.position, pose.orientation
    return np.array([p.x, p.y, p.z]), Rotation.from_quat([q.x, q.y, q.z, q.w])


def locate_with_codex(directory, target, model=None):
    cli = shutil.which("codex")
    if not cli:
        raise RuntimeError("找不到 codex CLI，请在已登录 Codex 的 zsh 终端运行")
    array = lambda size: {"type": "array", "items": {"type": "number"}, "minItems": size, "maxItems": size}
    schema = {"type": "object", "additionalProperties": False, "properties": {
        "found": {"type": "boolean"}, "target": {"type": "string"},
        "bbox_xyxy_px": array(4), "click_xy_px": array(2),
        "screen_quad_px": {"type": "array", "items": array(2), "minItems": 4, "maxItems": 4},
        "confidence": {"type": "number"}, "evidence": {"type": "string"},
    }}
    schema["required"] = list(schema["properties"])
    write_json(directory / "model_schema.json", schema)
    with Image.open(directory / "d435i_rgb.png") as im:
        width, height = im.size
    prompt = (
        f"只分析附图，不调用任何工具，不读取文件、不执行命令。图像为 D435i RGB 原图，尺寸 {width}x{height}。"
        f"任务是定位示波器触摸屏中用户指定的组件 {json.dumps(target, ensure_ascii=False)}。"
        "只定位屏幕内的目标，不定位屏幕外的物理按键。不推断开关是否必须切换。"
        "返回目标框及其内部适合触笔点击的位置。所有坐标必须是所附原图的实际像素坐标，"
        "左上原点，x向右y向下；禁止0~1000或0~1归一化。"
        "screen_quad_px 为有效显示屏的四角，按左上、右上、右下、左下顺序，排除仪器外壳。"
        "若无法可靠定位，found=false、confidence=0，坐标填零，evidence说明可见证据和缺失信息。"
        "evidence只陈述可见特征，不输出推理过程。目标可见即可定位，不能把不可辨识说成确定。"
    )
    (directory / "model_prompt.txt").write_text(prompt)
    command = [cli, "exec", "--sandbox", "read-only", "--ephemeral", "--skip-git-repo-check",
               "--cd", str(directory), "--output-schema", str(directory / "model_schema.json"),
               "--output-last-message", str(directory / "localization.json"),
               "--color", "never"]
    if model:
        command += ["--model", model]
    command += ["--image", str(directory / "d435i_rgb.png"), "--", prompt]
    # Do not retain or display the child agent's intermediate messages.
    started = time.monotonic()
    with (directory / "codex_status.log").open("w") as log:
        child = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=log)
        try:
            while child.poll() is None:
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    elapsed = time.monotonic() - started
                    print(f"[D435i] Codex 图像定位中，已用时 {elapsed:.0f}s", flush=True)
                    if elapsed > 240:
                        raise TimeoutError("Codex 图像定位超时")
            if child.returncode:
                raise RuntimeError(f"Codex 退出码 {child.returncode}，见 codex_status.log")
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill(); child.wait()
    actual_model = next((line.split(":", 1)[1].strip()
                         for line in (directory / "codex_status.log").read_text(errors="replace").splitlines()
                         if line.startswith("model:")), None)
    write_json(directory / "model_call.json", {"provider": "codex_cli", "requested_model": model,
                                               "reported_model": actual_model,
                                               "elapsed_s": round(time.monotonic() - started, 2)})
    return json.loads((directory / "localization.json").read_text())


def validate_location(result, size):
    width, height = size
    if not result.get("found") or not 0.8 <= float(result.get("confidence", 0)) <= 1:
        raise ValueError("模型未可靠定位目标：" + str(result.get("evidence", "")))
    box = np.asarray(result["bbox_xyxy_px"], float)
    click = np.asarray(result["click_xy_px"], float)
    quad = np.asarray(result["screen_quad_px"], np.float32)
    if box.shape != (4,) or click.shape != (2,) or quad.shape != (4, 2):
        raise ValueError("模型坐标维度无效")
    if not all(np.isfinite(a).all() for a in (box, click, quad)):
        raise ValueError("模型坐标包含无效值")
    x0, y0, x1, y1 = box
    if not (0 <= x0 < x1 < width and 0 <= y0 < y1 < height and
            x0 <= click[0] <= x1 and y0 <= click[1] <= y1):
        raise ValueError("目标框或点击像素越界")
    if (np.any(quad < 0) or np.any(quad[:, 0] >= width) or np.any(quad[:, 1] >= height)
            or not cv2.isContourConvex(quad) or cv2.contourArea(quad) < 1000
            or cv2.pointPolygonTest(quad, tuple(click), False) < 0):
        raise ValueError("屏幕四边形无效或不包含点击位置")
    return box, click, quad


def fit_screen_plane(points):
    points = np.asarray(points, float)
    original = len(points)
    for _ in range(10):
        if len(points) < 30:
            raise ValueError("有效屏面点不足30个")
        center = points.mean(axis=0)
        _, s, vt = np.linalg.svd(points - center, full_matrices=False)
        if s[1] < 0.01:
            raise ValueError("屏面采样退化为直线，无法确定法向")
        normal = vt[-1]
        distances = np.abs((points - center) @ normal)
        keep = distances <= max(0.0005, 2 * np.sqrt(np.mean(distances ** 2)))
        if keep.all():
            break
        points = points[keep]
    if len(points) < max(30, original * 0.5):
        raise ValueError("屏面拟合内点不足一半")
    center = points.mean(axis=0)
    _, _, vt = np.linalg.svd(points - center, full_matrices=False)
    normal = vt[-1] * (1 if vt[-1, 2] >= 0 else -1)
    rms = float(np.sqrt(np.mean(((points - center) @ normal) ** 2)))
    if normal[2] < np.cos(np.pi / 4) or rms > 0.005:
        raise ValueError(f"屏面法向/残差异常：normal={normal.tolist()}, RMS={rms * 1000:.2f}mm")
    # Match the orientation convention of vision_test::fitPlaneRPY.
    x = np.cross([0, 1, 0], normal); x /= np.linalg.norm(x)
    y = np.cross(normal, x)
    rpy = Rotation.from_matrix(np.column_stack([x, y, normal])).as_euler("xyz")
    return center, normal, rpy, rms, len(points)


def target_geometry(xyz, intrinsics, result):
    box, pixel, quad = validate_location(result, (intrinsics["width"], intrinsics["height"]))
    # The current publisher maps several SDK distortion types to plumb_bob.
    # Zero coefficients are unambiguous; do not guess for other camera profiles.
    if not np.allclose(intrinsics["d"], 0, atol=1e-12):
        raise ValueError("本诊断尚不支持非零畸变参数；需先确认 SDK 原始畸变类型")
    k = np.asarray(intrinsics["k"]).reshape(3, 3)
    if not np.isfinite(k).all() or min(k[0, 0], k[1, 1]) <= 0:
        raise ValueError("相机内参无效")
    xyz = xyz[np.isfinite(xyz).all(axis=1) & (xyz[:, 2] > .03) & (xyz[:, 2] < 1)]
    uvw = xyz @ k.T
    uv = uvw[:, :2] / uvw[:, 2, None]
    # The scene publisher samples every fourth native depth pixel. Projection
    # to color can space samples ~5-6 px apart; a 9x9 window may contain only
    # one sample. Use a bounded 15x15 window without changing the target ray.
    near = np.max(np.abs(uv - pixel), axis=1) <= 7.5
    if near.sum() < 3:
        raise ValueError("点击像素15×15邻域内有效点不足3个，不向远处借用深度")
    local = xyz[near]
    spread = float(np.percentile(local[:, 2], 75) - np.percentile(local[:, 2], 25))
    if spread > .008:
        raise ValueError("点击邻域深度变化超过8mm，可能跨越边框或反光无效区")
    depth = float(np.median(local[:, 2]))
    point = np.linalg.solve(k, [*pixel, 1.0]) * depth
    # The model's screen outline selects a planar ROI; it is never used to warp pixels.
    interior = quad.mean(axis=0) + .7 * (quad - quad.mean(axis=0))
    inside = np.array([cv2.pointPolygonTest(interior, tuple(p), False) >= 0 for p in uv])
    center, normal, rpy, rms, count = fit_screen_plane(xyz[inside])
    residual = float(abs((point - center) @ normal))
    if residual > .01:
        raise ValueError(f"目标深度偏离拟合屏面 {residual * 1000:.1f}mm")
    return {"camera_frame": CAMERA_FRAME, "units": "m", "pixel_raw": pixel.tolist(),
            "camera_xyz_m": point.tolist(), "normal_camera": normal.tolist(),
            "rpy_rad": rpy.tolist(), "rotation_convention": "Rz(yaw) Ry(pitch) Rx(roll)",
            "depth_samples": int(near.sum()), "depth_window_px": 15, "depth_iqr_m": spread,
            "plane_inliers": count, "plane_rms_m": rms, "target_plane_residual_m": residual,
            "depth_source": "native depth cloud transformed into D435i color optical frame",
            "projected_samples_px": uv[near].tolist()}


class Capture:
    def __init__(self):
        import rclpy
        from rclpy.qos import qos_profile_sensor_data
        from sensor_msgs.msg import Image as RosImage, PointCloud2, CameraInfo
        from geometry_msgs.msg import PoseStamped
        from tf2_ros import Buffer, TransformListener
        self.ros = rclpy
        rclpy.init()
        self.node = rclpy.create_node("d435i_target_diagnostic")
        self.buffer = Buffer(); self.listener = TransformListener(self.buffer, self.node)
        self.images = deque(maxlen=12); self.clouds = deque(maxlen=3)
        self.intrinsics = None; self.pose = None
        self.node.create_subscription(RosImage, RGB_TOPIC, self.images.append, qos_profile_sensor_data)
        self.node.create_subscription(PointCloud2, CLOUD_TOPIC, self.clouds.append, qos_profile_sensor_data)
        self.node.create_subscription(CameraInfo, "/vision_srv/camera/rgbd_intrinsics",
                                      lambda m: setattr(self, "intrinsics", m), 1)
        self.node.create_subscription(PoseStamped, "/end_pose_stamped",
                                      lambda m: setattr(self, "pose", (time.monotonic(), m)), qos_profile_sensor_data)

    def spin(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.ros.spin_once(self.node, timeout_sec=.05)

    def capture(self, directory):
        from rclpy.time import Time
        from tf2_ros import TransformException
        from rosidl_runtime_py.convert import message_to_ordereddict
        deadline = time.monotonic() + 15
        reason = "等待话题"
        while time.monotonic() < deadline:
            self.spin(.1)
            if not (self.images and self.clouds and self.intrinsics and self.pose):
                continue
            cloud = self.clouds[-1]
            image = min(self.images, key=lambda m: abs(stamp(m) - stamp(cloud)))
            if abs(stamp(image) - stamp(cloud)) > .1 or time.monotonic() - self.pose[0] > .3:
                reason = "图像/点云时间差超过100ms或法兰反馈过期"
                continue
            try:
                tf = self.buffer.lookup_transform("base_link", CAMERA_FRAME, Time.from_msg(cloud.header.stamp))
            except TransformException as exc:
                reason = str(exc)
                continue
            if cloud.header.frame_id != CAMERA_FRAME:
                raise ValueError(f"点云参考系不是 {CAMERA_FRAME}")
            if cloud.point_step != 16 or cloud.is_bigendian or cloud.height != 1 or [
                (f.name, f.offset, f.datatype) for f in cloud.fields
            ] != [(n, i * 4, 7) for i, n in enumerate(("x", "y", "z", "rgb"))]:
                raise ValueError("点云布局与当前视觉端定义不一致")
            info = self.intrinsics
            if (image.width, image.height) != (info.width, info.height):
                raise ValueError("RGB 图像和内参尺寸不一致")
            rgb = Image.frombytes("RGB", (image.width, image.height), Ros2VisionFrameSource._message_pixels(image))
            rgb.save(directory / "d435i_rgb.png")
            points = np.frombuffer(cloud.data, "<f4").reshape(-1, 4).copy()
            np.save(directory / "cloud.npy", points)
            meta = {"rgb_topic": RGB_TOPIC, "cloud_topic": CLOUD_TOPIC,
                    "image_stamp": stamp(image), "cloud_stamp": stamp(cloud),
                    "rgb_cloud_skew_s": stamp(image) - stamp(cloud),
                    "intrinsics": {"width": info.width, "height": info.height, "k": list(info.k), "d": list(info.d),
                                   "distortion_model": info.distortion_model},
                    "base_from_camera": message_to_ordereddict(tf),
                    "flange_at_capture": message_to_ordereddict(self.pose[1]),
                    "timestamp_note": "ROS publication/receive time, not verified hardware exposure time"}
            write_json(directory / "capture.json", meta)
            return points[:, :3], meta, self.pose[1].pose
        raise TimeoutError(f"D435i 采集未完成：图像={len(self.images)}，点云={len(self.clouds)}，"
                           f"内参={self.intrinsics is not None}，法兰反馈={self.pose is not None}；{reason}")

    def controller_parameters(self):
        from rcl_interfaces.srv import GetParameters
        from rclpy.parameter import parameter_value_to_python
        client = self.node.create_client(GetParameters, "/camera_target_transform_node/get_parameters")
        try:
            if not client.wait_for_service(timeout_sec=2):
                raise RuntimeError("无法查询现有手眼转换节点参数")
            names = ["hand_eye_file", "auto_execute", "movement_topic", "touch_tool_offset_xyz", "touch_tool_offset_rpy"]
            future = client.call_async(GetParameters.Request(names=names))
            deadline = time.monotonic() + 3
            while not future.done() and time.monotonic() < deadline:
                self.spin(.1)
            if not future.done():
                raise TimeoutError("查询手眼转换节点参数超时")
            values = dict(zip(names, [parameter_value_to_python(v) for v in future.result().values]))
            path = Path(values["hand_eye_file"])
            values["hand_eye_content"] = path.read_text()
            values["hand_eye_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
            return values
        finally:
            self.node.destroy_client(client)

    def ensure_stationary(self, original):
        self.spin(.5)
        if not self.pose or time.monotonic() - self.pose[0] > .3:
            raise ValueError("法兰反馈已过期")
        now = self.node.get_clock().now().nanoseconds * 1e-9
        if not self.images or not self.clouds or max(now-stamp(self.images[-1]), now-stamp(self.clouds[-1])) > 1:
            raise ValueError("D435i 实时数据已停止，不能使用旧帧执行")
        p0, r0 = pose_parts(original)
        p, r = pose_parts(self.pose[1].pose)
        if np.linalg.norm(p - p0) > .002 or (r0.inv() * r).magnitude() > np.deg2rad(1):
            raise ValueError("模型识别期间机械臂位姿发生变化，请重新采集")

    def execute(self, geometry, directory, original, parameters):
        from vision_test_msgs.msg import Movement
        from geometry_msgs.msg import PoseArray
        from std_msgs.msg import Int32, String
        from rosidl_runtime_py.convert import message_to_ordereddict
        outcome = {"sent_count": 0, "statuses": [], "completed": False}
        active = False
        def status(m):
            if active:
                outcome["completed"] = outcome["completed"] or m.data == 1
        def note(m):
            if active:
                outcome["statuses"].append(m.data)
                print("[控制端] " + m.data, flush=True)
        def snapshot(m):
            if active:
                if len(m.poses) != 5:
                    return
                camera, target = m.poses[1:3]
                c, r = pose_parts(camera)
                p, _ = pose_parts(target)
                if np.linalg.norm(r.inv().apply(p-c) - geometry["camera_xyz_m"]) < .0001:
                    outcome["controller_snapshot"] = message_to_ordereddict(m)
        self.node.create_subscription(Int32, "/vision_srv/movement_status", status, 10)
        self.node.create_subscription(String, "/grasp/camera_target_status", note, 10)
        self.node.create_subscription(PoseArray, "/grasp/click_transform_snapshot", snapshot, 10)
        pub = self.node.create_publisher(Movement, "/vision_srv/movement_info", 10)
        self.spin(1)
        self.ensure_stationary(original)
        if parameters["auto_execute"] is not True or parameters["movement_topic"] != "/vision_srv/movement_info":
            raise ValueError("现有控制端的自动执行或 movement 话题配置与本脚本不一致")
        if hashlib.sha256(Path(parameters["hand_eye_file"]).read_bytes()).hexdigest() != parameters["hand_eye_sha256"]:
            raise ValueError("模型识别期间手眼配置已改变，请重新运行")
        subscribers = self.node.get_subscriptions_info_by_topic("/vision_srv/movement_info")
        # Qt/rosbridge and recorders legitimately monitor the same message.
        # Count the actual transform controller rather than every subscriber.
        controllers = [s for s in subscribers if s.node_name == "camera_target_transform_node"]
        if len(controllers) != 1:
            raise ValueError("movement_info 未发现唯一的 camera_target_transform_node 控制端")
        outcome["subscribers"] = [s.node_namespace.rstrip("/") + "/" + s.node_name for s in subscribers]
        msg = Movement(op_type=0, tool_type=0)
        msg.pos.x, msg.pos.y, msg.pos.z = geometry["camera_xyz_m"]
        msg.orient.x, msg.orient.y, msg.orient.z = geometry["rpy_rad"]
        active = True
        outcome.update(sent_count=1, request=message_to_ordereddict(msg))
        write_json(directory / "execution.json", outcome)
        pub.publish(msg)
        print("[D435i] 已发送一次相机系目标，等待机械臂完成；不自动重试", flush=True)
        try:
            started = time.monotonic()
            while time.monotonic() - started < 45:
                self.spin(.2)
                if any("拒绝" in s for s in outcome["statuses"]):
                    raise RuntimeError("控制端拒绝目标，见 execution.json")
                if outcome["completed"] and "controller_snapshot" in outcome:
                    print("[D435i] 收到动作完成反馈；请以实际触点和屏幕状态判断命中", flush=True)
                    return
            raise TimeoutError("动作反馈超时，不再次发送目标")
        finally:
            write_json(directory / "execution.json", outcome)

    def close(self):
        self.node.destroy_node(); self.ros.shutdown()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", default="CH3", help="D435i 原图中的屏幕组件")
    parser.add_argument("--execute", action="store_true", help="识别后通过现有控制端真实点击一次")
    parser.add_argument("--model", help="Codex 模型；默认使用本机 Codex 配置")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "data/perception_results")
    args = parser.parse_args()
    directory = create_run_dir(args.output_dir.resolve(), "d435i_target")
    print("结果目录：", directory, flush=True)
    capture = None
    try:
        capture = Capture()
        xyz, meta, original = capture.capture(directory)
        parameters = capture.controller_parameters()
        write_json(directory / "controller_parameters.json", parameters)
        print("[D435i] 原图与点云已保存，调用 Codex 定位 " + args.target, flush=True)
        located = locate_with_codex(directory, args.target, args.model)
        box, pixel, quad = validate_location(located, (meta["intrinsics"]["width"], meta["intrinsics"]["height"]))
        with Image.open(directory / "d435i_rgb.png") as im:
            draw = ImageDraw.Draw(im)
            draw.polygon([tuple(p) for p in quad], outline="cyan", width=2)
            draw.rectangle(tuple(box), outline="lime", width=2)
            x, y = pixel
            draw.line((x-7, y, x+7, y), fill="yellow", width=2)
            draw.line((x, y-7, x, y+7), fill="yellow", width=2)
            im.save(directory / "target_annotated.png")
            zoom = im.crop((max(0, int(box[0])-30), max(0, int(box[1])-30), min(im.width, int(box[2])+30),
                            min(im.height, int(box[3])+30)))
            ImageOps.contain(zoom, (600, 400)).save(directory / "target_zoom.png")
        geometry = target_geometry(xyz, meta["intrinsics"], located)
        tf = meta["base_from_camera"]["transform"]
        q, t = tf["rotation"], tf["translation"]
        base = Rotation.from_quat([q[k] for k in "xyzw"]).apply(geometry["camera_xyz_m"]) + [t[k] for k in "xyz"]
        geometry["base_target_m_from_recorded_tf"] = base.tolist()
        geometry["image_sha256"] = hashlib.sha256((directory / "d435i_rgb.png").read_bytes()).hexdigest()
        write_json(directory / "geometry.json", geometry)
        capture.ensure_stationary(original)
        print("[D435i] 原图点击像素：", geometry["pixel_raw"], flush=True)
        print("[D435i] 彩色光学系 XYZ (mm)：", (np.asarray(geometry["camera_xyz_m"]) * 1000).round(2).tolist(), flush=True)
        print("[D435i] 基座系目标 (mm)：", (base * 1000).round(2).tolist(), flush=True)
        print(f"[D435i] 屏面 RMS={geometry['plane_rms_m']*1000:.2f}mm，点击邻域点数={geometry['depth_samples']}", flush=True)
        if args.execute:
            capture.execute(geometry, directory, original, parameters)
        else:
            print("只读诊断完成。查看 target_annotated.png 和 geometry.json；加 --execute 可重新识别并点击一次。", flush=True)
    except (RuntimeError, ValueError, TimeoutError, OSError) as exc:
        write_json(directory / "error.json", {"error": str(exc)})
        print("诊断未完成：", exc, file=sys.stderr)
        return 1
    finally:
        if capture:
            capture.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
