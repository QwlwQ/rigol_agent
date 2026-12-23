"""Evidence-driven steps with fresh observations and bounded physical actions."""
from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
import threading
import time
from typing import Callable

from execution.action_dispatcher import TouchPenActionDispatcher
from execution.capabilities import ensure_action_supported, UnsupportedCapabilityError
from execution.state_validator import StateValidator
from knowledge.visual_knowledge import component_key
from models.operation import OperationPlan, OperationStep
from perception.measurement_tabs import review_measurement_tabs


@dataclass
class Phase3RunResult:
    status: str
    plan: OperationPlan
    completed_steps: int = 0
    message: str = ""
    observations: list = field(default_factory=list)
    replans: int = 0
    observation_events: list[dict] = field(default_factory=list)
    execution_error: bool = False
    readings: list[dict] = field(default_factory=list)
    action_only_steps: list[str] = field(default_factory=list)


class Phase3Loop:
    _MAX_STEP_ATTEMPTS = 3

    def __init__(self, planner, observer, *, dispatcher=None, validator=None,
                 max_replans=2, min_action_confidence=0.7, audit=None):
        self.planner, self.observer = planner, observer
        self.dispatcher = dispatcher or TouchPenActionDispatcher()
        self.validator = validator or StateValidator()
        self.max_replans = max(0, max_replans)
        self.min_action_confidence = min_action_confidence
        self.audit = audit

    def _record(self, event, data):
        if self.audit:
            self.audit(event, data)

    @staticmethod
    def _report(progress, message):
        if progress:
            progress(message)

    def plan(self, goal, *, context=None):
        return self.planner.plan(goal) if context is None else self.planner.plan(goal, context=context)

    def run(self, goal, *, image_provider, click_executor, target_size, initial_plan=None,
            progress=None, on_observation=None, step_image_provider=None):
        plan = initial_plan or self.plan(goal)
        observations, events, history, readings, action_only = [], [], [], [], []
        preserved = set()
        for round_index in range(self.max_replans + 1):
            if plan.search_queries:
                return Phase3RunResult("failed", plan, message="手册补查尚未完成，不能执行临时计划")
            preserved.update(map(component_key, plan.preserve_targets))
            conflict = next((s.target for s in plan.steps if s.action in {"click", "select", "rotate"}
                             and component_key(s.target) in preserved), None)
            if conflict:
                return Phase3RunResult("manual_required", plan, message=f"计划与保持 {conflict} 不变的要求冲突")
            self._report(progress, f"闭环轮次 {round_index + 1}/{self.max_replans + 1}，执行 {len(plan.steps)} 个计划步骤")
            result = self._execute_plan(plan, image_provider, click_executor, target_size, observations,
                                        events, history, readings, action_only, progress, on_observation, round_index, step_image_provider)
            result.replans, result.observation_events = round_index, events
            result.readings, result.action_only_steps = list(readings), list(action_only)
            self._record("execution_result", {"status": result.status, "message": result.message,
                         "completed_steps": result.completed_steps, "readings": readings, "history": history})
            if result.status != "failed" or result.execution_error or round_index >= self.max_replans:
                return result
            self._report(progress, f"{result.message}，交给 DeepSeek 结合已完成步骤调整剩余计划")
            try:
                plan = self.plan(goal, context={"execution_feedback": self._feedback(plan, result),
                                               "completed_history": history, "readings": readings})
            except Exception as exc:
                result.message += f"；重规划失败：{exc}"
                return result
        return result

    def _execute_plan(self, plan, image_provider, click_executor, target_size, observations,
                      events, history, readings, action_only, progress, callback, round_index, step_image_provider):
        completed = 0
        def finish(status, message, error=False):
            return Phase3RunResult(status, plan, completed, message, observations, execution_error=error)

        def observe(step, index, attempt, phase):
            observation = self._observe_step(step_image_provider(step) if step_image_provider else image_provider(),
                                             step, progress=progress, phase=phase, attempt=attempt)
            observation.metadata["surface"] = step.surface
            if step.surface == "screen":
                review_measurement_tabs(observation, min_confidence=self.min_action_confidence)
            observations.append(observation)
            events.append({"observation": observation, "plan": plan, "step_index": index,
                           "attempt": attempt, "replan_index": round_index, "phase": phase})
            if callback:
                callback(observation, plan, index, attempt, round_index, phase)
            self._report_observation(progress, phase, observation)
            self._record("observation", {"step": step.step_id, "phase": phase, "attempt": attempt,
                                         "observation": observation.model_dump(mode="json")})
            return observation

        shared_before = None
        for index, step in enumerate(plan.steps, 1):
            if step.action == "manual":
                return finish("manual_required", step.instruction)
            try:
                ensure_action_supported(step.action, surface=step.surface)
            except UnsupportedCapabilityError as exc:
                return finish("manual_required", str(exc))
            if step.action != "observe" and step.intent == "ensure" and not step.expected_changes:
                return finish("failed", f"{step.target} 没有可验证的完成条件")
            # Never automatically repeat an explicitly requested one-shot action during replanning.
            if step.intent == "act":
                previous = [h for h in history if h.get("intent") == "act" and component_key(h["target"]) == component_key(step.target)
                            and h["action"] == step.action and h.get("round", round_index) < round_index]
                if previous:
                    if any(h.get("step_id") == step.step_id and h.get("instruction") == step.instruction for h in previous):
                        self._report(progress, f"{step.target} 的明确单次动作已经执行，保留完成记录")
                        completed += 1
                        continue
                    return finish("needs_observation", f"重规划再次包含 {step.target} 的单次动作，但无法对应已执行记录；停止重复发送")
            sent, last, step_done, last_uncertain = set(), "", False, True
            last_after = None
            for attempt in range(1, self._MAX_STEP_ATTEMPTS + 1):
                label = f"步骤 {index}/{len(plan.steps)} {step.target}，第 {attempt}/3 次"
                if shared_before is not None:
                    before, shared_before = shared_before, None
                    self._report(progress, f"{label}，使用紧邻读取步骤的同一帧核对操作条件")
                    self._record("shared_before", {"step": step.step_id, "image": before.image,
                                                   "from_step": plan.steps[index - 2].step_id})
                else:
                    self._report(progress, f"{label}，获取当前画面")
                    before = observe(step, index, attempt, "before")
                if before.tab_conflict:
                    last, last_uncertain = "测量分类证据冲突，未确认当前标签，暂停点击", True
                    if last_after is not None:
                        return finish("needs_observation", "点击后复核仍有测量分类冲突，停止重复点击")
                    continue
                if step.action == "observe":
                    items = [c for c in before.components if component_key(c.target) == component_key(step.target)]
                    # A later verification frame cannot establish which source
                    # produced this frame's reading.
                    sources = [c.source for c in plan.goal_conditions
                               if component_key(c.target) == component_key(step.target) and c.source]
                    if (len(items) == 1 and items[0].confidence >= self.min_action_confidence and
                            all(self._readable(getattr(items[0], k)) for k in step.read_fields) and
                            all(self.validator.same_value(items[0].source, expected) for expected in sources) and
                            self._preconditions_met(step, before) and
                            (not step.expected_changes or self._expected_present(step, before))):
                        reading = {"target": step.target, "image": before.image,
                                   "fields": {k: getattr(items[0], k) for k in step.read_fields},
                                   "evidence": items[0].evidence, "confidence": items[0].confidence}
                        readings.append(reading)
                        self._record("reading", reading)
                        self._report(progress, f"读取完成：{reading['fields']}")
                        if index < len(plan.steps) and self._can_share_read(step, plan.steps[index], before):
                            shared_before = before
                        step_done = True
                        break
                    last = f"{step.target} 的读取字段或关联状态尚未确认"
                    if len(items) == 1:
                        missing = [k for k in step.read_fields if not self._readable(getattr(items[0], k))]
                        if missing:
                            last = f"{step.target} 未读清字段：{', '.join(missing)}"
                    self._report(progress, last)
                    continue
                if (step.action != "select" and step.intent == "ensure" and step.skip_if
                        and self._source_confirmed(step, before)
                        and self._conditions(step.skip_if, before) is True):
                    self._report(progress, "后续子目标已满足，跳过准备动作")
                    step_done = True
                    break
                if step.intent == "ensure" and self._expected_present(step, before, sent):
                    self._report(progress, "当前状态已满足目标，跳过动作")
                    step_done = True
                    break
                if (last_after is not None and (last_after.tab_conflict or
                        (step.action == "click" and self._click_uncertain(step, last_after)))):
                    return finish("needs_observation", "上一动作反馈后的效果不确定；复核仍未确认目标，停止重复点击")
                preconditions = self._conditions(step.preconditions, before)
                if preconditions is not True:
                    last = f"{step.target} 的前置条件{'尚不确定' if preconditions is None else '不满足'}"
                    last_uncertain = preconditions is None
                    if preconditions is False:
                        break
                    continue
                component, error = self._component(before, step.target)
                if step.action == "select":
                    component, error = self._selection_click(step, before, sent)
                if component is None:
                    last = before.reason or error or f"未定位到组件：{step.target}"
                    last_uncertain = True
                    self._report(progress, last)
                    continue
                # For desired-state clicks, unknown is not evidence that a toggle is needed.
                if step.action == "click" and step.intent == "ensure" and self._click_uncertain(step, before):
                    last = f"{step.target} 的目标状态尚不确定，未发送点击"
                    last_uncertain = True
                    self._report(progress, last)
                    continue
                self._report(progress, f"定位到 {component.target}，发送一次点击并等待机械臂反馈")
                try:
                    action = self.dispatcher.dispatch("click", component.bbox, image_size=before.image_size, target_size=target_size)
                    self._record("action_requested", {"step": step.model_dump(mode="json"), "action": action,
                                                      "image": before.image})
                    click_executor(action)
                    sent.add(component_key(component.target))
                    self._record("motion_completed", {"step": step.step_id, "target": component.target})
                except Exception as exc:
                    return finish("failed", f"点击执行失败：{exc}", error=True)
                after = observe(step, index, attempt, "after")
                last_after = after
                misdirected = self._other_grid_focus(before, after)
                if misdirected:
                    return finish("needs_observation", misdirected)
                if step.intent == "act":
                    history.append({"target": step.target, "action": step.action, "intent": "act", "step_id": step.step_id, "round": round_index, "instruction": step.instruction})
                    if step.expected_changes and not self._expected_present(step, after):
                        return finish("needs_observation", "单次动作已执行，但指定效果尚未确认；不会重复该动作")
                    if not step.expected_changes:
                        action_only.append(step.target)
                    step_done = True
                    break
                if after.tab_conflict:
                    last, last_uncertain = "点击后测量分类证据冲突，等待新帧复核，不重复点击", True
                    continue
                if self._expected_present(step, after, sent):
                    step_done = True
                    break
                if step.action == "select" and component_key(component.target) == component_key(step.target):
                    last, last_uncertain = "已点击选择框，下一帧需在展开列表内核对并点击目标选项", True
                    self._report(progress, last)
                    continue
                last_uncertain = (self._click_uncertain(step, after) if step.action == "click"
                                  else self._conditions(step.expected_changes, after) is None)
                last = f"{step.target} 操作后{'状态尚不确定' if last_uncertain else '未达到目标'}"
                self._report(progress, last)
            if not step_done:
                # Perception/selection uncertainty must not trigger repeated full-task replanning.
                return finish("needs_observation" if last_uncertain or step.action in {"select", "observe"} else "failed", last)
            completed += 1
            history.append({"target": step.target, "action": step.action, "intent": step.intent,
                            "step_id": step.step_id, "round": round_index, "instruction": step.instruction, "verified": [c.model_dump(exclude_none=True) for c in step.expected_changes]})
            self._report(progress, f"步骤 {index} 完成，进入下一步")
        if plan.goal_conditions:
            probe = OperationStep(step_id="final-goal", action="observe", target=plan.goal_conditions[0].target,
                                  instruction="独立核对任务最终条件，不推测已满足", expected_changes=plan.goal_conditions)
            final = observe(probe, len(plan.steps) + 1, 1, "final")
            if self._conditions(plan.goal_conditions, final) is not True:
                return finish("needs_observation", "步骤已执行，但任务最终条件尚未全部验证")
        message = "操作与验证完成" if not action_only else "动作已执行；未声明效果条件的单次动作仅确认运动完成"
        return finish("success", message)

    @staticmethod
    def _other_grid_focus(before, after):
        def review(observation):
            return next((call["grid_review"] for call in observation.metadata.get("perception_calls", [])
                         if "grid_review" in call), {})

        prior, current = review(before), review(after)
        focus = current.get("focus")
        if (focus is not None and prior.get("column") == current.get("column")
                and focus != prior.get("focus") and focus != current.get("column")):
            return f"点击后焦点移至其它项目「{current['labels'][focus]}」，请核对结果栏，停止重复点击"
        return None

    def _click_uncertain(self, step, observation):
        # A different failed condition (e.g. a page) cannot establish the
        # current switch or measurement state. Never toggle on a partial match.
        if self._conditions(step.expected_changes, observation) is None:
            return True
        for condition in step.expected_changes:
            if component_key(condition.target) != component_key(step.target):
                continue
            for field in ("enabled", "selected", "observed_state"):
                wanted = getattr(condition, field)
                if wanted is not None and self.validator.evaluate(
                        {"target": step.target, field: wanted, "min_confidence": self.min_action_confidence},
                        observation) is None:
                    return True
        return False

    def _can_share_read(self, read, action, observation):
        """Only the immediately adjacent same-control check, never a result or post-click frame."""
        if (read.surface != action.surface or component_key(read.target) != component_key(action.target) or action.intent != "ensure"
                or action.action not in {"click", "select"} or read.expected_changes
                or {"unit", "source"}.intersection(read.read_fields)
                or self._conditions(action.expected_changes, observation) is None):
            return False
        if action.action == "select":
            # A fresh selection observation locates the scoped option in an open list.
            item = next(c for c in observation.components if component_key(c.target) == component_key(action.target))
            if item.expanded is not False or "expanded" not in read.read_fields:
                return False
        elif "displayed_value" in read.read_fields:
            return False
        return all(component_key(c.target) == component_key(action.target) or c in read.preconditions
                   for c in (*action.preconditions, *action.skip_if, *action.expected_changes))

    @staticmethod
    def _readable(value):
        if isinstance(value, str):
            text = value.strip().casefold()
            return text not in {"", "unknown", "未知", "n/a"} and bool(text.strip("*-— "))
        return value is not None

    def _component(self, observation, target):
        items = [c for c in observation.components if component_key(c.target) == component_key(target)]
        if len(items) != 1 or items[0].confidence < self.min_action_confidence or items[0].visible is False:
            return None, f"无法可靠定位唯一组件：{target}"
        return items[0], ""

    def _selection_click(self, step, observation, sent):
        control, error = self._component(observation, step.target)
        if control is None:
            return None, error
        value = step.selection_value
        option_name = f"{step.target}Option:{value}"
        if not value or component_key(option_name) in sent:
            return None, f"选择后尚未确认目标值，当前值={control.displayed_value!r}"
        expanded = control.expanded if control.expanded is not None else {"on": True, "off": False}.get(control.observed_state)
        if expanded is False:
            if self.validator.same_value(control.displayed_value, value) or component_key(control.target) in sent:
                return None, "等待确认选择框的最终值与收起状态"
            if control.target == "MeasurementSource" and not self._readable(control.displayed_value):
                return None, "尚未读清测量信源当前值，暂停展开"
            return control, ""
        if expanded is True:
            option, error = self._component(observation, option_name)
            if option and self.validator.same_value(option.displayed_value, value):
                return option, ""
            return None, f"已展开列表，但无法核对选项 {value}"
        return None, "无法判断选择框是否展开"

    def _conditions(self, conditions, observation):
        values = [self.validator.evaluate({**c.model_dump(exclude_none=True),
                                          "min_confidence": self.min_action_confidence}, observation) for c in conditions]
        return False if False in values else (None if None in values else True)

    def _preconditions_met(self, step, observation, verified_states=None):
        return self._conditions(step.preconditions, observation) is True

    def _source_confirmed(self, step, observation):
        # A selected tile on another channel cannot satisfy the measurement.
        source = [c for c in step.preconditions if c.target == "MeasurementSource"
                  and c.displayed_value and c.expanded is False]
        return self._conditions(source, observation) is True

    def _expected_present(self, step, observation, sent=()):
        if not step.expected_changes or self._conditions(step.expected_changes, observation) is not True:
            return False
        if step.action == "select":
            # Once we opened a dropdown, even a confident 'closed + desired'
            # report cannot stand in for selecting an option in that list.
            if (component_key(step.target) in sent
                    and component_key(f"{step.target}Option:{step.selection_value}") not in sent):
                return False
            control, _ = self._component(observation, step.target)
            if control is None:
                return False
            expanded = control.expanded if control.expanded is not None else {"on": True, "off": False}.get(control.observed_state)
            return expanded is False and self.validator.same_value(control.displayed_value, step.selection_value)
        return step.action != "click" or self._source_confirmed(step, observation)

    @staticmethod
    def _report_observation(progress, phase, observation):
        if progress:
            for call in observation.metadata.get("perception_calls", []):
                if review := call.get("channel_review"):
                    progress(f"{call['target']} 通道复核：{review['reason']}，enabled={review['enabled']}")
                if source := call.get("source_review"):
                    progress(f"信源局部复核：列表展开={source['expanded']}，框内文字颜色提示={source['header_color']}")
                if grid := call.get("grid_review"):
                    progress(f"水平网格复核：第 {grid['column'] + 1} 列，列表展开={grid['expanded']}，"
                             f"局部区域={call.get('detail_region', {}).get('xyxy')}")
            review = observation.metadata.get("measurement_tab_review", {})
            if observation.tab_conflict or review.get("decision") == "corrected":
                decision = (f"{review.get('reason', '证据冲突')}，暂停点击" if observation.tab_conflict
                            else f"复核为 {observation.screen_state}")
                for change in review.get("tab_updates", []):
                    decision += (f"，{change['target']}.selected "
                                 f"{change['original_selected']} → {change['selected']}")
                progress(f"测量页复核：原判={review.get('raw_page', observation.screen_state)}，"
                         f"绿色下划线={review.get('underline')}，模型原选中标签={review.get('selected_pages')}，"
                         f"参数网格={review.get('grid_pages')}，{decision}")
            details = ", ".join(f"{c.target}: value={c.displayed_value!r}, enabled={c.enabled}, selected={c.selected}, "
                                + (f"focused={c.focused}, " if c.focused is not None else "")
                                + f"expanded={c.expanded}, legacy={c.observed_state}, confidence={c.confidence:.2f}"
                                for c in observation.components) or "未定位到组件"
            progress(f"{phase}识别完成：screen_state={observation.screen_state}；{details}；image={observation.image}")

    def _observe_step(self, image, step, *, state="any", progress=None, phase="", attempt=1):
        finished, started = threading.Event(), time.monotonic()
        def heartbeat():
            while not finished.wait(5):
                self._report(progress, f"{phase} Qwen-VL 识别中，已用时 {time.monotonic() - started:.1f}s，目标={step.target}")
        worker = threading.Thread(target=heartbeat, daemon=True)
        worker.start()
        try:
            return self.observer.observe_step(image, step, state="any", attempt=attempt)
        finally:
            finished.set()
            worker.join(timeout=.2)

    @staticmethod
    def _feedback(plan, result):
        return {"previous_plan": plan.model_dump(mode="json", exclude={"knowledge"}),
                "failure": result.message, "completed_steps": result.completed_steps,
                "latest_observation": result.observations[-1].model_dump(mode="json") if result.observations else None}
