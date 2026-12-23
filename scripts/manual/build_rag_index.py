#!/usr/bin/env python3
"""Check the manual sources before building the local retrieval index."""
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.manual.build_source_chunks import DOCUMENT, build_chunks, check_records


def check_index_sources(document_path, chunks_path, records_path):
    document = json.loads(document_path.read_text(encoding="utf-8"))
    # Compare pages, independently of the chosen chunk size or local image paths.
    expected = build_chunks(document, document_path.parent / "docling_images", "DHO804", sys.maxsize)
    pages = defaultdict(list)
    with chunks_path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                chunk = json.loads(line)
                page, = chunk["pages"]
                pages[page].append(chunk)
    if list(pages) != [row["pages"][0] for row in expected]:
        raise ValueError("原文块页码或顺序与 Docling 文档不一致")
    for row in expected:
        page = row["pages"][0]
        parts = pages[page]
        text = "".join(p["text"] for p in parts)
        refs = list(dict.fromkeys(ref for p in parts for ref in p["source_refs"]))
        if text.replace("\n", "") != row["text"].replace("\n", "") or refs != row["source_refs"]:
            raise ValueError(f"PDF 第 {page} 页的文本或引用顺序与 Docling 不一致，请重新生成原文块")
    check_records(document, records_path)


if __name__ == "__main__":
    from knowledge.retrieval.rag import CHUNKS, INDEX, RECORDS, build_index

    if DOCUMENT.is_file():
        try:
            check_index_sources(DOCUMENT, CHUNKS, RECORDS)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise SystemExit(f"建库前手册核对失败：{exc}") from exc
        print("已核对原文块阅读顺序和结构化知识引用")
    else:
        print("本地缺少 Docling 原件，跳过来源核对，仅使用已有 JSONL", file=sys.stderr)
    print(f"已索引 {build_index()} 个手册节点，保存至 {INDEX}")
