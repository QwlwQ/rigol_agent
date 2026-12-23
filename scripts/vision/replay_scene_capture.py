#!/usr/bin/env python3
"""Package recorded scene samples and their recorded transforms for RViz playback."""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import rosbag2_py
import yaml
from geometry_msgs.msg import PoseStamped
from rclpy.serialization import serialize_message
from scipy.spatial.transform import Rotation
from sensor_msgs.msg import Image, PointCloud2, PointField


def header(message, seconds):
    nanoseconds = round(seconds * 1e9)
    message.header.stamp.sec, message.header.stamp.nanosec = divmod(nanoseconds, 10**9)
    message.header.frame_id = "base_link"
    return nanoseconds


def cloud_message(points, seconds):
    message = PointCloud2(height=1, width=len(points), is_dense=True, point_step=16)
    message.fields = [PointField(name=name, offset=i * 4, datatype=PointField.FLOAT32, count=1)
                      for i, name in enumerate(("x", "y", "z", "rgb"))]
    message.row_step = len(points) * 16
    message.data = np.asarray(points, dtype="<f4").tobytes()
    header(message, seconds)
    return message


def base_points(directory, sample):
    points = np.load(directory / (sample["stem"] + ".npy")).copy()
    if points.ndim != 2 or points.shape[1] != 4:
        raise ValueError("Expected recorded x,y,z,rgb float32 rows")
    points[:, :3] = Rotation.from_quat(sample["q"]).apply(points[:, :3]) + sample["t"]
    return points


def rviz_config():
    def topic(value):
        return {"Value": value, "Reliability Policy": "Reliable",
                "Durability Policy": "Volatile", "Depth": 1}

    def cloud(name, source, alpha):
        return {"Class": "rviz_default_plugins/PointCloud2", "Name": name,
                "Enabled": True, "Value": True, "Topic": topic(source),
                "Position Transformer": "XYZ", "Color Transformer": "RGB8",
                "Style": "Flat Squares", "Size (m)": 0.0015, "Decay Time": 0,
                "Alpha": alpha}

    return {
        "Panels": [{"Class": "rviz_common/Displays", "Name": "Displays"}],
        "Visualization Manager": {
            "Global Options": {"Fixed Frame": "base_link"},
            "Displays": [
                {"Class": "rviz_default_plugins/Grid", "Name": "Grid", "Value": True},
                cloud("Recorded moving scene", "/scene_replay/points", 1.0),
                cloud("Initial scene in grey", "/scene_replay/reference", 0.35),
                {"Class": "rviz_default_plugins/Image", "Name": "Recorded D435i RGB",
                 "Enabled": True, "Value": True, "Topic": topic("/scene_replay/rgb")},
                {"Class": "rviz_default_plugins/Pose", "Name": "Recorded camera pose",
                 "Enabled": True, "Value": True, "Shape": "Axes", "Axes Length": 0.04,
                 "Axes Radius": 0.002, "Topic": topic("/scene_replay/camera_pose")},
            ],
            "Tools": [{"Class": "rviz_default_plugins/Interact"},
                      {"Class": "rviz_default_plugins/MoveCamera"}],
            "Views": {"Current": {"Class": "rviz_default_plugins/Orbit", "Distance": 0.85,
                                  "Focal Point": {"X": 0.35, "Y": 0.02, "Z": 0.30},
                                  "Pitch": 0.4, "Yaw": -0.8, "Target Frame": "base_link"}},
        },
        "Window Geometry": {"Width": 1200, "Height": 900},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Capture directory containing clouds/index.json")
    args = parser.parse_args()
    directory = args.directory.resolve()
    samples_dir = directory / "clouds"
    samples = json.loads((samples_dir / "index.json").read_text())
    if not samples:
        parser.error("No recorded frames")
    destination = directory / "visual_replay"
    if destination.exists():
        parser.error(f"Replay already exists at {destination}")

    writer = rosbag2_py.SequentialWriter()
    writer.open(rosbag2_py.StorageOptions(uri=str(destination), storage_id="sqlite3"),
                rosbag2_py.ConverterOptions("", ""))
    types = {"points": "sensor_msgs/msg/PointCloud2", "reference": "sensor_msgs/msg/PointCloud2",
             "rgb": "sensor_msgs/msg/Image", "camera_pose": "geometry_msgs/msg/PoseStamped"}
    for name, type_name in types.items():
        writer.create_topic(rosbag2_py.TopicMetadata(name="/scene_replay/" + name,
                                                   type=type_name, serialization_format="cdr"))

    reference = base_points(samples_dir, samples[0])
    reference[:, 3].view("<u4")[:] = 0xA0A0A0
    events = []
    seen_images = set()
    for sample in samples:
        seconds = sample["stamp"]
        points = base_points(samples_dir, sample)
        events.append((round(seconds * 1e9), "points", cloud_message(points, seconds)))
        events.append((round(seconds * 1e9), "reference", cloud_message(reference, seconds)))
        pose = PoseStamped()
        stamp = header(pose, seconds)
        pose.pose.position.x, pose.pose.position.y, pose.pose.position.z = sample["t"]
        q = sample["q"]
        pose.pose.orientation.x, pose.pose.orientation.y = q[:2]
        pose.pose.orientation.z, pose.pose.orientation.w = q[2:]
        events.append((stamp, "camera_pose", pose))
        image_path = samples_dir / (sample["stem"] + ".jpg")
        image_time = seconds + sample.get("rgb_time_minus_cloud_s", 0.0)
        image_stamp = round(image_time * 1e9)
        if image_path.exists() and image_stamp not in seen_images:
            bgr = cv2.imread(str(image_path))
            message = Image(height=bgr.shape[0], width=bgr.shape[1], encoding="bgr8",
                            step=bgr.shape[1] * 3, data=bgr.tobytes())
            header(message, image_time)
            message.header.frame_id = "recorded_d435i_rgb_optical"
            events.append((image_stamp, "rgb", message))
            seen_images.add(image_stamp)
    for stamp, name, message in sorted(events, key=lambda event: event[0]):
        writer.write("/scene_replay/" + name, serialize_message(message), stamp)
    del writer
    (directory / "scene_replay.rviz").write_text(yaml.safe_dump(rviz_config(), sort_keys=False))
    skew = [abs(sample.get("rgb_time_minus_cloud_s", 0.0)) for sample in samples]
    (directory / "replay_manifest.json").write_text(json.dumps({
        "source": str(samples_dir), "frames": len(samples), "images": len(seen_images),
        "duration_s": samples[-1]["stamp"] - samples[0]["stamp"],
        "point_frame": "base_link", "transform_source": "per-sample recorded TF in index.json",
        "image_source": "JPEG RGB previews, original receive timestamps preserved",
        "max_rgb_cloud_skew_s": max(skew),
        "rgb_previews_over_100ms_skew": sum(value > 0.1 for value in skew),
    }, indent=2))
    print(destination)


if __name__ == "__main__":
    main()
