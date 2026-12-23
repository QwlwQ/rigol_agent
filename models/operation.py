"""Compact operation plans exchanged between the LLM, VLM, and executor."""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


ManualQuery = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]


class RetrievalNeed(BaseModel):
    """A search facet, never a proposed executable step."""
    model_config = ConfigDict(extra="forbid")

    purpose: ManualQuery = Field(description="要核实的知识，保留对象、指代和限制")
    query: ManualQuery = Field(description="适合手册的独立短查询")


class RetrievalPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    needs: list[RetrievalNeed] = Field(max_length=4)


class StateExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: str = Field(min_length=1)
    observed_state: str | None = None
    displayed_value: str | None = Field(default=None, min_length=1, description="控件当前显示的文字值，须从当前图像核对")
    screen_state: str | None = None
    enabled: bool | None = None
    selected: bool | None = None
    expanded: bool | None = None
    visible: bool | None = None
    unit: str | None = None
    source: str | None = None


class KnowledgeSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    record_type: str
    name: str = ""
    description: str = ""
    data: dict[str, Any] = Field(default_factory=dict)
    source_pages: list[int] = Field(default_factory=list)
    confidence: float | None = None


class OperationStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step_id: str = Field(min_length=1)
    target: str = Field(min_length=1)
    action: Literal["click", "select", "manual", "observe", "rotate"]
    instruction: str = Field(min_length=1)
    intent: Literal["ensure", "act"] = Field(default="ensure", description="ensure 达成状态后跳过；act 明确要求执行一次动作，不因状态已满足而跳过")
    surface: Literal["screen", "physical"] = "screen"
    option_value: str | None = None
    read_fields: list[Literal["displayed_value", "unit", "source", "enabled", "selected", "expanded", "visible"]] = Field(default_factory=lambda: ["displayed_value"])
    condition: str | None = Field(default=None, description="旧说明字段，不执行表达式；运行条件必须放入 preconditions")
    preconditions: list[StateExpectation] = Field(default_factory=list)
    skip_if: list[StateExpectation] = Field(default_factory=list, description="准备步骤可跳过的条件，必须由后续步骤验证同一个子目标")
    expected_changes: list[StateExpectation] = Field(default_factory=list)
    knowledge_record_ids: list[str] = Field(default_factory=list)

    @property
    def selection_value(self) -> str | None:
        if self.action == "select":
            if self.option_value:
                return self.option_value
            return next((item.displayed_value for item in self.expected_changes
                         if item.target == self.target and item.displayed_value), None)
        return None

    @property
    def visual_target_description(self) -> str:
        """Text passed to the VLM for this step only."""
        return self.instruction


class OperationPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    goal: str = Field(min_length=1)
    operation: str = Field(min_length=1)
    steps: list[OperationStep]
    goal_conditions: list[StateExpectation] = Field(default_factory=list, description="整个任务的最终状态要求，与准备步骤的中间状态分开")
    preserve_targets: list[str] = Field(default_factory=list, description="用户要求保持不变的控件目标")
    knowledge: list[KnowledgeSummary] = Field(default_factory=list)
    requires_manual_completion: bool = Field(default=False, description=(
        "仅当已确认必须由人处理时为 true。此时只给 manual 步骤，instruction 说明具体缺口。"
        "可现场核对的条件放入 preconditions，不能因为未来可能看不清就要求人工。"))
    notes: list[str] = Field(default_factory=list)
    clarification_required: bool = False
    clarification_question: str | None = None
    manual_search_query: str | None = Field(default=None, max_length=180,
        description="旧版单条查询，新请求使用 manual_search_queries")
    manual_search_queries: list[ManualQuery] = Field(default_factory=list, max_length=3,
        description="每个缺失的手册依据单独一条查询。请求补查时 steps 必须为空")

    @property
    def search_queries(self) -> list[str]:
        return [self.manual_search_query] if self.manual_search_query else self.manual_search_queries

    @model_validator(mode="after")
    def check_empty_plan(self):
        self.manual_search_query = (self.manual_search_query or "").strip() or None
        if self.manual_search_query and self.manual_search_queries:
            raise ValueError("请仅使用 manual_search_queries 请求补查")
        if self.search_queries:
            if self.operation == "no_action" or self.steps or self.requires_manual_completion or self.clarification_required:
                raise ValueError("补查请求必须使用空步骤列表，不能混合终止、澄清或操作")
            return self
        if self.operation == "search":
            raise ValueError("手册补查必须提供有效查询")
        if (self.operation == "no_action") != (not self.steps):
            raise ValueError("只有 no_action 或有效的手册补查请求可使用空步骤列表")
        return self

