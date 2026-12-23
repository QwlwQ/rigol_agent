import json

import pytest

from models.errors import AgentError
from models.operation import KnowledgeSummary, OperationPlan, OperationStep, StateExpectation
from planning.operation_planner import OperationPlanner


class Evidence:
    def __init__(self):
        self.queries = []

    def retrieve(self, query):
        self.queries.append(query)
        return [KnowledgeSummary(id=query, record_type="manual_text", description="原文", source_pages=[46])]


def click(ref):
    return OperationPlan(goal="目标", operation="device_operation", steps=[
        OperationStep(step_id="1", target="CH3", action="click", instruction="点击",
                      knowledge_record_ids=[ref], expected_changes=[StateExpectation(target="CH3", observed_state="on")])
    ])


def test_chinese_text_can_touch_channel_name_without_spaces():
    from knowledge.retrieval.observation_targets import build_observation_plan

    targets = build_observation_plan("打开模拟通道CH3的测量，忽略 CH31、通道33 和 XCH1", []).targets
    assert [t.target for t in targets if t.target.startswith("CH")] == ["CH3"]
    plan = click("ref")
    plan.goal = "打开模拟通道CH4并且测量周期值"
    plan.knowledge = Evidence().retrieve("ref")
    with pytest.raises(AgentError, match="缺少用户指定的 CH4"):
        OperationPlanner(evidence=Evidence())._validate_model_plan(plan)


def test_grounded_planning_performs_at_most_one_targeted_lookup():
    evidence = Evidence()

    class Model:
        def plan_operation(self, messages):
            user = json.loads(messages[-1]["content"])
            assert "draft_plan" not in user
            if user["search_remaining"]:
                plan = click("unused")
                plan.manual_search_query = "开启模拟通道"
                return plan
            assert [x["id"] for x in user["manual_evidence"]] == ["打开通道3", "开启模拟通道"]
            return click("开启模拟通道")

    result = OperationPlanner(llm=Model(), evidence=evidence).plan("打开通道3")
    assert evidence.queries == ["打开通道3", "开启模拟通道"]
    assert result.steps[0].knowledge_record_ids == ["开启模拟通道"]


def test_empty_lookup_skips_schema_repair_but_cannot_execute():
    import httpx
    from agent.llm import LLMClient
    from agent.phase3_loop import Phase3Loop

    pending = OperationPlan(goal="打开通道3", operation="打开通道", steps=[], manual_search_query="  开启通道  ")
    assert pending.manual_search_query == "开启通道"
    result = Phase3Loop(None, None).run(pending.goal, initial_plan=pending,
                                       image_provider=None, click_executor=None, target_size=(1290, 810))
    assert result.status == "failed" and not result.observations
    calls = []

    def respond(request):
        messages = json.loads(request.content)["messages"]
        calls.append(json.loads(messages[-1]["content"][0]["text"])["search_remaining"])
        plan = pending if len(calls) == 1 else click("开启通道")
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                                                      "message": {"content": plan.model_dump_json()}}]})

    llm = LLMClient(model="test", api_key="test", transport=httpx.MockTransport(respond))
    try:
        final = OperationPlanner(evidence=Evidence(), llm=llm).plan(pending.goal)
    finally:
        llm.close()
    assert calls == [1, 0] and final.steps[0].target == "CH3"
    with pytest.raises(ValueError):
        OperationPlan(goal="打开通道3", operation="设置", steps=[], manual_search_query="  ")


def test_second_empty_lookup_never_becomes_a_successful_empty_plan():
    class Model:
        def plan_operation(self, messages):
            return OperationPlan(goal="打开通道3", operation="search", steps=[], manual_search_query="通道开关")

    evidence = Evidence()
    with pytest.raises(AgentError, match="一次手册补查"):
        OperationPlanner(llm=Model(), evidence=evidence).plan("打开通道3")
    assert evidence.queries == ["打开通道3", "通道开关"]


def test_channel_number_needs_card_context_and_panel_does_not_need_a_button_box():
    plan = click("ref")
    card = plan.steps[0]
    card.target = card.expected_changes[0].target = "3"
    card.instruction = "点击屏幕下方通道3的状态标签"
    key = card.model_copy(deep=True)
    key.instruction = "在数字键盘上按 3 输入数值"
    panel = OperationStep(step_id="panel", target="Measure", instruction="打开测量面板",
                          action="click", knowledge_record_ids=["ref"],
                          expected_changes=[StateExpectation(target="测量面板", visible=True)])
    plan.steps.extend([key, panel])
    plan.knowledge = Evidence().retrieve("ref")
    OperationPlanner(evidence=Evidence())._validate_model_plan(plan)
    assert card.target == card.expected_changes[0].target == "CH3"
    assert key.target == key.expected_changes[0].target == "3"
    assert panel.expected_changes[0].model_dump(exclude_none=True) == {
        "target": "测量面板", "screen_state": "measurement_panel"}


@pytest.mark.parametrize("channel", ["CH1", "CH2", "CH3", "CH4"])
def test_channel_display_is_not_a_dropdown_and_repairs_before_execution(channel):
    goal = f"打开模拟通道 {channel}。"
    requests = []

    class Model:
        def plan_operation(self, messages):
            requests.append(messages)
            card = OperationStep(step_id="S1", target=channel, action="click",
                                 instruction="点击通道状态标签", knowledge_record_ids=[goal],
                                 expected_changes=[StateExpectation(target="@self", enabled=True)])
            if len(requests) == 2:
                return OperationPlan(goal=goal, operation="channel_enable", steps=[card])
            card.expected_changes = [StateExpectation(target="@self", selected=True)]
            display = OperationStep(step_id="S2", target="显示", action="select", option_value="ON",
                                    instruction="将显示选择为 ON", knowledge_record_ids=[goal],
                                    preconditions=[StateExpectation(target="@S1", selected=True)],
                                    expected_changes=[StateExpectation(target="@self", displayed_value="ON",
                                                                       expanded=False)])
            return OperationPlan(goal=goal, operation="channel_enable", steps=[card, display],
                                 goal_conditions=[StateExpectation(target="@S2", displayed_value="ON")])

    result = OperationPlanner(evidence=Evidence(), llm=Model()).plan(goal)
    assert len(requests) == 2
    feedback = requests[1][-1]["content"]
    assert "显示" in feedback and "enabled" in feedback and "selected" in feedback
    assert len(result.steps) == 1 and result.steps[0].target == channel
    assert result.steps[0].expected_changes == [StateExpectation(target=channel, enabled=True)]


def _menu_then_enable(goal, channel, switch="显示 ON"):
    return OperationPlan(goal=goal, operation="ensure_analog_channel", steps=[
        OperationStep(step_id="S1", target=channel, action="click", instruction="进入垂直菜单",
                      knowledge_record_ids=[goal],
                      expected_changes=[StateExpectation(target="@self", screen_state="channel_vertical_menu")]),
        OperationStep(step_id="S2", target=switch, action="click", instruction="打开显示",
                      knowledge_record_ids=[goal], expected_changes=[StateExpectation(target="@S1", enabled=True)])],
        goal_conditions=[StateExpectation(target="@S1", enabled=True)])


@pytest.mark.parametrize("channel,enabled,selected,expected_clicks", [
    ("CH3", True, True, 0), ("CH1", True, False, 0), ("CH4", False, False, 1),
    ("CH2", None, None, 0),
])
def test_enable_card_repair_uses_color_state_without_entering_menu(channel, enabled, selected, expected_clicks):
    from agent.phase3_loop import Phase3Loop
    from models.observation import Observation

    goal = f"让 {channel} 显示波形"
    calls, clicks = [], []

    class Model:
        def plan_operation(self, messages):
            calls.append(messages)
            plan = _menu_then_enable(goal, channel)
            if len(calls) == 1:
                assert "已开启且选中" in json.loads(messages[1]["content"])["panel_behavior"]
                return plan
            assert "@self.enabled=true" in messages[-1]["content"]
            plan.steps = [OperationStep(step_id="S1", target=channel, action="click",
                         instruction="打开通道", knowledge_record_ids=[goal],
                         expected_changes=[StateExpectation(target="@self", enabled=True)])]
            plan.goal_conditions = []
            return plan

    class Observer:
        def observe_step(self, image, step, **kwargs):
            assert step.target == channel
            return Observation(image=image, image_size=(100, 100), screen_state="main_screen", components=[
                dict(target=channel, bbox=[10, 10, 20, 20], confidence=.95,
                     enabled=True if clicks else enabled, selected=selected)])

    planner = OperationPlanner(evidence=Evidence(), llm=Model())
    result = Phase3Loop(planner, Observer()).run(goal, image_provider=lambda: "frame.jpg",
                                               target_size=(100, 100), click_executor=clicks.append)
    assert len(calls) == 2 and len(clicks) == expected_clicks
    assert result.status == ("needs_observation" if enabled is None else "success")
    assert len(result.observations) == (3 if enabled is None else 1 + expected_clicks)


def test_repeated_indirect_enable_fails_before_motion_even_with_a_different_switch_name():
    goal = "打开模拟通道 CH3。"
    calls = []

    class Model:
        def plan_operation(self, messages):
            calls.append(messages)
            return _menu_then_enable(goal, "通道3", "垂直菜单中的显示开关 ON")

    with pytest.raises(AgentError, match="卡片自身"):
        OperationPlanner(evidence=Evidence(), llm=Model()).plan(goal)
    assert len(calls) == 2


def test_explicit_menu_action_and_distinct_channel_settings_remain_separate():
    planner = OperationPlanner(evidence=Evidence())
    goal = "点一下 CH3 卡片，再确认垂直菜单中的 CH3 显示为 ON"
    plan = _menu_then_enable(goal, "CH3")
    plan.knowledge = Evidence().retrieve(goal)
    plan.steps[0].intent = "act"
    plan.steps[1].preconditions = [StateExpectation(target="screen", screen_state="channel_vertical_menu")]
    planner._validate_model_plan(plan)
    assert plan.steps[0].intent == "act" and plan.steps[1].target == "显示 ON"

    plan.goal = "打开 CH3 的菜单，从菜单启用 CH2"
    plan.steps[0].intent = "ensure"
    plan.steps[1].expected_changes = [StateExpectation(target="@other:CH2", enabled=True)]
    plan.goal_conditions = [StateExpectation(target="@other:CH2", enabled=True)]
    planner._validate_model_plan(plan)
    assert plan.steps[1].expected_changes[0].target == "CH2"


@pytest.mark.parametrize("label", ["显示", "显示 OFF", "显示开关 off"])
def test_channel_switch_and_real_dropdown_are_distinct(label):
    planner = OperationPlanner()
    plan = click("ref")
    plan.knowledge = Evidence().retrieve("ref")
    card = plan.steps[0]
    card.expected_changes = [StateExpectation(target="@self", screen_state="channel_vertical_menu")]
    control = OperationStep(step_id="2", target="耦合", action="select", instruction="切换耦合",
                            knowledge_record_ids=["ref"], option_value="交流",
                            preconditions=[StateExpectation(target="@self", screen_state="channel_vertical_menu")],
                            expected_changes=[StateExpectation(target="@self", displayed_value="交流")])
    plan.steps.append(control)
    planner._validate_model_plan(plan)
    control.target = control.expected_changes[0].target = label
    control.option_value = control.expected_changes[0].displayed_value = "OFF"
    with pytest.raises(AgentError, match="开关"):
        planner._validate_model_plan(plan)
    control.action, control.option_value = "click", None
    control.expected_changes = [StateExpectation(target="CH3", enabled=False)]
    planner._validate_model_plan(plan)


def test_channel_figure_reaches_planner_with_menu_and_switch_evidence():
    rag = pytest.importorskip("knowledge.retrieval.rag")
    index = object.__new__(rag.ManualRag)
    index.figure_notes = rag.yaml.safe_load(rag.FIGURES.read_text(encoding="utf-8"))
    index.sources = {row["chunk_id"]: row for row in
                     map(json.loads, rag.CHUNKS.read_text(encoding="utf-8").splitlines())}
    hit = KnowledgeSummary(id="source_00047:text:0", record_type="manual_text", data={"chunk_id": "source_00047"})
    payload = json.loads(OperationPlanner.manual_prompt("打开通道2", [index._with_context(hit)])[1]["content"])
    figure, = payload["manual_contexts"][0]["figures"]
    assert figure["source_ref"] == "#/pictures/100" and figure["pages"] == [46]
    assert "显示" in figure["description"] and "开关" in figure["description"]


def test_measurement_figures_reach_planner_only_for_linked_manual_context():
    rag = pytest.importorskip("knowledge.retrieval.rag")
    index = object.__new__(rag.ManualRag)
    index.figure_notes = rag.yaml.safe_load(rag.FIGURES.read_text(encoding="utf-8"))
    index.sources = {row["chunk_id"]: row for row in
                     map(json.loads, rag.CHUNKS.read_text(encoding="utf-8").splitlines())}
    hit = KnowledgeSummary(id="source_00132:text:0", record_type="manual_text", data={"chunk_id": "source_00132"})
    evidence = index._with_context(hit)
    payload = json.loads(OperationPlanner.manual_prompt("打开CH3的测量测量其周期值", [evidence])[1]["content"])
    figures = payload["manual_contexts"][0]["figures"]
    assert [f["source_ref"] for f in figures] == ["#/pictures/352", "#/pictures/354", "#/pictures/355"]
    assert "信源A" in figures[1]["description"] and "周期" in figures[1]["description"]
    assert "CH3" not in figures[1]["description"]
    assert not list(index._linked_figures(index.sources["source_00136"]))
    index.sources["source_00134"]["images"] = []
    assert len(list(index._linked_figures(index.sources["source_00132"]))) == 1


def test_fabricated_reference_never_returns_a_click():
    class Model:
        def plan_operation(self, messages):
            return click("invented-id")

    with pytest.raises(AgentError, match="有效的本次手册引用"):
        OperationPlanner(llm=Model(), evidence=Evidence()).plan("打开通道3")


def test_clarification_replaces_provisional_actions():
    class Model:
        def plan_operation(self, messages):
            result = click("old-id")
            result.clarification_required = True
            result.clarification_question = "偏移多少伏？"
            return result

    result = OperationPlanner(llm=Model(), evidence=Evidence()).plan("把第一路波形往上挪一点")
    assert [(s.action, s.instruction) for s in result.steps] == [("manual", "偏移多少伏？")]


def test_index_round_trip_duplicate_ids_and_stale_sources(tmp_path, monkeypatch):
    rag = pytest.importorskip("knowledge.retrieval.rag")
    import numpy as np

    class Encoder:
        def passage_embed(self, texts, batch_size):
            return iter(np.array([1., 0.]) for _ in texts)

        def query_embed(self, query):
            yield np.array([1., 0.])

    monkeypatch.setattr(rag, "_encoder", lambda offline: Encoder())
    records, chunks, index = (tmp_path / name for name in ("records", "chunks", "index"))
    record = dict(id="same", record_type="operation", name="操作", description="打开通道", pages=[1], source_refs=["#/texts/3"])
    records.write_text((json.dumps(record) + "\n") * 2)
    chunks.write_text(json.dumps(dict(chunk_id="source_1", pages=[1], text="打开模拟通道", tables=[], source_refs=["#/texts/3"])))
    assert rag.build_index(records, chunks, index) == 3
    evidence = rag.ManualRag(records, chunks, index).retrieve("打开通道3")
    assert len({item.id for item in evidence}) == 3
    assert any(item.description == "打开模拟通道" for item in evidence)
    assert all(item.data["source_chunk_ids"] == ["source_1"] for item in evidence if item.record_type == "operation")
    chunks.write_text(chunks.read_text() + "\n")
    with pytest.raises(AgentError, match="重新运行"):
        rag.ManualRag(records, chunks, index)


def test_filtered_hybrid_hits_and_full_source_are_consistent(tmp_path, monkeypatch):
    rag = pytest.importorskip("knowledge.retrieval.rag")
    import numpy as np
    from knowledge.retrieval.knowledge_retriever import KnowledgeRetriever
    from perception.knowledge_observer import KnowledgeDrivenObserver
    from tools.registry import register_phase3_tools

    class Encoder:
        def passage_embed(self, texts, batch_size):
            for text in texts:
                yield np.array([0., 1.] if "垂直" in text else [1., 0.])

        def query_embed(self, query):
            yield np.array([1., 0.])

    monkeypatch.setattr(rag, "_encoder", lambda offline: Encoder())
    records, chunks, index = (tmp_path / k for k in ("records", "chunks", "index"))
    base = dict(id="shared", record_type="operation", name="测量", description="说明", pages=[1])
    records.write_text("\n".join(json.dumps({**base, "chapter_id": chapter, "description": description})
                                 for chapter, description in [("a", "说明")] * 45 + [("b", "垂直设置")]))
    chunks.write_text(json.dumps(dict(chunk_id="source", pages=[1], text="测量峰峰值", tables=[])))
    rag.build_index(records, chunks, index)
    retriever = KnowledgeRetriever()
    retriever.local_index = rag.ManualRag(records, chunks, index)
    q = "测量峰峰值"
    filtered = retriever.retrieve(q, record_type="operation", chapter_id="b")
    assert [r.id for r in filtered] == ["record:46:shared"]
    raw, = retriever.search(q, record_type="operation", chapter_id="b")
    assert (raw["id"], raw["evidence_id"], raw["description"]) == ("shared", filtered[0].id, "垂直设置")
    assert not retriever.retrieve(q, chapter_id="absent")
    assert not retriever.retrieve(q, limit=0)
    sources = retriever.search(q, record_type="manual_text")
    assert [(s["chunk_id"], s["text"]) for s in sources] == [("source", q)]
    ids = [r.id for r in retriever.retrieve(q)]
    tool = register_phase3_tools(retriever=retriever)
    assert [r["id"] for r in tool.call("search_knowledge", {"query": q})] == ids
    assert [r.id for r in KnowledgeDrivenObserver(None, retriever).plan(q).records] == ids
    assert [r.id for r in OperationPlanner(retriever=retriever).plan(q, use_llm=False).knowledge] == ids


def test_persisted_chinese_bm25_keeps_single_character_and_original_citations(tmp_path):
    rag = pytest.importorskip("knowledge.retrieval.rag")
    # No dense signal is involved here: the lexical leg must preserve a
    # one-character Chinese token after reload and return the canonical node.
    nodes = [rag.TextNode(id_="vertical", text="竖 直 档 位", metadata={"evidence_id": "vertical"}),
             rag.TextNode(id_="period", text="周 期", metadata={"evidence_id": "period"})]
    lexical = rag._lexical_index(nodes)
    lexical.persist(str(tmp_path))
    restored = rag.ManualRag._load_bm25(tmp_path)
    store = rag.SimpleDocumentStore()
    store.add_documents(nodes)
    hits = rag.ChineseBM25(restored, 2, store).retrieve("竖")
    assert [(hit.node_id, hit.node.hash) for hit in hits] == [("vertical", nodes[0].hash)]
    assert not rag.ChineseBM25(restored, 2, store).retrieve("阻抗")


@pytest.mark.parametrize("bad_conditions", ["关闭或未激活", "active"])
def test_compound_measurement_repairs_unobservable_channel_condition_before_click(bad_conditions):
    from agent.phase3_loop import Phase3Loop
    from models.observation import Observation

    query = "打开模拟通道3，并且测量其峰峰值"
    calls = []

    class Model:
        def plan_operation(self, messages):
            calls.append(messages)
            plan = click(query)
            step = plan.steps[0]
            if len(calls) == 1 and bad_conditions == "关闭或未激活":
                step.preconditions = [StateExpectation(target="CH3", observed_state=bad_conditions)]
            else:
                step.preconditions = [StateExpectation(target="screen", screen_state="main_screen")]
                if len(calls) == 1:
                    step.expected_changes.append(StateExpectation(target="CH3", observed_state=bad_conditions))
            plan.steps.append(OperationStep(step_id="2", target="Measure", instruction="打开测量面板",
                              action="click", knowledge_record_ids=[query], expected_changes=[
                                  StateExpectation(target="screen", screen_state="measurement_panel")]))
            return plan

    planner = OperationPlanner(llm=Model(), evidence=Evidence())
    plan = planner.plan(query)
    assert len(calls) == 2 and bad_conditions in calls[1][-1]["content"]
    step = plan.steps[0]
    assert step.preconditions == [StateExpectation(target="screen", screen_state="main_screen")]
    loop = Phase3Loop(planner, None)
    frame = Observation(image="before.jpg", image_size=(1290, 810), screen_state="main_screen",
                        components=[dict(target="CH3", bbox=[374, 688, 542, 794], observed_state="off", confidence=.95)])
    assert loop._preconditions_met(step, frame) and not loop._expected_present(step, frame)
    frame.components[0].observed_state = "unknown"
    assert loop._preconditions_met(step, frame)
    assert loop._conditions(step.expected_changes, frame) is None
    frame.components[0].observed_state = "on"
    assert loop._expected_present(step, frame)


def test_unverifiable_selection_is_not_reinterpreted_as_channel_on():
    query = "打开模拟通道3，并且测量其峰峰值"
    calls = []

    class Model:
        def plan_operation(self, messages):
            calls.append(messages)
            plan = click(query)
            plan.steps[0].expected_changes.append(StateExpectation(target="CH3", observed_state="active"))
            return plan

    with pytest.raises(AgentError, match="active"):
        OperationPlanner(llm=Model(), evidence=Evidence()).plan(query)
    assert len(calls) == 2


def test_staying_in_measurement_panel_cannot_confirm_source_selection():
    query = "选择测量信源"
    plan = click(query)
    step = plan.steps[0]
    step.target = "信源"
    step.action = "select"
    step.option_value = "CH3"
    step.preconditions = [StateExpectation(target="screen", screen_state="measurement_vertical")]
    step.expected_changes = [StateExpectation(target="screen", screen_state="measurement_panel")]
    plan.knowledge = Evidence().retrieve(query)
    with pytest.raises(AgentError, match="select 需要"):
        OperationPlanner()._validate_model_plan(plan, context=None)


@pytest.mark.parametrize("desired,initial,click_count", [
    ("on", "on", 0), ("off", "off", 0), ("on", "off", 1), ("off", "on", 1),
])
def test_model_selects_goal_state_and_executor_observes_before_writing(desired, initial, click_count):
    from agent.phase3_loop import Phase3Loop
    from models.observation import Observation

    query = "让第三路参与采集" if desired == "on" else "停用第三路"

    class Model:
        def plan_operation(self, messages):
            plan = click(query)
            plan.steps[0].expected_changes[0].observed_state = desired
            plan.steps[0].skip_if = [plan.steps[0].expected_changes[0].model_copy()]
            return plan

    clicks = []
    class Observer:
        def observe_step(self, image, step, **kwargs):
            return Observation(image=image, image_size=(100, 100), components=[
                dict(target="CH3", bbox=[10, 10, 20, 20], observed_state=desired if clicks else initial, confidence=.95)])

    planner = OperationPlanner(llm=Model(), evidence=Evidence())
    result = Phase3Loop(planner, Observer()).run(query, image_provider=lambda: "frame.jpg",
            target_size=(100, 100), click_executor=clicks.append)
    assert result.status == "success" and len(clicks) == click_count


def test_model_can_leave_a_mentioned_channel_untouched():
    query = "打开测量菜单，保持通道3不变"
    plan = click(query)
    plan.goal, plan.preserve_targets = query, ["通道3"]
    plan.knowledge = Evidence().retrieve(query)
    planner = OperationPlanner()
    with pytest.raises(AgentError, match="保持不变"):
        planner._validate_model_plan(plan, context=None)
    plan.steps[0].target = "Measure"
    plan.steps[0].expected_changes = [StateExpectation(target="screen", screen_state="measurement_panel")]
    assert planner._validate_model_plan(plan, context=None).steps[0].target == "Measure"


def test_explicit_no_action_never_observes_or_clicks():
    from agent.phase3_loop import Phase3Loop
    plan = OperationPlan(goal="不用操作", operation="no_action", steps=[])
    result = Phase3Loop(None, None).run(plan.goal, initial_plan=plan, image_provider=None,
                                        click_executor=None, target_size=(100, 100))
    assert result.status == "success" and result.completed_steps == 0


def test_preparation_for_an_already_satisfied_subgoal_skips_without_claiming_menu_open():
    from agent.phase3_loop import Phase3Loop
    from models.observation import Observation

    goal = "停止显示第三路"
    desired = StateExpectation(target="CH3", observed_state="off")
    plan = OperationPlan(goal=goal, operation="device_operation", knowledge=Evidence().retrieve(goal), steps=[
        OperationStep(step_id="menu", target="CH3", action="click", instruction="进入通道设置",
                      skip_if=[desired], knowledge_record_ids=[goal],
                      expected_changes=[StateExpectation(target="screen", screen_state="channel_vertical_menu")]),
        OperationStep(step_id="disable", target="显示开关", action="click", instruction="关闭显示",
                      knowledge_record_ids=[goal], expected_changes=[desired])])
    OperationPlanner()._validate_model_plan(plan, context=None)

    class Observer:
        def observe_step(self, image, step, **kwargs):
            return Observation(image=image, image_size=(100, 100), screen_state="main_screen", components=[
                dict(target="CH3", bbox=[10, 10, 20, 20], observed_state="off", confidence=.95)])

    result = Phase3Loop(None, Observer()).run(goal, initial_plan=plan, image_provider=lambda: "frame.jpg",
                                               click_executor=pytest.fail, target_size=(100, 100))
    assert result.status == "success" and result.completed_steps == 2
