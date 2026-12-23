"""Turn manual search results and user wording into visual targets."""
from __future__ import annotations

import re
from typing import Any, Iterable

from pydantic import BaseModel, ConfigDict, Field

from knowledge.schemas import KnowledgeRecord


class ObservationTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: str = Field(min_length=1)
    state: str = "any"
    description: str = ""
    source_record_ids: list[str] = Field(default_factory=list)


class ObservationPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    records: list[KnowledgeRecord] = Field(default_factory=list)
    targets: list[ObservationTarget] = Field(default_factory=list)


_TARGET_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"峰峰值|峰-峰|peak\s*to\s*peak|p-p", "Peak-to-Peak"),
    (r"最大值|maximum|max\b", "Maximum"),
    (r"最小值|minimum|min\b", "Minimum"),
    (r"幅度值|amplitude", "Amplitude"),
    (r"频率|frequency", "Frequency"),
    (r"周期|period", "Period"),
    (r"延迟\s*\(?r\s*[-到]\s*f\)?|delay\s*\(?r[- ]f\)?", "Delay(r-f)"),
    (r"延迟|delay", "Delay"),
)


def _record_targets(record: KnowledgeRecord) -> list[str]:
    """Read explicit observation/component hints when an extractor provides them."""
    values: list[str] = []
    data: dict[str, Any] = record.data or {}
    for key, value in data.items():
        normalized = key.casefold().replace("-", "_")
        if normalized not in {"required_observation", "required_observations", "required_component", "required_components", "observation_targets"}:
            continue
        if isinstance(value, str):
            values.append(value)
        elif isinstance(value, (list, tuple)):
            values.extend(str(item) for item in value if isinstance(item, (str, int, float)))
    return values


def build_observation_plan(query: str, records: Iterable[KnowledgeRecord]) -> ObservationPlan:
    records = list(records)
    record_ids = [record.id for record in records]
    targets: list[ObservationTarget] = []

    def add(target: str, description: str = "") -> None:
        if not target or any(item.target.casefold() == target.casefold() for item in targets):
            return
        targets.append(ObservationTarget(target=target, description=description, source_record_ids=record_ids))

    # Explicit extracted hints have priority over heuristics.
    for record in records:
        for value in _record_targets(record):
            add(value, record.description)

    text = str(query or "")
    channel_range = re.search(
        r"(?:CH\s*)?([1-4])\s*(?:到|至|[-~])\s*(?:CH\s*)?([1-4])",
        text,
        flags=re.I,
    )
    # Chinese characters are word characters too. A word boundary misses 打开CH3的测量.
    channels = re.findall(
        r"(?<![A-Za-z0-9_])CH\s*([1-4])(?![A-Za-z0-9_])|通道\s*([1-4])(?!\d)|第\s*([一二三四1-4])\s*通道",
        text, flags=re.I,
    )
    chinese_channels = {"一": "1", "二": "2", "三": "3", "四": "4"}
    if re.search(r"(?:四个|4个|所有|全部)\s*(?:模拟)?通道|所有模拟通道", text, flags=re.I):
        for number in range(1, 5):
            add(f"CH{number}", "示波器模拟通道控制卡片")
    if channel_range:
        start, end = (int(channel_range.group(1)), int(channel_range.group(2)))
        step = 1 if start <= end else -1
        for number in range(start, end + step, step):
            add(f"CH{number}", "示波器模拟通道控制卡片")
    for match in channels:
        channel = next((item for item in match if item), "")
        channel = chinese_channels.get(channel, channel)
        add(f"CH{channel}", "示波器模拟通道控制卡片")
    physical_vertical_targets = False
    screen_vertical_controls = bool(re.search(r"触摸屏|屏幕|菜单|点击|touch\s*screen|menu", text, flags=re.I))
    if re.search(r"垂直\s*(?:档位|SCALE)|vertical\s*scale|垂直档位", text, flags=re.I):
        add("VerticalScaleControl" if screen_vertical_controls else "VerticalScale", "通道垂直菜单中的档位设置项" if screen_vertical_controls else "前面板标识为 垂直 SCALE 的通道垂直档位旋钮")
        physical_vertical_targets = True
    if re.search(r"垂直\s*(?:偏移|POSITION)|vertical\s*position|垂直档位.{0,8}偏移|垂直.{0,8}偏移", text, flags=re.I):
        add("VerticalPositionControl" if screen_vertical_controls else "VerticalPosition", "通道垂直菜单中的偏移设置项" if screen_vertical_controls else "前面板标识为 垂直 POSITION 的通道垂直偏移旋钮")
        physical_vertical_targets = True
    if re.search(r"测量|measure|measurement", text, flags=re.I):
        add("Measure", "测量面板入口或测量按钮")
    category = None
    if not physical_vertical_targets and re.search(r"垂直|vertical", text, flags=re.I):
        category = "Vertical"
    elif re.search(r"水平|horizontal", text, flags=re.I):
        category = "Horizontal"
    elif re.search(r"其它|其他|other", text, flags=re.I):
        category = "Other"
    # A parameter's category is present in the retrieved manual data even if
    # the user only names the parameter (for example ``峰峰值``).
    if category is None:
        if re.search(r"峰峰值|最大值|最小值|顶端值|底端值|幅度值|平均值|有效值|过冲|预冲|面积", text, re.I):
            category = "Vertical"
        elif re.search(r"频率|周期|上升时间|下降时间|脉宽|占空比|frequency|period", text, re.I):
            category = "Horizontal"
        elif re.search(r"延迟|相位|delay|phase|上升沿到下降沿", text, re.I):
            category = "Other"
    if category is None:
        for record in records:
            blob = f"{record.name} {record.description} {record.data}" 
            if "垂直" in blob and any(re.search(pattern, text, re.I) for pattern, _ in _TARGET_PATTERNS):
                category = "Vertical"
                break
            if "水平" in blob and re.search(r"频率|周期|frequency|period", text, re.I):
                category = "Horizontal"
                break
    if category:
        add(category, "测量面板分类标签")
    if re.search(r"上升沿到下降沿|上升沿.*下降沿", text, re.I):
        add("Delay(r-f)", "其它测量参数项：上升沿到下降沿")
    for pattern, label in _TARGET_PATTERNS:
        if label == "Delay" and any(item.target == "Delay(r-f)" for item in targets):
            continue
        if re.search(pattern, text, flags=re.I):
            add(label, "测量参数项")

    # If the query is a generic operation, keep the retrieved operation's
    # target/name available to the VLM rather than returning no targets.
    if not targets:
        for record in records:
            if record.record_type not in {"manual_text", "manual_table"}:
                add(record.name or record.id, record.description)
    return ObservationPlan(query=text, records=records, targets=targets)

