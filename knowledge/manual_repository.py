"""Read the extracted records by ID, or search them through the shared RAG index."""
import json
from functools import cached_property
from pathlib import Path

from .retrieval.knowledge_retriever import DEFAULT_RECORDS, KnowledgeRetriever


class ManualKnowledgeRepository:
    def __init__(self, path=DEFAULT_RECORDS):
        self.path = Path(path)
        self.retriever = KnowledgeRetriever(records_path=self.path)

    @cached_property
    def records(self):
        with self.path.open(encoding="utf-8") as stream:
            return [json.loads(line) for line in stream if line.strip()]

    def all(self):
        return list(self.records)

    def by_id(self, record_id):
        return [row for row in self.records if row.get("id") == record_id]

    def search(self, query="", *, record_type=None, chapter_id=None, limit=10):
        return self.retriever.search(query, record_type=record_type or "record", chapter_id=chapter_id, limit=limit)
