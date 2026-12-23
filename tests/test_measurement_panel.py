"""DHO804 panel regression tests. No network or hardware."""
import json
from pathlib import Path

import httpx
import pytest
from PIL import Image

from agent.phase3_loop import Phase3Loop
from knowledge.visual_knowledge import component_key
from models.errors import AgentError
from models.observation import ScreenRecognition
from models.operation import KnowledgeSummary, OperationPlan
from perception.component_locator import ComponentLocator
from perception.knowledge_observer import KnowledgeDrivenObserver
from perception.measurement_panel import Panel
from perception.vlm_client import Qwen3VLClient
from planning.operation_planner import OperationPlanner
from planning.prompt_context import compact_feedback


ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "data/perception_results/2026-12-16_17-22-05_interactive"


def audit(t, n):
    path = next((RUN / f"task_{t:03d}" / "audit").glob(f"{n:03d}_*.json"), None)
    if not path:
        pytest.skip("Optional Dec 16 lab audit unavailable")
    return json.loads(path.read_text(encoding="utf-8"))["data"]


def photo(n):
    path = ROOT / audit(2, n)["observation"]["image"]
    if not path.is_file():
        pytest.skip("Optional Dec 16 photo unavailable")
    return path


@pytest.mark.parametrize("name,expected", [
    ("屏幕下方的CH3通道状态标签", "CH3"),
    ("测量面板顶部的“水平”页签", "Horizontal"),
    ("水平测量页的“信源A”下拉选择框", "MeasurementSource"),
    ("水平测量页的“周期”测量项", "Period"),
    ("垂直测量页的‘幅度值’测量项", "Amplitude"),
    ("测量面板中的“上升时间”测量项", "上升时间"),
])
def test_scoped_names_keep_button_and_readout_distinct(name, expected):
    assert component_key(name) == component_key(expected)
    for unrelated in ["右侧结果栏中的“周期”测量结果", "周期有效值", "信源B下拉框",
                      "光标菜单的信源A下拉框", "MeasurementSourceOption:CH3"]:
        assert component_key(unrelated) != component_key(expected)


def test_repair_is_bounded_and_does_not_assign_citations():
    class Corpus:
        def retrieve(self, query):
            return [KnowledgeSummary(id="D", record_type="manual_text", description="原文")]

    calls = []

    class Model:
        def plan_operation(self, messages):
            calls.append(messages)
            return OperationPlan(goal="测试", operation="test", steps=[
                dict(step_id=sid, action="click", target=name, instruction="操作",
                     expected_changes=[dict(target="@self", selected=True)])
                for sid, name in [("S1", "信源A下拉框"), ("S5", "水平页签")]])

    with pytest.raises(AgentError, match="有效的本次手册引用"):
        OperationPlanner(llm=Model(), evidence=Corpus()).plan("测试")
    assert len(calls) == 2
    assert all(key in calls[1][-1]["content"] for key in ["S1 MeasurementSource", "S5 Horizontal"])


def test_recorded_plan_binds_targets_and_rechecks_source():
    plan = OperationPlan.model_validate(audit(2, 11))
    plan.knowledge = [KnowledgeSummary.model_validate(x) for x in audit(2, 7)["evidence"]]
    OperationPlanner()._validate_model_plan(plan)
    assert [s.target for s in plan.steps[:4]] == ["CH3", "Horizontal", "MeasurementSource", "Period"]
    assert plan.steps[-1].target != "Period"
    guard, = plan.steps[3].preconditions
    assert (guard.target, guard.displayed_value, guard.expanded) == ("MeasurementSource", "CH3", False)


def test_recorded_scene_does_not_pass_spurious_open_or_value_to_planner(monkeypatch):
    record = audit(1, 2)
    path = ROOT / record["image"]
    if not path.is_file():
        pytest.skip("Optional Dec 16 initial image unavailable")
    observer = KnowledgeDrivenObserver(None)
    original = ScreenRecognition.model_validate(record["metadata"]["screen_evidence"])
    monkeypatch.setattr(observer, "_recognize_screen", lambda *args, **kwargs: original)
    scene = observer.observe_scene(path).model_dump(mode="json")
    assert scene["metadata"]["raw_screen_caption"]["visible_components"] == original.visible_components
    feedback = compact_feedback(scene)["metadata"]
    assert "raw_screen_caption" not in feedback
    assert "列表收起" in feedback["screen_evidence"]["visible_components"][0]
    assert "CH1" not in str(feedback)


def test_scoped_search_keeps_original_goal_and_filters_shorter_parameter_name():
    class Corpus:
        def retrieve(self, query):
            return [KnowledgeSummary(id=query, record_type="manual_text")]

    initial = {"initial_observation": {"screen_state": "measurement_vertical"}}
    planner = OperationPlanner(evidence=Corpus())
    for name in ["周期", "周期有效值", "上升时间"]:
        goal = "打开模拟通道并测量其" + name
        session = planner.initial_retrieval(goal, needs=[], context=initial)
        assert [g["query"] for g in session.groups] == [goal, "选择测量参数 " + name]


def test_recorded_source_popup_and_unintended_other_item():
    for n in [25, 26, 41, 42, 49, 50, 57]:
        panel = Panel.inspect(photo(n))
        assert panel.expanded is False and panel.header_color == "CH3"
        assert len(panel.centers) == 6
        assert 370 <= panel.centers[0] < 390 and 470 <= panel.centers[1] < 495
        assert panel.focus == (0 if n in (25, 26) else 2)
    for n in [33, 34]:
        panel = Panel.inspect(photo(n))
        assert panel.expanded and panel.rows == ["CH1", "CH2", "CH3", "CH4"]
        assert not panel.centers
        assert not ComponentLocator(None).locate(photo(n), "Period").found


def client_for(replies):
    responses = iter(replies)

    def respond(request):
        parts = json.loads(request.content)["messages"][0]["content"]
        target, bbox, extra = next(responses)
        if target == "Period":
            assert len(parts) == 3 and "tile_label" in parts[-1]["text"]
        reply = dict(found=True, target=target, coordinate_mode="normalized_1000",
                     candidates=[dict(target=target, visible=True, confidence=.95,
                                      evidence=["模拟局部读图"], bbox=bbox, **extra)])
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply)}}]})

    return Qwen3VLClient(api_key="test", base_url="https://mock.invalid", model="test",
                         transport=httpx.MockTransport(respond))


def test_header_value_and_list_option_have_separate_images_and_coordinates():
    header, option = "MeasurementSource", "MeasurementSourceOption:CH3"
    box = [370, 230, 927, 840]
    vlm = client_for([
        (header, box, dict(displayed_value="CH1", expanded=False)),
        (header, box, dict(displayed_value="CH3", expanded=False)),
        (header, box, dict(displayed_value="CH3", expanded=False)),
        (option, [30, 515, 480, 730], dict(displayed_value="CH3")),
        (option, [30, 40, 480, 230], dict(displayed_value="CH3")),
    ])
    loc = ComponentLocator(vlm)
    try:
        assert not loc.locate_selection(photo(26), header).found
        closed = loc.locate_selection(photo(26), header).candidates[0]
        assert not closed.expanded and closed.displayed_value == "CH3"
        opened = loc.locate_selection(photo(33), header).candidates[0]
        assert opened.expanded and 690 < opened.bbox.x_min < 710
        choice = loc.locate(photo(33), option).candidates[0]
        assert 350 < choice.bbox.y_min < 365 and choice.bbox.y_max < 410
        assert not loc.locate(photo(33), option).found
        assert not loc.locate(photo(26), option).found
    finally:
        vlm.http.close()


def test_tile_crop_coordinate_guard_and_misclick_stop(tmp_path, monkeypatch):
    path = tmp_path / "frame.png"
    Image.new("RGB", (1290, 810)).save(path)
    layout = Panel("measurement_horizontal", False, "CH3", [], [380, 482, 584, 685, 787, 889], 0)
    monkeypatch.setattr(Panel, "inspect", lambda _: layout)
    vlm = client_for([("Period", [60, 85, 930, 915], dict(tile_label=label, item_style="normal"))
                      for label in ("频率", None, "周期", "周期")])
    locator = ComponentLocator(vlm)
    try:
        assert not locator.locate(path, "Period").found
        assert not locator.locate(path, "Period").found
        observer = KnowledgeDrivenObserver(locator)
        monkeypatch.setattr(observer, "_recognize_screen", lambda _: None)
        plan = OperationPlan(goal="检查", operation="test", steps=[
            dict(step_id="S1", target="Period", action="click", instruction="打开周期",
                 expected_changes=[dict(target="Period", selected=True)])])
        clicks = []

        def simulated_click(action):
            clicks.append(action["point"])
            monkeypatch.setattr(Panel, "inspect", lambda _: Panel(**{**vars(layout), "focus": 2}))

        result = Phase3Loop(None, observer).run(
            plan.goal, initial_plan=plan, image_provider=lambda: path,
            click_executor=simulated_click, target_size=(1290, 810))
        assert len(clicks) == 1 and 378 <= clicks[0]["x"] <= 382
        assert result.status == "needs_observation" and "上升时间" in result.message
    finally:
        vlm.http.close()
