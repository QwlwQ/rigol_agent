"""Regressions for PDF reading order and Docling-to-RAG source links."""
import json
from collections import Counter
from pathlib import Path

import pytest

from scripts.manual.build_rag_index import check_index_sources
from scripts.manual.build_source_chunks import (
    CHUNKS, DOCUMENT, build_chunks, check_chunks, check_records, compare_pdf, write_chunks,
)


def text_node(n, text, top, origin="BOTTOMLEFT"):
    return {"self_ref": f"#/texts/{n}", "text": text, "label": "text", "children": [],
            "prov": [{"page_no": 1, "bbox": {"t": top, "coord_origin": origin}}]}


def document(nodes, order):
    return {"body": {"children": [{"$ref": f"#/texts/{n}"} for n in order]},
            "pages": {"1": {}}, "texts": nodes}


def test_tree_including_nested_groups_wins_over_array_and_vertical_coordinates(tmp_path):
    # Simulate a column break. Neither ref number nor page height gives reading order.
    doc = document([text_node(0, "第二列", 780), text_node(1, "标题", 800),
                    text_node(2, "第一列", 300)], [1])
    doc["texts"][1]["children"] = [{"$ref": "#/groups/0"}]
    doc["groups"] = [{"self_ref": "#/groups/0", "children": [{"$ref": "#/texts/2"}, {"$ref": "#/texts/0"}]}]
    chunk, = build_chunks(doc, tmp_path, "test")
    assert chunk["text"] == "标题\n第一列\n第二列"
    assert chunk["source_refs"] == ["#/texts/1", "#/texts/2", "#/texts/0"]


@pytest.mark.parametrize("origin,tops", [("BOTTOMLEFT", [90, 60, 30]), ("TOPLEFT", [10, 40, 70])])
def test_displaced_line_can_be_restored_only_on_unambiguous_rows(tmp_path, origin, tops):
    nodes = [text_node(i, f"步骤{i}", top, origin) for i, top in enumerate(tops)]
    for node, top in zip(nodes, tops):
        node["prov"][0]["bbox"].update(l=0, r=80, b=top + (10 if origin == "TOPLEFT" else -10))
    doc = document(nodes, [0, 2, 1])
    doc["pages"]["1"]["size"] = {"width": 100}
    assert build_chunks(doc, tmp_path, "test")[0]["text"] == "步骤0\n步骤1\n步骤2"
    # Two columns with parallel rows. Keep Docling's order instead of interleaving them.
    nodes[1]["prov"][0]["bbox"].update(l=0, r=40)
    nodes[2]["prov"][0]["bbox"] = dict(nodes[1]["prov"][0]["bbox"], l=50, r=90)
    assert build_chunks(doc, tmp_path, "test")[0]["text"] == "步骤0\n步骤2\n步骤1"


def test_pdf_check_reads_text_not_reference_numbers(tmp_path, monkeypatch):
    import subprocess

    lines = ["第一段操作说明文字", "第二段操作说明文字"]
    doc = document([text_node(i, text, 80 - i * 20) for i, text in enumerate(lines)], [0, 1])
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(
        [], 0, stdout="\n".join(lines) + "\f"))
    chunks = build_chunks(doc, tmp_path, "test")
    assert compare_pdf(doc, chunks, tmp_path / "manual.pdf")["adjacent_pairs"] == 1
    chunks[0]["text"] = "\n".join(reversed(lines))
    with pytest.raises(ValueError, match="1/1"):
        compare_pdf(doc, chunks, tmp_path / "manual.pdf")


@pytest.mark.parametrize("origin,tops", [("BOTTOMLEFT", [700, 600, 500, 400]), ("TOPLEFT", [10, 20, 30, 40])])
def test_legacy_single_column_and_reversed_tree_guard(tmp_path, origin, tops):
    nodes = [text_node(i, f"步骤{i}", t, origin) for i, t in enumerate(tops)]
    elements = [dict(source_ref=i["self_ref"], type="text", text=i["text"], bbox=i["prov"][0]["bbox"])
                for i in reversed(nodes)]
    legacy = {"pages": [{"page_number": 1, "elements": elements}]}
    assert build_chunks(legacy, tmp_path, "test") == build_chunks(document(nodes, range(4)), tmp_path, "test")
    with pytest.raises(ValueError, match="疑似倒序"):
        build_chunks(document(nodes, reversed(range(4))), tmp_path, "test")
    del elements[0]["bbox"]
    with pytest.raises(ValueError, match="坐标原点"):
        build_chunks(legacy, tmp_path, "test")


@pytest.mark.parametrize("order", [[0, 1, 1], [0, 2], [0]])
def test_corrupt_references_cannot_silently_drop_or_duplicate_text(tmp_path, order):
    doc = document([text_node(0, "A", 20), text_node(1, "B", 10)], order)
    with pytest.raises(ValueError):
        build_chunks(doc, tmp_path, "test")


def test_long_text_and_stale_artifacts(tmp_path):
    doc = document([text_node(0, "AB", 20), text_node(1, "12345", 10)], [0, 1])
    source, chunks, records = [tmp_path / name for name in ("doc.json", "chunks.jsonl", "records.jsonl")]
    source.write_text(json.dumps(doc))
    records.write_text(json.dumps({"source_refs": ["#/texts/0"],
                                   "source_text": [{"source_ref": "#/texts/0", "text": "AB"}]}))
    parts = build_chunks(doc, tmp_path, "test", 3)
    assert [row["text"] for row in parts] == ["AB", "123", "45"]
    assert [row["source_refs"] for row in parts] == [["#/texts/0"], ["#/texts/1"], ["#/texts/1"]]
    write_chunks(chunks, parts)
    check_index_sources(source, chunks, records)
    write_chunks(chunks, parts[::-1])
    with pytest.raises(ValueError, match="第 1 页"):
        check_chunks(chunks, parts)
    with pytest.raises(ValueError, match="第 1 页"):
        check_index_sources(source, chunks, records)
    doc["texts"][0]["text"] = "替换后的文字"
    with pytest.raises(ValueError, match="摘录"):
        check_records(doc, records)


def test_dho804_checked_in_blocks_preserve_sources_and_operation_order():
    doc = json.loads(DOCUMENT.read_text(encoding="utf-8"))
    expected = build_chunks(doc, DOCUMENT.parent / "docling_images", "DHO804")
    check_chunks(CHUNKS, expected)
    assert Counter(ref for row in expected for ref in row["source_refs"]) == Counter(
        node["self_ref"] for kind in ("texts", "tables", "pictures") for node in doc[kind])
    by_page = {row["pages"][0]: row["text"] for row in expected}
    for page, phrases in [
        (46, ["5.1 打开或关闭模拟通道", "将一个信号接入", "点击屏幕下方的通道状态标签"]),
        (131, ["10.2.2 选择测量参数", "在 测量 菜单中", "垂直：包含最大值"]),
        (148, ["11.2 频率计", "点击屏幕左下角的功能导航图标", "11.2.1 测量设置"]),
        (156, ["调节垂直档位", "直档位 菜单右侧", "调节垂直偏移"]),
    ]:
        offsets = [by_page[page].index(phrase) for phrase in phrases]
        assert offsets == sorted(offsets)
    check_records(doc, Path(__file__).resolve().parents[1] /
                  "data/knowledge/DHO804/manual_extracted/knowledge_records.jsonl")
