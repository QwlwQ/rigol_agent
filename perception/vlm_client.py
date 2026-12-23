"""Alibaba Model Studio Qwen3-VL OpenAI-compatible HTTP adapter."""
import base64
import json
import mimetypes
import os
import re
import unicodedata
from pathlib import Path
import httpx
from PIL import Image
from integration.model_env import load_project_env
from models.perception import LocateResult
from models.observation import ScreenRecognition

class VisionClientError(RuntimeError):
    pass


def _content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(parts)
    return ""

def _json_payload(text):
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`").strip()
        if text.lower().startswith("json"):
            text = text[4:].strip()
    # Some vision responses contain an accidental numeric/markdown key inside
    # an otherwise usable JSON object. Remove only that non-schema noise.
    text = text.replace("`", "")
    text = re.sub(r'"[\s"]+(x_min|y_min|x_max|y_max)"', r'"\1"', text)
    text = re.sub(r',?\s*[" ]+\d+[" ]*\s*:\s*0\s*,?', ',', text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        for index, char in enumerate(text):
            if char == "{":
                try:
                    value, _ = decoder.raw_decode(text[index:])
                    return value
                except json.JSONDecodeError:
                    continue
    raise ValueError("响应中没有 JSON 对象")

def _measurement_state(candidate, evidence):
    """Infer membership from the item's fill and a source-matched result, never focus."""
    if candidate.get("visible") is False or not any(isinstance(s, str) and s.strip() for s in evidence):
        return "unknown"

    def source_key(value):
        if not isinstance(value, str):
            return ""
        text = "".join(unicodedata.normalize("NFKC", value).upper().split())
        return text if re.fullmatch(r"(?:CH[1-4]|MATH\d*|REF\d*)", text) else ""

    style = candidate.get("item_style")
    if candidate.get("result_entry") is True:
        panel = source_key(candidate.get("panel_source"))
        result = source_key(candidate.get("result_source"))
        if panel and panel == result:
            return "unknown" if style == "normal" else "on"
        # A same-name result with an unreadable source cannot justify toggling.
        if not panel or not result:
            return "unknown"
    return {"lighter": "on", "normal": "off"}.get(str(style), "unknown")


def _normalize_payload(raw, target, width, height, *, measurement_item=False):
    if not isinstance(raw, dict):
        raise ValueError("定位响应不是 JSON 对象")
    candidates = raw.get("candidates")
    if candidates is None:
        candidates = raw.get("results", [])
    if isinstance(candidates, dict):
        candidates = [candidates]
    if not candidates and isinstance(raw.get("bbox"), list):
        candidates = [{"target": target, "bbox": raw["bbox"], "confidence": raw.get("confidence", 0.0), "evidence": raw.get("evidence", [])}]
    normalized = []
    for candidate in candidates or []:
        if not isinstance(candidate, dict):
            continue
        box = candidate.get("bbox", candidate.get("box"))
        if isinstance(box, list) and len(box) == 4:
            box = {"x_min": box[0], "y_min": box[1], "x_max": box[2], "y_max": box[3]}
        elif isinstance(box, dict):
            aliases = {
                "x_min": ("x_min", "xmin", "x1", "left"),
                "y_min": ("y_min", "ymin", "y1", "top"),
                "x_max": ("x_max", "xmax", "x2", "right"),
                "y_max": ("y_max", "ymax", "y2", "bottom"),
            }
            box = {standard: next((box[key] for key in names if key in box), None) for standard, names in aliases.items()}
        if not isinstance(box, dict):
            continue
        if any(box.get(key) is None for key in ("x_min", "y_min", "x_max", "y_max")):
            continue
        state = candidate.get("observed_state", candidate.get("state"))
        evidence = candidate.get("evidence", [])
        if measurement_item:
            if not isinstance(evidence, list):
                evidence = []
            state = _measurement_state(candidate, evidence)
            candidate = {**candidate, "selected": {"on": True, "off": False}.get(state)}
            evidence = [*evidence, f"底色={candidate.get('item_style')}，绿框焦点={candidate.get('focused')}，"
                        f"同名结果={candidate.get('result_entry')}，面板/结果信源="
                        f"{candidate.get('panel_source')}/{candidate.get('result_source')}，已加入={candidate['selected']}"]
        normalized.append({
            "target": candidate.get("target", target),
            "bbox": box,
            "confidence": candidate.get("confidence", raw.get("confidence", 0.0)),
            "evidence": evidence,
            "displayed_value": candidate.get("displayed_value"),
            "observed_state": state,
            "focused": candidate.get("focused") if measurement_item else None,
            **{key: candidate.get(key) for key in ("enabled", "selected", "expanded", "visible", "unit", "source")},
        })
    found = bool(raw.get("found", bool(normalized)))
    reason = raw.get("reason")
    # A model may say found=true while refusing to provide a trustworthy box.
    # The schema must represent the actionable truth: no bbox means not found
    # for the purpose of a click.
    if found and not normalized:
        found = False
        reason = reason or "模型确认目标存在，但未提供可执行的 bbox"
    return {
        "found": found,
        "target": raw.get("target", target),
        "image_size": [width, height],
        "coordinate_mode": raw.get("coordinate_mode") or raw.get("bbox_coordinate_mode"),
        "candidates": normalized,
        "reason": reason,
    }


class Qwen3VLClient:
    def __init__(self, *, api_key=None, base_url=None, model=None, timeout=60, transport=None):
        load_project_env()
        self.api_key = api_key or os.getenv("QWEN_VL_API_KEY")
        self.base_url = (base_url or os.getenv("QWEN_VL_BASE_URL", "")).rstrip("/") + "/"
        self.model = model or os.getenv("QWEN_VL_MODEL")
        if not self.api_key or not self.base_url.strip("/") or not self.model:
            raise VisionClientError("请配置 QWEN_VL_API_KEY、QWEN_VL_BASE_URL 和 QWEN_VL_MODEL")
        self.http = httpx.Client(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=timeout,
            transport=transport,
            trust_env=False,
        )

    @staticmethod
    def data_url(path: Path) -> str:
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{encoded}"

    def locate(
        self,
        image_path: str | Path,
        target: str,
        *,
        state: str = "any",
        context: str = "",
        measurement_item: bool = False,
        overview: str | Path | None = None,
        _retry: bool = True,
    ) -> LocateResult:
        path = Path(image_path)
        if not path.is_file():
            raise VisionClientError(f"图片不存在：{path}")
        with Image.open(path) as image:
            actual_width, actual_height = image.size
        state_rule = "根据本帧实际证据独立报告状态，期望结果不是观察结果。状态看不清仍可返回可靠定位框。"
        extras = ""
        if measurement_item:
            extras = ('"item_style": "lighter/normal/unknown", "focused": null, "result_entry": null, '
                      '"panel_source": null, "result_source": null, ')
            if overview:
                extras += '"tile_label": null, '
        instruction = f'''你是示波器图像定位器。请在这张 Rigol DHO804 屏幕 ROI 中定位逻辑目标“{target}”，期望状态为“{state}”。{state_rule}{context}
displayed_value 只抄录目标的实际当前值，不要把控件名称或标签填作值。分别报告 enabled（启用）、selected（选中）、expanded（列表展开）、visible（可见），值为 true/false/null；不适用或无法判断填 null。unit 和 source 只从目标读数及其标识抄录，不得由任务或底部通道高亮推断。旧 observed_state 只作兼容。可见不代表启用或选中；不确定不等于关闭。
输入图片的实际像素尺寸是 [{actual_width}, {actual_height}]。
target 是请求标识，不要求屏幕逐字显示。确认目标后在每个 target 字段原样回传请求标识，可见文字写入证据，不能把相似控件当成目标。
只返回 JSON，不要 Markdown。格式：
{{"found": true/false, "target": "{target}", "image_size": [{actual_width}, {actual_height}], "coordinate_mode": "pixel 或 normalized_1000", "candidates": [{{"target": "{target}", "bbox": {{"x_min": 0, "y_min": 0, "x_max": 0, "y_max": 0}}, "confidence": 0.0, "observed_state": "on/off/unknown", "displayed_value": null, "enabled": null, "selected": null, "expanded": null, "visible": true, "unit": null, "source": null, {extras}"evidence": []}}], "reason": null}}
坐标统一使用 0 到 1000 的 normalized_1000 格式 [左,上,右,下]，coordinate_mode 必须填写 normalized_1000。客户端会将坐标换算回输入图片的 [{actual_width}, {actual_height}] 原始像素。找不到或无法确认时返回 found=false、空 candidates，并说明 reason。不要编造坐标。'''
        if measurement_item:
            instruction += """
仅框测量面板网格中的目标，不能框右侧结果栏。网格中看不到该按钮时 found=false。
多项测量可同时开启。关闭面板、切换分类、绿框移到另一项都不会清除已添加项目。每个候选另填以下字段并在 evidence 描述可见依据：
focused：本项是否有一圈绿色焦点框，true/false/null。绿框只表示焦点，与是否已加入测量分开。
item_style：比较同一网格各项的整块背景填色。明确较浅的开启底色填 lighter，明确为普通未开启底色填 normal。
仅亮字、绿色边线、图标轮廓、反光、颜色差异不清或缺少可靠对照均填 unknown，不能因无绿框就填 normal。
result_entry：右侧结果栏可读到同一测量项目时填 true，明确未见填 false，读不清填 null。没有结果条目不能证明未开启。
panel_source 和 result_source：分别抄录面板当前信源及右侧该结果的信源。读不清填 null，严禁从请求或通道卡片推断。
selected 由程序结合上述依据判断，返回 null。observed_state 填 unknown。"""
        images = [{"type": "image_url", "image_url": {"url": self.data_url(path)}}]
        if overview:
            images.append({"type": "image_url", "image_url": {"url": self.data_url(Path(overview))}})
            instruction += """
图一是从图二截出的单个测量项。每个候选必须额外输出 tile_label，逐字抄录图一标签。
只在图一定位，image_size 和 normalized_1000 只相对于图一，图二不返回坐标。
当右侧同名结果、信源不确定时，不能用其他测量的高亮或数值代替。"""
        payload = {"model": self.model, "messages": [{"role": "user", "content": [
            *images, {"type": "text", "text": instruction},
        ]}], "response_format": {"type": "json_object"}}
        try:
            response = self.http.post("chat/completions", json=payload)
            response.raise_for_status()
            body = response.json()
            content = _content_text(body["choices"][0]["message"].get("content"))
            raw = _json_payload(content)
            reported_size = raw.get("image_size") or [actual_width, actual_height]
            raw = _normalize_payload(raw, target, actual_width, actual_height, measurement_item=measurement_item)
            reported_width, reported_height = int(reported_size[0]), int(reported_size[1])
            if reported_width > 0 and reported_height > 0:
                scale_x = actual_width / reported_width
                scale_y = actual_height / reported_height
                # Qwen3-VL on the current provider consistently uses the
                # common 0..1000 coordinate convention, even when the
                # response echoes the original image size or labels the
                # mode as pixel. Keep pixel and auto as explicit opt-in
                # modes for providers with a different contract.
                configured_mode = os.getenv("QWEN_VL_COORDINATE_MODE", "normalized_1000").casefold()
                response_mode = str(raw.get("coordinate_mode") or "").casefold()
                coordinate_mode = configured_mode if configured_mode != "auto" else (response_mode or configured_mode)
                boxes = [c["bbox"] for c in raw.get("candidates", [])]
                values = [float(box[key]) for box in boxes for key in ("x_min", "y_min", "x_max", "y_max")]
                # Qwen vision responses sometimes use the common 0-1000
                # normalized coordinate convention despite a pixel prompt.
                exceeds_reported = any(
                    box.get("x_max", 0) > reported_width or box.get("y_max", 0) > reported_height
                    for box in boxes
                )
                if values and max(values) <= 1 and reported_width > 1 and reported_height > 1:
                    # Some gateways return 0..1 normalized boxes while still
                    # echoing the pixel image size.
                    scale_x, scale_y = actual_width, actual_height
                elif coordinate_mode in {"pixel", "pixels"}:
                    # Explicit override for a provider that obeys the pixel
                    # coordinate instruction.
                    scale_x, scale_y = actual_width / reported_width, actual_height / reported_height
                elif coordinate_mode in {"normalized", "normalized_1000", "1000"} or (
                    coordinate_mode == "auto" and values and max(values) <= 1000 and exceeds_reported
                ):
                    # Qwen-compatible gateways commonly return 0..1000 boxes
                    # even when they echo the original pixel image_size.
                    scale_x, scale_y = actual_width / 1000, actual_height / 1000
                for candidate in raw.get("candidates", []):
                    box = candidate.get("bbox", {})
                    for key in ("x_min", "x_max"):
                        if key in box:
                            box[key] = float(box[key]) * scale_x
                    for key in ("y_min", "y_max"):
                        if key in box:
                            box[key] = float(box[key]) * scale_y
            raw.pop("coordinate_mode", None)
            raw["image_size"] = [actual_width, actual_height]
            raw["diagnostics"] = {"model_response": _json_payload(content), "prompt": instruction}
            return LocateResult.model_validate(raw)
        except httpx.HTTPError as exc:
            raise VisionClientError(f"Qwen3-VL 请求失败：{exc}") from None
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            if _retry:
                retry_context = context + (
                    "\n严格重试要求：只输出一个完整、合法、单行 JSON 对象，不要输出分析、"
                    "注释、比较符号或 Markdown。必须填写 coordinate_mode，值只能是 pixel 或 normalized_1000。"
                )
                return self.locate(
                    image_path,
                    target,
                    state=state,
                    context=retry_context,
                    measurement_item=measurement_item,
                    overview=overview,
                    _retry=False,
                )
            detail = str(exc)
            diagnostic = ""
            if "bbox" in detail and isinstance(locals().get("raw"), dict):
                diagnostic = "；归一化后的候选框=" + json.dumps(raw.get("candidates", []), ensure_ascii=False)
            elif "没有 JSON" in detail and isinstance(locals().get("content"), str):
                diagnostic = "；模型文本摘要=" + content[:500].replace("\n", " ")
            elif isinstance(locals().get("raw"), dict):
                diagnostic = "；模型 JSON 摘要=" + json.dumps(raw, ensure_ascii=False)[:1200]
            raise VisionClientError(f"Qwen3-VL 返回结果无法解析：{detail}{diagnostic}") from None

    def recognize_screen(self, image_path: str | Path, *, context: str = "") -> ScreenRecognition:
        """Classify the current UI without requiring a target component."""
        path = Path(image_path)
        if not path.is_file():
            raise VisionClientError(f"图片不存在：{path}")
        with Image.open(path) as image:
            width, height = image.size
        instruction = f'''你是 Rigol DHO804 示波器界面状态识别器。请判断输入图片当前最符合的界面状态。
可选状态只能是：main_screen、channel_vertical_menu、measurement_panel、measurement_vertical、measurement_horizontal、measurement_other、unknown。
判断测量面板已展开需要看到面板内的分类标签或测量项目网格。仅看到工具栏的“测量”入口、底部通道卡片或波形刻度不足以判断面板已打开。
若测量面板打开，只将面板网格内可读的项目逐项抄入 measurement_items，读不清则留空列表。排除右侧结果栏，切换分类后结果仍可保留。观察顶部三个分类标签下方的绿色横线在左、中、右哪一栏，再与网格内容交叉核对。网格子项绿框、普通文字亮度、波形区刻度、底部通道不能区分测量页。证据冲突或无法确定分类时返回 measurement_panel。无法确定面板是否打开时返回 unknown。不要推测底部通道状态。{context}
只返回 JSON，不要 Markdown：
{{"measurement_items":[],"screen_state":"unknown","confidence":0.0,"evidence":[],"visible_components":[],"reason":null}}
图片原始尺寸为 [{width}, {height}]。'''
        payload = {"model": self.model, "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": self.data_url(path)}},
            {"type": "text", "text": instruction},
        ]}], "response_format": {"type": "json_object"}}
        try:
            response = self.http.post("chat/completions", json=payload)
            response.raise_for_status()
            body = response.json()
            content = _content_text(body["choices"][0]["message"].get("content"))
            raw = _json_payload(content)
            if not isinstance(raw, dict):
                raise ValueError("界面状态响应不是 JSON 对象")
            return ScreenRecognition.model_validate(raw)
        except httpx.HTTPError as exc:
            raise VisionClientError(f"Qwen3-VL 界面识别请求失败：{exc}") from None
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise VisionClientError(f"Qwen3-VL 界面识别结果无法解析：{exc}") from None

    def close(self):
        self.http.close()
