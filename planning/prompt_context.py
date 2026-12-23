"""Small wire representation for the planner. Keep the full retrieval and frames in audit."""
from __future__ import annotations

import json
from functools import lru_cache

from models.operation import OperationPlan


def _type_hint(field):
    if "anyOf" in field:
        return _type_hint(next(item for item in field["anyOf"] if item.get("type") != "null"))
    if "$ref" in field:
        return field["$ref"].split("/")[-1]
    if "enum" in field:
        return "|".join(field["enum"])
    if field["type"] == "array":
        return [_type_hint(field["items"])]
    return field["type"]


@lru_cache(maxsize=1)
def output_contract():
    """Only expose writable fields. Actual validation uses the complete Pydantic model."""
    schema = OperationPlan.model_json_schema()
    omitted = {"knowledge", "manual_search_query", "condition", "observed_state", "notes"}
    result = {}
    for name, model in [("OperationPlan", schema), *schema["$defs"].items()]:
        if name != "KnowledgeSummary":
            result[name] = {
                "required": model["required"],
                "fields": {key: _type_hint(field) for key, field in model["properties"].items()
                           if key not in omitted},
            }
    return result


def compact_evidence(evidence):
    """Deduplicate original text within a source and reference each figure once."""
    hits, contexts, figures = [], {}, {}
    for hit in evidence:
        links, texts = [], []
        for original in hit.data.get("source_contexts", []):
            text = original.get("text", "")
            pages = original.get("pages", [])
            texts.append(text)
            # Do not combine snippets from different source pages or sections.
            key = json.dumps({k: v for k, v in original.items() if k != "source_refs"},
                             ensure_ascii=False, sort_keys=True)
            if key not in contexts:
                part = {"context_id": f"C{len(contexts) + 1}", "pages": pages, "text": text}
                for field in ("section", "truncated", "tables"):
                    if original.get(field):
                        part[field] = original[field]
                for figure in original.get("figures", []):
                    note = {k: figure[k] for k in ("figure", "source_ref", "pages", "description") if k in figure}
                    fingerprint = json.dumps(note, ensure_ascii=False, sort_keys=True)
                    if fingerprint in figures:
                        part.setdefault("figure_ids", []).append(figures[fingerprint])
                    else:
                        fid = figures[fingerprint] = f"F{len(figures) + 1}"
                        part.setdefault("figures", []).append({"figure_id": fid, **note})
                contexts[key] = part
            links.append(contexts[key]["context_id"])

        data = {"context_ids": list(dict.fromkeys(links))}
        item = {"id": hit.id, "record_type": hit.record_type, "name": hit.name,
                "source_pages": hit.source_pages, "data": data}
        # Never drop a quotation merely because a parent page was retrieved:
        # its window may stop before the original passage.
        for quote in hit.data.get("excerpts", []):
            wording = quote.get("text") if isinstance(quote, dict) else quote
            if not wording or not any(wording in text for text in texts):
                data.setdefault("excerpts", []).append(quote)
        original_hit = hit.record_type in {"manual_text", "manual_table"}
        if (hit.description and (original_hit or not any(texts))
                and not any(hit.description in text for text in texts)):
            item["description"] = hit.description
        if not any(texts) and hit.data.get("details"):
            data["details"] = hit.data["details"]
        hits.append(item)
    return hits, list(contexts.values())


def compact_feedback(value):
    """Keep current observations, executed actions and failures, including False and 0."""
    if isinstance(value, list):
        return [compact_feedback(v) for v in value]
    if not isinstance(value, dict):
        return value
    omit = {"image", "image_size", "coordinate_space", "bbox", "perception_calls",
            "source_record_ids", "knowledge", "required_observations", "raw_screen_caption"}
    # In a perception result a null reading is meaningful. It is not False.
    component = "target" in value and "confidence" in value
    return {k: compact_feedback(v) for k, v in value.items()
            if k not in omit and (component or v not in (None, [], {}))}
