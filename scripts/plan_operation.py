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


def main():
    parser = argparse.ArgumentParser(description="生成 DHO804 知识驱动操作计划")
    parser.add_argument("query")
    parser.add_argument("--local", action="store_true", help="只使用本地规则，不调用 DeepSeek")
    args = parser.parse_args()
    llm = None if args.local else LLMClient()
    try:
        plan = OperationPlanner(llm=llm).plan(args.query, use_llm=not args.local)
        print(json.dumps(plan.model_dump(mode="json"), ensure_ascii=False, indent=2))
    finally:
        if llm is not None:
            llm.close()


if __name__ == "__main__":
    main()

