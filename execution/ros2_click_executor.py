"""ROS2 click publisher for the external vision and robot pipeline."""
from __future__ import annotations

import time

# sudo ip link set dev can0 up type can bitrate 1000000

class Ros2ClickExecutor:
    """Publish one coordinate click and wait for robot completion."""


    def __init__(
        self,
        *,
        click_topic: str = "/vision_srv/click_task",
        status_topic: str = "/vision_srv/movement_status",
        timeout: float = 45.0,
        progress=None,
        heartbeat_interval: float = 5.0,
    ):
        try:
            import rclpy
            from rclpy.qos import QoSProfile
            from std_msgs.msg import Int32
            from vision_test_msgs.msg import ClickTask
        except ImportError as exc:
            raise RuntimeError("ROS2 vision_test_msgs 未加载，请先 source 相关工作空间") from exc

        self._rclpy = rclpy
        self._ClickTask = ClickTask
        self._initialized_here = not rclpy.ok()
        if self._initialized_here:
            rclpy.init(args=None)
        self._node = rclpy.create_node("rigol_agent_click_executor")
        self._publisher = self._node.create_publisher(ClickTask, click_topic, QoSProfile(depth=10))
        self._status_value = None
        self._status_subscription = self._node.create_subscription(
            Int32,
            status_topic,
            self._status_callback,
            QoSProfile(depth=10),
        )
        self.timeout = float(timeout)
        self.progress = progress
        self.heartbeat_interval = max(1.0, float(heartbeat_interval))

    def _status_callback(self, message) -> None:
        self._status_value = int(message.data)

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
        message.pt.x = round(float(point["x"]))
        message.pt.y = round(float(point["y"]))
        self._status_value = None
        self._publisher.publish(message)

        deadline = time.monotonic() + self.timeout
        started = time.monotonic()
        next_heartbeat = started + self.heartbeat_interval
        while time.monotonic() < deadline:
            self._rclpy.spin_once(self._node, timeout_sec=0.1)
            if self._status_value == 1:
                return
            now = time.monotonic()
            if self.progress is not None and now >= next_heartbeat:
                self.progress(
                    f"机械臂执行等待中，已等待 {now - started:.1f}s/{self.timeout:.1f}s，"
                    "等待 /vision_srv/movement_status=1"
                )
                next_heartbeat = now + self.heartbeat_interval
        raise TimeoutError(f"等待机械臂动作完成超时：{self.timeout:.1f}s")

    def close(self) -> None:
        self._node.destroy_node()
        if self._initialized_here and self._rclpy.ok():
            self._rclpy.shutdown()
