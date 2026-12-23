"""Offline regression checks for plan binding and the compact model request."""
import json
from pathlib import Path

import httpx
import pytest

from agent.llm import LLMClient
from agent.phase3_loop import Phase3Loop
from execution.state_validator import StateValidator
from knowledge.visual_knowledge import ComponentNames, component_key
from models.errors import AgentError
from models.observation import Observation
from models.operation import KnowledgeSummary, OperationPlan
from models.perception import LocateResult
from perception.knowledge_observer import KnowledgeDrivenObserver
from planning.operation_planner import OperationPlanner


def evidence():
    return KnowledgeSummary(id="manual", record_type="manual_text", description="原文", source_pages=[12])


def step(target, sid="S1", **kwargs):
    return dict(step_id=sid, target=target, instruction="按原文操作", action="click",
                knowledge_record_ids=["manual"], **kwargs)


def plan(*steps, **kwargs):
    return OperationPlan(goal="测试", operation="change", steps=list(steps), knowledge=[evidence()], **kwargs)


def test_unseen_names_reuse_identity_not_state_or_values():
    obj = "探头补偿开关 Z9"
    p = plan(step(obj, expected_changes=[dict(target="@self", enabled=False)]),
             step("信号选择 Z9", "S2", preconditions=[dict(target="@S1", enabled=False)],
                  skip_if=[dict(target="@other:独立指示灯", visible=True)],
                  expected_changes=[dict(target="@self", selected=True)]),
             dict(step_id="S3", target="@S1", action="observe", instruction="复核", read_fields=["enabled"]),
             goal_conditions=[dict(target="@S3", enabled=False), dict(target="@S2", selected=True)])
    OperationPlanner()._validate_model_plan(p)
    first, second, third = p.steps
    assert first.target == first.expected_changes[0].target == second.preconditions[0].target == third.target == obj
    assert second.skip_if[0].target == "独立指示灯"
    assert [c.target for c in p.goal_conditions] == [obj, "信号选择 Z9"]
    assert first.expected_changes[0].enabled is False
    obs = Observation(image="frame", image_size=(20, 20), components=[
        dict(target=obj, confidence=.95, bbox=[1, 2, 10, 12], enabled=True)])
    assert StateValidator().evaluate(second.preconditions[0], obs) is False
    obs.components[0].enabled = None
    assert StateValidator().evaluate(second.preconditions[0], obs) is None


@pytest.mark.parametrize("ref", ["@S404", "@other:", "@other:@self", "探头开关", " "])
def test_unbound_names_do_not_trigger_a_second_localization(ref):
    p = plan(step("探头开关按钮", expected_changes=[dict(target=ref, enabled=True)]))
    with pytest.raises(AgentError, match="组件|控件"):
        OperationPlanner()._validate_model_plan(p)


def test_ambiguous_references_and_preserved_controls_block_execution():
    op = OperationPlanner()
    one = step("探头 A", expected_changes=[dict(target="@self", enabled=True)])
    two = step("探头 B", expected_changes=[dict(target="@self", enabled=True)])
    with pytest.raises(AgentError, match="唯一"):
        op._validate_model_plan(plan(one, two, goal_conditions=[dict(target="@S1", enabled=True)]))
    with pytest.raises(AgentError, match="保持不变"):
        op._validate_model_plan(plan(one, preserve_targets=["@S1"]))
    with pytest.raises(AgentError, match="引用"):
        op._validate_model_plan(plan(one, goal_conditions=[dict(target="@self", enabled=True)]))
    with pytest.raises(ValueError, match="多个目标"):
        ComponentNames({"targets": {"A": {"aliases": ["label"]}, "B": {"aliases": ["Label"]}}}).resolve("label")


def test_model_repairs_an_unseen_alternate_label_before_execution():
    class Corpus:
        def retrieve(self, query):
            return [evidence()]

    calls = []

    class Model:
        def plan_operation(self, messages):
            calls.append(messages)
            ref = "增益控制" if len(calls) == 1 else "@self"
            return plan(step("增益开关", expected_changes=[dict(target=ref, enabled=True)]))

    result = OperationPlanner(llm=Model(), evidence=Corpus()).plan("启用增益开关")
    assert len(calls) == 2 and "未声明的组件" in calls[-1][-1]["content"]
    assert result.steps[0].expected_changes[0].target == "增益开关"


def test_component_keys_do_not_merge_distinct_controls_or_options():
    assert component_key("ＣＨ３ 通道") == component_key("CH3通道状态标签") == component_key("通道3")
    for a, b in [("CH3", "3"), ("CH3", "CH30"), ("CH3", "CH3 垂直菜单"),
                 ("信源A", "信源B"), ("测量", "ChannelMenuMeasure"), ("周期", "周期有效值"),
                 ("周期", "周期结果"), ("MeasurementSourceOption:CH3", "CH3"),
                 ("ScaleOption:mV", "ScaleOption:MV")]:
        assert component_key(a) != component_key(b)
    observed = Observation(image="frame", image_size=(20, 20), components=[
        dict(target=name, confidence=.95, bbox=[1, 2, 10, 12], enabled=True)
        for name in ("CH3", "CH3通道")])
    assert StateValidator().evaluate(dict(target="CH3", enabled=True), observed) is None
    assert Phase3Loop(None, None)._component(observed, "CH3")[0] is None


def test_ch3_old_plan_off_on_and_unknown_with_one_localization_per_frame():
    p = plan(step("CH3通道状态标签", preconditions=[dict(target="通道3", visible=True)],
                  expected_changes=[dict(target="CH3通道", enabled=True)]))
    OperationPlanner()._validate_model_plan(p)

    class Locator:
        def locate(self, path, target, **kwargs):
            calls.append(target)
            return LocateResult(target=target, image_size=(100, 100), found=True,
                                candidates=[dict(target="CH3", enabled=next(values), selected=False,
                                                 confidence=.95, bbox=[1, 2, 10, 12], visible=True)])

    obs = KnowledgeDrivenObserver(Locator())
    obs._image_size = lambda path: (100, 100)
    for states, expected_clicks, status in [([False, True], 1, "success"), ([True], 0, "success"),
                                           ([None] * 3, 0, "needs_observation")]:
        values, clicks, calls = iter(states), [], []
        result = Phase3Loop(None, obs).run(p.goal, initial_plan=p, image_provider=lambda: "frame",
                                           click_executor=clicks.append, target_size=(100, 100))
        assert calls == ["CH3"] * len(states)
        assert len(clicks) == expected_clicks and result.status == status


def test_compact_input_keeps_uncovered_text_and_explicit_false_states():
    f = dict(source_ref="ref", description="插图所示", figure="图1", pages=[12])
    contexts = [dict(chunk_id=str(n), pages=[n], text="操作原文", figures=[f], source_refs=["unused"])
                for n in [12, 13]]
    contexts[0]["tables"] = [[["名称", "范围"]]]
    hit = KnowledgeSummary(id="op", record_type="operation", data=dict(source_contexts=contexts,
        excerpts=[{"text": "操作原文"}, {"text": "窗口外的注意事项"}]))
    original = hit.model_dump()
    msgs = OperationPlanner.manual_prompt("测试", [hit], {"execution_feedback": {
        "latest_observation": {"components": [{"enabled": False, "bbox": [1, 2, 3, 4]}],
                               "metadata": {"perception_calls": ["large trace"]}}}})
    content = msgs[1]["content"]
    payload = json.loads(content)
    assert content.count("插图所示") == 1 and "窗口外的注意事项" in content
    assert "unused" not in content and "large trace" not in content and "bbox" not in content
    assert payload["execution_feedback"]["execution_feedback"]["latest_observation"]["components"] == [{"enabled": False}]
    ctx1, ctx2 = payload["manual_contexts"]
    assert ctx1["tables"] == contexts[0]["tables"]
    assert ctx2["figure_ids"] == [ctx1["figures"][0]["figure_id"]]
    assert hit.model_dump() == original


@pytest.mark.parametrize(("host", "effort", "expected"), [
    ("api.deepseek.com", None, "low"), ("api.deepseek.com", "default", None),
    ("api.deepseek.com", "high", "high"), ("other.invalid", "high", None)])
def test_effort_and_usage_are_scoped_to_planning(monkeypatch, host, effort, expected):
    if effort is None:
        monkeypatch.delenv("RIGOL_PLANNING_EFFORT", raising=False)
        monkeypatch.setattr("agent.llm.load_project_env", lambda: None)
    else:
        monkeypatch.setenv("RIGOL_PLANNING_EFFORT", effort)
    requests, events = [], []

    def respond(req):
        requests.append(json.loads(req.content))
        content = {"needs": []} if len(requests) == 1 else {"goal": "test", "operation": "no_action", "steps": []}
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps(content), "reasoning_content": "hidden"}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 8, "completion_tokens_details": {"reasoning_tokens": 2}}})

    client = LLMClient(model="deepseek-flash", base_url="https://" + host, api_key="test",
                       transport=httpx.MockTransport(respond))
    client.audit = lambda event, obj: events.append((event, obj))
    try:
        client.plan_retrieval([dict(role="user", content="检索")])
        client.plan_operation([dict(role="user", content="规划")])
    finally:
        client.close()
    assert "reasoning_effort" not in requests[0] and requests[1].get("reasoning_effort") == expected
    assert events[2][1]["input_chars"] == 2 and events[3][1]["usage"]["reasoning_tokens"] == 2
    assert "hidden" not in str(events)


def test_dec16_audit_replay_when_available():
    audit = Path(__file__).resolve().parents[1] / "data/perception_results/2026-12-16_16-07-40_interactive/task_001/audit"
    if not (audit / "015_observation.json").exists():
        pytest.skip("optional lab audit not available")

    def load(n):
        return json.loads(next(audit.glob(f"{n:03}_*.json")).read_text(encoding="utf-8"))["data"]

    planner, loop = OperationPlanner(), Phase3Loop(None, None)
    p = OperationPlan.model_validate(load(11))
    p.knowledge = OperationPlan.model_validate(load(12)["plan"]).knowledge
    planner._validate_model_plan(p, context=load(3)["observation_and_feedback"])
    assert p.steps[0].target == p.steps[1].preconditions[1].target == p.goal_conditions[0].target == "CH3"
    for i in range(13, 16):
        observation = Observation.model_validate(load(i)["observation"])
        assert loop._preconditions_met(p.steps[0], observation)
        assert not loop._click_uncertain(p.steps[0], observation)
        assert not loop._expected_present(p.steps[0], observation)
        assert loop._component(observation, "CH3")[0] is not None
    old = load(8)
    payload = json.loads(old[1]["content"])
    new = planner.manual_prompt(payload["goal"], p.knowledge, payload["execution_feedback"],
                                groups=payload["retrieval_groups"], search_remaining=payload["search_remaining"])
    assert sum(len(m["content"]) for m in new) < .6 * sum(len(m["content"]) for m in old)
    current = json.loads(new[1]["content"])
    for before, after in zip(payload["manual_evidence"], current["manual_evidence"], strict=True):
        assert before["id"] == after["id"]
        for c in payload["manual_contexts"]:
            if c["context_id"] in before["data"]["context_ids"]:
                assert any(x["text"] == c["text"] and x["pages"] == c["pages"]
                           and x["context_id"] in after["data"]["context_ids"] for x in current["manual_contexts"])
