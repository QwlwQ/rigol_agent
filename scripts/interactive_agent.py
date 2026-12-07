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

from PIL import Image, ImageDraw, ImageFont

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv():
        pass

from integration.vision_frame_source import (
    VISION_SOURCE_DESCRIPTIONS,
    VISION_TOPICS,
    Ros2VisionFrameSource,
    image_sharpness,
)
from knowledge.retrieval.knowledge_retriever import KnowledgeRetriever
from agent.llm import LLMClient
from agent.phase3_loop import Phase3Loop
from execution.ros2_click_executor import Ros2ClickExecutor
from models.operation import OperationPlan
from models.errors import AgentError
from perception.component_locator import ComponentLocator
from perception.knowledge_observer import KnowledgeDrivenObserver
from perception.vlm_client import Qwen3VLClient, VisionClientError
from planning.operation_planner import OperationPlanner
from scripts.perception_output import RESULTS_ROOT, create_run_dir


def _source_for_task(task: str, requested: str) -> str:
    if requested != "auto":
        return requested
    task_text = task.casefold()
    if any(term in task_text for term in ("触摸屏", "屏幕", "菜单", "touch screen", "menu")):
        return "screen"
    physical_terms = (
        "物理按键", "前面板", "旋钮", "按键", "knob", "run/stop", "run stop",
        "档位", "偏移", "physical button", "front panel",
    )
    return "board" if any(term in task_text for term in physical_terms) else "screen"


def _clarify_task(task: str, planner: OperationPlanner) -> str | None:
    plan = planner.plan(task, use_llm=False)
    if not plan.clarification_required:
        return task
    print(f"\n需要确认：{plan.clarification_question}")
    answer = input("请输入 1、2 或 3：").strip().casefold()
    method = {
        "1": "，通过前面板旋钮设置",
        "2": "，通过触摸屏菜单设置",
        "3": "，只读取当前档位和偏移",
    }.get(answer)
    if method is None:
        print("未识别确认选项，请重新输入完整任务。")
        return None
    return task + method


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

    output.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(image) as source:
        annotated = source.convert("RGB")
        draw = ImageDraw.Draw(annotated)
        try:
            font = ImageFont.truetype("NotoSansCJK-Regular.ttc", 15, index=2)
        except OSError:
            font = ImageFont.truetype("DejaVuSans.ttf", 15)
        for component in observation.components:
            box = component.bbox
            draw.rectangle((box.x_min, box.y_min, box.x_max, box.y_max), outline="red", width=3)
            label = f"{component.target} {component.observed_state} {component.confidence:.2f}"
            label_bounds = draw.textbbox((0, 0), label, font=font, anchor="lt")
            label_width = label_bounds[2] + 2
            label_height = label_bounds[3] + 2
            label_box = (
                box.x_min,
                max(0, box.y_min - label_height),
                min(annotated.width, box.x_min + label_width),
                box.y_min,
            )
            draw.rectangle(label_box, fill="red")
            draw.text((box.x_min, label_box[1]), label, font=font, anchor="lt", fill="white")
        annotated_path = output.with_name(output.stem + "_annotated.jpg")
        annotated.save(annotated_path)

    payload["annotated_image"] = str(annotated_path)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return payload


def _print_plan(plan: OperationPlan) -> None:
    print(f"计划类型：{plan.operation}")
    if plan.requires_manual_completion:
        print(f"需要人工完成：{plan.notes[0] if plan.notes else '当前能力不支持'}")
        return
    for index, step in enumerate(plan.steps, start=1):
        conditions = []
        for item in step.expected_changes:
            if item.observed_state:
                conditions.append(f"{item.target}={item.observed_state}")
            if item.screen_state:
                conditions.append(f"screen_state={item.screen_state}")
        expected = " 且 ".join(dict.fromkeys(conditions)) or "无"
        print(f"  {index}. {step.target} | action={step.action} | 预期={expected}")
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
    frame_source = Ros2VisionFrameSource(topic=VISION_TOPICS[source_name])
    planning_started = time.perf_counter()
    try:
        plan = planner.plan(task, use_llm=True)
    except AgentError as exc:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "planning_error.json").write_text(json.dumps({
            "task": task, "model": getattr(planner.llm, "model", None), "error": str(exc),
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
        print("当前任务需要人工完成，暂不调用视觉或硬件执行工具。")
        return None
    observation_only = plan.operation == "observation" or all(
        step.action == "observe" for step in plan.steps
    )
    if execute and not observation_only and source_name != "screen":
        print("当前执行模式先支持 screen 触摸屏坐标点击，board 物理面板执行器尚未接入。")
        return None
    if execute and not observation_only:
        print("当前任务进入闭环执行模式，将在每个点击后重新获取图像并验证状态。")

        def progress(message: str) -> None:
            print(f"[闭环] {message}", flush=True)

        observation_sequence = 0

        def save_observation(observation, current_plan, step_index, attempt, replan_index, phase) -> None:
            nonlocal observation_sequence
            observation_sequence += 1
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
                vision_source=source_name,
                vision_topic=VISION_TOPICS[source_name],
            )
            print(f"感知标注已保存：{payload['annotated_image']}", flush=True)

        executor = Ros2ClickExecutor(progress=progress)
        try:
            loop = Phase3Loop(planner, observer)
            execution_started = time.perf_counter()
            result = loop.run(
                task,
                image_provider=lambda: frame_source.capture().path,
                click_executor=executor,
                target_size=(1290, 810),
                initial_plan=plan,
                progress=progress,
                on_observation=save_observation,
            )
            elapsed_ms = round((time.perf_counter() - execution_started) * 1000, 2)
            print(f"闭环结果：{result.status}，已完成步骤：{result.completed_steps}，重规划次数：{result.replans}")
            print(f"结果说明：{result.message}")
            print(f"闭环耗时：{elapsed_ms} ms")
            for observation in result.observations:
                print(f"  observation: {observation.image} | screen_state={observation.screen_state}")
        finally:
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
    plan_targets.extend(target.target for target in observer.plan(task).targets)
    observation = observer.observe(frame.path, task, targets=plan_targets)
    output = output_dir / f"interactive_{index:03d}.json"
    payload = _write_observation(frame.path, observation, output, task=task, plan=plan, frame=frame)
    payload["planner_model"] = getattr(planner.llm, "model", "unknown")
    payload["planning_ms"] = planning_ms
    payload["vision_model"] = getattr(observer.locator.client, "model", "unknown")
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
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
            f"bbox={component['bbox']}, confidence={component['confidence']}"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="交互式规划、观察并执行示波器任务")
    parser.add_argument("--output-dir", type=Path, default=RESULTS_ROOT, help="保存每次运行子目录的根目录")
    parser.add_argument(
        "--source",
        choices=["auto", *sorted(VISION_TOPICS)],
        default="auto",
        help="视觉输入：auto 按任务选择，screen 触摸屏，board 物理面板，rgb_raw 原始 RGB 诊断画面",
    )
    parser.add_argument(
        "--observe-only",
        action="store_true",
        help="只获取图像并调用 Qwen3-VL，不发送机械臂点击",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args()

    load_dotenv()
    llm = LLMClient()
    planner = OperationPlanner(llm=llm)
    run_dir = None
    client = Qwen3VLClient()
    observer = KnowledgeDrivenObserver(ComponentLocator(client), KnowledgeRetriever())

    task = input("请输入任务内容，输入 q 或 exit 结束：").strip()
    index = 0
    try:
        while task.casefold() not in {"q", "quit", "exit"}:
            if not task:
                task = input("任务不能为空，请重新输入：").strip()
                continue
            try:
                task = _clarify_task(task, planner)
                if task is None:
                    task = input("请输入完整任务：").strip()
                    continue
                index += 1
                if run_dir is None:
                    run_dir = create_run_dir(args.output_dir, "interactive")
                task_dir = run_dir / f"task_{index:03d}"
                print(f"本任务感知结果目录：{task_dir}", flush=True)
                current_task = task
                for _ in range(3):
                    source_name = _source_for_task(current_task, args.source)
                    follow_up = _run_task(
                        current_task,
                        index=index,
                        planner=planner,
                        observer=observer,
                        source_name=source_name,
                        output_dir=task_dir,
                        fallback_frame_dir=args.output_dir.parent / "vision_frames",
                        execute=not args.observe_only or args.execute,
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
