from knowledge.retrieval.knowledge_retriever import KnowledgeRetriever
from models.operation import OperationPlan
from models.operation import OperationStep, StateExpectation
from models.observation import Observation
from agent.phase3_loop import Phase3Loop
import httpx
from PIL import Image
from perception.vlm_client import Qwen3VLClient
from perception.target_knowledge import TargetKnowledge
from planning.operation_planner import OperationPlanner
from perception.knowledge_observer import KnowledgeDrivenObserver
from perception.component_locator import ComponentLocator
from models.perception import LocateResult


def test_channel_activation_ends_on_verified_channel_and_preserves_explicit_page_goals():
    class Model:
        def plan_operation(self, _messages):
            return OperationPlan(goal="打开模拟通道3", operation="device_operation", steps=[
                OperationStep(
                    step_id="1", target="CH3", action="click", instruction="开启 CH3",
                    expected_changes=[
                        StateExpectation(target="CH3", observed_state="on", screen_state="main_screen"),
                        StateExpectation(target="screen", screen_state="main_screen"),
                    ],
                )
            ])

    class Observer:
        states = iter([("main_screen", "off"), ("measurement_vertical", "on")])

        def observe_step(self, image, step, **kwargs):
            screen, state = next(self.states)
            return Observation(image=image, image_size=(100, 80), screen_state=screen, components=[
                {"target": step.target, "bbox": [1, 1, 10, 10], "observed_state": state, "confidence": 0.95}
            ])

    planner = OperationPlanner(llm=Model())
    plan = planner.plan("打开模拟通道3")
    assert plan.steps[0].expected_changes == [StateExpectation(target="CH3", observed_state="on")]
    clicks = []
    result = Phase3Loop(planner, Observer()).run(
        plan.goal, image_provider=lambda: "frame.jpg", click_executor=clicks.append,
        target_size=(100, 80), initial_plan=plan,
    )
    assert (result.status, len(clicks), len(result.observations)) == ("success", 1, 2)
    explicit = planner.plan("打开模拟通道3并返回主界面")
    assert not Phase3Loop(planner, Observer())._expected_present(explicit.steps[0], result.observations[-1])


def test_channel_card_description_matches_draft_but_menu_stays_separate():
    class Model:
        def plan_operation(self, _messages):
            return OperationPlan(goal="打开模拟通道3", operation="device_operation", steps=[
                OperationStep(step_id="1", target="CH3 通道卡片（屏幕底部通道栏）", action="click",
                              instruction="开启 CH3", expected_changes=[
                                  StateExpectation(target="CH3 通道卡片", observed_state="on")]),
                OperationStep(step_id="2", target="CH3 垂直菜单", action="click",
                              instruction="打开菜单", expected_changes=[
                                  StateExpectation(target="screen", screen_state="channel_vertical_menu")]),
            ])

    plan = OperationPlanner(llm=Model()).plan("打开模拟通道3")
    assert [step.target for step in plan.steps] == ["CH3", "CH3 垂直菜单"]
    assert plan.steps[0].expected_changes == [StateExpectation(target="CH3", observed_state="on")]


def test_invalid_model_plan_gets_one_schema_repair():
    import json
    from agent.llm import LLMClient

    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        content = {"goal": "打开通道3", "operation": "device_operation", "steps": []}
        if len(requests) == 2:
            content["steps"] = [{"step_id": "1", "target": "CH3", "action": "click", "instruction": "开启 CH3"}]
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps(content, ensure_ascii=False)}}]})

    llm = LLMClient(model="test", api_key="test", transport=httpx.MockTransport(respond))
    try:
        plan = llm.plan_operation([{"role": "user", "content": "打开通道3"}])
    finally:
        llm.close()
    assert plan.steps[0].target == "CH3" and len(requests) == 2
    assert "steps" in requests[1]["messages"][-1]["content"][0]["text"]


def test_operation_planner_sends_retrieved_knowledge_to_llm():
    class FakeLLM:
        model = "deepseek-test"

        def __init__(self):
            self.messages = None

        def plan_operation(self, messages):
            self.messages = messages
            return OperationPlanner().plan("测量 CH2 的峰峰值", use_llm=False)

    llm = FakeLLM()
    OperationPlanner(llm=llm).plan("测量 CH2 的峰峰值", use_llm=True)
    payload = llm.messages[-1]["content"]
    assert "select_measurement_parameters" in payload
    assert "peak_to_peak" in payload


def test_observer_can_use_targets_from_final_operation_plan():
    base_plan = KnowledgeRetriever().observation_plan("测量通道3的频率值")
    selected = KnowledgeDrivenObserver._plan_from_targets(base_plan, ["CH3", "Source", "CH3", "Frequency"])
    assert [item.target for item in selected.targets] == ["CH3", "Source", "Frequency"]


def test_operation_planner_preserves_explicit_channel_when_llm_omits_it():
    class FakeLLM:
        def plan_operation(self, _messages):
            return OperationPlan(
                goal="测量通道3的周期",
                operation="measurement",
                steps=[OperationStep(
                    step_id="step-1", target="Measure", action="click",
                    instruction="打开测量面板",
                )],
            )

    plan = OperationPlanner(llm=FakeLLM()).plan("测量通道3的周期", use_llm=True)
    assert plan.steps[0].target == "CH3"


def test_non_observation_replan_restores_click_action_when_llm_returns_observe():
    class FakeLLM:
        def plan_operation(self, _messages):
            return OperationPlan(
                goal="打开模拟通道 CH1 到 CH4",
                operation="device_operation",
                steps=[OperationStep(
                    step_id="step-1", target="CH3", action="observe",
                    instruction="观察 CH3 状态",
                )],
            )

    plan = OperationPlanner(llm=FakeLLM()).plan("打开模拟通道 CH1 到 CH4", use_llm=True)
    assert plan.operation == "device_operation"
    assert all(step.action == "click" for step in plan.steps)


def test_llm_plan_discards_natural_language_screen_state_values():
    class FakeLLM:
        def plan_operation(self, _messages):
            return OperationPlan(
                goal="打开通道3",
                operation="device_operation",
                steps=[OperationStep(
                    step_id="step-1",
                    target="CH3",
                    action="click",
                    instruction="点击 CH3",
                    preconditions=[StateExpectation(
                        target="CH3",
                        observed_state="off",
                        screen_state="底部通道栏可见 CH3 卡片",
                    )],
                    expected_changes=[StateExpectation(
                        target="CH3",
                        observed_state="on",
                        screen_state="底部 CH3 通道卡片出现紫色开启标识",
                    )],
                )],
            )

    plan = OperationPlanner(llm=FakeLLM()).plan("打开通道3", use_llm=True)
    assert plan.steps[0].expected_changes[0].screen_state is None
    assert plan.steps[0].preconditions[0].screen_state is None


def test_replan_resumes_after_last_verified_step_without_reobserving_it():
    steps = [
        OperationStep(
            step_id=str(number),
            target=f"CH{number}",
            action="click",
            instruction=f"点击 CH{number}",
            preconditions=[StateExpectation(target=f"CH{number}", observed_state="off")],
            expected_changes=[StateExpectation(target=f"CH{number}", observed_state="on")],
        )
        for number in range(1, 4)
    ]
    plan = OperationPlan(goal="打开 CH1 到 CH3", operation="device_operation", steps=steps)

    class Planner:
        def __init__(self):
            self.calls = 0

        def plan(self, _goal, context=None, use_llm=True):
            self.calls += 1
            return plan

    class Observer:
        def __init__(self):
            self.current = {"CH1": "off", "CH2": "off", "CH3": "off"}
            self.target_order = []

        def observe_step(self, _image, step, **kwargs):
            self.target_order.append(step.target)
            return Observation(
                image="current.jpg",
                image_size=(100, 80),
                components=[{
                    "target": step.target,
                    "bbox": [1, 1, 10, 10],
                    "observed_state": self.current[step.target],
                    "confidence": 0.9,
                }],
            )

    planner = Planner()
    observer = Observer()
    clicks = []

    def click(action):
        clicks.append(action)
        if len(clicks) == 1:
            observer.current["CH1"] = "on"
        elif len(clicks) >= 5:
            observer.current["CH2"] = "on"
            if len(clicks) >= 6:
                observer.current["CH3"] = "on"

    result = Phase3Loop(planner, observer, max_replans=1).run(
        "打开 CH1 到 CH3",
        image_provider=lambda: "current.jpg",
        click_executor=click,
        target_size=(100, 80),
    )
    assert result.status == "success"
    assert result.replans == 1
    assert observer.target_order.count("CH1") == 2
    assert observer.target_order[-4:] == ["CH2", "CH2", "CH3", "CH3"]


def test_llm_planner_does_not_replace_manual_hardware_boundary():
    class FakeLLM:
        def plan_operation(self, _messages):
            raise AssertionError("manual hardware tasks must not call the text planner")

    plan = OperationPlanner(llm=FakeLLM()).plan("旋转水平 SCALE 旋钮", use_llm=True)
    assert plan.requires_manual_completion is True


def test_operation_plan_contains_stateful_click_steps():
    plan = OperationPlanner().plan("测量 CH2 的峰峰值", use_llm=False)
    assert isinstance(plan, OperationPlan)
    assert [step.target for step in plan.steps] == ["CH2", "Measure", "Vertical", "Peak-to-Peak"]
    assert plan.steps[0].condition == "observed_state == off"
    assert plan.steps[0].expected_changes[0].observed_state == "on"
    assert plan.steps[1].expected_changes[0].screen_state == "measurement_panel"
    assert {item.id for item in plan.knowledge} >= {"select_measurement_parameters", "peak_to_peak"}
    measure_step = plan.steps[1]
    assert measure_step.preconditions[0].screen_state == "main_screen"
    assert measure_step.condition == "screen_state != measurement_panel"


def test_amplitude_is_a_distinct_vertical_measurement_target():
    plan = KnowledgeRetriever().observation_plan("测量当前通道的幅度值")
    assert [item.target for item in plan.targets] == ["Measure", "Vertical", "Amplitude"]


def test_chinese_channel_request_generates_channel_and_measure_targets():
    plan = KnowledgeRetriever().observation_plan("打开通道2,打开测量界面")
    assert [item.target for item in plan.targets] == ["CH2", "Measure"]


def test_channel_range_expands_to_four_ordered_channel_steps():
    observation = KnowledgeRetriever().observation_plan("先后打开模拟通道 CH1 到 CH4")
    assert [item.target for item in observation.targets] == ["CH1", "CH2", "CH3", "CH4"]

    plan = OperationPlanner().plan("先后打开模拟通道 CH1 到 CH4", use_llm=False)
    assert [step.target for step in plan.steps] == ["CH1", "CH2", "CH3", "CH4"]
    assert [item.target for item in plan.steps[3].preconditions] == ["CH4", "CH1", "CH2", "CH3"]


def test_unsupported_physical_operation_becomes_manual_step():
    plan = OperationPlanner().plan("旋转水平 SCALE 旋钮", use_llm=False)
    assert plan.requires_manual_completion is True
    assert plan.steps[0].action == "manual"
    assert "手动完成" in plan.steps[0].instruction


def test_vertical_controls_are_not_mapped_to_measurement_vertical():
    observation = KnowledgeRetriever().observation_plan("设置通道1的垂直档位还有偏移")
    assert [item.target for item in observation.targets] == ["CH1", "VerticalScale", "VerticalPosition"]


def test_ambiguous_vertical_control_request_requires_method_confirmation():
    plan = OperationPlanner().plan("设置通道1的垂直档位还有偏移", use_llm=False)
    assert plan.clarification_required is True
    assert plan.steps[0].action == "manual"
    assert "前面板旋钮" in plan.clarification_question


def test_touchscreen_vertical_settings_open_channel_menu_before_controls():
    plan = OperationPlanner().plan(
        "设置通道1的垂直档位还有偏移，通过触摸屏菜单设置",
        use_llm=False,
    )
    assert [step.target for step in plan.steps] == [
        "CH1", "CH1", "VerticalScaleControl", "VerticalPositionControl",
    ]
    assert plan.steps[1].expected_changes[0].screen_state == "channel_vertical_menu"
    assert plan.steps[2].preconditions[0].screen_state == "channel_vertical_menu"


def test_operation_summaries_are_compact():
    summaries = KnowledgeRetriever().operation_summaries("测量 CH2 的峰峰值", limit=5)
    assert len(summaries) <= 5
    assert all(not item.source_pages or isinstance(item.source_pages[0], int) for item in summaries)
    assert all(len(item.description) <= 320 for item in summaries)


def test_phase3_loop_skips_already_satisfied_conditional_click():
    plan = OperationPlan(
        goal="打开 CH2", operation="device_operation", steps=[OperationStep(
            step_id="1", target="CH2", action="click", instruction="点击 CH2",
            condition="observed_state == off",
            preconditions=[StateExpectation(target="CH2", observed_state="off")],
            expected_changes=[StateExpectation(target="CH2", observed_state="on")],
        )],
    )

    class Planner:
        def plan(self, _):
            return plan

    class Observer:
        def observe_step(self, image, step, **kwargs):
            return Observation(image=str(image), image_size=(100, 80), components=[
                {"target": step.target, "bbox": [1, 1, 10, 10], "observed_state": "on", "confidence": 0.9}
            ])

    clicks = []
    result = Phase3Loop(Planner(), Observer()).run(
        "打开 CH2", image_provider=lambda: "current.jpg",
        click_executor=clicks.append, target_size=(100, 80),
    )
    assert result.status == "success"
    assert result.completed_steps == 1
    assert clicks == []


def test_phase3_loop_returns_structured_failure_when_click_fails():
    plan = OperationPlan(
        goal="打开 CH2", operation="device_operation", steps=[OperationStep(
            step_id="1", target="CH2", action="click", instruction="点击 CH2",
            expected_changes=[StateExpectation(target="CH2", observed_state="on")],
        )],
    )

    class Planner:
        def plan(self, _):
            return plan

    class Observer:
        def observe_step(self, image, step, **kwargs):
            return Observation(image=str(image), image_size=(100, 80), components=[
                {"target": step.target, "bbox": [1, 1, 10, 10], "observed_state": "off", "confidence": 0.9}
            ])

    def failing_click(_action):
        raise RuntimeError("设备连接断开")

    result = Phase3Loop(Planner(), Observer()).run(
        "打开 CH2", image_provider=lambda: "current.jpg",
        click_executor=failing_click, target_size=(100, 80),
    )
    assert result.status == "failed"
    assert result.completed_steps == 0
    assert "点击执行失败" in result.message
    assert result.replans == 0


def test_vision_cancel_must_follow_matching_point_ack():
    from types import SimpleNamespace
    from execution.ros2_click_executor import Ros2ClickExecutor

    executor = Ros2ClickExecutor.__new__(Ros2ClickExecutor)
    executor._point_ack = "[Vision Srv] 已定位屏幕坐标:(464,745),"
    executor._vision_acknowledged = False
    executor._vision_error = None
    cancel = "[Vision Srv] 屏幕深度平面异常，本次动作已取消：Screen normal exceeds the 45 degree tilt limit."
    for note in ("[Vision Srv] 已定位屏幕坐标:(10,20), 等待机械臂移动到指定位置", cancel):
        executor._info_callback(SimpleNamespace(data=note))
    assert executor._vision_error is None
    for note in (executor._point_ack + " 等待机械臂移动到指定位置", cancel):
        executor._info_callback(SimpleNamespace(data=note))
    assert executor._vision_error == cancel


def test_qwen_common_1000_bbox_is_mapped_to_original_pixels(tmp_path, monkeypatch):
    image = tmp_path / "screen.jpg"
    Image.new("RGB", (1290, 810)).save(image)
    monkeypatch.setenv("QWEN_VL_COORDINATE_MODE", "normalized_1000")

    def handler(_request):
        return httpx.Response(200, json={"choices": [{"message": {"content": (
            '{"found":true,"target":"Amplitude","image_size":[1290,810],'
            '"candidates":[{"bbox":[650,440,730,530],"confidence":0.9}]}'
        )}}]})

    client = Qwen3VLClient(api_key="test", base_url="http://test/v1", model="test", transport=httpx.MockTransport(handler))
    result = client.locate(image, "Amplitude")
    client.close()
    box = result.candidates[0].bbox
    assert round(box.x_min, 1) == 838.5
    assert round(box.x_max, 1) == 941.7


def test_qwen_does_not_accept_dark_card_as_channel_off(tmp_path):
    image = tmp_path / "screen.jpg"
    Image.new("RGB", (1290, 810)).save(image)

    def handler(_request):
        return httpx.Response(200, json={"choices": [{"message": {"content": (
            '{"found":true,"target":"CH2","image_size":[1290,810],'
            '"candidates":[{"bbox":[190,850,310,980],"confidence":0.95,'
            '"observed_state":"off","evidence":["卡片主体呈深灰/黑色背景",'
            '"整体无浅蓝色/青色填充"]}]} '
        )}}]})

    client = Qwen3VLClient(
        api_key="test",
        base_url="http://test/v1",
        model="test",
        transport=httpx.MockTransport(handler),
    )
    result = client.locate(image, "CH2")
    client.close()
    assert result.candidates[0].observed_state == "unknown"
    assert "系统校验" in result.candidates[0].evidence[-1]


def test_qwen_measure_bbox_from_reported_1000_coordinates_maps_to_top_right(tmp_path, monkeypatch):
    image = tmp_path / "screen.jpg"
    Image.new("RGB", (1290, 810)).save(image)
    monkeypatch.delenv("QWEN_VL_COORDINATE_MODE", raising=False)

    def handler(_request):
        return httpx.Response(200, json={"choices": [{"message": {"content": (
            '{"found":true,"target":"Measure","image_size":[1290,810],'
            '"candidates":[{"bbox":[907,36,952,98],"confidence":0.98}]}'
        )}}]})

    client = Qwen3VLClient(api_key="test", base_url="http://test/v1", model="test", transport=httpx.MockTransport(handler))
    result = client.locate(image, "Measure")
    client.close()
    box = result.candidates[0].bbox
    assert round(box.x_min, 1) == 1170.0
    assert round(box.x_max, 1) == 1228.1
    assert round(box.y_min, 1) == 29.2
    assert round(box.y_max, 1) == 79.4


def test_qwen_auto_mode_preserves_in_bounds_pixel_bbox(tmp_path, monkeypatch):
    image = tmp_path / "screen.jpg"
    Image.new("RGB", (1290, 810)).save(image)
    monkeypatch.setenv("QWEN_VL_COORDINATE_MODE", "auto")

    def handler(_request):
        return httpx.Response(200, json={"choices": [{"message": {"content": (
            '{"found":true,"target":"CH3","image_size":[1290,810],'
            '"candidates":[{"bbox":[390,690,540,805],"confidence":0.95}]}'
        )}}]})

    client = Qwen3VLClient(api_key="test", base_url="http://test/v1", model="test", transport=httpx.MockTransport(handler))
    result = client.locate(image, "CH3")
    client.close()
    box = result.candidates[0].bbox
    assert round(box.y_min, 1) == 690.0
    assert round(box.y_max, 1) == 805.0


def test_qwen_response_coordinate_mode_maps_normalized_bbox(tmp_path, monkeypatch):
    image = tmp_path / "screen.jpg"
    Image.new("RGB", (1290, 810)).save(image)
    monkeypatch.setenv("QWEN_VL_COORDINATE_MODE", "auto")

    def handler(_request):
        return httpx.Response(200, json={"choices": [{"message": {"content": (
            '{"found":true,"target":"Period","image_size":[1290,810],'
            '"coordinate_mode":"normalized_1000",'
            '"candidates":[{"bbox":[265,434,330,527],"confidence":0.95}]}'
        )}}]})

    client = Qwen3VLClient(api_key="test", base_url="http://test/v1", model="test", transport=httpx.MockTransport(handler))
    result = client.locate(image, "Period")
    client.close()
    box = result.candidates[0].bbox
    assert round(box.x_min, 1) == 341.9
    assert round(box.y_min, 1) == 351.5


def test_qwen_retries_malformed_json_response(tmp_path, monkeypatch):
    image = tmp_path / "screen.jpg"
    Image.new("RGB", (1290, 810)).save(image)
    monkeypatch.setenv("QWEN_VL_COORDINATE_MODE", "auto")
    calls = []

    def handler(_request):
        calls.append(True)
        content = "{malformed" if len(calls) == 1 else (
            '{"found":true,"target":"Period","image_size":[1290,810],'
            '"coordinate_mode":"pixel","candidates":['
            '{"bbox":[340,345,430,430],"confidence":0.9}]}'
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    client = Qwen3VLClient(api_key="test", base_url="http://test/v1", model="test", transport=httpx.MockTransport(handler))
    result = client.locate(image, "Period")
    client.close()
    assert len(calls) == 2
    assert result.candidates[0].bbox.x_min == 340


def test_visual_vocabulary_can_be_extended_in_yaml(tmp_path):
    path = tmp_path / "visual_knowledge.yaml"
    path.write_text(
        "targets:\n  CustomButton:\n    aliases: [自定义按钮]\n    visual_description: 找到自定义按钮\n",
        encoding="utf-8",
    )
    knowledge = TargetKnowledge(path=path, components_path=tmp_path / "missing.yaml")
    assert knowledge.resolve("自定义按钮") == "CustomButton"
    assert "找到自定义按钮" in knowledge.describe("CustomButton")


def test_channel_observation_prompt_includes_on_and_off_rules():
    description = TargetKnowledge().describe("CH3")
    assert "on 状态判定" in description
    assert "off 状态判定" in description


def test_phase3_loop_replans_after_post_action_feedback():
    first_plan = OperationPlan(
        goal="打开 CH2", operation="device_operation", steps=[OperationStep(
            step_id="1", target="CH2", action="click", instruction="点击 CH2",
            expected_changes=[StateExpectation(target="CH2", observed_state="on")],
        )],
    )
    second_plan = first_plan.model_copy(deep=True)
    contexts = []

    class Planner:
        def __init__(self):
            self.calls = 0

        def plan(self, goal, context=None, use_llm=True):
            self.calls += 1
            contexts.append(context)
            return first_plan if self.calls == 1 else second_plan

    class Observer:
        def __init__(self):
            self.calls = 0

        def observe_step(self, image, step, **kwargs):
            self.calls += 1
            state = "off" if self.calls <= 6 else "on"
            return Observation(image=str(image), image_size=(100, 80), components=[
                {"target": "CH2", "bbox": [1, 1, 10, 10], "observed_state": state, "confidence": 0.9}
            ])

    clicks = []
    result = Phase3Loop(Planner(), Observer(), max_replans=1).run(
        "打开 CH2", image_provider=lambda: "current.jpg",
        click_executor=clicks.append, target_size=(100, 80),
    )
    assert result.status == "success"
    assert result.replans == 1
    assert len(clicks) == 3
    assert "执行结果" in contexts[1]


def test_phase3_loop_verifies_each_channel_before_advancing():
    steps = []
    for number in range(1, 5):
        steps.append(OperationStep(
            step_id=str(number), target=f"CH{number}", action="click", instruction=f"点击 CH{number}",
            expected_changes=[StateExpectation(target=f"CH{number}", observed_state="on")],
        ))
    plan = OperationPlan(goal="打开 CH1 到 CH4", operation="device_operation", steps=steps)

    class Planner:
        def plan(self, _):
            return plan

    class Observer:
        def __init__(self):
            self.current = {f"CH{number}": "off" for number in range(1, 5)}
            self.target_order = []

        def observe_step(self, image, step, **kwargs):
            self.target_order.append(step.target)
            return Observation(image=str(image), image_size=(100, 80), components=[
                {"target": step.target, "bbox": [1, 1, 10, 10], "observed_state": self.current[step.target], "confidence": 0.9}
            ])

    observer = Observer()
    clicks = []

    def click(action):
        clicks.append(action)
        observer.current[f"CH{len(clicks)}"] = "on"

    result = Phase3Loop(Planner(), observer).run(
        "打开 CH1 到 CH4", image_provider=lambda: "current.jpg",
        click_executor=click, target_size=(100, 80),
    )
    assert result.status == "success"
    assert result.completed_steps == 4
    assert len(clicks) == 4
    assert observer.target_order == ["CH1", "CH1", "CH2", "CH2", "CH3", "CH3", "CH4", "CH4"]

