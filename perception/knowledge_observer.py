"""Knowledge-driven visual observation for one current image."""
from __future__ import annotations

from pathlib import Path

from knowledge.retrieval.knowledge_retriever import KnowledgeRetriever
from models.observation import Observation, ObservationComponent, ScreenRecognition
from knowledge.retrieval.observation_targets import ObservationPlan, ObservationTarget


class KnowledgeDrivenObserver:
    """Retrieve the operation context, then ask the locator for each target.

    This class performs observation only.  It does not click, rotate, retry, or
    hand an unverified coordinate to a robot adapter.
    """

    def __init__(self, locator, retriever: KnowledgeRetriever | None = None):
        self.locator = locator
        self.retriever = retriever or KnowledgeRetriever()

    def plan(self, query: str, *, limit: int = 5):
        return self.retriever.observation_plan(query, limit=limit)

    def observe(
        self,
        image: str | Path,
        query: str,
        *,
        state: str = "any",
        limit: int = 5,
        context: str = "",
        targets: list[str] | None = None,
    ) -> Observation:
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
                    confidence=candidate.confidence,
                    evidence=candidate.evidence,
                    source_record_ids=target.source_record_ids,
                ))
            if not result.found and result.reason:
                reasons.append(f"{target.target}: {result.reason}")
        return Observation(
            image=str(image),
            image_size=image_size,
            screen_state=screen_result.screen_state if screen_result else self._screen_state(plan),
            components=components,
            required_observations=[target.target for target in plan.targets],
            confidence=min((item.confidence for item in components), default=None),
            reason="；".join(reasons) if reasons else None,
            metadata={
                "knowledge_record_ids": [record.id for record in plan.records],
                "screen_evidence": screen_result.model_dump(mode="json") if screen_result else {},
            },
        )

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

    def observe_step(self, image: str | Path, step, *, state: str = "any") -> Observation:
        """Observe exactly one planned step target on the latest image."""
        path = Path(image)
        targets = [(step.target, state, getattr(step, "visual_target_description", getattr(step, "instruction", "")))]
        seen = {step.target.casefold()}
        for expected in getattr(step, "preconditions", []):
            if expected.target.casefold() == "screen" or expected.target.casefold() in seen:
                continue
            targets.append((
                expected.target,
                expected.observed_state or "any",
                f"验证前置状态：{expected.target} 应为 {expected.observed_state or 'any'}",
            ))
            seen.add(expected.target.casefold())

        image_size = self._image_size(path)
        screen_result = self._recognize_screen(path, context=getattr(step, "instruction", ""))
        components: list[ObservationComponent] = []
        reasons: list[str] = []
        for target, target_state, target_context in targets:
            # Preconditions describe how the observer should interpret the
            # image, but they must not hide an already-satisfied current step.
            if target.casefold() == step.target.casefold():
                expected_state = next(
                    (
                        expectation.observed_state
                        for expectation in getattr(step, "preconditions", [])
                        if expectation.target.casefold() == target.casefold()
                        and expectation.observed_state
                    ),
                    None,
                )
                if expected_state:
                    target_context += (
                        f"\n当前步骤的执行前置状态要求为 {expected_state}，"
                        "但必须根据当前图片报告实际状态。比较所有通道卡片后，"
                        "不要把无法选中或没有波形直接当成 unknown。"
                    )
            result = self.locator.locate(path, target, state=target_state, context=target_context)
            image_size = tuple(result.image_size)
            components.extend(ObservationComponent(
                target=candidate.target,
                bbox=candidate.bbox,
                observed_state=candidate.observed_state or "unknown",
                confidence=candidate.confidence,
                evidence=candidate.evidence,
            ) for candidate in result.candidates)
            if not result.found and result.reason:
                reasons.append(f"{target}: {result.reason}")
        return Observation(
            image=str(image), image_size=image_size,
            screen_state=screen_result.screen_state if screen_result else self._screen_state_for_target(step.target), components=components,
            required_observations=[target for target, _, _ in targets],
            confidence=min((item.confidence for item in components), default=None),
            reason="；".join(reasons) if reasons else None,
            metadata={"screen_evidence": screen_result.model_dump(mode="json") if screen_result else {}},
        )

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
    def _screen_state_for_target(target: str) -> str:
        return {
            "Measure": "measurement_panel",
            "Vertical": "measurement_vertical",
            "Horizontal": "measurement_horizontal",
            "Other": "measurement_other",
        }.get(str(target), "unknown")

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
    def _screen_state(plan, ) -> str:
        targets = {target.target.casefold() for target in plan.targets}
        if "vertical" in targets:
            return "measurement_vertical"
        if "horizontal" in targets:
            return "measurement_horizontal"
        if "other" in targets:
            return "measurement_other"
        if "measure" in targets:
            return "measurement_panel"
        return "unknown"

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

