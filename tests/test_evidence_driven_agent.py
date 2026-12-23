"""Offline behavioral checks for the evidence-led planner and physical-action boundary."""
import json
from pathlib import Path

import pytest
from agent.phase3_loop import Phase3Loop
from agent.run_audit import RunAudit
from models.observation import Observation
from models.operation import OperationPlan, OperationStep, StateExpectation, KnowledgeSummary
from planning.operation_planner import OperationPlanner
from execution.state_validator import StateValidator
from execution.capabilities import available_tools


class Evidence:
    def retrieve(self, query):
        return [KnowledgeSummary(id="manual", record_type="manual_text", description="设备操作原文")]


def component(target, **values):
    return dict(target=target, bbox=[10, 10, 20, 20], confidence=.95, **values)


def frame(*items, page="main_screen"):
    return Observation(image="frame.png", image_size=(100, 100), screen_state=page, components=list(items))


def plan_for(*steps):
    return OperationPlan(goal="用户目标", operation="device_operation", steps=list(steps))


def step_for(target="CH3", **fields):
    return OperationStep(step_id=target, target=target, action="click", instruction="根据原文操作", knowledge_record_ids=["manual"], **fields)


def run(plan, frames, planner=None):
    clicks=[]
    class Observer:
        def observe_step(self, image, step, **kwargs):
            result=frames.pop(0)
            return result
    result=Phase3Loop(planner, Observer(), max_replans=0).run(plan.goal, initial_plan=plan,
        image_provider=lambda:"frame.png", click_executor=clicks.append, target_size=(100,100))
    return result,clicks


@pytest.mark.parametrize('desired,current,count', [(True,True,0),(False,False,0),(True,False,1),(False,True,1)])
def test_state_goals_are_idempotent_without_injected_opposite_preconditions(desired,current,count):
    step=step_for(expected_changes=[StateExpectation(target="CH3",enabled=desired)])
    plan=plan_for(step);plan.knowledge=Evidence().retrieve('')
    OperationPlanner()._validate_model_plan(plan)
    assert step.preconditions==[]
    result,clicks=run(plan,[frame(component('CH3',enabled=current)), frame(component('CH3',enabled=desired))])
    assert result.status=='success' and len(clicks)==count


def test_explicit_click_is_not_skipped_when_selected():
    step=step_for(intent='act',expected_changes=[StateExpectation(target='CH3',enabled=True)])
    result, clicks=run(plan_for(step),[frame(component('CH3',enabled=True))]*2)
    assert result.status=='success' and len(clicks)==1


def test_select_any_dropdown_can_open_when_current_value_is_unreadable():
    step=OperationStep(step_id='s',target='Coupling',action='select',instruction='选择交流耦合',option_value='AC',
        expected_changes=[StateExpectation(target='Coupling',displayed_value='AC')])
    closed=frame(component('Coupling',expanded=False,displayed_value=None))
    opened=frame(component('Coupling',expanded=True),component('CouplingOption:AC',displayed_value='AC'))
    done=frame(component('Coupling',expanded=False,displayed_value='AC'))
    result,clicks=run(plan_for(step),[closed,opened,opened,done])
    assert result.status=='success' and len(clicks)==2


def test_open_list_candidate_does_not_prove_selection():
    step=OperationStep(step_id='s',target='Coupling',action='select',instruction='选择交流',option_value='AC',
        expected_changes=[StateExpectation(target='Coupling',displayed_value='AC')])
    observation=frame(component('Coupling',expanded=True,displayed_value='AC'))
    assert not Phase3Loop(None,None)._expected_present(step,observation)


def test_recheck_committed_value_of_dropdown_before_next_action():
    select = OperationStep(step_id="s", target="信源A", action="select", instruction="选择信源",
                           option_value="CH3", knowledge_record_ids=["manual"],
                           expected_changes=[StateExpectation(target="信源A", displayed_value="CH3")])
    period = step_for("周期", preconditions=[StateExpectation(target="信源A", displayed_value="CH3")],
                      expected_changes=[StateExpectation(target="周期", selected=True)])
    plan = plan_for(select, period)
    plan.knowledge = Evidence().retrieve("")
    OperationPlanner()._validate_model_plan(plan)
    assert period.preconditions[0].expanded is False
    result, clicks = run(plan, [
        frame(component("MeasurementSource", displayed_value="CH3", expanded=False)),
        frame(component("MeasurementSource", displayed_value="CH3", expanded=True), component("Period", selected=False)),
    ])
    assert result.status == "failed" and not clicks


def test_unknown_does_not_toggle_or_trigger_full_task_replanning():
    class Planner:
        def plan(self,*args,**kwargs):raise AssertionError('感知不确定不应重规划')
    step=step_for(expected_changes=[StateExpectation(target='CH3',enabled=True)])
    result,clicks=run(plan_for(step),[frame(component('CH3',enabled=None))]*3,Planner())
    assert result.status=='needs_observation' and not clicks


def test_failed_page_condition_cannot_override_unknown_switch_state():
    step = step_for(expected_changes=[StateExpectation(target="CH3", enabled=True,
                                                      screen_state="channel_vertical_menu")])
    result, clicks = run(plan_for(step), [frame(component("CH3", enabled=None))] * 3)
    assert result.status == "needs_observation" and not clicks


def test_adjacent_read_and_ensure_share_only_before_and_preserve_reading():
    read = OperationStep(step_id="r", action="observe", instruction="读取通道状态", target="CH3",
                         read_fields=["visible", "enabled", "selected"])
    enable = step_for(expected_changes=[StateExpectation(target="CH3", enabled=True)])
    result, clicks = run(plan_for(read, enable), [
        frame(component("CH3", visible=True, enabled=False, selected=False)),
        frame(component("CH3", visible=True, enabled=True, selected=True))])
    assert len(clicks) == 1 and result.status == "success" and result.completed_steps == 2
    assert result.readings[0]["fields"]["enabled"] is False
    assert [o.components[0].enabled for o in result.observations] == [False, True]


def test_unknown_read_reports_missing_field_without_reusing_a_bad_frame():
    read = OperationStep(step_id="r", target="CH3", action="observe", instruction="检查通道",
                         read_fields=["enabled", "visible"])
    enable = step_for(expected_changes=[StateExpectation(target="CH3", enabled=True)])
    result, clicks = run(plan_for(read, enable), [frame(component("CH3", visible=True))] * 3)
    assert "enabled" in result.message and result.status == "needs_observation" and not clicks


def test_closed_selection_can_share_read_but_new_source_guard_needs_a_fresh_observation():
    source = StateExpectation(target="Source", displayed_value="CH3", expanded=False)
    read = OperationStep(step_id="r", target="Source", action="observe", instruction="核对来源",
                         read_fields=["expanded", "displayed_value"])
    select = OperationStep(step_id="s", target="Source", action="select", instruction="选择信源",
                           expected_changes=[source])
    result, clicks = run(plan_for(read, select), [frame(component("Source", expanded=False, displayed_value="CH3"))])
    assert result.status == "success" and len(result.observations) == 1 and not clicks
    check = OperationStep(step_id="check", target="Period", action="observe", instruction="观察",
                          read_fields=["selected"])
    add = step_for("Period", preconditions=[source], expected_changes=[StateExpectation(target="Period", selected=True)])
    result, clicks = run(plan_for(check, add), [
        frame(component("Period", selected=False)),
        frame(component("Period", selected=False), component("Source", displayed_value="CH1", expanded=False))])
    assert len(result.observations) == 2 and result.status == "failed" and not clicks


def test_mixed_operation_and_read_returns_source_and_unit():
    enable=step_for(expected_changes=[StateExpectation(target='CH3',enabled=True)])
    read=OperationStep(step_id='read',target='周期结果',action='observe',instruction='读取当前周期结果',
        read_fields=['displayed_value','unit','source'],expected_changes=[StateExpectation(target='周期结果',source='CH3')])
    result,clicks=run(plan_for(enable,read),[
        frame(component('CH3',enabled=False)),frame(component('CH3',enabled=True)),
        frame(component('周期结果',displayed_value='2.0',unit='ms',source='CH3'))])
    assert result.status=='success' and len(clicks)==1
    assert result.readings[0]['fields']==dict(displayed_value='2.0',unit='ms',source='CH3')


def test_read_missing_source_cannot_claim_measurement_complete():
    read=OperationStep(step_id='read',target='周期结果',action='observe',instruction='读取',read_fields=['displayed_value','unit','source'])
    result,clicks=run(plan_for(read),[frame(component('周期结果',displayed_value='2.0',unit='ms'))]*3)
    assert result.status=='needs_observation' and not result.readings and not clicks


def test_gripper_is_visible_but_unavailable_and_cannot_move():
    tools=available_tools()
    assert next(t for t in tools if t['action']=='rotate')['available'] is False
    step=OperationStep(step_id='rotate',target='旋钮',action='rotate',surface='physical',instruction='旋转')
    result,clicks=run(plan_for(step),[])
    assert result.status=='manual_required' and not clicks


def test_model_gets_raw_intent_scene_and_tools_without_a_device_template(tmp_path):
    goal='不要转动旋钮，通过手册提供的触屏方法观察当前状态'
    captured=[]
    class Model:
        def plan_operation(self,messages):
            captured.append(messages)
            return OperationPlan(goal=goal,operation='observation',steps=[OperationStep(step_id='read',target='当前档位',action='observe',instruction='读取')])
    planner=OperationPlanner(evidence=Evidence(),llm=Model(),audit=RunAudit(tmp_path))
    result=planner.plan(goal,context={'initial_observation':{'screen_state':'main_screen'}})
    payload=json.loads(captured[0][1]['content'])
    assert payload['goal']==goal and payload['available_tools']
    assert 'visual_hints' not in payload
    assert 'MeasurementSource' not in captured[0][0]['content']
    assert result.steps[0].action=='observe'
    assert list(tmp_path.glob('*model_plan.json')) and list(tmp_path.glob('*validated_plan.json'))


def test_validator_does_not_turn_menu_text_into_another_button():
    step=step_for('Measure',expected_changes=[StateExpectation(target='screen',screen_state='measurement_panel')],
                  preconditions=[StateExpectation(target='screen',screen_state='channel_vertical_menu')])
    plan=plan_for(step);plan.knowledge=Evidence().retrieve('')
    OperationPlanner()._validate_model_plan(plan)
    assert step.target=='Measure'


def test_typed_state_is_not_inferred_from_generic_on():
    observation=frame(component('CH3',observed_state='on'))
    assert StateValidator().evaluate(StateExpectation(target='CH3',selected=True),observation) is None


def test_final_goal_is_verified_after_steps():
    step=step_for(expected_changes=[StateExpectation(target='CH3',enabled=True)])
    plan=plan_for(step);plan.goal_conditions=[StateExpectation(target='CH3',enabled=True)]
    result,clicks=run(plan,[frame(component('CH3',enabled=True)),frame(component('CH3',enabled=False))])
    assert result.status=='needs_observation' and not clicks


def test_known_source_repairs_match_actual_docling_text():
    root=Path(__file__).resolve().parents[1]
    records=[json.loads(l) for l in (root/'data/knowledge/DHO804/manual_extracted/knowledge_records.jsonl').read_text().splitlines()]
    document=json.loads((root/'data/parsed/DHO804/docling_document.json').read_text())
    texts={x['self_ref']:x['text'] for x in document['texts']}
    repaired=[r for r in records if r.get('verification_status')=='source_refs_reviewed_2026-12-15']
    assert len(repaired)==3
    for record in repaired:
        for quote in record['source_text']:
            assert quote['text']==texts[quote['source_ref']]
    threshold=next(r for r in repaired if r['id']=='measurement_source_selection')
    assert '门限' in threshold['name'] and '#/texts/2402' in threshold['source_refs']


def test_explicit_two_clicks_in_one_plan_are_not_deduplicated():
    one=step_for(intent='act');two=step_for(intent='act');two.step_id='second'
    result,clicks=run(plan_for(one,two),[frame(component('CH3'))]*4)
    assert result.status=='success' and len(clicks)==2


def test_units_are_case_sensitive():
    observation=frame(component('Reading',unit='mV'))
    assert StateValidator().evaluate(StateExpectation(target='Reading',unit='MV'),observation) is False


def test_invisible_component_cannot_be_clicked():
    result,clicks=run(plan_for(step_for(intent='act')),[frame(component('CH3',visible=False))]*3)
    assert result.status=='needs_observation' and not clicks


def test_dropdown_detail_preserves_full_image_coordinates(tmp_path):
    from PIL import Image
    from perception.component_locator import ComponentLocator
    from models.perception import LocateResult
    image=tmp_path/'frame.png';Image.new('RGB',(200,100)).save(image)
    calls=[]
    class Client:
        def locate(self,path,target,**kwargs):
            calls.append(kwargs)
            size=Image.open(path).size
            return LocateResult(target=target,found=True,image_size=size,candidates=[dict(target=target,
                bbox=[30,30,90,60] if len(calls)==1 else [2,3,10,11], confidence=.95,
                displayed_value='信源A' if len(calls)==1 else 'CH2',expanded=False)])
    result=ComponentLocator(Client()).locate_selection(image,'MeasurementSource')
    assert len(calls)==2 and result.candidates[0].displayed_value=='CH2'
    assert result.candidates[0].bbox.x_min==30 and result.image_size==(200,100)
    assert result.diagnostics['detail_region']['source_image']==str(image)


def test_interactive_read_observes_before_planning_and_never_initializes_robot(tmp_path,monkeypatch):
    from PIL import Image
    from types import SimpleNamespace
    from scripts import interactive_agent as cli
    image=tmp_path/'frame.png';Image.new('RGB',(100,100)).save(image)
    goal='读取通道3的周期值，保持设置不变'
    seen=[]
    class Source:
        def __init__(self,**kwargs):pass
        def capture(self):return SimpleNamespace(path=image)
    class Observer:
        def observe_scene(self,path):
            seen.append('scene');return frame(page='measurement_horizontal')
        def observe_step(self,path,step,**kwargs):
            seen.append('read');result=frame(component(step.target,displayed_value='1',unit='ms',source='CH3'))
            result.image=str(image);return result
    class Model:
        def plan_operation(self,messages):
            seen.append('plan');payload=json.loads(messages[1]['content'])
            assert payload['goal']==goal
            assert payload['execution_feedback']['initial_observation']['screen_state']=='measurement_horizontal'
            return OperationPlan(goal=goal,operation='observation',steps=[OperationStep(step_id='read',
                target='周期',action='observe',instruction='读取 CH3 周期',read_fields=['displayed_value','unit','source'])])
    monkeypatch.setattr(cli,'Ros2VisionFrameSource',Source)
    monkeypatch.setattr(cli,'Ros2ClickExecutor',lambda **kw: pytest.fail('只读任务不应创建机械臂接口'))
    monkeypatch.setattr(cli,'_write_observation',lambda *a,**kw: {'annotated_image':str(image)})
    result=cli._run_task(goal,index=1,planner=OperationPlanner(evidence=Evidence(),llm=Model()),observer=Observer(),
        source_name='screen',output_dir=tmp_path/'task',fallback_frame_dir=tmp_path,execute=True)
    assert result is None and seen==['scene','plan','read']
    audit=json.loads(next((tmp_path/'task/audit').glob('*task_result.json')).read_text())['data']
    assert audit['readings'][0]['fields']==dict(displayed_value='1',unit='ms',source='CH3')


def test_measurement_alias_is_normalized_without_changing_the_selected_state(tmp_path):
    from PIL import Image
    from perception.component_locator import ComponentLocator
    from models.perception import LocateResult
    image=tmp_path/'frame.png';Image.new('RGB',(100,100)).save(image)
    class Client:
        def locate(self,path,target,**kwargs):
            assert kwargs['measurement_item'] is True
            return LocateResult(target=target,found=True,image_size=(100,100),
                candidates=[component('周期',selected=False)])
    result=ComponentLocator(Client()).locate(image,'Period')
    assert result.candidates[0].target=='Period' and result.candidates[0].selected is False


def test_replanned_single_action_cannot_be_reissued_under_a_different_id():
    action=step_for(intent='act')
    failed=step_for('Next',expected_changes=[StateExpectation(target='Next',enabled=True)])
    class Observer:
        def observe_step(self,image,step,**kw):return frame(component(step.target,enabled=False))
    class Planner:
        def plan(self,*args,**kw):
            repeated=action.model_copy(update={'step_id':'renamed'})
            return plan_for(repeated)
    clicks=[]
    result=Phase3Loop(Planner(),Observer(),max_replans=1).run('用户要求',initial_plan=plan_for(action,failed),
        image_provider=lambda:'frame.png',click_executor=clicks.append,target_size=(100,100))
    assert result.status=='needs_observation' and len(clicks)==4


def test_low_confidence_page_cannot_prove_navigation_completed():
    observed=frame(page='measurement_vertical');observed.metadata['screen_evidence']={'confidence':.2}
    assert StateValidator().evaluate(StateExpectation(target='screen',screen_state='measurement_panel'),observed) is None


@pytest.mark.parametrize("still_blocked", [True, False])
def test_manual_veto_with_only_automatic_steps_gets_one_model_review(still_blocked, capsys):
    from scripts.interactive_agent import _print_plan
    requests = []

    class Model:
        def plan_operation(self, messages):
            requests.append(messages)
            step = step_for("水平", expected_changes=[StateExpectation(target="screen", screen_state="measurement_horizontal")])
            plan = plan_for(step)
            if len(requests) == 1 or still_blocked:
                plan.requires_manual_completion = True
                plan.notes = ["当前是垂直页", "无法确认信源选择依据"]
            return plan

    plan = OperationPlanner(llm=Model(), evidence=Evidence()).plan("切换至水平页")
    assert len(requests) == 2
    assert "必须人工完成" in requests[1][-1]["content"]
    assert plan.requires_manual_completion is still_blocked
    if still_blocked:
        assert [s.action for s in plan.steps] == ["manual"]
        _print_plan(plan)
        assert "无法确认信源选择依据" in capsys.readouterr().out
        result, clicks = run(plan, [])
        assert result.status == "manual_required" and not clicks
    else:
        assert plan.steps[0].action == "click" and plan.steps[0].target == "Horizontal"


def test_manual_step_reason_preserved_without_requesting_automatic_alternative():
    class Model:
        def plan_operation(self, messages):
            assert len(messages) == 2
            return OperationPlan(goal="旋转", operation="device_operation", requires_manual_completion=True,
                steps=[OperationStep(step_id="1", target="旋钮", action="manual", instruction="缺少夹爪")])
    plan = OperationPlanner(llm=Model(), evidence=Evidence()).plan("旋转")
    assert plan.steps[0].instruction == "缺少夹爪"


@pytest.mark.parametrize(("source", "value"), [("CH1", "3.2"), ("CH3", "*****"), ("CH3", " ")])
def test_reading_must_be_valid_and_from_the_requested_source_in_the_same_frame(source, value):
    read = OperationStep(step_id="r", target="周期结果", action="observe", instruction="读周期",
                         read_fields=["displayed_value", "unit", "source"])
    plan = plan_for(read)
    plan.goal_conditions = [StateExpectation(target="周期结果", source="CH3")]
    result, clicks = run(plan, [frame(component("周期结果", displayed_value=value, unit="ms", source=source))] * 3)
    assert result.status == "needs_observation" and not result.readings and not clicks


def test_initial_scene_reports_dropdown_and_guard_rechecks_it_on_the_new_frame():
    from perception.knowledge_observer import KnowledgeDrivenObserver
    from models.observation import ScreenRecognition
    from models.perception import LocateResult

    class Locator:
        def __init__(self):
            self.client = self

        def recognize_screen(self, path, context):
            if path.name == "initial.png":
                assert "下拉选择框" in context
                return ScreenRecognition(screen_state="measurement_vertical", confidence=.95,
                                         visible_components=["信源A，当前值未知，收起"])
            return ScreenRecognition(screen_state="measurement_horizontal", confidence=.95)

        def locate(self, path, target, **kwargs):
            assert target == "Period"
            return LocateResult(target=target, found=False, image_size=(100, 100), candidates=[])

        def locate_selection(self, path, target, **kwargs):
            assert path.name == "new.png" and target == "MeasurementSource"
            assert "CH3" not in kwargs["context"]
            return LocateResult(target=target, found=True, image_size=(100, 100),
                                candidates=[component(target, displayed_value="CH1", expanded=False)])

    observer = KnowledgeDrivenObserver(Locator())
    observer._image_size = lambda path: (100, 100)
    scene = observer.observe_scene("initial.png")
    assert "信源A" in scene.metadata["screen_evidence"]["visible_components"][0]
    step = step_for("Period", intent="act", preconditions=[
        StateExpectation(target="MeasurementSource", displayed_value="CH3", expanded=False)])
    fresh = observer.observe_step("new.png", step)
    result, clicks = run(plan_for(step), [fresh])
    assert result.status == "failed" and "前置条件" in result.message and not clicks
