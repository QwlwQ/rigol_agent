from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from models.perception import LocateResult
from .measurement_panel import Panel, locate_source, locate_tile, withheld
from .target_knowledge import TargetKnowledge
from .vlm_client import Qwen3VLClient

class ComponentLocator:
    def __init__(self, client: Qwen3VLClient, target_knowledge: TargetKnowledge | None = None):
        self.client = client
        self.target_knowledge = target_knowledge or TargetKnowledge()

    def locate_selection(self, image_path, target, state="any", context=""):
        """Read a dropdown's value independently from its label, with local review."""
        result = self.locate(image_path, target, state=state, context=context)
        if not result.found or len(result.candidates) != 1:
            return result
        item = result.candidates[0]
        def is_label(value):
            return bool(value) and self.target_knowledge.resolve(value).casefold() == self.target_knowledge.resolve(target).casefold()
        value_is_label = is_label(item.displayed_value)
        if item.displayed_value and not value_is_label:
            return result
        with Image.open(image_path) as source, TemporaryDirectory() as directory:
            box = item.bbox
            pad = max(16, int(box.y_max - box.y_min))
            left, top = max(0, int(box.x_min) - pad), max(0, int(box.y_min) - pad)
            right, bottom = min(source.width, int(box.x_max) + pad), min(source.height, int(box.y_max) + pad)
            crop = source.crop((left, top, right, bottom))
            detail_path = Path(directory) / "selection_detail.png"
            crop.resize((crop.width * 3, crop.height * 3), Image.Resampling.LANCZOS).save(detail_path)
            detail = self.client.locate(detail_path, target, state="any", context=context +
                "\n这是选择框局部放大。区分左侧控件名称、实际选项值、下拉箭头；标签不能填入 displayed_value。没有读清当前选项填 null，仍报告 expanded。")
        result.diagnostics["detail"] = detail.diagnostics
        result.diagnostics["detail_region"] = {"xyxy": [left, top, right, bottom], "scale": 3,
                                               "source_image": str(image_path)}
        if (detail.found and len(detail.candidates) == 1 and
                self.target_knowledge.resolve(detail.candidates[0].target) == self.target_knowledge.resolve(target)):
            read = detail.candidates[0]
            item.displayed_value = read.displayed_value
            if is_label(item.displayed_value):
                item.displayed_value = None
            item.expanded = read.expanded
            item.confidence = min(item.confidence, read.confidence)
            item.evidence.extend(read.evidence)
        else:
            item.displayed_value = None
        return result

    def locate(self, image_path: str | Path, target: str, state: str = "any", context: str = "") -> LocateResult:
        target = self.target_knowledge.resolve(target)
        measurement_item = self.target_knowledge.is_measurement_item(target)
        source = target.partition("Option:")[0] == "MeasurementSource"
        if source or measurement_item:
            panel = Panel.inspect(image_path)
            if panel:
                if source and panel.page != "measurement_other":
                    return locate_source(self.client, image_path, target, panel, context)
                if measurement_item:
                    labels = self.target_knowledge.screen_states["measurement_horizontal"].get("first_row", [])
                    row = [self.target_knowledge.resolve(label) for label in labels]
                    if target in row:
                        return locate_tile(self.client, image_path, target, panel, labels, row.index(target))
                    if panel.page != "measurement_other" and panel.expanded is not False:
                        return withheld(target, image_path, "无法确认测量网格未被信源列表遮挡",
                                        {"source_review": vars(panel)})
        if measurement_item:
            # Inspect the actual selection even when the planner wants a particular outcome.
            state = "any"
        visual_description = self.target_knowledge.describe(target, state=state)
        merged_context = f"逻辑目标：{target}\n期望状态：{state}\n逻辑目标的设备视觉描述：{visual_description}"
        if context:
            merged_context += "\n补充上下文：" + context
        # Visual hints describe appearance; they do not impose a fixed image region.
        options = {"measurement_item": True} if measurement_item else {}
        result = self.client.locate(image_path, target, state=state, context=merged_context, **options)
        for candidate in result.candidates:
            if self.target_knowledge.resolve(candidate.target) == target:
                candidate.target = target
        return result
