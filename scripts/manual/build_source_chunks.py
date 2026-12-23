#!/usr/bin/env python3
"""Build or verify source blocks with Docling reading order and single-column layout checks."""
import argparse
import json
import subprocess
import tempfile
from collections import defaultdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DOCUMENT = PROJECT_ROOT / "data/parsed/DHO804/docling_document.json"
CHUNKS = PROJECT_ROOT / "data/index/DHO804/source_chunks.jsonl"


def _table_rows(item):
    rows = defaultdict(list)
    for cell in item["data"]["table_cells"]:
        rows[cell["start_row_offset_idx"]].append(cell["text"])
    return [rows[index] for index in sorted(rows)]


def docling_pages(document, image_root):
    # Arrays are object stores. A group, picture or heading can itself contain
    # children. Follow only children, not backlinks such as captions or parent.
    nodes = {node["self_ref"]: node for kind in ("groups", "texts", "tables", "pictures")
             for node in document.get(kind, [])}
    pages = defaultdict(list)
    seen = set()

    def walk(parent, in_picture=False):
        for link in parent.get("children", []):
            ref = link["$ref"]
            if ref in seen or ref not in nodes:
                raise ValueError(f"Docling 文档树存在重复或无效引用 {ref}")
            seen.add(ref)
            item = nodes[ref]
            if not ref.startswith("#/groups/"):
                prov = item.get("prov", [])
                if not prov or len({p["page_no"] for p in prov}) != 1:
                    raise ValueError(f"{ref} 缺少页码或横跨多页，请先核对该元素的分页")
                page = prov[0]["page_no"]
                if str(page) not in document["pages"]:
                    raise ValueError(f"{ref} 引用了不存在的 PDF 页 {page}")
                element = dict(source_ref=ref, bbox=prov[0].get("bbox"), label=item.get("label"),
                               in_picture=in_picture)
                if ref.startswith("#/texts/"):
                    element.update(type="text", text=item.get("text") or item.get("orig") or "")
                elif ref.startswith("#/tables/"):
                    element.update(type="table", rows=_table_rows(item))
                else:
                    number = int(ref.rsplit("/", 1)[1]) + 1
                    path = image_root / f"figure_{number:04d}.png"
                    stored = path.relative_to(PROJECT_ROOT) if path.is_relative_to(PROJECT_ROOT) else path
                    element.update(type="image", path=str(stored) if path.is_file() else None)
                pages[page].append(element)
            walk(item, in_picture or ref.startswith("#/pictures/"))

    walk(document["body"])
    walk(document.get("furniture", {}))
    missing = [ref for ref in nodes.keys() - seen if not ref.startswith("#/groups/")]
    if missing:
        raise ValueError(f"Docling 树中缺少 {len(missing)} 个元素，例如 {min(missing)}")
    for page, elements in pages.items():
        width = document["pages"][str(page)].get("size", {}).get("width")
        if _single_column(elements, width):
            # Stable sorting keeps tree order on equal baselines, including footer fields.
            elements.sort(key=_top)
    return pages


def _top(element):
    """Relative top for comparing boxes with the same origin on one page."""
    box = element.get("bbox") or {}
    if not isinstance(box, dict) or box.get("coord_origin") not in ("BOTTOMLEFT", "TOPLEFT"):
        return None
    return -box["t"] if box["coord_origin"] == "BOTTOMLEFT" else box["t"]


def _single_column(elements, width):
    """Some Docling trees place detached paragraphs or callouts at the end of the page."""
    if not width or any(_top(e) is None for e in elements):
        return False
    if len({e["bbox"]["coord_origin"] for e in elements}) != 1:
        return False
    # A wide paragraph and non-overlapping body rows are evidence for a
    # single column. Figure labels, headers and footers can sit side by side.
    rows = [e for e in elements if e["type"] == "text" and not e["in_picture"]
            and e["label"] not in ("page_header", "page_footer", "caption", "formula")]
    if len(rows) < 2 or any(not {"b", "l", "r"} <= e["bbox"].keys() for e in rows):
        return False
    if not any(e["bbox"]["r"] - e["bbox"]["l"] > width / 2 for e in rows):
        return False
    rows.sort(key=_top)
    for first, second in zip(rows, rows[1:]):
        box = first["bbox"]
        bottom = -box["b"] if box["coord_origin"] == "BOTTOMLEFT" else box["b"]
        if bottom > _top(second):
            return False
    return True


def _check_direction(page, elements):
    # Sanity check only. Do not guess an alternative order on ambiguous pages.
    body = [e for e in elements if e["type"] == "text" and e.get("text")
            and e.get("label") not in ("page_header", "page_footer", "caption", "formula")]
    tops = [_top(e) for e in body]
    if None in tops or len({e["bbox"]["coord_origin"] for e in body}) != 1:
        return
    deltas = [b - a for a, b in zip(tops, tops[1:]) if abs(b - a) > 1]
    if len(deltas) >= 3 and sum(d < 0 for d in deltas) / len(deltas) >= 0.8:
        raise ValueError(f"PDF 第 {page} 页正文疑似倒序，请对照 PDF 和 Docling 阅读顺序")


def _legacy_pages(document):
    # Compatibility for old single-column normalized_document.json exports.
    pages = {}
    for row in document["pages"]:
        page, elements = row["page_number"], row["elements"]
        if page in pages:
            raise ValueError(f"重复的 PDF 页码 {page}")
        if len(elements) > 1:
            if any(_top(e) is None for e in elements) or len({e["bbox"]["coord_origin"] for e in elements}) != 1:
                raise ValueError(f"旧格式第 {page} 页没有统一的坐标原点，请直接使用 docling_document.json")
            elements = sorted(elements, key=_top)
        pages[page] = elements
    return pages


def _page_parts(elements, max_chars):
    """Break at element boundaries when possible. A long text retains its ref on both parts."""
    def empty():
        return dict(text="", tables=[], images=[], source_refs=[])

    part = empty()
    for element in elements:
        ref = element["source_ref"]
        kind = element["type"]
        if kind == "text":
            line = element.get("text") or ""
            if part["text"] and len(part["text"]) + 1 + len(line) > max_chars:
                yield part
                part = empty()
            while len(line) > max_chars:
                part["text"] = line[:max_chars]
                part["source_refs"].append(ref)
                yield part
                part = empty()
                line = line[max_chars:]
            if line:
                part["text"] += ("\n" if part["text"] else "") + line
        elif kind == "table":
            part["tables"].append(element["rows"])
        elif kind == "image":
            part["images"].append({key: element.get(key) for key in ("path", "bbox", "source_ref")})
        else:
            raise ValueError(f"不支持的元素类型 {kind} ({ref})")
        part["source_refs"].append(ref)
    if part["source_refs"]:
        yield part


def build_chunks(document, image_root, device, max_chars=5000):
    if max_chars < 1:
        raise ValueError("--max-chars 必须大于零")
    if isinstance(document.get("pages"), list):
        pages = _legacy_pages(document)
    else:
        pages = docling_pages(document, image_root)
    chunks = []
    for page, elements in sorted(pages.items()):
        _check_direction(page, elements)
        for part in _page_parts(elements, max_chars):
            chunks.append(dict(chunk_id=f"source_{len(chunks)+1:05d}", device=device,
                               pages=[page], **part, verification_status="unprocessed"))
    if not chunks or not any(row["text"].strip() for row in chunks):
        raise ValueError("未得到可检索的手册文本，请检查 PDF 文本层或 OCR")
    return chunks


def check_chunks(path, expected):
    with path.open(encoding="utf-8") as stream:
        actual = [json.loads(line) for line in stream if line.strip()]
    for old, new in zip(actual, expected):
        if old != new:
            fields = ", ".join(sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k)))
            raise ValueError(f"PDF 第 {new['pages'][0]} 页 {new['chunk_id']} 与来源不一致 ({fields})，请重新生成原文块")
    if len(actual) != len(expected):
        raise ValueError(f"原文块数量不符，预期 {len(expected)}，实际 {len(actual)}")


def check_records(document, path):
    """A reused element number in a new PDF may point at a different paragraph."""
    nodes = {item["self_ref"]: item for kind in ("texts", "tables", "pictures")
             for item in document.get(kind, [])}
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            record = json.loads(line)
            for ref in record["source_refs"]:
                if ref not in nodes:
                    raise ValueError(f"知识记录第 {number} 行的引用 {ref} 不在当前手册内")
            for excerpt in record.get("source_text", []):
                ref = excerpt["source_ref"]
                node = nodes.get(ref, {})
                if ref not in record["source_refs"] or excerpt["text"] != (node.get("text") or node.get("orig") or ""):
                    raise ValueError(f"知识记录第 {number} 行的摘录 {ref} 与当前手册不一致，请核对 PDF 版本")


def compare_pdf(document, chunks, pdf):
    """Check relative order against an independent text extractor, without relying on ref order."""
    result = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(pdf.resolve()), "-"],
                            capture_output=True, encoding="utf-8")
    if result.returncode:
        raise ValueError(f"pdftotext 提取失败 {result.stderr.strip()}")
    pages = result.stdout.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    if len(pages) != len(document["pages"]):
        raise ValueError("PDF 页数与 Docling 原件不一致，请核对版本")
    original = {n: "".join(text.split()) for n, text in enumerate(pages, 1)}
    actual = defaultdict(str)
    for chunk in chunks:
        actual[chunk["pages"][0]] += "".join(chunk["text"].split())

    anchors = defaultdict(list)
    for node in document["texts"]:
        if node.get("label") not in ("section_header", "list_item", "text"):
            continue
        page = node["prov"][0]["page_no"]
        phrase = "".join(node["text"].split())
        if len(phrase) >= 8 and original[page].count(phrase) == actual[page].count(phrase) == 1:
            anchors[page].append((actual[page].index(phrase), original[page].index(phrase), node["self_ref"]))
    pairs = 0
    reverse = []
    for page, hits in anchors.items():
        hits.sort()
        for left, right in zip(hits, hits[1:]):
            pairs += 1
            if left[1] > right[1]:
                reverse.append((page, left[2], right[2]))
    if not pairs:
        raise ValueError("PDF 中未找到足够的唯一文本进行顺序核对，请检查文本层或 OCR")
    if reverse:
        raise ValueError(f"PDF 对照发现 {len(reverse)}/{pairs} 对顺序不同，"
                         f"请复核页码与原文引用（前 10 对）{reverse[:10]}")
    return dict(pages_checked=sum(len(hits) >= 2 for hits in anchors.values()),
                adjacent_pairs=pairs, reversed_pairs=0)


def write_chunks(path, chunks):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        staged = Path(directory) / path.name
        with staged.open("w", encoding="utf-8") as stream:
            for chunk in chunks:
                stream.write(json.dumps(chunk, ensure_ascii=False) + "\n")
        check_chunks(staged, chunks)
        staged.replace(path)


def main():
    parser = argparse.ArgumentParser(description="按 Docling 阅读顺序生成或检查原文知识块")
    parser.add_argument("--input", type=Path, default=DOCUMENT, help="parse_manual.py --docling 生成的 docling_document.json")
    parser.add_argument("--output", type=Path, default=CHUNKS)
    parser.add_argument("--device", default="DHO804")
    parser.add_argument("--max-chars", type=int, default=5000)
    parser.add_argument("--pdf", type=Path, help="额外使用 pdftotext 对照原 PDF 的文本顺序")
    parser.add_argument("--records", type=Path, help="同时检查已补全来源的结构化知识 JSONL 与 Docling 引用")
    parser.add_argument("--check", action="store_true", help="只对照解析结果检查已有 JSONL，不写文件")
    args = parser.parse_args()
    if any(path and path.resolve() == args.output.resolve() for path in (args.input, args.records, args.pdf)):
        parser.error("输入和输出不能指向同一文件")
    try:
        document = json.loads(args.input.read_text(encoding="utf-8"))
        chunks = build_chunks(document, args.input.resolve().parent / "docling_images", args.device, args.max_chars)
        if args.records:
            check_records(document, args.records)
        comparison = compare_pdf(document, chunks, args.pdf) if args.pdf else None
        if args.check:
            check_chunks(args.output, chunks)
        else:
            write_chunks(args.output, chunks)
    except (OSError, KeyError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(output=str(args.output), mode="checked" if args.check else "written", pdf=comparison,
                          pages=len({row["pages"][0] for row in chunks}), chunks=len(chunks),
                          source_refs=len({ref for row in chunks for ref in row["source_refs"]})),
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
