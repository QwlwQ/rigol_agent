"""Compile retrieved manual knowledge into a stepwise operation plan."""
from __future__ import annotations

import json
import re

from execution.capabilities import capability_for_request
from knowledge.retrieval.knowledge_retriever import KnowledgeRetriever
from knowledge.visual_knowledge import load_visual_knowledge
from models.operation import OperationPlan, OperationStep, StateExpectation


_VALID_SCREEN_STATES = {
    "main_screen",
    "channel_vertical_menu",
    "measurement_panel",
    "measurement_vertical",
    "measurement_horizontal",
    "measurement_other",
    "unknown",
}

# Only a bare activation request can discard an incidental page condition.
# Compound goals such as "打开 CH3 并返回主界面" retain the model's page checks.
_CHANNEL = r"(?:(?:模拟)?通道\s*(?:CH)?|CH)\s*[1-4一二三四]"
_CHANNEL_GROUP = r"(?:四个|4个|全部|所有)\s*(?:模拟)?通道"
_OPEN = r"(?:打开|开启|启用)"
_OPEN_CHANNELS_ONLY = re.compile(
    rf"(?:请\s*)?(?:(?:依次|先后)\s*)?{_OPEN}\s*(?:{_CHANNEL}|{_CHANNEL_GROUP})"
    rf"(?:\s*(?:、|[,，]|和|与|到|至|[-~～])\s*(?:{_OPEN}\s*)?(?:{_CHANNEL}|[1-4一二三四]))*"
    r"[。.!！]?", re.I,
)


def _screen_channel_target(name: str) -> str:
    # A channel card and its location label identify the same touch target.
    # Source-list entries, physical keys and channel menus remain distinct.
    match = re.fullmatch(
        r"(?:CH|(?:模拟)?通道)\s*([1-4])\s*(?:(?:通道)?(?:卡片|状态标签|页签))?"
        r"(?:\s*[（(](?:屏幕)?底部通道栏[）)])?", name.strip(), re.I,
    )
    return f"CH{match[1]}" if match else name


class OperationPlanner:
    def __init__(self, retriever: KnowledgeRetriever | None = None, llm=None):
        self.retriever = retriever or KnowledgeRetriever()
        self.llm = llm
        self.visual_knowledge = load_visual_knowledge()

    def plan(self, goal: str, context=None, *, use_llm: bool = True) -> OperationPlan:
        plan = self._compile(goal, context=context)
        if (
            use_llm
            and self.llm is not None
            and hasattr(self.llm, "plan_operation")
            and not plan.requires_manual_completion
            and not plan.clarification_required
        ):
            model_plan = self.llm.plan_operation(self.prompt_messages(goal, plan, context=context))
            if not model_plan.knowledge:
                model_plan.knowledge = plan.knowledge
            draft_by_target = {step.target.casefold(): step for step in plan.steps}
            open_channels_only = _OPEN_CHANNELS_ONLY.fullmatch(goal.strip()) is not None
            for model_step in model_plan.steps:
                model_step.target = _screen_channel_target(model_step.target)
                for expectation in (*model_step.preconditions, *model_step.expected_changes):
                    expectation.target = _screen_channel_target(expectation.target)
                draft_step = draft_by_target.get(model_step.target.casefold())
                if draft_step is None:
                    continue
                model_step.preconditions = self._merge_expectations(
                    model_step.preconditions,
                    draft_step.preconditions,
                )
                activation_target = model_step.target if open_channels_only and draft_step.condition == "observed_state == off" else None
                model_step.expected_changes = self._merge_expectations(
                    model_step.expected_changes,
                    draft_step.expected_changes,
                    activation_target=activation_target,
                )
                if draft_step.action == "click" and model_step.action == "observe":
                    # A non-observation request must remain executable after
                    # replanning. DeepSeek can otherwise turn a click into an
                    # observation step after receiving uncertain visual state,
                    # which makes the closed loop stop before the next action.
                    model_step.action = "click"
                    model_step.expected_changes = draft_step.expected_changes
            if plan.operation == "observation":
                model_plan.operation = "observation"
                for model_step in model_plan.steps:
                    model_step.action = "observe"
                    model_step.expected_changes = []
            planned_targets = {step.target.casefold() for step in model_plan.steps}
            for draft_step in reversed(plan.steps):
                if draft_step.target.casefold() not in planned_targets:
                    model_plan.steps.insert(0, draft_step)
                    planned_targets.add(draft_step.target.casefold())
            return model_plan
        return plan

    @staticmethod
    def _merge_expectations(
        model_items: list[StateExpectation],
        draft_items: list[StateExpectation],
        *,
        activation_target: str | None = None,
    ) -> list[StateExpectation]:
        """Keep only real screen states and preserve draft verification rules."""
        cleaned: list[StateExpectation] = []
        keys = set()
        for item in (*model_items, *draft_items):
            if activation_target and item.screen_state == "main_screen":
                if item.target.casefold() == "screen" and not item.observed_state:
                    continue
                if item.target == activation_target and (item.observed_state or "").casefold() == "on":
                    item = StateExpectation(target=activation_target, observed_state="on")
            if item.screen_state not in _VALID_SCREEN_STATES:
                item.screen_state = None
            if item.target.casefold() == "screen" and not item.screen_state:
                continue
            key = (item.target.casefold(), item.observed_state, item.screen_state)
            if key not in keys:
                cleaned.append(item)
                keys.add(key)
        return cleaned

    def _compile(self, goal: str, context=None) -> OperationPlan:
        clarification = self._clarification_question(goal)
        if clarification:
            return OperationPlan(
                goal=goal,
                operation="clarification",
                steps=[OperationStep(
                    step_id="clarify-1",
                    target="execution_method",
                    action="manual",
                    instruction=clarification,
                )],
                requires_manual_completion=True,
                clarification_required=True,
                clarification_question=clarification,
                notes=["需要确认执行方式后再选择视觉输入和动作工具。"],
            )
        notice = capability_for_request(goal)
        if not notice.supported:
            return OperationPlan(
                goal=goal,
                operation="manual_completion",
                steps=[OperationStep(
                    step_id="manual-1", target=goal, action="manual",
                    instruction=notice.message,
                )],
                requires_manual_completion=True,
                notes=[notice.message],
            )

        observation_plan = self.retriever.observation_plan(goal)
        names = [item.target for item in observation_plan.targets]
        summaries = self.retriever.operation_summaries(goal)
        records = [record.id for record in summaries]
        steps: list[OperationStep] = []
        observation_only = bool(re.search(r"查看|观察|识别|读取|查询|状态|位置", goal, flags=re.I))
        screen_control = bool(re.search(r"触摸屏|屏幕|菜单|点击|touch\s*screen|menu", goal, flags=re.I))

        def add(target, instruction, expected=None, screen=None, condition=None, preconditions=None):
            expected_changes = []
            action = "observe" if observation_only else "click"
            if action == "click" and (expected or screen):
                expected_changes.append(StateExpectation(target=target, observed_state=expected, screen_state=screen))
            steps.append(OperationStep(
                step_id=f"step-{len(steps) + 1}", target=target, action=action,
                instruction=instruction, condition=condition,
                preconditions=preconditions or [],
                expected_changes=expected_changes, knowledge_record_ids=records,
            ))

        channel_targets = [target for target in names if re.fullmatch(r"CH[1-4]", target, flags=re.I)]
        for target in names:
            if re.fullmatch(r"CH[1-4]", target, flags=re.I):
                if observation_only:
                    add(target, f"观察并报告 {target} 的位置和当前状态")
                else:
                    previous_channels = [
                        StateExpectation(target=previous, observed_state="on")
                        for previous in channel_targets
                        if channel_targets.index(previous) < channel_targets.index(target)
                    ]
                    add(
                        target,
                        f"仅当观察到 {target} 为 off 时点击通道卡片，并确认开启成功后再继续",
                        expected="on",
                        condition="observed_state == off",
                        preconditions=[StateExpectation(target=target, observed_state="off"), *previous_channels],
                    )
        if screen_control and not observation_only and any(target in names for target in ("VerticalScaleControl", "VerticalPositionControl")):
            add(
                "CH1",
                "在通道已打开并激活后，再次点击 CH1 通道状态标签打开通道垂直菜单",
                screen="channel_vertical_menu",
                condition="screen_state != channel_vertical_menu",
                preconditions=[
                    StateExpectation(target="CH1", observed_state="on"),
                    StateExpectation(target="screen", screen_state="main_screen"),
                ],
            )
        for target in ("VerticalScale", "VerticalPosition", "VerticalScaleControl", "VerticalPositionControl"):
            if target in names:
                if observation_only:
                    add(target, f"观察并报告 {target} 的位置")
                else:
                    add(target, f"定位 {target} 对应的设置控件", preconditions=[StateExpectation(target="screen", screen_state="channel_vertical_menu")] if screen_control else None)
        if "Measure" in names:
            add(
                "Measure",
                "仅当测量面板尚未打开时点击主界面右上角测量入口",
                screen="measurement_panel",
                condition="screen_state != measurement_panel",
                preconditions=[StateExpectation(target="screen", screen_state="main_screen")],
            )
        for category, screen in (("Vertical", "measurement_vertical"), ("Horizontal", "measurement_horizontal"), ("Other", "measurement_other")):
            if category in names:
                add(category, f"点击测量分类 {category}", screen=screen, preconditions=[StateExpectation(target="screen", screen_state="measurement_panel")])
        parameter_targets = {"Peak-to-Peak", "Maximum", "Minimum", "Amplitude", "Frequency", "Period", "Delay", "Delay(r-f)"}
        for target in names:
            if target in parameter_targets:
                add(target, f"点击测量项 {target}", expected="on", preconditions=[StateExpectation(target="screen", screen_state="measurement_vertical" if "Vertical" in names else "measurement_panel")])

        if not steps:
            target = names[0] if names else goal
            add(target, f"定位并点击目标组件 {target}")
        return OperationPlan(
            goal=goal,
            operation="observation" if observation_only else ("measurement" if "Measure" in names else "device_operation"),
            steps=steps,
            knowledge=summaries,
            notes=["每一步执行前重新观察当前图片；执行后按 expected_changes 验证。"],
        )

    @staticmethod
    def _clarification_question(goal: str) -> str | None:
        text = str(goal or "")
        mentions_vertical_control = bool(re.search(
            r"垂直\s*(?:档位|偏移)|vertical\s*(?:scale|position)",
            text,
            flags=re.I,
        ))
        if not mentions_vertical_control:
            return None
        if re.search(r"只读取|查看|观察|读取|查询|识别", text, flags=re.I):
            return None
        has_method = bool(re.search(
            r"前面板|旋钮|触摸屏|屏幕|菜单|点击|按键|knob|front\s*panel|touch\s*screen|menu",
            text,
            flags=re.I,
        ))
        if has_method:
            return None
        return "请确认设置方式：输入 1 使用前面板旋钮，输入 2 使用触摸屏菜单，输入 3 只读取当前档位和偏移。"

    @staticmethod
    def prompt_messages(goal: str, plan: OperationPlan, context=None):
        operation_hints = load_visual_knowledge().get("operations", {})
        feedback = context or ""
        return [
            {
                "role": "system",
                "content": (
                    "你是 Rigol DHO804 操作规划器。根据用户目标和精简后的说明书证据生成 OperationPlan。"
                    "只规划屏幕组件/物理按钮点击；旋钮旋转、插拔、接线必须 action=manual。"
                    "每个 click 步骤必须写 target、instruction、前置条件和 expected_changes。"
                    "expected_changes 只写当前动作需要实现的结果。单纯开启通道以通道 on 为完成条件；"
                    "任务要求打开菜单或返回特定页面时才把相应页面列为完成条件。"
                    "同一组件在 target 及状态条件中使用草案中的同一名称。位置描述写入 instruction。"
                    "不要输出 bbox；bbox 由视觉模型根据最新相机画面定位。"
                    "必须只返回符合 OperationPlan 的 JSON 对象。"
                    "如果 draft_plan.operation 是 observation，所有步骤必须保持 action=observe，不得输出 click。"
                    "用户明确指定的 CH1、CH2、CH3 或 CH4 必须保留在最终步骤中；测量任务不能丢失用户指定的测量通道。"
                    "screen_state 字段只能使用 main_screen、channel_vertical_menu、measurement_panel、measurement_vertical、measurement_horizontal、measurement_other 或 unknown。"
                    "不要把颜色、位置、操作说明或自然语言描述写入 screen_state。"
                    "用户要求按顺序执行的多个动作必须拆成有序步骤；前一步的 expected_changes 未确认时，不得进入后一步。"
                    "复杂流程的每个会改变界面或设备状态的 click 步骤都必须给出可由视觉观察验证的 expected_changes。"
                    "如果用户反馈包含当前画面、动作失败或预期状态未达到，必须基于反馈修正步骤顺序、前置条件、目标或动作，不能原样重复已经失败的计划。"
                    "设备操作提示如下，必须遵守：" + json.dumps(operation_hints, ensure_ascii=False)
                ),
            },
            {"role": "user", "content": json.dumps({
                "goal": goal,
                "draft_plan": plan.model_dump(mode="json"),
                "execution_feedback": feedback,
            }, ensure_ascii=False)},
        ]
