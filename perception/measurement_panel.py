"""Same-frame checks for the centered, rectified DHO804 measurement panel.

Layout coordinates delimit inspection regions. Only a verified, remapped
detector box can be used by the dispatcher.
"""
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image

from models.perception import LocateResult
from .coordinates import CoordinateTransform
from .measurement_tabs import _underline


def _source_ink(patch):
    """Independent color check on the small CH text, never on bottom cards."""
    peak = patch.max(axis=2)
    pixels = patch[peak >= max(125, np.percentile(peak, 82))]
    if len(pixels) < 70:
        return None
    r, g, b = pixels.mean(axis=0)
    if g > 1.14 * b and g > 1.23 * r:
        return "CH1"
    if b > 1.48 * g and b > 145:
        if r > .73 * g:
            return "CH3"
        if r < .60 * g:
            return "CH4"
    if b > 160 and .78 * b < g < 1.13 * b and r < .62 * g:
        return "CH2"
    return None


def _row_centers(rgb):
    """Fit the six-column row to this image's icon strokes, allowing one dim tile."""
    strip = rgb[361:400, 320:945]
    g, b = strip[:, :, 1], strip[:, :, 2]
    strokes = (b > 105) & (g > 65) & (g > .42 * b) & (g < 1.05 * b)
    xs = np.flatnonzero(strokes.sum(axis=0) > 5) + 320
    runs = np.split(xs, np.flatnonzero(np.diff(xs) > 6) + 1)
    peaks = [float(run[0] + run[-1]) / 2 for run in runs
             if len(run) and 22 <= run[-1] - run[0] <= 48]
    if len(peaks) not in (5, 6):
        return []
    cols = np.rint((np.asarray(peaks) - 380) / 102).astype(int)
    if min(cols) < 0 or max(cols) > 5 or len(set(cols)) != len(peaks):
        return []
    pitch, origin = np.polyfit(cols, peaks, 1)
    if not 95 < pitch < 109 or np.max(np.abs(origin + cols * pitch - peaks)) > 7:
        return []
    return [round(float(origin + i * pitch)) for i in range(6)]


@dataclass
class Panel:
    page: str | None
    expanded: bool | None
    header_color: str | None
    rows: list
    centers: list
    focus: int | None

    @classmethod
    def inspect(cls, path):
        try:
            with Image.open(path) as frame:
                if frame.width < 960 or not 1.56 <= frame.width / frame.height <= 1.63:
                    return None
                rgb = np.asarray(frame.convert("RGB").resize((1290, 810), Image.Resampling.BILINEAR))
        except OSError:
            return None
        page, _ = _underline(path)
        # This layout applies to the single-source vertical/horizontal panels.
        if page not in ("measurement_vertical", "measurement_horizontal"):
            return cls(page, None, None, [], [], None)
        header = _source_ink(rgb[207:236, 696:752])
        arrow = (rgb[201:241, 798:837].min(axis=2) > 120).sum()
        rows = [_source_ink(rgb[y-12:y+12, 700:745]) for y in (277, 328, 378, 429)]
        expanded = None
        if 50 < arrow < 400:
            if sum(label == f"CH{i}" for i, label in enumerate(rows, 1)) >= 3:
                expanded = True
            # The lower two rows overlap measurement icons even when closed.
            elif (rgb[260:343, 700:745].max(axis=2) > 150).sum() < 40:
                expanded = False
        centers = _row_centers(rgb) if page == "measurement_horizontal" and expanded is False else []
        focus = []
        for i, x in enumerate(centers):
            band = rgb[351:365, x-36:x+36].astype(int)
            r, g, b = band.transpose(2, 0, 1)
            if ((g > r + 36) & (g > b) & (g > 85)).any(axis=0).mean() > .55:
                focus.append(i)
        return cls(page, expanded, header, rows, centers, focus[0] if len(focus) == 1 else None)


def withheld(target, path, reason, diagnostics):
    with Image.open(path) as frame:
        return LocateResult(target=target, found=False, candidates=[], image_size=frame.size,
                            reason=reason, diagnostics=diagnostics)


def locate_region(client, path, target, region, context, diagnostics, *, tile=False):
    """VLM sees the enlarged detail first. Map its box back exactly once."""
    with Image.open(path) as image, TemporaryDirectory() as work:
        w, h = image.size
        left, top, right, bottom = (round(v * scale) for v, scale in
                                    zip(region, (w / 1290, h / 810) * 2))
        size = (right - left, bottom - top)
        detail = Path(work) / "control.png"
        image.crop((left, top, right, bottom)).resize(
            (size[0] * 4, size[1] * 4), Image.Resampling.LANCZOS).save(detail)
        result = client.locate(detail, target, state="any", context=context,
                               **({"measurement_item": True, "overview": path} if tile else {}))
    diagnostics.update(result.diagnostics)
    diagnostics["detail_region"] = {"xyxy": [left, top, right, bottom], "scale": 4,
                                    "source_image": str(path)}
    if not result.found or len(result.candidates) != 1:
        return withheld(target, path, result.reason or "局部图中未能唯一定位", diagnostics)
    item = result.candidates[0]
    if (item.target != target or item.confidence < .8 or item.visible is not True
            or not item.evidence or result.image_size != (size[0] * 4, size[1] * 4)):
        return withheld(target, path, "局部控件的身份、尺寸或可见性不可靠", diagnostics)
    remap = CoordinateTransform(result.image_size, size, offset=(left, top))
    item.bbox = remap.bbox(item.bbox)
    return LocateResult(target=target, found=True, image_size=(w, h), candidates=[item],
                        diagnostics=diagnostics)


def locate_source(client, path, target, panel, context):
    """Read only the header or the expanded list, never a waveform or card."""
    info = {"source_review": vars(panel)}
    if panel.expanded is None:
        return withheld(target, path, "无法核对信源列表展开状态", info)
    _, _, option = target.partition("Option:")
    if option and not panel.expanded:
        return withheld(target, path, "未确认展开的信源列表", info)
    if option:
        region = (687, 247, 997, 456)
        hint = f"这是信源A的展开列表。仅框独立选项 {option}，逐字抄录选项为 displayed_value。"
    else:
        region = (599, 183, 857, 254)
        hint = "仅框信源A标签右侧含当前值和箭头的小框，逐字抄录 displayed_value。此局部图不含列表，不判断展开。"
    result = locate_region(client, path, target, region, context + "\n" + hint, info)
    if not result.found:
        return result
    item = result.candidates[0]
    x, y = CoordinateTransform(result.image_size, (1290, 810)).center(item.bbox)
    value = "".join((item.displayed_value or "").split()).upper()
    if option:
        if option in ("CH1", "CH2", "CH3", "CH4"):
            row = int(option[-1]) - 1
            if not (697 <= x < 839 and abs(y - (277 + 51 * row)) < 21 and panel.rows[row] == option):
                return withheld(target, path, "信源选项的行、颜色或定位框不一致", info)
        if value != option.upper():
            return withheld(target, path, "候选文字与请求选项不一致", info)
    else:
        if not (698 <= x <= 836 and 202 <= y <= 240):
            return withheld(target, path, "信源定位框未落在当前值区域", info)
        if value in ("CH1", "CH2", "CH3", "CH4"):
            if panel.header_color != value:
                return withheld(target, path, "信源文字与框内通道颜色不能相互确认", info)
            item.displayed_value = value
        elif not value.startswith(("MATH", "REF")) or panel.header_color:
            return withheld(target, path, "未可靠读出信源框内的通道", info)
        item.expanded = panel.expanded
        item.observed_state = "on" if panel.expanded else "off"
        item.evidence.append(f"信源框局部复核 {value}，列表展开={panel.expanded}")
    return result


def locate_tile(client, path, target, panel, labels, index):
    """Verify the requested first-row cell against the label in its own crop."""
    info = {"grid_review": {**vars(panel), "labels": labels, "column": index}}
    if not panel.centers or panel.expanded is not False:
        return withheld(target, path, "未确认水平首行网格或信源列表尚未收起", info)
    x = panel.centers[index]
    region = (x - 50, 350, x + 50, 441)
    context = ("第一张图是单个按钮的局部放大图，只框图一的完整按钮（含图标和文字），"
               "用 tile_label 逐字抄录按钮文字。图二是同帧全屏，只用于比较底色、信源和结果栏。"
               "禁止从请求名称反推文字，读不清填 null。")
    result = locate_region(client, path, target, region, context, info, tile=True)
    if not result.found:
        return result
    item = result.candidates[0]
    cx, cy = CoordinateTransform(result.image_size, (1290, 810)).center(item.bbox)
    raw = info.get("model_response", {}).get("candidates", [])
    text = raw[0].get("tile_label") if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], dict) else None
    if ("".join(str(text).split()) != labels[index] or abs(cx - x) > 22 or abs(cy - 396) > 21):
        return withheld(target, path, "按钮局部文字或定位框与网格位置不符", info)
    item.evidence.append(f"水平首行第 {index + 1} 列，局部文字={text}")
    return result
