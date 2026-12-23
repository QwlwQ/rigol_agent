"""Select the Agent's ROS transport before creating its first ROS node."""
from __future__ import annotations

import os
from pathlib import Path


def configure_ros_transport() -> str | None:
    """Use UDP on Fast DDS unless the caller selected a middleware or profile."""
    middleware = os.environ.get("RMW_IMPLEMENTATION", "")
    if middleware not in {"", "rmw_fastrtps_cpp", "rmw_fastrtps_dynamic_cpp"}:
        return None
    for name in ("FASTDDS_DEFAULT_PROFILES_FILE", "FASTRTPS_DEFAULT_PROFILES_FILE"):
        if os.environ.get(name):
            return os.environ[name]
    profile = Path(__file__).resolve().parents[1] / "config" / "ros2_udp.xml"
    if not profile.is_file():
        raise RuntimeError(f"缺少 Agent ROS2 通信配置：{profile}")
    os.environ["FASTRTPS_DEFAULT_PROFILES_FILE"] = str(profile)
    return str(profile)
