"""Offline channel-state checks. No device, camera, or external API."""
import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from agent.phase3_loop import Phase3Loop
from models.observation import ScreenRecognition
from models.operation import OperationPlan, OperationStep, StateExpectation
from models.perception import LocateResult
from perception.channel_state import review_channel
from perception.knowledge_observer import KnowledgeDrivenObserver


def candidate(**overrides):
    fields = dict(target="CH3", visible=True, selected=False, enabled=None, observed_state="unknown",
                  bbox=[380, 696, 542, 794], displayed_value="50.00mV", confidence=.95)
    fields.update(overrides)
    return LocateResult(target="CH3", found=True, image_size=(1290, 810), candidates=[fields])


def strip(tmp_path, colors):
    # Synthetic pixel patches for unit tests only.
    pixels = np.zeros((810, 1290, 3), dtype=np.uint8)
    for x, color in zip((124, 270, 416, 562), colors):
        pixels[730:755, x-4:x+4] = color
        pixels[733:741, x+35:x+80] = color
    path = tmp_path / "pixels.png"
    Image.fromarray(pixels).save(path)
    return path


GREY, YELLOW, PURPLE = (65, 105, 170), (140, 215, 64), (169, 187, 251)


@pytest.mark.parametrize("colors, expected", [
    ([YELLOW, GREY, GREY, GREY], False),
    ([YELLOW, GREY, PURPLE, GREY], True),
    ([GREY] * 4, None),
    ([(0, 0, 0)] * 4, None),
    ([(255, 255, 255)] * 4, None),
])
def test_color_review_requires_distinct_evidence_and_preserves_box(tmp_path, colors, expected):
    result = candidate()
    review_channel(None, strip(tmp_path, colors), "CH3", result, 1)
    item = result.candidates[0]
    assert item.enabled is expected and item.selected is False and item.bbox.x_min == 380
    assert result.diagnostics["channel_review"]["original_enabled"] is None


@pytest.mark.parametrize("overrides", [dict(enabled=True), dict(selected=True),
                                        dict(visible=False), dict(confidence=.45),
                                        dict(bbox=[251, 698, 384, 793])])
def test_conflicting_or_bad_detection_cannot_become_off(tmp_path, overrides):
    result = candidate(**overrides)
    review_channel(None, strip(tmp_path, [YELLOW, GREY, GREY, GREY]), "CH3", result, 1)
    assert result.candidates[0].enabled is None


def test_adjacent_and_tight_crops_are_for_state_only(tmp_path):
    path = strip(tmp_path, [GREY] * 4)
    sizes = []

    class Locator:
        def locate(self, path, target, **kwargs):
            with Image.open(path) as im:
                sizes.append(im.size)
            return candidate(bbox=[2, 2, 25, 40], enabled=False, observed_state="off", evidence=["灰色"])

    for attempt in (2, 3):
        result = candidate()
        review_channel(Locator(), path, "CH3", result, attempt)
        assert result.candidates[0].enabled is False and result.candidates[0].bbox.x_min == 380
    assert len(set(sizes)) == 2


def test_recorded_channel_images_when_available(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(root)
    audit = root / "data/perception_results/2026-12-15_18-11-39_interactive/task_001/audit"
    records = [audit / f"{n:03}_observation.json" for n in (17, 18, 19)]
    if not all(f.is_file() for f in records):
        pytest.skip("optional lab audit not available")
    frames = [json.loads(f.read_text())["data"]["observation"] for f in records]
    on = root / "data/vision_frames/screen_20261215T100402_185233Z.jpg"
    if not on.is_file() or not all(Path(o["image"]).is_file() for o in frames):
        pytest.skip("optional lab images not available")
    for o in frames:
        result = LocateResult(target="CH3", found=True, image_size=o["image_size"],
                              candidates=[{k: v for k, v in o["components"][0].items() if k != "source_record_ids"}])
        review_channel(None, o["image"], "CH3", result, 1)
        assert result.candidates[0].enabled is False

    # The later task has no after image. Use the separate earlier on-frame as
    # a positive control with an unknown response, not as a physical success.
    class Locator:
        def recognize_screen(self, path, **kwargs):
            return ScreenRecognition(screen_state="main_screen", confidence=.95)

        def locate(self, path, target, **kwargs):
            return candidate(selected=path == on)

    locator = Locator()
    locator.client = locator
    observer = KnowledgeDrivenObserver(locator, retriever=object())
    read = OperationStep(step_id="r", action="observe", target="CH3", instruction="读取",
                         read_fields=["enabled", "selected", "visible"])
    enable = OperationStep(step_id="e", action="click", target="CH3", instruction="打开",
                           expected_changes=[StateExpectation(target="CH3", enabled=True)])
    plan = OperationPlan(goal="打开CH3", operation="test", steps=[read, enable])
    inputs, actions = iter([frames[0]["image"], on]), []
    result = Phase3Loop(None, observer).run(plan.goal, initial_plan=plan, image_provider=lambda: next(inputs),
                                            click_executor=actions.append, target_size=(1290, 810))
    assert result.status == "success" and len(actions) == 1 and len(result.observations) == 2
