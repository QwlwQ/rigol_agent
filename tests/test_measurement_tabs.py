"""Offline checks for measurement navigation. No camera, API or ROS calls."""
import json
from pathlib import Path

import numpy as np
import pytest

from agent.phase3_loop import Phase3Loop
from execution.state_validator import StateValidator
from models.observation import Observation
from models.operation import OperationPlan, OperationStep, StateExpectation
from perception import measurement_tabs


VERTICAL = "measurement_vertical"
HORIZONTAL = "measurement_horizontal"


def frame(page, selected, *, items=(), confidence=.95):
    return Observation(
        image="not-on-disk.jpg", image_size=(1290, 810), screen_state=page,
        components=[] if selected is None else [
            dict(target="Horizontal", selected=selected, visible=True, confidence=confidence, bbox=[540, 116, 740, 155])],
        metadata={"screen_evidence": {"screen_state": page, "confidence": .95, "measurement_items": list(items)}})


def navigation(split=False):
    conditions = [StateExpectation(target="Horizontal", selected=True, screen_state=HORIZONTAL)]
    if split:
        conditions = [StateExpectation(target="Horizontal", selected=True),
                      StateExpectation(target="screen", screen_state=HORIZONTAL)]
    return OperationPlan(goal="切换水平", operation="measurement", steps=[
        OperationStep(step_id="switch", target="Horizontal", action="click", instruction="切换分类",
                      expected_changes=conditions, skip_if=conditions)])


def replay(plan, observations):
    frames = iter(observations)
    clicks, events = [], []

    class Observer:
        def observe_step(self, path, step, **kwargs):
            return next(frames)

    class Planner:
        def plan(self, *args, **kwargs):
            pytest.fail("Conflicting evidence must not cause a replan")

    result = Phase3Loop(Planner(), Observer()).run(
        plan.goal, initial_plan=plan, image_provider=lambda: None, target_size=(1290, 810),
        click_executor=clicks.append, progress=events.append)
    return result, clicks, events


@pytest.mark.parametrize("split", [False, True])
def test_unresolved_disagreement_never_repeats_motion(split):
    frames = [frame(VERTICAL, False), frame(VERTICAL, True), frame(VERTICAL, True)]
    result, clicks, events = replay(navigation(split), frames)
    assert result.status == "needs_observation" and len(clicks) == 1 and not result.replans
    assert any("证据冲突" in e for e in events)
    assert StateValidator().evaluate({"screen_state": HORIZONTAL}, frame(VERTICAL, True)) is None


def test_conflict_can_clear_on_a_fresh_frame_without_retrying_the_click():
    result, clicks, _ = replay(navigation(), [
        frame(VERTICAL, False), frame(VERTICAL, True), frame(HORIZONTAL, True)])
    assert result.status == "success" and len(clicks) == 1


def test_tab_says_unselected_but_current_page_is_already_horizontal():
    result, clicks, _ = replay(navigation(), [frame(HORIZONTAL, False) for _ in range(3)])
    assert result.status == "needs_observation" and not clicks


@pytest.mark.parametrize("center,page", [(.34, VERTICAL), (.50, HORIZONTAL), (.66, "measurement_other")])
def test_underline_must_be_thin_and_unique(center, page):
    mask = np.zeros((24, 1000), dtype=bool)
    assert measurement_tabs._score_strip(mask, 4)[0] is None
    x = round(center * 1000)
    mask[9:12, x-75:x+75] = True
    assert measurement_tabs._score_strip(mask, 4)[0] == page
    mask[9:12, 260:740] = True
    assert measurement_tabs._score_strip(mask, 4)[0] is None
    mask.fill(False)
    mask[:, x-75:x+75] = True
    assert measurement_tabs._score_strip(mask, 4)[0] is None


def test_confirmed_navigation_misses_still_allow_three_attempts():
    result, clicks, _ = replay(navigation(), [frame(VERTICAL, False) for _ in range(5)] + [frame(HORIZONTAL, True)])
    assert result.status == "success" and len(clicks) == 3


def test_underline_needs_corroboration_and_preserves_original_evidence(monkeypatch):
    monkeypatch.setattr(measurement_tabs, "_underline", lambda image: (HORIZONTAL, {}))
    review = measurement_tabs.review_measurement_tabs
    assert review(frame(VERTICAL, None)).tab_conflict
    assert review(frame(VERTICAL, True, confidence=.4)).tab_conflict
    assert review(frame(VERTICAL, True, items=["最大值", "峰峰值"])).tab_conflict
    assert review(frame(VERTICAL, None, items=["周期有效值", "频率"])).tab_conflict
    assert review(frame("main_screen", None)).screen_state == "main_screen"
    assert review(frame(VERTICAL, None, items=["周期", "正脉宽"])).screen_state == HORIZONTAL
    result = review(frame(VERTICAL, True))
    assert result.screen_state == HORIZONTAL
    assert result.metadata["screen_evidence"]["screen_state"] == VERTICAL
    assert result.metadata["measurement_tab_review"]["decision"] == "corrected"


def test_recorded_horizontal_navigation_when_local_session_is_available(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    audit = root / "data/perception_results/2026-12-15_16-22-32_interactive/task_001/audit"
    if not (audit / "041_observation.json").is_file():
        pytest.skip("Optional original lab frames are not part of the checkout")
    monkeypatch.chdir(root)
    records = [json.loads((audit / f"{n:03}_observation.json").read_text())["data"]["observation"]
               for n in (15, 25, 26, 33, 34, 41)]
    if not all(Path(r["image"]).is_file() for r in records):
        pytest.skip("Original image files have been archived")
    plan = OperationPlan.model_validate(json.loads((audit / "014_validated_plan.json").read_text())["data"]["plan"])
    # Only the category switch was recorded. The full goal requires a later
    # CH3 period reading, which these six frames cannot verify.
    plan = plan.model_copy(update={"steps": plan.steps[:1], "goal_conditions": []})
    reviewed = [measurement_tabs.review_measurement_tabs(Observation.model_validate(d)) for d in records]
    assert [o.screen_state for o in reviewed] == [VERTICAL] + [HORIZONTAL] * 5
    result, clicks, _ = replay(plan, [Observation.model_validate(d) for d in records])
    assert result.status == "success" and len(clicks) == 1 and len(result.observations) == 2


@pytest.mark.parametrize(("target", "page", "items", "x", "expected"), [
    ("Horizontal", VERTICAL, ["最大值", "最小值"], 645, False),
    ("Horizontal", HORIZONTAL, ["周期", "频率"], 645, True),
    ("Vertical", HORIZONTAL, ["周期", "频率"], 436, False),
    ("Other", "measurement_other", ["相位", "延迟"], 850, True),
])
def test_page_grid_and_unique_stroke_resolve_only_tab_selection(monkeypatch, target, page, items, x, expected):
    monkeypatch.setattr(measurement_tabs, "_underline", lambda _: (page, {}))
    o = frame(page, not expected, items=items)
    c = o.components[0]
    c.target = target
    c.bbox = type(c.bbox).model_validate([x - 42, 110, x + 42, 145])
    raw_box = c.bbox.model_dump()
    measurement_tabs.review_measurement_tabs(o)
    assert not o.tab_conflict and o.screen_state == page and c.selected is expected
    assert c.bbox.model_dump() == raw_box
    review = o.metadata["measurement_tab_review"]
    assert review["decision"] == "corrected"
    assert review["tab_updates"][0]["original_selected"] is not expected


@pytest.mark.parametrize("problem", ["missing_grid", "wrong_grid", "duplicate", "hidden", "visibility_unknown", "wrong_box",
                                      "low_page", "low_tab", "bad_line"])
def test_conflicts_without_reliable_corroboration_block_motion(monkeypatch, problem):
    line = None if problem == "bad_line" else VERTICAL
    monkeypatch.setattr(measurement_tabs, "_underline", lambda _: (line, {}))
    items = {"missing_grid": [], "wrong_grid": ["周期", "频率"]}.get(problem, ["最大值", "最小值"])
    o = frame(VERTICAL, True, items=items)
    if problem == "duplicate":
        o.components.append(o.components[0].model_copy(deep=True))
    if problem == "hidden":
        o.components[0].visible = False
    if problem == "visibility_unknown":
        o.components[0].visible = None
    if problem == "wrong_box":
        o.components[0].bbox = type(o.components[0].bbox).model_validate([590, 414, 715, 448])
    if problem == "low_page":
        o.metadata["screen_evidence"]["confidence"] = .5
    if problem == "low_tab":
        o.components[0].confidence = .5
    result, clicks, _ = replay(navigation(), [o.model_copy(deep=True) for _ in range(3)])
    assert result.status == "needs_observation" and not clicks


def test_recorded_dec16_horizontal_conflict_with_separate_dec15_after_control(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(root)
    runs = root / "data/perception_results"
    audit = runs / "2026-12-16_16-57-16_interactive/task_001/audit"
    older = runs / "2026-12-15_16-22-32_interactive/task_001/audit/025_observation.json"
    if not (audit / "034_observation.json").exists() or not older.exists():
        pytest.skip("Optional lab sessions unavailable")

    def load(path):
        return json.loads(path.read_text(encoding="utf-8"))["data"]

    plan = OperationPlan.model_validate(load(audit / "012_validated_plan.json")["plan"])
    plan = plan.model_copy(update={"steps": [plan.steps[2]], "goal_conditions": []})
    for n in (32, 33, 34):
        before = Observation.model_validate(load(audit / f"{n:03}_observation.json")["observation"])
        after = Observation.model_validate(load(older)["observation"])
        if not all(Path(o.image).is_file() for o in (before, after)):
            pytest.skip("Archived images unavailable")
        # Replay the unreviewed model answers, not the old conflict verdict.
        assert before.metadata.pop("measurement_tab_review")["decision"] == "conflict"
        before.screen_state = before.metadata["screen_evidence"]["screen_state"]
        raw = before.metadata["perception_calls"][0]["model_response"]["candidates"][0]
        box = before.components[0].bbox.model_copy()
        result, clicks, log = replay(plan, [before, after])
        assert before.components[0].selected is False and raw["selected"] is True
        assert before.components[0].bbox == box and before.screen_state == VERTICAL
        assert any("Horizontal.selected True → False" in event for event in log)
        assert result.status == "success" and len(clicks) == 1 and after.screen_state == HORIZONTAL


@pytest.mark.parametrize(("style", "focus", "result", "source", "expected"), [
    ("unknown", True, False, None, None),
    ("unknown", False, False, None, None),
    ("lighter", False, False, None, True),
    ("normal", True, False, None, False),
    ("unknown", False, True, "CH3", True),
    ("unknown", True, True, "CH1", None),
    ("normal", False, True, "CH3", None),
    ("normal", False, True, None, None),
])
def test_measurement_item_membership_is_independent_of_focus(style, focus, result, source, expected):
    from perception.vlm_client import _normalize_payload

    raw = dict(bbox=[10, 12, 100, 80], confidence=.95, focused=focus, item_style=style,
               result_entry=result, panel_source="CH3", result_source=source, evidence=["同帧核对"])
    component = _normalize_payload({"candidates": [raw]}, "Period", 1290, 810,
                                   measurement_item=True)["candidates"][0]
    assert component["focused"] is focus and component["selected"] is expected
    assert component["observed_state"] == {True: "on", False: "off", None: "unknown"}[expected]


def test_reopening_panel_resets_category_not_measurement_membership(monkeypatch):
    from perception.target_knowledge import TargetKnowledge
    from planning.operation_planner import OperationPlanner

    assert TargetKnowledge().is_measurement_item("上升时间")
    assert not TargetKnowledge().is_measurement_item("周期测量结果")
    payload = json.loads(OperationPlanner.manual_prompt("检查", [])[1]["content"])
    assert "默认回到垂直页" in payload["panel_behavior"] and "保留" in payload["panel_behavior"]
    seq = iter([VERTICAL, HORIZONTAL, HORIZONTAL])
    monkeypatch.setattr(measurement_tabs, "_underline", lambda _: (next(seq), {}))
    plan = navigation()
    plan.steps.append(OperationStep(step_id="item", target="Period", action="click", instruction="加入周期",
        expected_changes=[StateExpectation(target="Period", selected=True)]))
    # Reopening starts on Vertical. A previously activated period is still lighter
    # on returning to Horizontal, even though a different item has focus.
    item = frame(HORIZONTAL, True, items=["周期", "频率"])
    item.components[0].target = "Period"
    item.components[0].focused = False
    result, clicks, _ = replay(plan, [frame(VERTICAL, True, items=["最大值", "最小值"]),
                                      frame(HORIZONTAL, False, items=["周期", "频率"]), item])
    assert result.status == "success" and result.completed_steps == 2 and len(clicks) == 1
    assert item.components[0].selected and not item.components[0].focused
