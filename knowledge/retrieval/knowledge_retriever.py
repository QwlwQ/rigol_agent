"""Shared manual RAG interface for planning, observation, tools and CLI."""
import json
import subprocess
import sys
import tempfile
from functools import cached_property
from pathlib import Path

from knowledge.schemas import KnowledgeRecord
from models.errors import AgentError
from models.operation import KnowledgeSummary
from .observation_targets import build_observation_plan

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RECORDS = ROOT / "data/knowledge/DHO804/manual_extracted/knowledge_records.jsonl"


class KnowledgeRetriever:
    def __init__(self, repository=None, *, records_path=None):
        path = repository.path if repository is not None else records_path
        self.records_path = Path(path or DEFAULT_RECORDS).resolve()

    @cached_property
    def local_index(self):
        try:
            from .rag import ManualRag, build_index
        except ModuleNotFoundError as exc:
            if exc.name.split(".")[0] not in {"jieba", "fastembed", "llama_index", "bm25s", "Stemmer"}:
                raise
            return None
        if self.records_path == DEFAULT_RECORDS:
            return ManualRag()
        # A caller-supplied corpus has no matching manual pages. Keep its index isolated.
        self._temporary_index = tempfile.TemporaryDirectory()
        directory = Path(self._temporary_index.name)
        chunks, index = directory / "chunks.jsonl", directory / "index"
        chunks.touch()
        build_index(self.records_path, chunks, index, offline=True)
        return ManualRag(self.records_path, chunks, index)

    def _query(self, query, *, limit, record_type, chapter_id, full):
        if not query.strip() or limit < 1:
            return []
        if self.local_index is not None:
            run = self.local_index.full_records if full else self.local_index.retrieve
            return run(query, limit=limit, record_type=record_type, chapter_id=chapter_id)
        rows = self._subprocess(query, limit=limit, record_type=record_type, chapter_id=chapter_id, full=full)
        return rows if full else [KnowledgeSummary.model_validate(row) for row in rows]

    def retrieve_many(self, queries):
        """Independent rankings, sharing one model load even from ROS Python."""
        if self.local_index is not None or len(queries) < 2:
            return [self.retrieve(query) for query in queries]
        groups = self._subprocess(json.dumps(queries, ensure_ascii=False), batch=True)
        return [[KnowledgeSummary.model_validate(row) for row in group] for group in groups]

    def _subprocess(self, query, *, limit=8, record_type=None, chapter_id=None, full=False, batch=False):
        python = ROOT / ".venv/bin/python"
        if not python.is_file() or Path(sys.prefix) == python.parents[1]:
            raise AgentError("缺少 RAG 依赖，请运行 .venv/bin/python -m pip install -e '.[rag]'")
        # ROS system Python can delegate retrieval to the project environment.
        cmd = [str(python), str(ROOT / "scripts/search_knowledge.py"), "--limit", str(limit)]
        if record_type:
            cmd.extend(["--type", record_type])
        if chapter_id:
            cmd.extend(["--chapter", chapter_id])
        if self.records_path != DEFAULT_RECORDS:
            cmd.extend(["--records", str(self.records_path)])
        if full:
            cmd.append("--full")
        if batch:
            cmd.append("--batch")
        try:
            result = subprocess.run([*cmd, "--", query], capture_output=True, text=True, timeout=90)
        except subprocess.TimeoutExpired as exc:
            raise AgentError("本地手册检索超时") from exc
        if result.returncode:
            raise AgentError("本地手册检索失败：" + result.stderr.strip()[-600:])
        return json.loads(result.stdout)

    def retrieve(self, query, *, limit=8, record_type=None, chapter_id=None):
        return self._query(query, limit=limit, record_type=record_type, chapter_id=chapter_id, full=False)

    def search(self, query, *, limit=8, record_type=None, chapter_id=None):
        """Original JSONL payload of each RAG hit, alongside its unambiguous evidence ID."""
        return self._query(query, limit=limit, record_type=record_type, chapter_id=chapter_id, full=True)

    @staticmethod
    def _observation_record(item):
        return KnowledgeRecord(
            **item.model_dump(), chapter_id=item.data.get("chapter_id"),
            chapter_title=item.data.get("chapter") or "", source_refs=item.data.get("source_refs", []),
            source_text=item.data.get("excerpts", []), pages=item.source_pages,
        )

    @classmethod
    def observation_from_evidence(cls, query, evidence):
        return build_observation_plan(query, [cls._observation_record(item) for item in evidence])

    def observation_plan(self, query, **options):
        return self.observation_from_evidence(query, self.retrieve(query, **options))

    def records(self, query, **options):
        records = []
        for raw in self.search(query, **options):
            item = KnowledgeSummary.model_validate(raw.pop("matched_evidence"))
            if item.record_type in {"manual_text", "manual_table"}:
                records.append(self._observation_record(item))
            else:
                records.append(KnowledgeRecord.model_validate({**raw, "id": item.id}))
        return records

    def required_observations(self, query, **options):
        return self.observation_plan(query, **options).targets

    operation_summaries = retrieve
