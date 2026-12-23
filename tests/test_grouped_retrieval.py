"""Offline integration of the retrieval, planner and execution boundaries."""
import json

import httpx
import pytest

from agent.llm import LLMClient
from agent.phase3_loop import Phase3Loop
from knowledge.retrieval.grouped import GroupedRetrieval
from knowledge.retrieval.sections import ManualSections
from models.errors import AgentError
from models.operation import KnowledgeSummary, OperationPlan, RetrievalNeed, RetrievalPlan
from planning.operation_planner import OperationPlanner


GOAL = "打开模拟通道CH3，并且测量其周期值"
NEEDS = [RetrievalNeed(purpose="开启 CH3", query="打开模拟通道"),
         RetrievalNeed(purpose="获取 CH3 周期", query="测量周期")]


def hit(key, **data):
    return KnowledgeSummary(id=key, record_type="manual_text", description="原文", data=data)


class Corpus:
    def __init__(self):
        self.calls = []

    def retrieve(self, q):
        self.calls.append(q)
        return [hit("shared"), *(hit(f"{q}-{i}") for i in range(8))]


def test_group_budget_sharing_and_merged_purposes():
    corpus = Corpus()
    session = GroupedRetrieval(corpus, GOAL)
    detail = session.initial([*NEEDS, RetrievalNeed(purpose="周期单位", query=" 测量周期 ")])
    assert corpus.calls == [GOAL, "打开模拟通道", "测量周期"]
    assert len(set(x.id for x in session.evidence)) == len(session.evidence) == 8
    assert "周期单位" in session.groups[-1]["purpose"]
    for group in detail["groups"]:
        assert "shared" in group["evidence_ids"] and group["query"] + "-0" in group["evidence_ids"]
        assert len(group["candidate_ids"]) > len(group["evidence_ids"])
    with pytest.raises(AgentError, match="重复"):
        session.supplement(["测量周期", GOAL], 1)


def test_two_rounds_via_typed_model_keep_goal_and_allow_intermediate_navigation():
    corpus, calls, log = Corpus(), [], []
    context = {"initial_observation": {"screen_state": "main_screen"}}

    def respond(request):
        body = json.loads(request.content)
        payload = json.loads(body["messages"][-1]["content"][0]["text"])
        assert payload["goal"] == GOAL
        name = body["response_format"]["json_schema"]["name"]
        calls.append(name)
        if name == "retrieval_plan":
            assert "steps" not in payload["output_schema"]["properties"]
            reply = RetrievalPlan(needs=NEEDS).model_dump()
        else:
            assert payload["execution_feedback"] == context
            assert payload["search_remaining"] == 4 - len(calls)
            allowed = {item["id"] for item in payload["manual_evidence"]}
            assert all(set(group["evidence_ids"]) <= allowed for group in payload["retrieval_groups"])
            if len(calls) < 4:
                missing = ["测量菜单入口", "选择信源", "选择信源"] if len(calls) == 2 else ["跨页操作", "结果读取"]
                reply = dict(goal=GOAL, operation="search", manual_search_queries=missing, steps=[])
            else:
                assert len(allowed) == 14
                assert {"选择信源-0", "测量菜单入口-0", "跨页操作-0", "结果读取-0"} <= allowed
                # A navigation action absent from the goal and initial questions is allowed.
                reply = dict(goal="模型改写", operation="measurement", steps=[
                    dict(step_id="open", action="click", target="CH3", instruction="打开 CH3",
                         expected_changes=[dict(target="CH3", enabled=True)], knowledge_record_ids=["打开模拟通道-0"]),
                    dict(step_id="enter", action="click", target="Measure", instruction="进入测量菜单",
                         expected_changes=[dict(target="screen", screen_state="measurement_panel")],
                         knowledge_record_ids=["测量菜单入口-0"]),
                    dict(step_id="read", action="observe", target="周期", instruction="读取 CH3 的周期",
                         read_fields=["source", "unit", "displayed_value"])])
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps(reply, ensure_ascii=False)}}]})

    client = LLMClient(model="mock", api_key="mock", structured_output="json_schema",
                       transport=httpx.MockTransport(respond))
    try:
        planner = OperationPlanner(evidence=corpus, llm=client, audit=lambda event, obj: log.append((event, obj)))
        final = planner.plan(GOAL, context=context)
        assert planner._needs(GOAL)[1] == "cached"
    finally:
        client.close()
    assert calls == ["retrieval_plan"] + ["operation_plan"] * 3
    assert corpus.calls == [GOAL, "打开模拟通道", "测量周期", "测量菜单入口", "选择信源", "跨页操作", "结果读取"]
    assert final.goal == GOAL and final.steps[1].target == "Measure"
    assert [data["round"] for event, data in log if event == "retrieval"] == [0, 1, 2]


def test_bad_split_falls_back_to_verbatim_search_without_schema_retry():
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {
            "content": '{"needs":[{"query":" ", "purpose":"missing"}]}'}}]})

    client = LLMClient(model="mock", api_key="mock", transport=httpx.MockTransport(respond))
    corpus = Corpus()
    try:
        session = OperationPlanner(llm=client, evidence=corpus).initial_retrieval(GOAL)
    finally:
        client.close()
    assert corpus.calls == [GOAL] and len(requests) == 1 and session.search_budget == 1


def test_search_requests_fail_closed_and_have_a_hard_budget():
    class Model:
        def plan_retrieval(self, messages):
            return RetrievalPlan(needs=NEEDS)

        def plan_operation(self, messages):
            number = json.loads(messages[-1]["content"])["search_remaining"]
            return OperationPlan(goal=GOAL, operation="search", steps=[], manual_search_queries=[f"问题{number}"])

    corpus = Corpus()
    with pytest.raises(AgentError, match="两轮"):
        OperationPlanner(evidence=corpus, llm=Model()).plan(GOAL)
    assert corpus.calls[-2:] == ["问题2", "问题1"]
    pending = OperationPlan(goal=GOAL, operation="search", steps=[], manual_search_queries=["需要补查"])
    result = Phase3Loop(None, None).run(GOAL, initial_plan=pending, image_provider=pytest.fail,
                                         click_executor=pytest.fail, target_size=(100, 100))
    assert result.status == "failed" and not result.observations
    for bad in ([" "], ["a", "b", "c", "d"]):
        with pytest.raises(ValueError):
            OperationPlan(goal=GOAL, operation="search", steps=[], manual_search_queries=bad)
    with pytest.raises(ValueError):
        OperationPlan(goal=GOAL, operation="search", manual_search_queries=["abc"],
                      steps=[dict(step_id="1", target="CH3", action="click", instruction="点击")])


def test_no_new_evidence_stops_before_another_call():
    class Model:
        def plan_operation(self, messages):
            return OperationPlan(goal=GOAL, operation="search", steps=[], manual_search_queries=["不同查询"])

    class SameHits:
        def retrieve(self, query):
            return [hit("same")]

    with pytest.raises(AgentError, match="未找到更多"):
        OperationPlanner(evidence=SameHits(), llm=Model()).plan(GOAL)


def test_section_expansion_stops_at_siblings_and_gaps():
    def row(page, text):
        return dict(chunk_id=f"p{page}", pages=[page], text=text, source_refs=[
            f"#/texts/{page * 10 + i}" for i in range(len(text.splitlines()))])

    sections = ManualSections({1: row(1, "1.1 旧章节\n不可借用\n1.2 功能\n父级说明"),
                               2: row(2, "1.2.1 选择参数\n步骤一"),
                               3: row(3, "步骤二"), 4: row(4, "步骤三\n1.2.2 其它\n不相关"),
                               7: row(7, "缺页后内容")})
    parts = list(sections.expand({"p3": (0, 3)}))
    assert [part["pages"] for part in parts] == [[2], [1], [4]]
    assert parts[1]["text"] == "1.2 功能\n父级说明"
    assert parts[1]["source_refs"] == ["#/texts/12", "#/texts/13"]
    assert parts[2]["text"] == "步骤三"
    assert not list(sections.expand({"p7": (0, 2)}))


def test_existing_manual_record_recovers_menu_and_parameter_instructions():
    rag = pytest.importorskip("knowledge.retrieval.rag")
    index = object.__new__(rag.ManualRag)
    index.sources = {row["chunk_id"]: row for row in map(json.loads, rag.CHUNKS.read_text().splitlines())}
    index.figure_notes = rag.yaml.safe_load(rag.FIGURES.read_text())
    # Use actual source refs and the existing record, without requiring cached vectors.
    record = next(row for row in map(json.loads, rag.RECORDS.read_text().splitlines())
                  if row["id"] == "horizontal_measurement_parameters")
    pages = [key for key, source in index.sources.items() if set(source["source_refs"]) & set(record["source_refs"])]
    summary = KnowledgeSummary(id=record["id"], name=record["name"], record_type=record["record_type"],
                               data={"source_chunk_ids": pages, "excerpts": record["source_text"]})
    contexts = index._with_context(summary).data["source_contexts"]
    by_page = {c["pages"][0]: c for c in contexts}
    assert "点击屏幕右上方工具栏中的 测量" in by_page[125]["text"]
    assert "10.1 AUTO" not in by_page[125]["text"]
    assert "10.2.2 选择测量参数" in by_page[131]["text"] and "#/texts/2362" in by_page[131]["source_refs"]
    assert "水平：包含周期" in by_page[132]["text"]
    assert "图 10.5" in by_page[133]["text"] and 134 not in by_page


def test_linked_raw_page_protects_low_ranked_parameter_record_from_other_groups():
    class Ranked:
        def retrieve(self, q):
            if q != "测量周期":
                return [hit(f"{q}-{i}") for i in range(8)]
            return [hit("光标"), hit("快速测量", source_chunk_ids=["p125"]), hit("频率计"),
                    hit("定义", chunk_id="p126"), hit("水平参数", source_chunk_ids=["p132"]),
                    hit("入口", chunk_id="p125"), hit("水平原文", chunk_id="p132")]

    session = GroupedRetrieval(Ranked(), GOAL)
    batch = session.initial(NEEDS)
    assert batch["groups"][2]["candidate_ids"][4] == "水平参数"
    assert session.groups[2]["evidence_ids"][:2] == ["快速测量", "水平参数"]


def test_structured_record_anchor_uses_matching_text_on_cited_page_only():
    rag = pytest.importorskip("knowledge.retrieval.rag")
    index = object.__new__(rag.ManualRag)
    index.figure_notes = []
    index.sources = {
        "first": dict(chunk_id="first", pages=[1], text="2.1 目标入口\n入口说明\n2.1.1 上节"),
        "second": dict(chunk_id="second", pages=[2], text="上节的公式\n2.1.2 参数\n以下是参数选择列表的各个选项"),
    }
    summary = KnowledgeSummary(id="fact", record_type="definition", description="此处是参数选择列表的各个选项",
                               data={"source_chunk_ids": ["second"], "excerpts": [{"text": "上节的公式"}]})
    contexts = index._with_context(summary).data["source_contexts"]
    assert contexts[1]["section"] == "2.1 目标入口"
    assert "2.1.1" not in contexts[1]["text"]
    summary.data["source_chunk_ids"] = []
    assert not index._with_context(summary).data["source_contexts"]
