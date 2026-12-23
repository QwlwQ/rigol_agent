#!/usr/bin/env python3
"""Generate the compact operation plan consumed by the Agent."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from planning.operation_planner import OperationPlanner
from agent.llm import LLMClient
from knowledge.retrieval.knowledge_retriever import KnowledgeRetriever
from models.operation import RetrievalNeed


def _group_report(session):
    for group in session.groups:
        hits = [hit for hit in session.evidence if hit.id in group["evidence_ids"]]
        sections = {}
        for hit in hits:
            for context in hit.data.get("source_contexts", []):
                if context.get("section"):
                    sections.setdefault(context["section"], set()).update(context["pages"])
        yield {**group, "hit_pages": sorted({page for hit in hits for page in hit.source_pages}),
               "section_pages": {title: sorted(pages) for title, pages in sections.items()}}


def main():
    parser = argparse.ArgumentParser(description="生成 DHO804 知识驱动操作计划")
    parser.add_argument("query")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--evidence", action="store_true", help="查看初始手册证据")
    mode.add_argument("--prompt", action="store_true", help="预览操作规划提示，不执行设备动作")
    mode.add_argument("--groups", action="store_true", help="查看各组证据 ID、命中页和回取小节")
    split = parser.add_mutually_exclusive_group()
    split.add_argument("--need", action="append", help="离线指定检索问题，可重复使用，最多四条")
    split.add_argument("--auto-needs", action="store_true", help="按交互模式调用模型拆分检索需求，可能产生 API 费用")
    mode.add_argument("--local", action="store_true", help="预览本地 RAG 草案；涉及通道的请求只列观察目标")
    args = parser.parse_args()
    evidence = KnowledgeRetriever()
    preview = args.evidence or args.prompt or args.groups
    if not preview and (args.need or args.auto_needs):
        parser.error("--need 和 --auto-needs 仅用于 --groups、--evidence 或 --prompt")
    if args.need and (len(args.need) > 4 or any(not 1 <= len(q.strip()) <= 180 for q in args.need)):
        parser.error("最多四条检索问题，每条 1 至 180 字符")
    llm = None if args.local or (preview and not args.auto_needs) else LLMClient()
    try:
        planner = OperationPlanner(retriever=evidence, llm=llm)
        if preview:
            needs = None if args.auto_needs else [RetrievalNeed(purpose=q, query=q) for q in args.need or []]
            session = planner.initial_retrieval(args.query, needs=needs)
            if args.prompt:
                output = planner.manual_prompt(args.query, session.evidence, groups=session.groups,
                                               search_remaining=session.search_budget)
            elif args.groups:
                output = list(_group_report(session))
            else:
                output = [item.model_dump() for item in session.evidence]
            print(json.dumps(output, ensure_ascii=False, indent=2))
            return
        plan = planner.plan(args.query, use_llm=not args.local)
        print(json.dumps(plan.model_dump(mode="json"), ensure_ascii=False, indent=2))
    finally:
        if llm is not None:
            llm.close()


if __name__ == "__main__":
    main()

