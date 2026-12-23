"""ROS2 click publisher for the external vision and robot pipeline."""
from __future__ import annotations

import time

from integration.ros2_runtime import configure_ros_transport

class Ros2ClickExecutor:
    """Publish one coordinate click and wait for robot completion."""

    _INFO_TOPIC = "/vision_srv/srv_info"
    _CLICK_TOPIC = "/vision_srv/click_task"

    def __init__(
        self,
        *,
        click_topic: str = "/vision_srv/click_task",
        status_topic: str = "/vision_srv/movement_status",
        timeout: float = 45.0,
        progress=None,
        heartbeat_interval: float = 5.0,
    ):
        profile = configure_ros_transport()
        if progress is not None:
            progress(f"正在初始化 ROS2 点击接口，通信配置：{profile or '当前中间件配置'}")
        try:
            import rclpy
            from rclpy.qos import QoSProfile
            from std_msgs.msg import Int32, String
            from vision_test_msgs.msg import ClickTask
        except ImportError as exc:
            raise RuntimeError("ROS2 vision_test_msgs 未加载，请先 source 相关工作空间") from exc

        self._rclpy = rclpy
        self._ClickTask = ClickTask
        self._initialized_here = not rclpy.ok()
        if self._initialized_here:
            rclpy.init(args=None)
        if progress is not None:
            progress("正在创建 ROS2 点击通信节点")
        self._node = rclpy.create_node("rigol_agent_click_executor")
        self._observation_publisher = None
        self._publisher = self._node.create_publisher(ClickTask, click_topic, QoSProfile(depth=10))
        self._click_topic = click_topic
        self._status_topic = status_topic
        self._status_value = None
        self._point_ack = None
        self._point_rejection = None
        self._vision_started = False
        self._vision_acknowledged = False
        self._target_submitted = False
        self._vision_error = None
        self._info_subscription = self._node.create_subscription(
            String, self._INFO_TOPIC, self._info_callback, QoSProfile(depth=10)
        )
        self._target_subscription = self._node.create_subscription(
            String, "/grasp/camera_target_status", self._target_callback, QoSProfile(depth=10)
        )
        self._status_subscription = self._node.create_subscription(
            Int32,
            status_topic,
            self._status_callback,
            QoSProfile(depth=10),
        )
        self.timeout = float(timeout)
        self.progress = progress
        self.heartbeat_interval = max(1.0, float(heartbeat_interval))
        if progress is not None:
            progress("ROS2 点击节点已创建，准备连接视觉端和动作反馈端")

    def _wait_for_connections(self):
        # The first click is often issued immediately after creating this node.
        # Volatile DDS publications made before discovery are not replayed.
        deadline = time.monotonic() + min(5.0, self.timeout)
        while True:
            missing = []
            matched = self._publisher.get_subscription_count() > 0
            if self._click_topic == self._CLICK_TOPIC:
                # A topic monitor alone must not count as the vision receiver.
                matched = matched and any(
                    ep.node_name == "command_receiver" and ep.topic_type == "vision_test_msgs/msg/ClickTask"
                    for ep in self._node.get_subscriptions_info_by_topic(self._click_topic)
                )
            if not matched:
                missing.append(f"终端 1 的点击接收端 {self._click_topic}")
            if not self._node.count_publishers(self._INFO_TOPIC):
                missing.append(f"终端 1 的视觉反馈 {self._INFO_TOPIC}")
            if not self._node.count_publishers(self._status_topic):
                missing.append(f"终端 5 的动作反馈 {self._status_topic}")
            if not missing:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("未发送点击，未发现" + "、".join(missing))
            self._rclpy.spin_once(self._node, timeout_sec=min(.05, remaining))

    def _status_callback(self, message) -> None:
        # The shared status topic carries no request ID. Ignore old completions.
        if self._vision_acknowledged:
            self._status_value = int(message.data)

    def _target_callback(self, message) -> None:
        if not self._vision_acknowledged:
            return
        note = message.data
        if note.startswith(("拒绝相机目标", "拒绝执行")):
            self._vision_error = f"终端 5 目标转换节点报告：{note}"
        elif note.startswith("已将计算后的法兰目标提交到 "):
            self._target_submitted = True
            if self.progress:
                self.progress(note)

    def show_observation(self, annotated_path) -> None:
        """Display the same annotated frame that was saved for this observation."""
        from pathlib import Path
        from PIL import Image
        from rclpy.qos import DurabilityPolicy, QoSProfile
        from sensor_msgs.msg import Image as RosImage

        if self._observation_publisher is None:
            qos = QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL)
            self._observation_publisher = self._node.create_publisher(
                RosImage, "/rigol_agent/observation_image", qos
            )
        with Image.open(annotated_path) as image:
            rgb = image.convert("RGB")
            message = RosImage()
            message.header.stamp = self._node.get_clock().now().to_msg()
            message.header.frame_id = Path(annotated_path).stem
            message.width, message.height = rgb.size
            message.encoding = "rgb8"
            message.step = rgb.width * 3
            message.data = rgb.tobytes()
        self._observation_publisher.publish(message)

    def _info_callback(self, message) -> None:
        note = message.data
        if note.startswith("[vision_srv] 正在定位单击目标"):
            self._vision_started = True
        elif note.startswith("[Vision Srv] 已定位屏幕坐标:"):
            self._vision_acknowledged = bool(self._point_ack and note.startswith(self._point_ack))
            if self._vision_acknowledged and self.progress:
                self.progress("视觉端已确认本次屏幕坐标，等待目标转换和运动反馈")
        elif note.startswith("[Vision Srv] 屏幕配准失败:") and self._point_rejection and note.startswith(self._point_rejection):
            self._vision_error = note
        elif self._vision_acknowledged and note.startswith((
            "[Vision Srv] 屏幕深度平面异常，本次动作已取消",
            "[Vision Srv] 目标深度无效，本次动作已取消",
            "[Vision Srv] RGBD屏幕图像无效，本次动作已取消",
        )):
            self._vision_error = note

    def _waiting_for(self):
        if self._target_submitted:
            return f"法兰目标已提交，等待终端 5 的 {self._status_topic}=1"
        if self._vision_acknowledged:
            return "视觉端已定位，尚未收到目标提交或完成反馈，检查终端 1 的深度和终端 5 的目标转换"
        if self._vision_started:
            return "视觉端正在定位，尚未确认本次坐标，检查终端 1 的两路屏幕分割"
        return "尚未收到本次点击的视觉定位回执，检查终端 1 的 command_receiver"

    def __call__(self, action: dict) -> None:
        point = action.get("point") or {}
        if "x" not in point or "y" not in point:
            raise ValueError("点击动作缺少 point.x 或 point.y")

        message = self._ClickTask()
        # category_id=0 with is_used_cord=true selects the direct screen point
        # path in vision_test and avoids relying on its detector class IDs.
        message.category_id = 0
        message.class_id = 0
        message.is_used_cord = True
        x = round(float(point["x"]))
        y = round(float(point["y"]))
        message.pt.x = x
        message.pt.y = y
        self._point_ack = self._point_rejection = None
        self._vision_acknowledged = False
        self._wait_for_connections()
        self._point_ack = f"[Vision Srv] 已定位屏幕坐标:({x},{y}),"
        self._point_rejection = f"[Vision Srv] 屏幕配准失败:({x},{y}),"
        self._vision_started = self._target_submitted = False
        self._vision_error = None
        self._status_value = None
        self._publisher.publish(message)
        if self.progress:
            self.progress(f"已向 {self._click_topic} 发布一次点击 ({x}, {y})，等待视觉定位回执")

        deadline = time.monotonic() + self.timeout
        started = time.monotonic()
        next_heartbeat = started + self.heartbeat_interval
        while time.monotonic() < deadline:
            self._rclpy.spin_once(self._node, timeout_sec=0.1)
            if self._vision_error:
                raise RuntimeError(self._vision_error)
            if self._status_value == 1:
                return
            now = time.monotonic()
            if self.progress is not None and now >= next_heartbeat:
                self.progress(f"已等待 {now - started:.1f}s/{self.timeout:.1f}s，{self._waiting_for()}")
                next_heartbeat = now + self.heartbeat_interval
        raise TimeoutError(f"点击反馈超时 {self.timeout:.1f}s，{self._waiting_for()}。未自动重发")

    def close(self) -> None:
        self._node.destroy_node()
        if self._initialized_here and self._rclpy.ok():
            self._rclpy.shutdown()
