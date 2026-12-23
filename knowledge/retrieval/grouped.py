"""Collect evidence per question, without converting questions into device actions."""
import re
import time

from models.errors import AgentError


def query_key(query):
    return re.sub(r"\s+", " ", query.strip()).casefold()


def _by_source(query, ranking):
    """Give each directly linked record/page pair one slot before redundant hits.

    Only original RRF hits participate. A shared source helps coverage, not
    verification: the planner still needs to check the actual wording.
    """
    pages = {item.data["chunk_id"] for item in ranking if item.data.get("chunk_id")}
    linked = {key for item in ranking for key in item.data.get("source_chunk_ids", [])[:2]}
    paired = pages & linked
    covered = set()
    pairs, singles, repeats = [], [], []
    # Resolve a literal record title before a broader same-page hit, e.g. two
    # opposite operations described together. Do not infer intent from substrings.
    for item in sorted(ranking, key=lambda hit: query_key(hit.name) != query_key(query)):
        keys = ({item.data["chunk_id"]} if item.data.get("chunk_id")
                else set(item.data.get("source_chunk_ids", [])[:2]))
        if keys and keys <= covered:
            repeats.append(item)
        elif keys & paired:
            pairs.append(item)
        else:
            singles.append(item)
        covered.update(keys)
    remaining = singles + repeats
    if pairs and not any(item.data.get("chunk_id") for item in pairs):
        # Prefer the highest ranked original window over unrelated summaries.
        original = next(item for item in ranking if item.data.get("chunk_id"))
        remaining.remove(original)
        pairs.append(original)
    return pairs + remaining


def _round_robin(rankings, limit, excluded):
    # A global rank sum lets a popular but unrelated section crowd out a rare need.
    # Each group gets one new ID per pass. Shared hits consume a single slot.
    queues = [iter(items) for items in rankings]
    seen = set(excluded)
    chosen = []
    while len(chosen) < limit:
        previous = len(chosen)
        for queue in queues:
            hit = next((item for item in queue if item.id not in seen), None)
            if hit is not None:
                seen.add(hit.id)
                chosen.append(hit)
                if len(chosen) == limit:
                    return chosen
        if len(chosen) == previous:
            break
    return chosen


class GroupedRetrieval:
    """One planning attempt. Only this session's evidence IDs may be cited."""

    def __init__(self, retriever, goal):
        self.retriever = retriever
        self.goal = goal
        self.evidence = []
        self.groups = []
        self.queries = set()

    @property
    def search_budget(self):
        return 2 if sum(group["round"] == 0 for group in self.groups) > 1 else 1

    def initial(self, needs):
        # The original text is always searched verbatim, even if the model paraphrased it.
        return self._run([("完整任务", self.goal), *((n.purpose, n.query) for n in needs)], 0, 8)

    def supplement(self, queries, round_number):
        return self._run([("待补依据", q) for q in queries], round_number, 3)

    def _run(self, requests, round_number, limit):
        pending = {}
        for purpose, query in requests:
            key = query_key(query)
            if key and key not in self.queries:
                purposes, _ = pending.setdefault(key, ([], query))
                if purpose not in purposes:
                    purposes.append(purpose)
        if not pending:
            raise AgentError("补查仅重复已有查询，未执行。请核对缺失的手册依据。")
        started = time.perf_counter()
        self.queries.update(pending)
        queries = [q for _, q in pending.values()]
        batch = getattr(self.retriever, "retrieve_many", None)
        rankings = batch(queries) if batch else [self.retriever.retrieve(q) for q in queries]
        old = {item.id for item in self.evidence}
        if round_number:
            queues = [_by_source(q, items) for q, items in zip(queries, rankings, strict=True)]
        elif len(rankings) > 1:
            # Keep the whole-task ranking as a recall path, not a second global fusion.
            queues = [_by_source(q, items) for q, items in zip(queries[1:], rankings[1:], strict=True)]
            queues.append(rankings[0])
        else:
            queues = rankings
        added = _round_robin(queues, limit, old)
        self.evidence.extend(added)
        details = []
        for (purposes, query), ranking in zip(pending.values(), rankings, strict=True):
            ids = [item.id for item in ranking]
            group = dict(round=round_number, purpose=" / ".join(purposes), query=query,
                         evidence_ids=[item.id for item in self.evidence if item.id in ids])
            self.groups.append(group)
            details.append({**group, "candidate_ids": ids})
        return dict(query=queries[0] if len(queries) == 1 else self.goal,
                    goal=self.goal, round=round_number, groups=details,
                    elapsed_s=time.perf_counter() - started,
                    evidence=[item.model_dump(mode="json") for item in added])
