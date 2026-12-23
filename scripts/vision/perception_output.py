"""Paths, annotation and result persistence shared by perception commands."""
import json
from datetime import datetime
from itertools import count
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


RESULTS_ROOT = Path("data/perception_results")


def create_run_dir(root: Path, command: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    name = datetime.now().strftime("%Y-%m-%d_%H-%M-%S") + "_" + command
    for index in count(1):
        path = root / (name if index == 1 else f"{name}_{index:03d}")
        try:
            path.mkdir()
        except FileExistsError:
            continue
        return path


def single_result_path(output: Path | None, command: str, filename: str) -> Path:
    if output is not None:
        return output
    return create_run_dir(RESULTS_ROOT, command) / filename


def save_annotated_image(image, components, output: Path, *, labels=False):
    with Image.open(image) as source:
        annotated = source.convert("RGB")
    draw = ImageDraw.Draw(annotated)
    if labels:
        try:
            font = ImageFont.truetype("NotoSansCJK-Regular.ttc", 15, index=2)
        except OSError:
            font = ImageFont.truetype("DejaVuSans.ttf", 15)
    for component in components:
        box = component.bbox
        draw.rectangle((box.x_min, box.y_min, box.x_max, box.y_max), outline="red", width=3)
        if labels:
            properties = [f"{key}={getattr(component, key)}" for key in ("enabled", "selected", "expanded", "visible")
                          if getattr(component, key, None) is not None]
            if not properties:
                properties.append(str(component.observed_state))
            value = getattr(component, "displayed_value", None)
            if value:
                properties.append("value=" + " ".join(value.split()))
            label = f"{component.target} {' '.join(properties)} {component.confidence:.2f}"
            _, _, width, height = draw.textbbox((0, 0), label, font=font, anchor="lt")
            top = max(0, box.y_min - height - 2)
            right = min(annotated.width, box.x_min + width + 2)
            draw.rectangle((box.x_min, top, right, box.y_min), fill="red")
            draw.text((box.x_min, top), label, font=font, anchor="lt", fill="white")
    annotated.save(output)


def save_perception_result(image, components, output: Path, payload: dict, *, labels=False) -> dict:
    output.parent.mkdir(parents=True, exist_ok=True)
    annotated_path = output.with_name(output.stem + "_annotated.jpg")
    save_annotated_image(image, components, annotated_path, labels=labels)
    payload["annotated_image"] = str(annotated_path)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload
