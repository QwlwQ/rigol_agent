#!/usr/bin/env python3
"""Inspect the same hybrid RAG results used by the interactive Agent."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from knowledge.retrieval.knowledge_retriever import KnowledgeRetriever
from models.operation import KnowledgeSummary


def main():
    parser = argparse.ArgumentParser(description="检索手册记录及原文（中文向量 + BM25）")
    parser.add_argument("query")
    parser.add_argument("--type", dest="record_type", help="操作类型或原文类型，如 operation、manual_text")
    parser.add_argument("--chapter", help="筛选带有该章节 ID 的记录")
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--full", action="store_true", help="返回命中节点对应的完整来源 JSONL 行及 evidence_id")
    parser.add_argument("--plan", action="store_true", help="同时显示视觉观察目标")
    parser.add_argument("--batch", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--records", type=Path, help="使用独立的结构化 JSONL 语料")
    args = parser.parse_args()
    retriever = KnowledgeRetriever(records_path=args.records)
    options = dict(record_type=args.record_type, chapter_id=args.chapter, limit=args.limit)
    if args.batch:
        if args.full or args.plan:
            parser.error("--batch 仅用于批量返回证据")
        groups = [retriever.retrieve(q, **options) for q in json.loads(args.query)]
        print(json.dumps([[item.model_dump() for item in group] for group in groups], ensure_ascii=False))
        return
    if args.full:
        result = retriever.search(args.query, **options)
        if args.plan:
            evidence = [KnowledgeSummary.model_validate(row["matched_evidence"]) for row in result]
    else:
        evidence = retriever.retrieve(args.query, **options)
        result = [item.model_dump() for item in evidence]
    if args.plan:
        plan = retriever.observation_from_evidence(args.query, evidence)
        result = {"query": args.query, "records": result,
                  "required_observations": [item.model_dump() for item in plan.targets]}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
