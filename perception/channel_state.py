"""Same-frame DHO804 channel evidence. Never replace the full-screen click box."""
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from perception.vlm_client import VisionClientError


# Inner digit and scale text only, excluding the focus border and common blue line.
# Coordinates in the 1290 x 810 rectified layout, not motion targets.
_CENTERS = {"CH1": 124, "CH2": 270, "CH3": 416, "CH4": 562}


def _ink(patch):
    """Estimate foreground from the brightest strokes, retaining contrast as a quality gate."""
    peak = patch.max(axis=2)
    low, high = np.percentile(peak, [10, 92])
    rgb = patch[peak >= high].mean(axis=0)
    return {"rgb": [round(float(x), 1) for x in rgb], "contrast": round(float(high - low), 1)}


def _colored(name, rgb):
    # Relative channels tolerate exposure changes. The industrial camera has a
    # blue cast even on grey text, so blue intensity alone is not evidence.
    r, g, b = rgb
    if name == "CH1":
        return g > 1.28 * b and r > .87 * b
    if name == "CH2":
        return g > .83 * b and b > 1.25 * r and g > 1.45 * r
    if name == "CH3":
        return b > 1.12 * g and r > .73 * g
    return b > 215 and b > 1.84 * g and r < .52 * g


def _neutral(rgb):
    r, g, b = rgb
    return .50 * g <= r <= .70 * g and .52 * b <= g <= .78 * b


def _sample(frame, name):
    x = _CENTERS[name]
    digit = _ink(frame[722:764, x - 14:x + 14])
    text = _ink(frame[724:751, x + 28:x + 94])
    patches = (digit, text)
    valid = (digit["contrast"] >= 36 and text["contrast"] >= 18
             and all(max(p["rgb"]) >= 85 for p in patches))
    style = "unknown"
    if valid and all(_colored(name, p["rgb"]) for p in patches):
        style = "colored"
    elif valid and all(_neutral(p["rgb"]) for p in patches):
        style = "neutral"
    return {"digit": digit, "text": text, "readable": valid, "style": style}


def _color_vote(samples, name):
    card = samples[name]
    if card["style"] == "colored":
        return True
    if card["style"] != "neutral":
        return None
    # Absence of a saturated colour is insufficient. Require a distinctly
    # coloured peer and two other readable cards of similar neutral style.
    level = max(card["text"]["rgb"])
    peers = [sample for key, sample in samples.items() if key != name]
    matching = sum(p["style"] == "neutral" and .72 * level <= max(p["text"]["rgb"]) <= 1.38 * level
                   for p in peers)
    if matching >= 2 and any(p["style"] == "colored" for p in peers):
        return False
    return None


def _detail(locator, image, target, attempt, review):
    # Read state only. The full-screen detection remains the only coordinate source.
    x = _CENTERS[target]
    region = (88, 687, 714, 810) if attempt == 2 else (x - 24, 697, x + 121, 810)
    scale = 2 if attempt == 2 else 4
    patch = image.crop(region)
    review["detail_region"] = {"xyxy_1290x810": region, "scale": scale}
    with TemporaryDirectory() as folder:
        path = Path(folder) / "channel.png"
        patch.resize((patch.width * scale, patch.height * scale), Image.Resampling.LANCZOS).save(path)
        try:
            detail = locator.locate(path, target, state="any", context=(
                "这是通道栏局部放大图，裁切后不要按左右顺序推断编号。请认准卡片数字，"
                "分别核对编号和档位文字与选中边框。仅在这张图有明确依据时报告 enabled。"))
        except VisionClientError as exc:
            review["detail_error"] = str(exc)
            return None
    review["detail"] = detail.model_dump(mode="json")
    if not detail.found or len(detail.candidates) != 1:
        return None
    item = detail.candidates[0]
    if (item.target != target or item.visible is not True or item.confidence < .8
            or not item.evidence or not _consistent(item)):
        return None
    if item.enabled is False and item.selected is not False:
        return None
    return item.enabled


def _consistent(item):
    legacy = {"on": True, "off": False}.get(item.observed_state)
    return ((item.enabled is None or legacy is None or item.enabled == legacy)
            and not (item.selected is True and (item.enabled is False or legacy is False)))


def review_channel(locator, path, target, result, attempt):
    """Fuse typed VLM states with corroborated colour evidence on a fresh screen."""
    if target not in _CENTERS or not result.found or len(result.candidates) != 1:
        return
    item = result.candidates[0]
    if item.target != target or item.visible is not True or item.confidence < .8:
        return
    w, h = result.image_size
    if w < 960 or not 1.56 <= w / h <= 1.63:
        return
    box, x = item.bbox, _CENTERS[target]
    left, right = box.x_min * 1290 / w, box.x_max * 1290 / w
    top, bottom = box.y_min * 810 / h, box.y_max * 810 / h
    if not (x - 58 <= left <= x - 8 and x + 94 <= right <= x + 156
            and 670 <= top <= 722 and 765 <= bottom <= 810):
        return
    try:
        with Image.open(path) as source:
            if source.size != (w, h):
                return
            image = source.convert("RGB").resize((1290, 810), Image.Resampling.BILINEAR)
    except OSError:
        return
    frame = np.asarray(image)
    samples = {name: _sample(frame, name) for name in _CENTERS}
    vote = _color_vote(samples, target)
    review = {"original_enabled": item.enabled, "original_state": item.observed_state,
              "original_selected": item.selected, "cards": samples, "color_vote": vote}
    legacy = {"on": True, "off": False}.get(item.observed_state)
    votes = {v for v in (vote, item.enabled, legacy) if v is not None}
    enabled, reason = item.enabled, "保留全图判断"
    conflict = not _consistent(item) or len(votes) > 1 or (vote is False and item.selected is True)
    if conflict:
        enabled, reason = None, "通道颜色或状态证据冲突"
    elif enabled is None:
        reason = "当前帧颜色证据不足"
        if vote is True:
            enabled, reason = True, "编号和档位文字均呈通道专属色"
        elif (vote is False and item.selected is False
              and any(ch.isdigit() for ch in item.displayed_value or "")):
            enabled, reason = False, "编号和档位文字与另外两张灰色卡片一致，同帧有独立彩色参照"
        elif attempt >= 2 and samples[target]["readable"]:
            detail = _detail(locator, image, target, attempt, review)
            if (detail is not None and (not votes or detail in votes)
                    and (detail or item.selected is not True)):
                enabled, reason = detail, "局部放大复核"
    if enabled is not item.enabled or conflict:
        item.enabled = enabled
        item.observed_state = {None: "unknown", True: "on", False: "off"}[enabled]
        item.evidence.append(f"通道复核：{reason}")
    review.update(reason=reason, enabled=enabled, conflict=conflict)
    result.diagnostics["channel_review"] = review
