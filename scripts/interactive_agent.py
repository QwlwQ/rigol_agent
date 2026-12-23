#!/usr/bin/env python3
"""Interactive Phase 3 planner, observer, and closed-loop executor."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image

from integration.vision_frame_source import (
    VISION_SOURCE_DESCRIPTIONS,
    VISION_TOPICS,
    Ros2VisionFrameSource,
    image_sharpness,
)
from knowledge.retrieval.knowledge_retriever import KnowledgeRetriever
from agent.llm import LLMClient
from agent.run_audit import RunAudit
from agent.phase3_loop import Phase3Loop
from execution.action_dispatcher import SCREEN_CLICK_SIZE
from execution.ros2_click_executor import Ros2ClickExecutor
from models.operation import OperationPlan
from models.errors import AgentError
from perception.component_locator import ComponentLocator
from perception.knowledge_observer import KnowledgeDrivenObserver
from perception.vlm_client import Qwen3VLClient, VisionClientError
from planning.operation_planner import OperationPlanner
from scripts.vision.perception_output import RESULTS_ROOT, create_run_dir, save_perception_result


def _source_for_task(task: str, requested: str) -> str:
    if requested != "auto":
        return requested
    # The currently available physical executor is a touch pen. Do not route
    # a whole compound request by keywords; each planned step declares surface.
    return "screen"


def _write_observation(
    image: Path,
    observation,
    output: Path,
    *,
    task: str,
    plan: OperationPlan,
    frame=None,
    vision_source: str | None = None,
    vision_topic: str | None = None,
    planning_metadata: dict | None = None,
) -> dict:
    payload = observation.model_dump(mode="json")
    payload["query"] = task
    payload["plan"] = plan.model_dump(mode="json")
    source_name = frame.source if frame is not None else vision_source or "custom"
    topic_name = frame.topic if frame is not None else vision_topic or "custom"
    payload["vision_source"] = source_name
    payload["vision_topic"] = topic_name
    payload["vision_source_description"] = VISION_SOURCE_DESCRIPTIONS.get(source_name, "自定义视觉话题")
    if frame is not None:
        sharpness = frame.sharpness
    else:
        with Image.open(image) as quality_image:
            sharpness = image_sharpness(quality_image)
    payload["vision_sharpness"] = round(sharpness, 3)

    if planning_metadata:
        payload.update(planning_metadata)
    return save_perception_result(image, observation.components, output, payload, labels=True)


def _print_plan(plan: OperationPlan) -> None:
    print(f"计划类型：{plan.operation}")
    if plan.preserve_targets:
        print(f"保持不变：{', '.join(plan.preserve_targets)}")
    if plan.clarification_required:
        return
    if plan.requires_manual_completion:
        print(f"需要人工完成：{plan.steps[0].instruction}")
        return
    for index, step in enumerate(plan.steps, start=1):
        conditions = []
        for item in step.expected_changes:
            if item.observed_state:
                conditions.append(f"{item.target}={item.observed_state}")
            if item.displayed_value:
                conditions.append(f"{item.target} 显示 {item.displayed_value}")
            for key in ("enabled", "selected", "expanded", "visible", "unit", "source"):
                if getattr(item, key) is not None:
                    conditions.append(f"{item.target}.{key}={getattr(item, key)}")
            if item.screen_state:
                conditions.append(f"screen_state={item.screen_state}")
        expected = " 且 ".join(dict.fromkeys(conditions)) or "无"
        intention = "单次动作" if step.intent == "act" else "达成目标"
        if step.action == "observe":
            intention = "读取 " + ", ".join(step.read_fields)
        print(f"  {index}. {step.target} | action={step.action} | {intention} | 预期={expected}")
        print(f"     {step.instruction}")


def _run_task(
    task: str,
    *,
    index: int,
    planner: OperationPlanner,
    observer: KnowledgeDrivenObserver,
    source_name: str,
    output_dir: Path,
    fallback_frame_dir: Path,
    execute: bool = True,
) -> str | None:
    audit = RunAudit(output_dir / "audit")
    audit("user_request", {"task": task, "execute": execute, "source": source_name})
    planner.audit = audit
    if planner.llm is not None:
        planner.llm.audit = audit
    frame_source = Ros2VisionFrameSource(topic=VISION_TOPICS[source_name])
    planning_started = time.perf_counter()
    print("[规划] 正在准备手册依据与操作计划", flush=True)
    try:
        print("[规划] 获取当前画面，核对界面后检索手册", flush=True)
        frame = frame_source.capture()
        scene = observer.observe_scene(frame.path)
        audit("initial_observation", scene.model_dump(mode="json"))
        plan = planner.plan(task, context={"initial_observation": scene.model_dump(mode="json")}, use_llm=True)
    except AgentError as exc:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "planning_error.json").write_text(json.dumps({
            "task": task, "model": getattr(planner.llm, "model", None), "error": str(exc),
            "planning_ms": round((time.perf_counter() - planning_started) * 1000, 2),
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        raise
    planning_ms = round((time.perf_counter() - planning_started) * 1000, 2)
    print("\n操作计划")
    _print_plan(plan)
    print(f"规划模型：{getattr(planner.llm, 'model', 'unknown')}，规划耗时：{planning_ms} ms")
    if plan.clarification_required:
        question = plan.clarification_question or "请补充当前任务缺少的信息。"
        print(f"需要补充：{question}")
        answer = input("请输入补充信息，直接回车取消本次任务：").strip()
        return f"{task}，补充信息：{answer}" if answer else None
    if plan.requires_manual_completion:
        print("规划阶段已停止，未向机械臂发送动作。")
        return None
    if plan.operation == "no_action":
        print("本次任务无需操作。")
        return None
    observation_only = plan.operation == "observation" or all(
        step.action == "observe" for step in plan.steps
    )
    if execute and not observation_only and source_name != "screen":
        print("当前执行模式先支持 screen 触摸屏坐标点击，board 物理面板执行器尚未接入。")
        return None
    if execute:
        print("当前任务进入闭环执行模式，将在每个点击后重新获取图像并验证状态。", flush=True)

        def progress(message: str) -> None:
            print(f"[闭环] {message}", flush=True)

        observation_sequence = 0
        captured_sources = {str(frame.path): source_name}

        def save_observation(observation, current_plan, step_index, attempt, replan_index, phase) -> None:
            nonlocal observation_sequence
            observation_sequence += 1
            actual_source = captured_sources.get(observation.image, source_name)
            observation.metadata.update(vision_source=actual_source, vision_topic=VISION_TOPICS[actual_source])
            event_output = output_dir / (
                f"interactive_{index:03d}_round_{replan_index + 1:02d}_"
                f"step_{step_index:02d}_attempt_{attempt:02d}_"
                f"{phase}_{observation_sequence:02d}.json"
            )
            payload = _write_observation(
                Path(observation.image),
                observation,
                event_output,
                task=task,
                plan=current_plan,
                vision_source=observation.metadata.get("vision_source", source_name),
                vision_topic=observation.metadata.get("vision_topic", VISION_TOPICS[source_name]),
            )
            print(f"感知标注已保存：{payload['annotated_image']}", flush=True)
            try:
                if executor is not None:
                    executor.show_observation(payload["annotated_image"])
            except Exception as exc:
                progress(f"RViz 感知图发布失败：{exc}")

        executor = None
        def click_progress(message):
            progress(message)
            audit("click_progress", {"message": message})

        def perform_click(action):
            nonlocal executor
            if executor is None:
                executor = Ros2ClickExecutor(progress=click_progress)
            executor(action)

        sources = {source_name: frame_source}
        def capture_step(step):
            name = "board" if step.surface == "physical" else source_name
            if name not in sources:
                sources[name] = Ros2VisionFrameSource(topic=VISION_TOPICS[name])
            captured = sources[name].capture().path
            captured_sources[str(captured)] = name
            return captured

        try:
            loop = Phase3Loop(planner, observer, audit=audit)
            execution_started = time.perf_counter()
            result = loop.run(
                task,
                image_provider=lambda: frame_source.capture().path,
                click_executor=perform_click,
                step_image_provider=capture_step,
                target_size=SCREEN_CLICK_SIZE,
                initial_plan=plan,
                progress=progress,
                on_observation=save_observation,
            )
            elapsed_ms = round((time.perf_counter() - execution_started) * 1000, 2)
            print(f"闭环结果：{result.status}，已完成步骤：{result.completed_steps}，重规划次数：{result.replans}")
            print(f"结果说明：{result.message}")
            for reading in result.readings:
                print(f"读取结果：{reading['target']} → {reading['fields']}")
            audit("task_result", {"status": result.status, "message": result.message,
                                 "readings": result.readings, "plan": result.plan.model_dump(mode="json")})
            print(f"闭环耗时：{elapsed_ms} ms")
            for observation in result.observations:
                print(f"  observation: {observation.image} | screen_state={observation.screen_state}")
            if result.status == "needs_observation":
                answer = input("调整画面或手动核对后输入 r 重新规划并取帧，回车结束本次任务：").strip().casefold()
                return task if answer == "r" else None
        finally:
            if executor is not None:
                executor.close()
        return None
    print(f"\n正在获取最新 {frame_source.source} 帧并调用 Qwen3-VL...")

    try:
        frame = frame_source.capture()
    except TimeoutError:
        if source_name != "board":
            raise
        print("board 话题暂时没有输出帧，回退到 rgb_raw 检查整机画面。")
        frame_source = Ros2VisionFrameSource(topic=VISION_TOPICS["rgb_raw"], output_dir=fallback_frame_dir)
        frame = frame_source.capture()
    started = time.perf_counter()
    plan_targets = [step.target for step in plan.steps if step.action != "manual"]
    observation_plan = KnowledgeRetriever.observation_from_evidence(task, plan.knowledge)
    observation = observer.observe(frame.path, task, targets=plan_targets, plan=observation_plan)
    output = output_dir / f"interactive_{index:03d}.json"
    payload = _write_observation(
        frame.path, observation, output, task=task, plan=plan, frame=frame,
        planning_metadata={
            "planner_model": getattr(planner.llm, "model", "unknown"),
            "planning_ms": planning_ms,
            "vision_model": getattr(observer.locator.client, "model", "unknown"),
        },
    )
    elapsed_ms = round((time.perf_counter() - started) * 1000, 2)

    print("观察结果")
    print(f"  screen_state: {payload.get('screen_state')}")
    print(f"  image: {payload.get('image')}")
    print(f"  vision_source: {payload.get('vision_source')} ({payload.get('vision_topic')})")
    print(f"  vision_sharpness: {payload.get('vision_sharpness')}")
    print(f"  annotated_image: {payload.get('annotated_image')}")
    print(f"  planner_model: {payload.get('planner_model')}")
    print(f"  planning_ms: {payload.get('planning_ms')}")
    print(f"  vision_model: {payload.get('vision_model')}")
    print(f"  inference_ms: {elapsed_ms}")
    for component in payload.get("components", []):
        print(
            f"  {component['target']}: state={component['observed_state']}, "
            f"显示值={component.get('displayed_value')}, bbox={component['bbox']}, confidence={component['confidence']}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="交互式规划、观察并执行示波器任务")
    parser.add_argument("--output-dir", type=Path, default=RESULTS_ROOT, help="保存每次运行子目录的根目录")
    parser.add_argument(
        "--source",
        choices=["auto", *sorted(VISION_TOPICS)],
        default="auto",
        help="视觉输入：auto 默认触屏，读取步骤按 surface 选择相机；screen 触屏，board 面板，rgb_raw 原图",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--observe-only",
        action="store_true",
        help="只获取图像并调用 Qwen3-VL，不发送机械臂点击",
    )
    mode.add_argument(
        "--execute",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()

    llm = LLMClient(progress=lambda message: print(f"[规划] {message}", flush=True))
    retriever = KnowledgeRetriever()
    planner = OperationPlanner(retriever=retriever, llm=llm)
    run_dir = None
    client = Qwen3VLClient()
    observer = KnowledgeDrivenObserver(ComponentLocator(client), retriever)

    task = input("请输入任务内容，输入 q 或 exit 结束：").strip()
    index = 0
    try:
        while task.casefold() not in {"q", "quit", "exit"}:
            if not task:
                task = input("任务不能为空，请重新输入：").strip()
                continue
            try:
                index += 1
                if run_dir is None:
                    run_dir = create_run_dir(args.output_dir, "interactive")
                task_dir = run_dir / f"task_{index:03d}"
                print(f"本任务感知结果目录：{task_dir}", flush=True)
                task_dir.mkdir(parents=True, exist_ok=True)
                (task_dir / "request.json").write_text(json.dumps({"original_task": task}, ensure_ascii=False, indent=2), encoding="utf-8")
                current_task = task
                for request_index in range(3):
                    source_name = _source_for_task(current_task, args.source)
                    follow_up = _run_task(
                        current_task,
                        index=index,
                        planner=planner,
                        observer=observer,
                        source_name=source_name,
                        output_dir=task_dir if request_index == 0 else task_dir / f"followup_{request_index:02d}",
                        fallback_frame_dir=args.output_dir.parent / "vision_frames",
                        execute=not args.observe_only,
                    )
                    if not follow_up:
                        break
                    current_task = follow_up
            except (RuntimeError, TimeoutError, OSError, ValueError, VisionClientError) as exc:
                print(f"任务处理失败：{exc}")
            task = input("\n输入新任务继续，输入 q 或 exit 结束：").strip()
    except (EOFError, KeyboardInterrupt):
        print("\n交互 Agent 已结束。")
    finally:
        llm.close()
        client.close()


if __name__ == "__main__":
    main()
