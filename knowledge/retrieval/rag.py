"""Local DHO804 manual index. Only the retrieval environment needs the RAG extras."""
import errno
import hashlib
import json
import logging
import re
import tempfile
from collections import defaultdict
from copy import copy
from difflib import SequenceMatcher
from functools import cached_property, lru_cache
from pathlib import Path

import jieba
import yaml
from fastembed import TextEmbedding
from llama_index.core import StorageContext, VectorStoreIndex, load_index_from_storage
from llama_index.core.embeddings import BaseEmbedding
from llama_index.core.llms import MockLLM
from llama_index.core.postprocessor.types import BaseNodePostprocessor
from llama_index.core.retrievers import BaseRetriever, QueryFusionRetriever, VectorIndexRetriever
from llama_index.core.retrievers.fusion_retriever import FUSION_MODES
from llama_index.core.schema import NodeWithScore, TextNode
from llama_index.core.storage.docstore import SimpleDocumentStore
from llama_index.core.storage.index_store import SimpleIndexStore
from llama_index.retrievers.bm25 import BM25Retriever

from models.errors import AgentError
from models.operation import KnowledgeSummary
from .sections import ManualSections

ROOT = Path(__file__).resolve().parents[2]
RECORDS = ROOT / "data/knowledge/DHO804/manual_extracted/knowledge_records.jsonl"
CHUNKS = ROOT / "data/index/DHO804/source_chunks.jsonl"
FIGURES = ROOT / "data/knowledge/DHO804/manual_figures.yaml"
INDEX = ROOT / "data/index/DHO804/manual_rag"
MODEL = "BAAI/bge-small-zh-v1.5"
CHAPTER_CONFIG = ROOT / "config/manual.yaml"
FORMAT = "llamaindex-hybrid-v2-context"
jieba.setLogLevel(logging.WARNING)


def _terms(text):
    return [term for term in jieba.lcut(text.casefold()) if re.search(r"\w", term)]


def _source_anchor(summary, text):
    """Locate a literal span on an already linked page. Never create a new citation."""
    if summary.data.get("chunk_id"):
        return summary.description
    # Some extracted records cite the preceding formula or figure caption. A
    # longer verbatim phrase can disambiguate the section on that same page.
    match = SequenceMatcher(None, summary.description, text, autojunk=False).find_longest_match()
    if match.size >= 10:
        return text[match.b:match.b + match.size]
    if summary.name and summary.name in text:
        return summary.name
    return next((q["text"] for q in summary.data.get("excerpts", [])
                 if q.get("text") and not q["text"].startswith("|") and q["text"] in text), "")


def _fingerprint(records, chunks):
    inputs = [records, chunks]
    if chunks.resolve() == CHUNKS:
        inputs.append(CHAPTER_CONFIG)
    return [FORMAT, MODEL, *(hashlib.sha256(path.read_bytes()).hexdigest() for path in inputs)]


def _windows(lines, size=380):
    """Keep short complete lines together and retain bounded overlap for long lines."""
    block = ""
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if len(block) + len(line) > size and block:
            yield block
            block = ""
        while len(line) > size:
            yield line[:size]
            line = line[size - 40:]
        block = (block + "\n" + line).strip()
    if block:
        yield block


def _nodes(records, chunks):
    with records.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            # The business id is non-unique in the extraction. Cite a snapshot-local row.
            text = f"{row.get('name', '')} {row.get('description', '')}"
            details = json.dumps(row.get("data", {}), ensure_ascii=False)
            quotes = []
            for element in row.get("source_text", []):
                if isinstance(element, dict) and element.get("text"):
                    quotes.append({"ref": element["source_ref"], "text": element["text"][:260]})
            hints = {key: value for key, value in row.get("data", {}).items()
                     if key.lower().replace("-", "_") in {"required_observation", "required_observations",
                         "required_component", "required_components", "observation_targets"}}
            summary = KnowledgeSummary(
                id=f"record:{number}:{row['id']}", record_type=row["record_type"],
                name=row.get("name", ""), description=row.get("description", "")[:360],
                data={**hints, "chapter": row.get("chapter_title"), "chapter_id": row.get("chapter_id"), "details": details[:360],
                      "source_refs": row.get("source_refs", [])[:12], "excerpts": quotes[:5],
                      "verification_status": row.get("verification_status", "unverified")},
                source_pages=row.get("source_pages") or row.get("pages", []), confidence=row.get("confidence"),
            )
            yield summary, text + " " + details[:500], "record", summary.id, row

    page_chapters = {}
    if chunks.resolve() == CHUNKS:
        config = yaml.safe_load(CHAPTER_CONFIG.read_text(encoding="utf-8"))
        for chapter in config["normalize_scope"]["chapters"]:
            for start, end in chapter["page_ranges"]:
                for page in range(start, end + 1):
                    page_chapters[page] = chapter["id"]
    with chunks.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            chapters = {page_chapters.get(page) for page in row["pages"]}
            chapter = row.get("chapter_id") or (chapters.pop() if len(chapters) == 1 else None)
            for kind, lines in (("text", row["text"].splitlines()),
                                ("table", [json.dumps(table, ensure_ascii=False) for table in row["tables"]])):
                for i, passage in enumerate(_windows(lines)):
                    summary = KnowledgeSummary(
                        id=f"{row['chunk_id']}:{kind}:{i}", record_type="manual_" + kind,
                        name=f"手册第 {row['pages'][0]} 页", description=passage,
                        data={"chunk_id": row["chunk_id"], "chapter_id": chapter}, source_pages=row["pages"],
                    )
                    yield summary, passage, "manual", row["chunk_id"], row


def _encoder(offline):
    return TextEmbedding(MODEL, cache_dir=str(ROOT / ".tmp/rag-models"),
                         threads=2, local_files_only=offline)


class LocalBGE(BaseEmbedding):
    """Use the project's cached ONNX weights and FastEmbed's query/passage methods."""

    model_name: str = MODEL
    embed_batch_size: int = 16
    offline: bool = True

    @cached_property
    def encoder(self):
        return _encoder(offline=self.offline)

    def _get_query_embedding(self, query):
        return next(self.encoder.query_embed(query)).tolist()

    async def _aget_query_embedding(self, query):
        return self._get_query_embedding(query)

    def _get_text_embedding(self, text):
        return self._get_text_embeddings([text])[0]

    def _get_text_embeddings(self, texts):
        return [v.tolist() for v in self.encoder.passage_embed(texts, batch_size=self.embed_batch_size)]


# BM25's plugin accepts a token regex, but not a Chinese segmentation function.
# Segment both sides and give fusion the same canonical node on both branches.
BM25_OPTIONS = dict(skip_stemming=True, token_pattern=r"(?u)\b\w+\b")


def _lexical_index(nodes):
    lexical_nodes = [TextNode(id_=node.node_id, text=" ".join(_terms(node.text))) for node in nodes]
    return BM25Retriever(nodes=lexical_nodes, language=None, **BM25_OPTIONS)


class ChineseBM25(BaseRetriever):
    def __init__(self, index, depth, docstore):
        super().__init__()
        # Share the read-only corpus and score arrays, keep top_k local to this call.
        self.retriever = copy(index)
        self.retriever.similarity_top_k = depth
        self.docstore = docstore

    def _retrieve(self, query_bundle):
        query = " ".join(_terms(query_bundle.query_str))
        if not query:
            return []
        return [NodeWithScore(node=self.docstore.get_node(hit.node_id), score=hit.score)
                for hit in self.retriever.retrieve(query) if hit.score > 0]


class ManualEvidencePostprocessor(BaseNodePostprocessor):
    """Reserve space for both extracted facts and original wording in the planner prompt."""

    limit: int
    balance_sources: bool

    def _postprocess_nodes(self, nodes, query_bundle=None):
        if not self.balance_sources:
            return nodes[:self.limit]
        selected = []
        counts = defaultdict(int)
        for hit in nodes:
            kind = hit.node.metadata["kind"]
            if counts[kind] < (self.limit + 1) // 2:
                selected.append(hit)
                counts[kind] += 1
                if len(selected) == self.limit:
                    return selected
        # A corpus or candidate set may contain only a single kind.
        chosen = {hit.node_id for hit in selected}
        remainder = [hit for hit in nodes if hit.node_id not in chosen]
        return selected + remainder[:self.limit - len(selected)]


def _snapshot(records, chunks, index):
    signature = json.dumps(_fingerprint(records, chunks)).encode()
    return index / hashlib.sha256(signature).hexdigest()


def build_index(records=RECORDS, chunks=CHUNKS, index=INDEX, *, offline=False):
    snapshot = _snapshot(records, chunks, index)
    if snapshot.is_dir():
        return json.loads((snapshot / "count.json").read_text())
    index.mkdir(parents=True, exist_ok=True)
    nodes, evidence, sources = [], {}, {}
    for summary, text, kind, source_id, raw in _nodes(records, chunks):
        metadata = {"evidence_id": summary.id, "kind": kind, "record_type": summary.record_type,
                    "chapter_id": summary.data.get("chapter_id") or ""}
        nodes.append(TextNode(id_=summary.id, text=text, metadata=metadata,
                              excluded_embed_metadata_keys=list(metadata),
                              excluded_llm_metadata_keys=list(metadata)))
        evidence[summary.id] = summary.model_dump()
        sources[source_id] = raw

    # Link only manual pages which actually contain a cited element.
    by_ref = defaultdict(list)
    for row in sources.values():
        if "chunk_id" in row:
            for ref in row.get("source_refs", []):
                by_ref[ref].append(row["chunk_id"])
    for key, item in evidence.items():
        if key in sources and "source_refs" in sources[key]:
            item["data"]["source_chunk_ids"] = list(dict.fromkeys(
                page for ref in sources[key]["source_refs"] for page in by_ref[ref]))

    with tempfile.TemporaryDirectory(dir=index) as directory:
        stage = Path(directory) / "snapshot"
        stage.mkdir()
        vector = VectorStoreIndex(nodes, embed_model=LocalBGE(offline=offline))
        vector.storage_context.persist(persist_dir=str(stage / "vector"))
        if nodes:
            _lexical_index(nodes).persist(str(stage / "bm25"))
        for name, value in (("evidence", evidence), ("sources", sources), ("count", len(nodes))):
            (stage / f"{name}.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        if snapshot != _snapshot(records, chunks, index):
            raise AgentError("构建期间手册有变化，请重新运行 scripts/manual/build_rag_index.py")
        try:
            stage.rename(snapshot)
        except OSError as exc:
            if exc.errno not in (errno.EEXIST, errno.ENOTEMPTY) or not snapshot.is_dir():
                raise
    return len(nodes)


class ManualRag:
    def __init__(self, records=RECORDS, chunks=CHUNKS, index=INDEX):
        self.snapshot = _snapshot(records, chunks, index)
        self.figure_notes = (yaml.safe_load(FIGURES.read_text(encoding="utf-8")) or []
                             if chunks.resolve() == CHUNKS else [])
        if not self.snapshot.is_dir():
            raise AgentError("手册索引缺失或版本已变化，请重新运行 .venv/bin/python scripts/manual/build_rag_index.py")
        self.evidence = {key: KnowledgeSummary.model_validate(item) for key, item in
                         json.loads((self.snapshot / "evidence.json").read_text(encoding="utf-8")).items()}
        directory = self.snapshot / "vector"
        # The 0.12 file loaders for these two stores print to stdout, which is
        # the JSON transport for ROS subprocess clients. Use their dict loaders.
        storage = StorageContext.from_defaults(
            persist_dir=str(directory),
            docstore=SimpleDocumentStore.from_dict(json.loads((directory / "docstore.json").read_bytes())),
            index_store=SimpleIndexStore.from_dict(json.loads((directory / "index_store.json").read_bytes())),
        )
        self.vector = load_index_from_storage(storage, embed_model=LocalBGE())
        if self.evidence:
            self.bm25 = self._load_bm25(self.snapshot / "bm25")
        # Filtered BM25 indexes use statistics from the requested corpus only.
        self.filtered_lexical = lru_cache(maxsize=4)(self._filtered_lexical)

    def _linked_figures(self, row):
        """Attach reviewed figure descriptions only through references in this manual."""
        refs = set(row.get("source_refs", []))
        for note in self.figure_notes:
            if refs.isdisjoint(note["linked_text_refs"]):
                continue
            page = self.sources.get(note["chunk_id"], {})
            if (note["figure"] not in page.get("text", "") or
                    not any(img.get("source_ref") == note["source_ref"] for img in page.get("images", []))):
                continue  # Stale annotations must not become evidence for another figure.
            yield {**note, "pages": page["pages"]}

    def _with_context(self, summary):
        """Return source wording alongside a hit; never merge different chapters by name."""
        result = summary.model_copy(deep=True)
        chunk_ids = ([summary.data["chunk_id"]] if summary.data.get("chunk_id") else
                     summary.data.get("source_chunk_ids", [])[:2])
        contexts = []
        anchors = {}
        for chunk_id in chunk_ids:
            row = self.sources.get(chunk_id)
            if not row:
                continue
            text = row.get("text", "")
            # Keep a bounded section around the actual quote, not an arbitrary page prefix.
            anchor = _source_anchor(summary, text)
            position = text.find(anchor)
            if anchor and position >= 0:
                anchors[chunk_id] = (position, len(anchor))
            start = max(0, position - 500) if position >= 0 else 0
            contexts.append({"chunk_id": chunk_id, "pages": row.get("pages", []),
                             "source_refs": row.get("source_refs", []),
                             "text": text[start:start + 2500], "text_start": start,
                             "truncated": len(text) > 2500,
                             "tables": row.get("tables", [])[:1]})
            figures = list(self._linked_figures(row))
            if figures:
                contexts[-1]["figures"] = figures
        for part in self.sections.expand(anchors):
            figures = list(self._linked_figures(part))
            if figures:
                part["figures"] = figures
            contexts.append(part)
        result.data["source_contexts"] = contexts
        return result

    @cached_property
    def sections(self):
        return ManualSections(self.sources)

    @staticmethod
    def _load_bm25(directory):
        retriever = BM25Retriever.from_persist_dir(str(directory))
        # Plugin 0.5 persists corpus and scores but omits tokenizer settings.
        retriever.skip_stemming = BM25_OPTIONS["skip_stemming"]
        retriever.token_pattern = BM25_OPTIONS["token_pattern"]
        return retriever

    def _filtered_lexical(self, node_ids):
        return _lexical_index(self.vector.docstore.get_nodes(node_ids))

    @cached_property
    def sources(self):
        return json.loads((self.snapshot / "sources.json").read_text(encoding="utf-8"))

    def retrieve(self, query, *, limit=8, record_type=None, chapter_id=None):
        if not query.strip() or limit < 1 or not self.evidence:
            return []
        filtered = bool(record_type or chapter_id)
        ids = None
        lexical = self.bm25
        if filtered:
            ids = tuple(key for key, item in self.evidence.items()
                        if (not chapter_id or item.data.get("chapter_id") == chapter_id)
                        and (not record_type or record_type == item.record_type
                             or record_type == ("manual" if "chunk_id" in item.data else "record")))
            if not ids:
                return []
            lexical = self.filtered_lexical(ids)
        depth = min(max(40, limit), len(ids) if filtered else len(self.evidence))
        dense = VectorIndexRetriever(index=self.vector, node_ids=ids, similarity_top_k=depth)
        sparse = ChineseBM25(lexical, depth, self.vector.docstore)
        # Fusion resolves an LLM even with expansion disabled. No generation runs.
        fusion = QueryFusionRetriever([dense, sparse], mode=FUSION_MODES.RECIPROCAL_RANK,
                                      num_queries=1, use_async=False, llm=MockLLM(),
                                      similarity_top_k=2 * depth)
        processor = ManualEvidencePostprocessor(limit=limit, balance_sources=not filtered)
        hits = processor.postprocess_nodes(fusion.retrieve(query))
        return [self._with_context(self.evidence[hit.node_id]) for hit in hits]

    def full_records(self, query, **options):
        return [{**self.sources[item.data.get("chunk_id", item.id)], "evidence_id": item.id,
                 "matched_evidence": item.model_dump()} for item in self.retrieve(query, **options)]
