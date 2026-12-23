"""Read-only ROS capture shared by the screen diagnostics."""
from collections import deque
from functools import partial
import time

from PIL import Image

VIEWS = ("rgb", "rgbd")


def capture(timeout, warnings, *, max_skew_ms=None, robot=None):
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
        warning = f"自定义消息不可用，缺少实时裁切参数：{exc}"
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

    robot_samples = {}
    if robot is not None:
        from geometry_msgs.msg import PoseStamped
        from sensor_msgs.msg import JointState
        for topic, cls in (("/end_pose_stamped", PoseStamped), ("/joint_states_feedback", JointState)):
            robot_samples[topic] = deque(maxlen=100)
            def remember(msg, key=topic):
                stamp = msg.header.stamp
                robot_samples[key].append((stamp.sec + stamp.nanosec * 1e-9, msg))
            node.create_subscription(cls, topic, remember, 5)

    def matched_frames():
        # All four image headers are ROS publication times, not hardware exposure times.
        for anchor, _ in reversed(buffers["rgb_screen"]):
            group = {key: min(samples, key=lambda item: abs(item[0] - anchor))
                     for key, samples in buffers.items() if samples}
            stamps = [p[0] for p in group.values()]
            if len(group) == 4 and min(stamps) > 0 and (max(stamps)-min(stamps))*1000 <= max_skew_ms:
                return group
        return None

    matched = None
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
            if max_skew_ms is not None:
                current = matched_frames()
                if current:
                    matched = current
                    if all(robot_samples.values()):
                        break
                continue
            if all(buffers.values()) and len(params) == len(param_types) * len(VIEWS):
                break
        if not buffers["rgb_screen"]:
            raise RuntimeError("未收到 /vision_srv/camera/rgb_screen。请检查视觉节点和工业相机的屏幕裁切；若手动关闭过屏幕发送，可在 Qt 点击“屏幕分割重投影显示”恢复。")
        anchor = buffers["rgb_screen"][-1][0]
        if max_skew_ms is not None:
            if not matched:
                raise RuntimeError(f"两路原图与两路拉正图未在 {max_skew_ms} ms 发布时间窗口内到齐")
            anchor = matched["rgb_screen"][0]
            buffers = {key: [value] for key, value in matched.items()}
            for topic, samples in robot_samples.items():
                if samples:
                    stamp, msg = min(samples, key=lambda item: abs(item[0] - anchor))
                    robot[topic] = {"stamp": stamp, "delta_ms": (stamp - anchor) * 1000,
                                    "message": dict(message_to_ordereddict(msg))}
                else:
                    robot[topic] = None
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
