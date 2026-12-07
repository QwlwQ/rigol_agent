"""Knowledge → plan → perception → action → verification closed loop."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import threading
import time
from typing import Callable

from execution.action_dispatcher import TouchPenActionDispatcher
from execution.state_validator import StateValidator
from models.operation import OperationPlan, OperationStep


@dataclass
class Phase3RunResult:
    status: str
    plan: OperationPlan
    completed_steps: int = 0
    message: str = ""
    observations: list[object] = field(default_factory=list)
    replans: int = 0
    observation_events: list[dict] = field(default_factory=list)
    execution_error: bool = False


class Phase3Loop:
    """Execute one step at a time and replan when feedback contradicts the plan."""

    _MAX_STEP_ATTEMPTS = 3

    def __init__(
        self,
        planner,
        observer,
        *,
        dispatcher=None,
        validator=None,
        max_replans: int = 2,
        min_action_confidence: float = 0.7,
    ):
        self.planner = planner
        self.observer = observer
        self.dispatcher = dispatcher or TouchPenActionDispatcher()
        self.validator = validator or StateValidator()
        self.max_replans = max(0, max_replans)
        self.min_action_confidence = min_action_confidence

    def plan(self, goal: str, *, context=None) -> OperationPlan:
        try:
            return self.planner.plan(goal, context=context, use_llm=True)
        except TypeError:
            return self.planner.plan(goal)

    def run(
        self,
        goal: str,
        *,
        image_provider: Callable[[], str | Path],
        click_executor: Callable[[dict], object],
        target_size: tuple[int, int],
        initial_plan: OperationPlan | None = None,
        progress: Callable[[str], None] | None = None,
        on_observation: Callable[[object, OperationPlan, int, int, int, str], None] | None = None,
    ) -> Phase3RunResult:
        plan = initial_plan or self.plan(goal)
        observations: list[object] = []
        observation_events: list[dict] = []
        verified_states: dict[str, str] = {}

        for replan_index in range(self.max_replans + 1):
            self._report(
                progress,
                f"闭环轮次 {replan_index + 1}/{self.max_replans + 1}，执行 {len(plan.steps)} 个计划步骤",
            )
            result = self._execute_plan(
                plan,
                image_provider=image_provider,
                click_executor=click_executor,
                target_size=target_size,
                observations=observations,
                verified_states=verified_states,
                progress=progress,
                observation_events=observation_events,
                replan_index=replan_index,
                on_observation=on_observation,
            )
            result.replans = replan_index
            result.observation_events = observation_events
            if result.status in {"success", "manual_required"} or result.execution_error:
                return result
            if replan_index >= self.max_replans:
                return result

            feedback = self._feedback(plan, result)
            try:
                self._report(progress, "当前步骤未完成，正在把最新感知反馈交给 DeepSeek 重规划")
                plan = self.plan(goal, context=feedback)
                self._report(progress, f"重规划完成，新的计划包含 {len(plan.steps)} 个步骤")
            except Exception as exc:
                result.message += f"；重规划失败：{exc}"
                return result
            if plan.requires_manual_completion or plan.clarification_required:
                return Phase3RunResult(
                    "manual_required",
                    plan,
                    result.completed_steps,
                    plan.clarification_question or (plan.notes[0] if plan.notes else "需要人工确认"),
                    observations,
                    replan_index + 1,
                )

        return Phase3RunResult("failed", plan, message="闭环执行失败", observations=observations)

    def _execute_plan(
        self,
        plan: OperationPlan,
        *,
        image_provider,
        click_executor,
        target_size,
        observations,
        verified_states,
        progress,
        observation_events,
        replan_index,
        on_observation,
    ) -> Phase3RunResult:
        completed = 0
        for step_index, step in enumerate(plan.steps, start=1):
            if step.action == "manual":
                return Phase3RunResult("manual_required", plan, completed, step.instruction, observations)
            if step.action != "click":
                self._report(
                    progress,
                    f"步骤 {step_index}/{len(plan.steps)} {step.target} 的动作类型为 {step.action}，当前执行器只支持 click",
                )
                return Phase3RunResult("failed", plan, completed, f"暂不支持动作：{step.action}", observations)
            if not step.expected_changes:
                return Phase3RunResult(
                    "failed",
                    plan,
                    completed,
                    f"计划步骤 {step.target} 没有可验证的 expected_changes，拒绝执行未闭环动作",
                    observations,
                )

            if self._expected_states_known(step, verified_states):
                self._report(
                    progress,
                    f"步骤 {step_index}/{len(plan.steps)} {step.target} 已在前一轮验证通过，跳过重复感知和点击",
                )
                self._remember_expected_states(step, verified_states)
                completed += 1
                continue

            step_completed = False
            last_failure = f"操作后状态未达到预期：{step.target}"
            for attempt in range(1, self._MAX_STEP_ATTEMPTS + 1):
                self._report(
                    progress,
                    f"步骤 {step_index}/{len(plan.steps)} {step.target}，第 {attempt}/{self._MAX_STEP_ATTEMPTS} 次，获取执行前画面并识别",
                )
                before_image = image_provider()
                before = self._observe_step(
                    before_image,
                    step,
                    progress=progress,
                    phase="执行前",
                )
                observations.append(before)
                observation_events.append({
                    "observation": before,
                    "plan": plan,
                    "step_index": step_index,
                    "attempt": attempt,
                    "replan_index": replan_index,
                    "phase": "before",
                })
                self._notify_observation(
                    on_observation, before, plan, step_index, attempt, replan_index, "before"
                )
                self._report_observation(progress, "执行前识别", before)
                self._remember_observed_states(before, verified_states)

                # A replan can contain steps that the previous round already
                # completed. Verify the current state before looking for a bbox.
                if step.expected_changes and self._expected_present(step, before):
                    self._report(progress, f"步骤 {step_index} 已满足预期状态，跳过点击")
                    self._remember_expected_states(step, verified_states)
                    completed += 1
                    step_completed = True
                    break

                component = next(
                    (item for item in before.components if item.target.casefold() == step.target.casefold()),
                    None,
                )
                if component is None:
                    last_failure = f"未定位到组件：{step.target}"
                    break
                if component.confidence < self.min_action_confidence:
                    last_failure = f"组件 {step.target} 的定位置信度过低：{component.confidence:.2f}，拒绝执行点击"
                    break
                if not self._preconditions_met(step, before, verified_states):
                    if step.condition and step.expected_changes and self._expected_present(step, before):
                        self._remember_expected_states(step, verified_states)
                        completed += 1
                        step_completed = True
                        break
                    observed = next(
                        (item for item in before.components if item.target.casefold() == step.target.casefold()),
                        None,
                    )
                    if observed is not None and observed.observed_state.casefold() == "unknown" and attempt < self._MAX_STEP_ATTEMPTS:
                        last_failure = f"前置状态暂不确定：{step.target}，重新获取画面确认"
                        self._report(progress, last_failure)
                        continue
                    last_failure = f"前置状态不满足：{step.target}"
                    break

                try:
                    self._report(
                        progress,
                        f"步骤 {step_index} 定位到 {step.target}，bbox={component.bbox.model_dump()}，"
                        f"confidence={component.confidence:.2f}，发送一次点击并等待机械臂反馈",
                    )
                    action = self.dispatcher.dispatch(
                        "click",
                        component.bbox,
                        image_size=before.image_size,
                        target_size=target_size,
                    )
                    click_executor(action)
                    self._report(progress, f"步骤 {step_index} 已收到机械臂完成反馈，获取执行后画面并验证")
                except Exception as exc:
                    return Phase3RunResult(
                        "failed", plan, completed, f"点击执行失败：{exc}", observations, execution_error=True
                    )

                # Verify this same step immediately. A failed verification
                # never advances to the next planned step.
                after_image = image_provider()
                expected_state = next((item.observed_state for item in step.expected_changes if item.observed_state), None)
                after = self._observe_step(
                    after_image,
                    step,
                    state=expected_state or "any",
                    progress=progress,
                    phase="执行后",
                )
                observations.append(after)
                observation_events.append({
                    "observation": after,
                    "plan": plan,
                    "step_index": step_index,
                    "attempt": attempt,
                    "replan_index": replan_index,
                    "phase": "after",
                })
                self._notify_observation(
                    on_observation, after, plan, step_index, attempt, replan_index, "after"
                )
                self._report_observation(progress, "执行后识别", after)
                self._remember_observed_states(after, verified_states)
                if self._expected_present(step, after):
                    self._report(progress, f"步骤 {step_index} 验证通过，进入下一步")
                    self._remember_expected_states(step, verified_states)
                    completed += 1
                    step_completed = True
                    break
                last_failure = f"操作后状态未达到预期：{step.target}（第 {attempt} 次确认失败）"
                self._report(progress, last_failure)

            if not step_completed:
                return Phase3RunResult("failed", plan, completed, last_failure, observations)
        return Phase3RunResult("success", plan, completed, "操作完成", observations)

    @staticmethod
    def _report(progress: Callable[[str], None] | None, message: str) -> None:
        if progress is not None:
            progress(message)

    @staticmethod
    def _report_observation(progress: Callable[[str], None] | None, phase: str, observation) -> None:
        if progress is None:
            return
        components = ", ".join(
            f"{item.target}={item.observed_state},confidence={item.confidence:.2f}"
            for item in observation.components
        ) or "未找到组件"
        progress(
            f"{phase}完成：screen_state={observation.screen_state}；{components}；"
            f"image={observation.image}"
        )

    def _observe_step(self, image, step, *, state="any", progress=None, phase=""):
        if progress is None:
            return self.observer.observe_step(image, step, state=state)

        finished = threading.Event()
        started = time.monotonic()

        def report_waiting() -> None:
            while not finished.wait(5.0):
                progress(
                    f"{phase} Qwen3-VL 识别中，已用时 {time.monotonic() - started:.1f}s，"
                    f"当前目标={step.target}"
                )

        heartbeat = threading.Thread(target=report_waiting, daemon=True)
        heartbeat.start()
        try:
            return self.observer.observe_step(image, step, state=state)
        finally:
            finished.set()
            heartbeat.join(timeout=0.2)

    @staticmethod
    def _notify_observation(
        on_observation,
        observation,
        plan,
        step_index: int,
        attempt: int,
        replan_index: int,
        phase: str,
    ) -> None:
        if on_observation is not None:
            on_observation(observation, plan, step_index, attempt, replan_index, phase)

    def _preconditions_met(self, step: OperationStep, observation, verified_states=None) -> bool:
        verified_states = verified_states or {}
        for expected in step.preconditions:
            if expected.target.casefold() == "screen":
                if expected.screen_state and observation.screen_state != expected.screen_state:
                    return False
                continue
            if expected.observed_state:
                observed = next((
                    item for item in observation.components
                    if item.target.casefold() == expected.target.casefold()
                ), None)
                if observed is not None:
                    if observed.observed_state.casefold() != expected.observed_state.casefold():
                        return False
                    continue
                if verified_states.get(expected.target.casefold(), "").casefold() != expected.observed_state.casefold():
                    return False
        return True

    @staticmethod
    def _remember_observed_states(observation, verified_states: dict[str, str]) -> None:
        for component in observation.components:
            verified_states[component.target.casefold()] = component.observed_state

    @staticmethod
    def _remember_expected_states(step: OperationStep, verified_states: dict[str, str]) -> None:
        for expected in step.expected_changes:
            if expected.observed_state:
                verified_states[expected.target.casefold()] = expected.observed_state

    def _expected_present(self, step: OperationStep, observation) -> bool:
        for expected in step.expected_changes:
            requirement = {"target": expected.target}
            if expected.observed_state:
                requirement["observed_state"] = expected.observed_state
            if expected.screen_state:
                requirement["screen_state"] = expected.screen_state
            if not self.validator.validate(requirement, observation):
                return False
        return True

    @staticmethod
    def _expected_states_known(step: OperationStep, verified_states: dict[str, str]) -> bool:
        expectations = [item for item in step.expected_changes if item.observed_state]
        if not expectations:
            return False
        if any(item.screen_state for item in step.expected_changes):
            return False
        return all(
            verified_states.get(item.target.casefold(), "").casefold()
            == item.observed_state.casefold()
            for item in expectations
        )

    @staticmethod
    def _feedback(plan: OperationPlan, result: Phase3RunResult) -> str:
        latest = result.observations[-1] if result.observations else None
        if latest is None:
            observation_text = "没有得到有效的操作后观察结果。"
        else:
            components = [
                {
                    "target": item.target,
                    "state": item.observed_state,
                    "confidence": item.confidence,
                }
                for item in latest.components
            ]
            observation_text = (
                f"screen_state={latest.screen_state}; "
                f"components={components}; image={latest.image}"
            )
        return (
            f"原计划={plan.model_dump(mode='json')}; "
            f"执行结果={result.message}; 已完成步骤={result.completed_steps}; "
            f"最新反馈={observation_text}"
        )
