"""Knowledge-driven visual observation for one current image."""
from __future__ import annotations

from pathlib import Path

from knowledge.retrieval.knowledge_retriever import KnowledgeRetriever
from knowledge.visual_knowledge import component_key
from models.observation import MEASUREMENT_TABS, Observation, ObservationComponent, ScreenRecognition
from .channel_state import review_channel
from .measurement_panel import Panel
from .measurement_tabs import review_measurement_tabs
from knowledge.retrieval.observation_targets import ObservationPlan, ObservationTarget


class KnowledgeDrivenObserver:
    """Retrieve the operation context, then ask the locator for each target.

    This class performs observation only.  It does not click, rotate, retry, or
    hand an unverified coordinate to a robot adapter.
    """

    def __init__(self, locator, retriever: KnowledgeRetriever | None = None):
        self.locator = locator
        self.retriever = retriever or KnowledgeRetriever()

    def plan(self, query: str, *, limit: int = 8):
        return self.retriever.observation_plan(query, limit=limit)

    def observe(
        self,
        image: str | Path,
        query: str,
        *,
        state: str = "any",
        limit: int = 8,
        context: str = "",
        targets: list[str] | None = None,
        plan: ObservationPlan | None = None,
    ) -> Observation:
        if plan is None:
            plan = self.plan(query, limit=limit)
        if targets:
            plan = self._plan_from_targets(plan, targets)
        path = Path(image)
        # The locator validates existence and reads the original dimensions;
        # this read keeps the observation object useful with fake locators too.
        image_size = self._image_size(path)
        components: list[ObservationComponent] = []
        reasons: list[str] = []
        screen_result = self._recognize_screen(path, context=context)
        for target in plan.targets:
            target_context = self._context(plan, target, context)
            if screen_result is not None:
                target_context += f"\n当前图片的界面状态识别为：{screen_result.screen_state}。请根据该状态选择目标，不要把面板标题当作主界面入口按钮。"
            result = self.locator.locate(
                path,
                target.target,
                state=state if state != "any" else target.state,
                context=target_context,
            )
            if getattr(result, "image_size", None):
                image_size = tuple(result.image_size)
            for candidate in result.candidates:
                components.append(ObservationComponent(
                    target=candidate.target,
                    bbox=candidate.bbox,
                    observed_state=candidate.observed_state or "unknown",
                    displayed_value=candidate.displayed_value,
                    **{key: getattr(candidate, key, None) for key in ("enabled", "selected", "focused", "expanded", "visible", "unit", "source")},
                    confidence=candidate.confidence,
                    evidence=candidate.evidence,
                    source_record_ids=target.source_record_ids,
                ))
            if not result.found and result.reason:
                reasons.append(f"{target.target}: {result.reason}")
        observation = Observation(
            image=str(image),
            image_size=image_size,
            screen_state=screen_result.screen_state if screen_result else "unknown",
            components=components,
            required_observations=[target.target for target in plan.targets],
            confidence=min((item.confidence for item in components), default=None),
            reason="；".join(reasons) if reasons else None,
            metadata={
                "knowledge_record_ids": [record.id for record in plan.records],
                "screen_evidence": screen_result.model_dump(mode="json") if screen_result else {},
            },
        )
        return review_measurement_tabs(observation)

    @staticmethod
    def _plan_from_targets(plan: ObservationPlan, targets: list[str]) -> ObservationPlan:
        existing = {item.target.casefold(): item for item in plan.targets}
        selected: list[ObservationTarget] = []
        for name in targets:
            key = str(name).casefold()
            if key in {item.target.casefold() for item in selected}:
                continue
            selected.append(existing.get(key) or ObservationTarget(
                target=str(name),
                description="DeepSeek 操作计划中的目标组件。",
                source_record_ids=[record.id for record in plan.records],
            ))
        return ObservationPlan(query=plan.query, records=plan.records, targets=selected)

    def observe_scene(self, image):
        path = Path(image)
        result = self._recognize_screen(path, context=(
            "规划前请在 visible_components 的字符串列表中单独记录当前面板的下拉选择框。"
            "每个选择框分别说明可见标签、框内实际显示的值、是否展开。标签和当前值不能混用。"
            "箭头常驻，只有下方出现多行列表才表示展开，不能据箭头推断。"
            "看不清的值写未知，不得从底部通道、波形颜色或列表候选项推断。"))
        metadata = {"screen_evidence": result.model_dump(mode="json") if result else {}}
        if result and result.screen_state in ("measurement_horizontal", "measurement_vertical", "measurement_panel"):
            panel = Panel.inspect(path)
            if panel and panel.page in ("measurement_horizontal", "measurement_vertical"):
                # A global caption is not a confirmed dropdown reading. Preserve
                # the original in the audit, but don't plan a spurious collapse.
                metadata["raw_screen_caption"] = metadata["screen_evidence"]
                status = {True: "展开", False: "收起", None: "未知"}[panel.expanded]
                metadata["screen_evidence"] = {
                    **metadata["screen_evidence"], "reason": None,
                    "visible_components": [f"信源A选择框，列表{status}，当前值待执行时局部核对"],
                    "evidence": [s for s in result.evidence if not any(
                        word in s for word in ("信源", "下拉", "CH", "Math"))]}
        observation = Observation(image=str(path), image_size=self._image_size(path),
                                  screen_state=result.screen_state if result else "unknown",
                                  components=[], metadata=metadata)
        return review_measurement_tabs(observation)

    def observe_step(self, image, step, *, state="any", attempt=1):
        """Observe actual values, without using expected values as answers."""
        from execution.state_validator import StateValidator
        path = Path(image)
        # A navigation instruction often describes the previous page, even
        # when this is the verification frame. Keep it out of tab recognition.
        context = ("先比较全部三栏下方的横线，仅左栏垂直、中栏水平、右栏其它之一能选中。"
                   "绿色横线位于别栏时本标签 selected=false。文字可见不表示选中。"
                   "忽略网格子项的绿色外框，无法判断填 null。"
                   if step.target in MEASUREMENT_TABS else step.visual_target_description)
        targets = [(step.target, context)]
        seen = {component_key(step.target)}
        dropdowns = set()
        if step.action == "select" or (step.action == "observe" and "expanded" in step.read_fields):
            dropdowns.add(component_key(step.target))
        for expected in (*step.preconditions, *step.expected_changes, *step.skip_if):
            if expected.expanded is not None and expected.displayed_value is not None:
                dropdowns.add(component_key(expected.target))
            if (component_key(expected.target) not in seen and
                    StateValidator.has_component_condition(expected.model_dump(exclude_none=True))):
                targets.append((expected.target, "独立核对该控件当前属性和值。"))
                seen.add(component_key(expected.target))
        screen_result = self._recognize_screen(path)
        components, reasons, diagnostics = [], [], []
        for target, context in targets:
            if component_key(target) in dropdowns:
                context = "读取此选择框实际当前值和展开状态。控件标签不是当前值；禁止用任务要求推测当前值。"
                locate = getattr(self.locator, "locate_selection", self.locator.locate)
            else:
                locate = self.locator.locate
            if step.action == "observe":
                if target == step.target:
                    context += f"\n本次读取字段为 {', '.join(step.read_fields)}，按当前画面独立判断，读不清填 null，不使用期望值补全。"
            result = locate(path, target, state="any", context=context)
            if (step.surface == "screen" and screen_result and screen_result.confidence >= .7
                    and screen_result.screen_state != "unknown"):
                review_channel(self.locator, path, target, result, attempt)
            diagnostics.append({"target": target, **getattr(result, "diagnostics", {})})
            if not result.found:
                reasons.append(f"{target}: {result.reason or '未定位'}")
                continue
            if step.action == "select" and target == step.target and len(result.candidates) == 1:
                control = result.candidates[0]
                expanded = control.expanded if control.expanded is not None else {"on": True, "off": False}.get(control.observed_state)
                if expanded is True and step.selection_value:
                    option = f"{step.target}Option:{step.selection_value}"
                    targets.append((option, f"仅定位 {step.target} 当前展开列表中的选项 {step.selection_value}；排除其它控件。逐字抄录选项值。"))
            for candidate in result.candidates:
                components.append(ObservationComponent(**candidate.model_dump(exclude_none=True),
                                                       source_record_ids=step.knowledge_record_ids))
        return Observation(image=str(image), image_size=self._image_size(path),
                           screen_state=screen_result.screen_state if screen_result else "unknown",
                           components=components, required_observations=[t for t, _ in targets],
                           reason="；".join(reasons) or None,
                           metadata={"screen_evidence": screen_result.model_dump(mode="json") if screen_result else {},
                                     "perception_calls": diagnostics})

    def _recognize_screen(self, path: Path, *, context: str = "") -> ScreenRecognition | None:
        client = getattr(self.locator, "client", None)
        recognize = getattr(client, "recognize_screen", None)
        if recognize is None:
            return None
        try:
            knowledge = getattr(self.locator, "target_knowledge", None)
            configured = knowledge.screen_prompt() if knowledge is not None and hasattr(knowledge, "screen_prompt") else ""
            merged = "\n".join(item for item in (configured, context) if item)
            return recognize(path, context=merged)
        except Exception:
            # A screen-state failure must not discard a valid component bbox.
            return None

    @staticmethod
    def _image_size(path: Path) -> tuple[int, int]:
        try:
            from PIL import Image
            with Image.open(path) as image:
                return image.size
        except (OSError, ValueError):
            # A fake locator can return a fully formed result in tests; a real
            # locator will produce a more specific missing-image error.
            return (1, 1)

    @staticmethod
    def _context(plan, target, extra: str) -> str:
        target_text = target.target.casefold()
        snippets = []
        for record in plan.records:
            record_text = f"{record.id} {record.name} {record.description} {record.data}".casefold()
            if target_text in record_text and record.description:
                snippets.append(record.description)
        context = "相关说明书知识：" + "；".join(snippets[:2]) if snippets else ""
        if target.description:
            context += "\n目标说明：" + target.description
        if extra:
            context += "\n" + extra
        return context

