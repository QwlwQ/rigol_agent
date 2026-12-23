import json

import pytest
from models.errors import AgentError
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


def _manual_ref(messages):
    evidence = json.loads(messages[1]["content"])["manual_evidence"]
    return next(row["id"] for row in evidence if row["record_type"] == "manual_text")


def test_channel_activation_ends_on_verified_channel_and_preserves_explicit_page_goals():
    class Model:
        def plan_operation(self, _messages):
            return OperationPlan(goal="打开模拟通道3", operation="device_operation", steps=[
                OperationStep(
                    step_id="1", target="CH3", action="click", instruction="开启 CH3",
                    knowledge_record_ids=[_manual_ref(_messages)],
                    expected_changes=[StateExpectation(target="CH3", observed_state="on")] + (
                        [StateExpectation(target="screen", screen_state="main_screen")]
                        if "返回主界面" in json.loads(_messages[-1]["content"])["goal"] else []),
                )],
            )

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
                              instruction="开启 CH3", knowledge_record_ids=[_manual_ref(_messages)], expected_changes=[
                                  StateExpectation(target="CH3 通道卡片", observed_state="on")]),
                OperationStep(step_id="2", target="CH3 垂直菜单", action="click",
                              instruction="打开菜单", knowledge_record_ids=[_manual_ref(_messages)], expected_changes=[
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


@pytest.mark.parametrize("error,reason", [
    (httpx.ReadTimeout, "等待服务端响应数据超时"),
    (httpx.ConnectError, "建立连接失败或超时"),
])
def test_planner_reports_transport_failure_and_retry(error, reason, monkeypatch):
    from agent.llm import LLMClient

    def fail(request):
        raise error("test failure", request=request)

    monkeypatch.setattr("agent.llm.time.sleep", lambda _: None)
    progress = []
    client = LLMClient(model="test", api_key="test", base_url="https://test.invalid",
                       transport=httpx.MockTransport(fail), retries=1, progress=progress.append)
    try:
        with pytest.raises(AgentError, match=reason) as failure:
            client.plan_operation([{"role": "user", "content": "测试"}])
        assert "请求 2/2" in str(failure.value)
        assert error.__name__ in str(failure.value)
        assert any(reason in line and "即将重试" in line for line in progress)
    finally:
        client.close()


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
    evidence = json.loads(payload)["manual_evidence"]
    assert any(item["id"].endswith(":peak_to_peak") for item in evidence)
    assert any(item["record_type"] == "manual_text" and item["source_pages"] for item in evidence)


def test_observer_can_use_targets_from_final_operation_plan():
    base_plan = KnowledgeRetriever().observation_plan("测量通道3的频率值")
    selected = KnowledgeDrivenObserver._plan_from_targets(base_plan, ["CH3", "Source", "CH3", "Frequency"])
    assert [item.target for item in selected.targets] == ["CH3", "Source", "Frequency"]


def test_operation_planner_rejects_plan_missing_explicit_channel():
    class FakeLLM:
        def plan_operation(self, _messages):
            return OperationPlan(
                goal="测量通道3的周期",
                operation="measurement",
                steps=[OperationStep(
                    step_id="step-1", target="Measure", action="click",
                    instruction="打开测量面板", knowledge_record_ids=[_manual_ref(_messages)],
                )],
            )

    with pytest.raises(AgentError, match="缺少用户指定的 CH3"):
        OperationPlanner(llm=FakeLLM()).plan("测量通道3的周期", use_llm=True)


def test_activation_plan_cannot_replace_requested_actions_with_observe():
    class FakeLLM:
        def plan_operation(self, _messages):
            return OperationPlan(
                goal="打开模拟通道 CH1 到 CH4",
                operation="device_operation",
                steps=[OperationStep(
                    step_id=f"step-{i}", target=f"CH{i}", action="observe",
                    instruction=f"观察 CH{i} 状态",
                ) for i in range(1, 5)],
            )

    with pytest.raises(AgentError, match="只返回了观察步骤"):
        OperationPlanner(llm=FakeLLM()).plan("打开模拟通道 CH1 到 CH4", use_llm=True)


def test_llm_plan_rejects_unobservable_screen_state_values():
    class FakeLLM:
        def plan_operation(self, _messages):
            return OperationPlan(
                goal="打开通道3",
                operation="device_operation",
                steps=[OperationStep(
                    step_id="step-1",
                    target="CH3",
                    action="click",
                    instruction="点击 CH3", knowledge_record_ids=[_manual_ref(_messages)],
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

    with pytest.raises(AgentError, match="无法识别"):
        OperationPlanner(llm=FakeLLM()).plan("打开通道3", use_llm=True)


def test_replan_rechecks_current_state_without_reclicking_completed_goal():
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
    assert observer.target_order.count("CH1") == 3
    assert observer.target_order[-4:] == ["CH2", "CH2", "CH3", "CH3"]


def test_llm_planner_does_not_replace_manual_hardware_boundary():
    class FakeLLM:
        def plan_operation(self, _messages):
            import json
            payload = json.loads(_messages[1]["content"])
            assert next(t for t in payload["available_tools"] if t["action"] == "rotate")["available"] is False
            return OperationPlan(goal=payload["goal"], operation="device_operation", requires_manual_completion=True,
                                 steps=[OperationStep(step_id="manual", target="旋钮", action="manual", instruction="夹爪尚未接入")])

    plan = OperationPlanner(llm=FakeLLM()).plan("旋转水平 SCALE 旋钮", use_llm=True)
    assert plan.requires_manual_completion is True


def test_local_draft_does_not_enable_a_mentioned_measurement_source():
    plan = OperationPlanner().plan("测量 CH2 的峰峰值", use_llm=False)
    assert isinstance(plan, OperationPlan)
    assert [step.target for step in plan.steps] == ["CH2", "Measure", "Vertical", "Peak-to-Peak"]
    assert all(step.action == "observe" for step in plan.steps)
    assert any(item.id.endswith(":peak_to_peak") for item in plan.knowledge)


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
    assert all(s.action == "observe" for s in plan.steps)


def test_local_preview_never_generates_physical_steps():
    plan = OperationPlanner().plan("旋转水平 SCALE 旋钮", use_llm=False)
    assert plan.operation == "observation"
    assert all(step.action == "observe" for step in plan.steps)


def test_vertical_controls_are_not_mapped_to_measurement_vertical():
    observation = KnowledgeRetriever().observation_plan("设置通道1的垂直档位还有偏移")
    assert [item.target for item in observation.targets] == ["CH1", "VerticalScale", "VerticalPosition"]


def test_local_preview_does_not_inject_a_method_confirmation_template():
    plan = OperationPlanner().plan("设置通道1的垂直档位还有偏移", use_llm=False)
    assert plan.clarification_required is False
    assert all(step.action == "observe" for step in plan.steps)


def test_local_preview_includes_vertical_controls_without_actuating_channel():
    plan = OperationPlanner().plan(
        "设置通道1的垂直档位还有偏移，通过触摸屏菜单设置",
        use_llm=False,
    )
    assert [step.target for step in plan.steps] == [
        "CH1", "VerticalScaleControl", "VerticalPositionControl",
    ]
    assert all(s.action == "observe" for s in plan.steps)


def test_operation_summaries_are_compact():
    summaries = KnowledgeRetriever().operation_summaries("测量 CH2 的峰峰值", limit=5)
    assert len(summaries) <= 5
    assert all(not item.source_pages or isinstance(item.source_pages[0], int) for item in summaries)
    assert all(len(item.description) <= 380 for item in summaries)
    assert all("page_context_images" not in item.data for item in summaries)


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
    executor.progress = None
    executor._vision_acknowledged = False
    executor._vision_error = None
    cancel = "[Vision Srv] 屏幕深度平面异常，本次动作已取消：Screen normal exceeds the 45 degree tilt limit."
    for note in ("[Vision Srv] 已定位屏幕坐标:(10,20), 等待机械臂移动到指定位置", cancel):
        executor._info_callback(SimpleNamespace(data=note))
    assert executor._vision_error is None
    for note in (executor._point_ack + " 等待机械臂移动到指定位置", cancel):
        executor._info_callback(SimpleNamespace(data=note))
    assert executor._vision_error == cancel


@pytest.mark.parametrize("cause", ["屏幕深度平面异常", "目标深度无效", "RGBD屏幕图像无效"])
def test_click_executor_surfaces_depth_rejection_without_resending(cause):
    from types import SimpleNamespace
    from execution.ros2_click_executor import Ros2ClickExecutor

    executor = Ros2ClickExecutor.__new__(Ros2ClickExecutor)
    sent = []
    cancel = f"[Vision Srv] {cause}，本次动作已取消"
    messages = iter(["[Vision Srv] 已定位屏幕坐标:(12,34), 等待机械臂移动到指定位置", cancel])
    executor._ClickTask = lambda: SimpleNamespace(pt=SimpleNamespace())
    executor._click_topic = executor._CLICK_TOPIC
    executor._status_topic = "/vision_srv/movement_status"
    executor._publisher = SimpleNamespace(publish=sent.append, get_subscription_count=lambda: 1)
    receiver = SimpleNamespace(node_name="command_receiver", topic_type="vision_test_msgs/msg/ClickTask")
    executor._node = SimpleNamespace(count_publishers=lambda _: 1, get_subscriptions_info_by_topic=lambda _: [receiver])
    executor._rclpy = SimpleNamespace(
        spin_once=lambda *args, **kwargs: executor._info_callback(SimpleNamespace(data=next(messages)))
    )
    executor.timeout = 45
    executor.progress = None
    executor.heartbeat_interval = 5
    with pytest.raises(RuntimeError, match=cause):
        executor({"point": {"x": 12, "y": 34}})
    assert [(msg.pt.x, msg.pt.y) for msg in sent] == [(12, 34)]


def test_first_click_waits_for_vision_and_ignores_unrelated_motion_feedback():
    from types import SimpleNamespace
    from execution.ros2_click_executor import Ros2ClickExecutor

    executor = Ros2ClickExecutor.__new__(Ros2ClickExecutor)
    executor._click_topic = executor._CLICK_TOPIC
    executor._status_topic = "/vision_srv/movement_status"
    executor._ClickTask = lambda: SimpleNamespace(pt=SimpleNamespace())
    executor.progress, executor.timeout, executor.heartbeat_interval = None, 1, 5
    sent, polls = [], []
    def endpoints(_topic):
        name = "command_receiver" if len(polls) >= 2 else "topic_monitor"
        return [SimpleNamespace(node_name=name, topic_type="vision_test_msgs/msg/ClickTask")]
    executor._node = SimpleNamespace(count_publishers=lambda _: 1, get_subscriptions_info_by_topic=endpoints)
    executor._publisher = SimpleNamespace(get_subscription_count=lambda: int(bool(polls)),
                                         publish=lambda msg: sent.append((len(polls), msg.pt.x, msg.pt.y)))
    def spin(*args, **kwargs):
        polls.append(1)
        if len(polls) == 3:
            executor._status_callback(SimpleNamespace(data=1))
        elif len(polls) == 4:
            executor._info_callback(SimpleNamespace(data="[Vision Srv] 已定位屏幕坐标:(639,126), 等待"))
        elif len(polls) == 5:
            executor._status_callback(SimpleNamespace(data=1))
    executor._rclpy = SimpleNamespace(spin_once=spin)
    executor({"point": {"x": 638.55, "y": 125.55}})
    assert sent == [(2, 639, 126)] and len(polls) == 5


def test_missing_motion_publisher_never_sends_click():
    from types import SimpleNamespace
    from execution.ros2_click_executor import Ros2ClickExecutor

    executor = Ros2ClickExecutor.__new__(Ros2ClickExecutor)
    executor._click_topic, executor._status_topic = "/test/click", "/test/status"
    executor._ClickTask = lambda: SimpleNamespace(pt=SimpleNamespace())
    executor._node = SimpleNamespace(count_publishers=lambda topic: int(topic != "/test/status"))
    executor._publisher = SimpleNamespace(get_subscription_count=lambda: 1,
                                         publish=lambda msg: pytest.fail("无反馈链路不应下发"))
    executor.timeout = 0
    with pytest.raises(TimeoutError, match="未发送点击.*终端 5.*status"):
        executor({"point": {"x": 639, "y": 126}})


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


def test_qwen_preserves_model_evidence_without_keyword_state_overrides(tmp_path):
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
    assert result.candidates[0].observed_state == "off"
    assert "系统校验" not in result.candidates[0].evidence[-1]
    assert result.diagnostics["model_response"]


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


def test_replanning_keeps_feedback_and_does_not_repeat_a_failed_model_call():
    calls = []

    class Planner:
        def plan(self, goal, context=None, use_llm=True):
            calls.append((goal, context))
            raise TypeError("模型响应处理失败")

    loop = Phase3Loop(Planner(), None)
    with pytest.raises(TypeError, match="模型响应处理失败"):
        loop.plan("打开 CH3", context="点击后仍为 off")
    assert calls == [("打开 CH3", "点击后仍为 off")]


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
    assert contexts[1]["execution_feedback"]["latest_observation"]
    assert contexts[1]["execution_feedback"]["failure"]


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



def test_measure_locator_keeps_valid_box_without_a_fixed_toolbar_boundary(tmp_path):
    frame = tmp_path / "screen.jpg"
    Image.new("RGB", (1290, 810)).save(frame)
    class Client:
        def locate(self, path, target, *, state, context):
            with Image.open(path) as image:
                assert image.size == (1290, 810)
                return LocateResult(target=target, image_size=image.size, found=True,
                                    candidates=[dict(target="测量", bbox=[200, 400, 260, 450], confidence=.95)])
    result = ComponentLocator(Client()).locate(frame, "测量")
    assert result.candidates[0].target == "Measure"
    assert result.candidates[0].bbox.x_min == 200


def test_channel_menu_lookup_uses_target_description_without_recropping(tmp_path):
    frame = tmp_path / "screen.jpg"
    Image.new("RGB", (1290, 810)).save(frame)
    class Client:
        def locate(self, path, target, *, state, context):
            with Image.open(path) as image:
                assert image.size == (1290, 810)
                assert "菜单" in context
                return LocateResult(target=target, image_size=image.size, found=False,
                                    candidates=[], reason="菜单内未见该按钮")
    result = ComponentLocator(Client()).locate(frame, "垂直菜单测量入口")
    assert not result.found and result.reason == "菜单内未见该按钮"


def test_navigation_retries_three_confirmed_misses_without_treating_channel_on_as_menu_open():
    step = OperationStep(step_id="1", target="CH3", action="click", instruction="打开通道垂直菜单",
                         expected_changes=[StateExpectation(target="screen", screen_state="channel_vertical_menu")])
    plan = OperationPlan(goal="打开通道垂直菜单", operation="device_operation", steps=[step])

    class Planner:
        def plan(self, goal, context=None):
            return plan

    class Observer:
        def observe_step(self, image, step, **kwargs):
            return Observation(image=image, screen_state="main_screen", image_size=(1290, 810), components=[
                dict(target="CH3", observed_state="on", bbox=[380, 700, 540, 790], confidence=.95)])

    clicks = []
    result = Phase3Loop(Planner(), Observer(), max_replans=0).run(
        plan.goal, initial_plan=plan, image_provider=lambda: "frame.jpg", click_executor=clicks.append,
        target_size=(1290, 810))
    assert len(clicks) == 3 and result.status == "failed"


@pytest.mark.parametrize(("page", "canonical"), [("main_screen", "Measure"),
                                                 ("channel_vertical_menu", "Measure")])
def test_measure_alias_plan_dispatch_and_verify(page, canonical):
    from models.operation import KnowledgeSummary

    plan = OperationPlan(goal="进入测量菜单", operation="measurement", steps=[
        OperationStep(step_id="1", target="测量", action="click", instruction="点击测量按钮",
                      preconditions=[StateExpectation(target="screen", screen_state=page)],
                      expected_changes=[StateExpectation(target="screen", screen_state="measurement_panel")],
                      knowledge_record_ids=["ref"])], knowledge=[KnowledgeSummary(id="ref", record_type="manual_text")])
    planner = OperationPlanner()
    planner._validate_model_plan(plan, context=None)
    assert plan.steps[0].target == canonical

    class Observer:
        pages = iter([page, "measurement_vertical"])
        def observe_step(self, image, step, **kwargs):
            return Observation(image=image, screen_state=next(self.pages), image_size=(1290, 810), components=[
                dict(target=canonical, observed_state="unknown", bbox=[100, 30, 160, 80], confidence=.95)])

    clicks = []
    result = Phase3Loop(planner, Observer(), max_replans=0).run(plan.goal, initial_plan=plan,
        image_provider=lambda: "frame.jpg", click_executor=clicks.append, target_size=(1290, 810))
    assert result.status == "success" and len(clicks) == 1


@pytest.mark.parametrize(("frames", "points", "status"), [
    ([("off", "CH3", None, .95)], [], "success"),
    ([("off", "CH1", None, .95), ("on", "CH1", "CH3", .95),
      ("on", "CH1", "CH3", .95), ("off", "CH3", None, .95)], [15, 55], "success"),
    ([("off", None, None, .95)], [], "needs_observation"),
    # A false positive 'closed + CH3' after clicking the header is not a selection.
    ([("off", "CH1", None, .95), ("off", "CH3", None, .95)], [15], "needs_observation"),
    ([("on", "CH3", "CH3", .95), ("off", "CH3", None, .95)], [55], "success"),
    ([("off", "CH3", None, .2)], [], "needs_observation"),
    ([("on", "CH1", "CH2", .95)], [], "needs_observation"),
    ([("on", "CH1", "CH3", .95), ("off", "CH1", None, .95)], [55], "needs_observation"),
])
def test_select_source_uses_fresh_value_and_scoped_option(frames, points, status):
    from models.operation import KnowledgeSummary
    step = OperationStep(step_id="select", action="select", target="信源", instruction="选择测量信源",
                         expected_changes=[StateExpectation(target="信源", displayed_value="CH3")],
                         knowledge_record_ids=["ref"])
    plan = OperationPlan(goal="测量 CH3 的峰峰值", operation="measurement", steps=[step],
                         knowledge=[KnowledgeSummary(id="ref", record_type="manual_text")])
    planner = OperationPlanner()
    planner._validate_model_plan(plan, context=None)

    class Observer:
        count = 0

        def observe_step(self, image, step, **kw):
            state, value, option, confidence = frames[min(self.count, len(frames) - 1)]
            self.count += 1
            components = [dict(target="MeasurementSource", observed_state=state, displayed_value=value,
                               confidence=confidence, bbox=[10, 10, 20, 20]),
                          dict(target="CH3", observed_state="on", displayed_value="CH3",
                               confidence=.99, bbox=[70, 70, 90, 90])]
            if option:
                components.append(dict(target="MeasurementSourceOption:CH3", displayed_value=option,
                                       confidence=.95, bbox=[50, 50, 60, 60]))
            return Observation(image=image, screen_state="measurement_vertical", image_size=(100, 100),
                               components=components)

    clicks = []
    result = Phase3Loop(planner, Observer()).run(plan.goal, initial_plan=plan, image_provider=lambda: "screen.jpg",
                                                click_executor=clicks.append, target_size=(100, 100))
    assert [click["point"]["x"] for click in clicks] == points
    assert result.status == status and result.replans == 0


def test_source_observer_requests_option_only_in_open_list(tmp_path):
    image = tmp_path / "screen.jpg"
    Image.new("RGB", (100, 100)).save(image)
    calls = []

    class Locator:
        def locate(self, path, target, *, state, context):
            calls.append(target)
            if target == "MeasurementSource":
                assert "CH3" not in context
            return LocateResult(found=True, target=target, image_size=(100, 100), candidates=[
                dict(target=target, observed_state="on", displayed_value="CH1" if len(calls) == 1 else "CH3",
                     confidence=.95, bbox=[10, 10, 20, 20])])

    step = OperationStep(step_id="select", target="MeasurementSource", action="select", instruction="选择 CH3",
                         expected_changes=[StateExpectation(target="MeasurementSource", displayed_value="CH3")])
    obs = KnowledgeDrivenObserver(Locator()).observe_step(image, step)
    assert calls == ["MeasurementSource", "MeasurementSourceOption:CH3"]
    assert [c.displayed_value for c in obs.components] == ["CH1", "CH3"]


@pytest.mark.parametrize("frames,clicks_expected,status", [
    (["main_screen", "main_screen", "main_screen", "measurement_vertical"], [15, 35], "success"),
    (["main_screen", "main_screen", "measurement_vertical"], [15], "success"),
    (["main_screen"] * 6, [15, 35, 55], "failed"),
    (["main_screen"] * 5 + ["measurement_vertical"], [15, 35, 55], "success"),
    (["main_screen", "unknown", "main_screen"], [15], "needs_observation"),
])
def test_navigation_relocalizes_up_to_three_times_after_confirmed_misses(frames, clicks_expected, status):
    plan = OperationPlan(goal="打开通道3，并且测量峰峰值", operation="measurement", steps=[
        OperationStep(step_id="1", target="CH3", action="click", instruction="开启通道",
                      preconditions=[StateExpectation(target="CH3", observed_state="off")],
                      expected_changes=[StateExpectation(target="CH3", observed_state="on")]),
        OperationStep(step_id="2", target="Measure", action="click", instruction="打开测量面板",
                      expected_changes=[StateExpectation(target="screen", screen_state="measurement_panel")])])

    class Observer:
        frame_index = 0

        def observe_step(self, image, step, **kwargs):
            if step.target == "CH3":
                state, page, x = "on", "main_screen", 1
            else:
                page = frames[self.frame_index]
                self.frame_index += 1
                state, x = "unknown", self.frame_index * 10
            return Observation(image=image, image_size=(100, 80), screen_state=page,
                               metadata={"screen_evidence": {"confidence": .95}}, components=[
                dict(target=step.target, bbox=[x, 1, x + 10, 11], observed_state=state, confidence=.95)])

    clicks = []
    result = Phase3Loop(None, Observer(), max_replans=0).run(plan.goal, initial_plan=plan, image_provider=lambda: "frame.jpg",
                                              click_executor=clicks.append, target_size=(100, 80))
    assert result.replans == 0 and result.status == status
    assert [event["point"]["x"] for event in clicks] == clicks_expected


@pytest.mark.parametrize("frames,status,click_count", [
    (["none", "none", "none"], "needs_observation", 0),
    (["selected_marker"] * 3, "needs_observation", 0),
    (["lighter"], "success", 0),
    (["normal", "normal", "normal", "lighter"], "success", 2),
])
def test_measurement_button_visibility_is_not_selection(frames, status, click_count):
    from perception.vlm_client import _normalize_payload
    from models.operation import KnowledgeSummary

    page = StateExpectation(target="screen", screen_state="measurement_vertical")
    step = OperationStep(step_id="3", target="幅度值", action="click", instruction="点击幅度值",
                         knowledge_record_ids=["manual"], preconditions=[page],
                         expected_changes=[StateExpectation(target="Amplitude", observed_state="on")])
    plan = OperationPlan(goal="点击幅度值按钮", operation="measurement", steps=[step],
                         knowledge=[KnowledgeSummary(id="manual", record_type="manual_text")])
    planner = OperationPlanner()
    planner._validate_model_plan(plan, context=None)
    assert plan.steps[0].preconditions == [page]
    indicators = iter(frames)

    class Observer:
        def observe_step(self, image, step, **kwargs):
            indicator = next(indicators)
            candidate = {"bbox": [10, 10, 50, 40], "observed_state": "unknown",
                         "confidence": 0.95, "item_style": indicator, "focused": indicator == "selected_marker",
                         "evidence": ["按钮可交互" if indicator == "none" else indicator]}
            result = _normalize_payload({"candidates": [candidate]}, "Amplitude", 100, 80, measurement_item=True)
            return Observation(image=image, image_size=(100, 80), screen_state="measurement_vertical",
                               components=result["candidates"])

    clicks = []
    result = Phase3Loop(planner, Observer()).run(plan.goal, image_provider=lambda: "frame.jpg",
                click_executor=clicks.append, target_size=(100, 80), initial_plan=plan)
    assert (result.status, len(clicks)) == (status, click_count)
