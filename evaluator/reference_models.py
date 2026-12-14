# -*- coding: utf-8 -*-
"""多源基准（snapshot / cli）的统一数据模型。

本模块不导入 evaluator.models，避免与 CaseContract 形成循环依赖。
所有新字段都带默认值，历史 SQL 链路不会触碰这些类型。
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class ReferenceSourceType(str, Enum):
    CLI = "cli"
    SNAPSHOT = "snapshot"
    SQL = "sql"


class ReferenceStatus(str, Enum):
    OK = "ok"
    TRUE_ZERO = "true_zero"
    PARTIAL_MISSING = "partial_missing"
    CALIBER_CONFLICT = "caliber_conflict"
    SOURCE_UNAVAILABLE = "source_unavailable"
    FETCH_ERROR = "fetch_error"


class CaliberState(str, Enum):
    CONFIRMED = "confirmed"
    PENDING_CONFIRMATION = "pending_confirmation"
    SOURCE_BLOCKED = "source_blocked"


class ReferenceTable(BaseModel):
    """一张基准表（单值题也使用 shape=scalar 的一行表）。"""

    model_config = ConfigDict(extra="forbid")

    name: str = "primary"
    label: str = ""
    shape: Literal["scalar", "series", "table", "kv", "none"] = "table"
    columns: List[str] = Field(default_factory=list)
    rows: List[Dict[str, Any]] = Field(default_factory=list)
    row_key: List[str] = Field(default_factory=list)
    units: Dict[str, str] = Field(default_factory=dict)
    field_scales: Dict[str, str] = Field(default_factory=dict)
    tolerances: Dict[str, float] = Field(default_factory=dict)
    row_count: int = 0
    truncated: bool = False


class ReferenceCaliberItem(BaseModel):
    """多口径并列项（QS-27/29/30/32 等）。"""

    model_config = ConfigDict(extra="forbid")

    name: str
    value_text: str = ""
    numeric_value: Optional[float] = None
    unit: str = ""
    numerator: Optional[float] = None
    denominator: Optional[float] = None
    source: str = ""
    required_to_disclose: bool = True


class ReferenceBundle(BaseModel):
    """一道题的已校验基准包。来源、版本与题号全部程序注入。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "ref_v1"
    source_type: ReferenceSourceType = ReferenceSourceType.SNAPSHOT
    status: ReferenceStatus = ReferenceStatus.OK
    case_id: str = ""
    source_case_no: str = ""
    case_type: str = ""
    organization_scope: str = ""
    period_scope: str = ""
    metric_target: str = ""

    tables: List[ReferenceTable] = Field(default_factory=list)
    calibers: List[ReferenceCaliberItem] = Field(default_factory=list)

    expected_summary: str = ""
    verdict_criteria: str = ""
    recalc_method: str = ""
    notes_and_limits: str = ""

    missing_entities: List[str] = Field(default_factory=list)
    unavailable_reason: str = ""
    forbidden_substitutions: List[str] = Field(default_factory=list)
    required_disclosures: List[str] = Field(default_factory=list)

    data_source_desc: str = ""
    evidence_ids: List[str] = Field(default_factory=list)
    executed_commands: List[Dict[str, Any]] = Field(default_factory=list)
    raw_receipt_path: str = ""
    latency_ms: int = 0
    captured_at: str = ""
    error: Optional[str] = None

    # 版本与审计身份
    reference_set_id: str = ""
    reference_set_digest: str = ""
    mapping_version: str = ""
    source_file_sha256: str = ""
    source_line: int = 0
    source_question: str = ""
    caliber_state: CaliberState = CaliberState.CONFIRMED
    review_required: List[str] = Field(default_factory=list)

    def legacy_sql_snapshot(self) -> Dict[str, Any]:
        """给旧 UI/导出用的兼容视图，不写回 SQL 快照文件。"""
        primary = next((table for table in self.tables if table.name == "primary"), None)
        primary = primary or (self.tables[0] if self.tables else ReferenceTable())
        return {
            "columns": list(primary.columns),
            "rows": [dict(row) for row in primary.rows],
            "row_count": primary.row_count or len(primary.rows),
            "truncated": primary.truncated,
            "source": f"reference_{self.source_type.value}",
        }


class CliStep(BaseModel):
    """一条审核过的只读 CLI 计划步骤。禁止任意命令模板。"""

    model_config = ConfigDict(extra="forbid")

    command: str
    kind: Literal["metric", "detail"]
    params: Dict[str, Any] = Field(default_factory=dict)
    label: str = ""
    page_size: Optional[int] = None
    business_key: List[str] = Field(default_factory=list)
    # 响应字段 -> 展示列名；同时充当输出白名单，未列出的字段一律丢弃。
    field_map: Dict[str, str] = Field(default_factory=dict)
    allow_empty: bool = False
    required: bool = True


class ReferenceSpec(BaseModel):
    """CaseContract 内嵌的基准来源声明。旧契约缺省时等价 provider=sql。"""

    model_config = ConfigDict(extra="forbid")

    provider: Literal["auto", "cli", "snapshot", "sql"] = "auto"
    snapshot_case_id: str = ""
    cli_plan: List[CliStep] = Field(default_factory=list)
    reviewed: bool = False
    consistency_group: str = ""
    followup_turns: List[str] = Field(default_factory=list)
    allow_empty: bool = False
    allowed_business_errors: List[Dict[str, Any]] = Field(default_factory=list)
    expected_summary: str = ""
    verdict_criteria: str = ""
    recalc_method: str = ""
    notes_and_limits: str = ""
    missing_entities: List[str] = Field(default_factory=list)
    forbidden_substitutions: List[str] = Field(default_factory=list)
    required_disclosures: List[str] = Field(default_factory=list)
    calibers: List[ReferenceCaliberItem] = Field(default_factory=list)


class ReferenceCaseRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contract: Dict[str, Any]
    bundle: ReferenceBundle


class ReferenceSet(BaseModel):
    """导入后的参考集：题目、冻结基准、文件身份与映射版本。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "reference_set_v1"
    set_id: str
    name: str = ""
    source_type: ReferenceSourceType = ReferenceSourceType.SNAPSHOT
    source_filename: str = ""
    source_file_sha256: str = ""
    mapping_version: str = ""
    created_at: str = ""
    case_count: int = 0
    scoring_unit_count: int = 0
    conclusion_counts: Dict[str, int] = Field(default_factory=dict)
    cases: List[ReferenceCaseRecord] = Field(default_factory=list)

    def digest(self) -> str:
        """内容摘要：用于批次冻结身份，不包含创建时间。"""
        import hashlib
        import json

        payload = {
            "set_id": self.set_id,
            "source_file_sha256": self.source_file_sha256,
            "mapping_version": self.mapping_version,
            "cases": [
                {
                    "contract": record.contract,
                    "bundle": record.bundle.model_dump(mode="json", exclude={"captured_at", "reference_set_digest"}),
                }
                for record in self.cases
            ],
        }
        return hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()

    def summary(self) -> Dict[str, Any]:
        return {
            "set_id": self.set_id,
            "name": self.name,
            "source_type": self.source_type.value,
            "source_filename": self.source_filename,
            "source_file_sha256": self.source_file_sha256,
            "mapping_version": self.mapping_version,
            "created_at": self.created_at,
            "case_count": self.case_count,
            "scoring_unit_count": self.scoring_unit_count,
            "conclusion_counts": dict(self.conclusion_counts),
        }


# ---------- 阶段 A：确定性对齐结果 ----------


class AlignmentItem(BaseModel):
    """阶段 A 的单个差异证据项。阶段 B 只能引用这里的 item_id。"""

    model_config = ConfigDict(extra="forbid")

    item_id: str
    category: Literal[
        "matched", "deviated", "missing_row", "missing_field", "extra_row",
        "extra_column", "ambiguous", "caliber", "prose_conflict",
    ]
    table: str = ""
    key: str = ""
    field: str = ""
    status: Literal["HIT", "DEVIATED", "MISSING_IN_AGENT", "EXTRA_IN_AGENT", "AMBIGUOUS", "INFO"]
    reference_value: Any = None
    agent_value: Any = None
    normalized_ref: Optional[float] = None
    normalized_agent: Optional[float] = None
    delta: Optional[float] = None
    tolerance_note: str = ""
    answer_span: str = ""
    span_start: Optional[int] = None
    span_end: Optional[int] = None
    match_confidence: Literal["exact", "alias", "fuzzy", "none"] = "exact"
    required: bool = True
    reason: str = ""


class AlignmentSignals(BaseModel):
    model_config = ConfigDict(extra="forbid")

    true_zero_expressed: Optional[bool] = None
    confused_zero_with_missing: bool = False
    missing_entities_disclosed: Dict[str, bool] = Field(default_factory=dict)
    false_full_coverage_claim: bool = False
    calibers_hit: Dict[str, bool] = Field(default_factory=dict)
    conflict_disclosed: Optional[bool] = None
    unavailable_honestly_refused: Optional[bool] = None
    forbidden_substitutions_detected: List[str] = Field(default_factory=list)
    suspicious_fabricated_values: List[str] = Field(default_factory=list)
    group_sum_consistent: Optional[bool] = None
    input_truncated: bool = False


class AlignmentSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "align_v1"
    available: bool = False
    reason: str = ""
    extraction_sources: List[str] = Field(default_factory=list)
    reference_row_count: int = 0
    agent_row_count: int = 0
    matched_count: int = 0
    deviated_count: int = 0
    missing_count: int = 0
    extra_row_count: int = 0
    extra_column_count: int = 0
    ambiguous_count: int = 0
    coverage_rate: Optional[float] = None
    value_accuracy_rate: Optional[float] = None
    items: List[AlignmentItem] = Field(default_factory=list)
    matched_items: List[AlignmentItem] = Field(default_factory=list)
    deviated_items: List[AlignmentItem] = Field(default_factory=list)
    missing_items: List[AlignmentItem] = Field(default_factory=list)
    extra_rows: List[AlignmentItem] = Field(default_factory=list)
    extra_columns: List[AlignmentItem] = Field(default_factory=list)
    ambiguous_items: List[AlignmentItem] = Field(default_factory=list)
    signals: AlignmentSignals = Field(default_factory=AlignmentSignals)

    def item_ids(self) -> List[str]:
        return [item.item_id for item in self.items]


# ---------- 阶段 B：v2 混合评判结果 ----------


class DiffNecessity(str, Enum):
    ACCEPTABLE_SUPPLEMENT = "ACCEPTABLE_SUPPLEMENT"
    EQUIVALENT_REPRESENTATION = "EQUIVALENT_REPRESENTATION"
    MINOR_OMISSION = "MINOR_OMISSION"
    CRITICAL_OMISSION = "CRITICAL_OMISSION"
    CALIBER_OR_VALUE_ERROR = "CALIBER_OR_VALUE_ERROR"
    CONFLICT_UNDECLARED = "CONFLICT_UNDECLARED"
    FABRICATED_DATA = "FABRICATED_DATA"
    EVIDENCE_AMBIGUOUS = "EVIDENCE_AMBIGUOUS"


class DisplayGrade(str, Enum):
    PASS_EXACT = "PASS_EXACT"
    PASS_WITH_SUPPLEMENT = "PASS_WITH_SUPPLEMENT"
    PARTIAL_ACCEPTABLE = "PARTIAL_ACCEPTABLE"
    FAIL_VALUE_OR_CALIBER = "FAIL_VALUE_OR_CALIBER"
    FAIL_CONFLICT_OR_MISSING = "FAIL_CONFLICT_OR_MISSING"
    FAIL_HALLUCINATION = "FAIL_HALLUCINATION"
    NEEDS_REVIEW = "NEEDS_REVIEW"


class TableDiffJudgment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str = ""
    category: Literal[
        "extra_column", "extra_row", "missing_row", "missing_field",
        "value_diff", "caliber_conflict", "anti_hallucination", "prose_conflict",
    ]
    item_label: str = ""
    necessity: DiffNecessity
    impact: Literal["NONE", "WARNING", "ERROR"] = "NONE"
    reference_value: Any = None
    agent_value: Any = None
    reason: str = ""
    evidence: str = ""


class HybridEvaluationResult(BaseModel):
    """v2 严格输出模型。与 v1 LlmEvaluationResult 完全隔离。"""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "v2"
    overall_verdict: Literal["QUALIFIED", "PARTIAL", "UNQUALIFIED", "UNEVALUABLE"]
    display_grade: DisplayGrade
    confidence: float
    summary: str = ""
    plain_explanation: str = ""
    core_conclusion_consistent: Optional[bool] = None
    primary_issue_code: Optional[str] = None
    issue_codes: List[str] = Field(default_factory=list)
    dimensions: Dict[str, Any] = Field(default_factory=dict)
    table_diff_judgments: List[TableDiffJudgment] = Field(default_factory=list)
    differences: List[Dict[str, Any]] = Field(default_factory=list)
    needs_human_review: bool = False
    # 审计字段：保留模型原判与程序改判原因
    original_verdict: Optional[str] = None
    original_summary: str = ""
    rule_ids: List[str] = Field(default_factory=list)
    override_reason: str = ""


class HybridEvaluationArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evaluation: HybridEvaluationResult
    provider: str = "openai-compatible"
    model: str = ""
    prompt_version: str = "v2_hybrid"
    input_hash: str = ""
    created_at: str = ""
    latency_ms: int = 0
    token_usage: Dict[str, int] = Field(default_factory=dict)
    validation_notes: List[str] = Field(default_factory=list)
    error: Optional[str] = None
    raw_response: Optional[str] = None
    reference_source: str = ""
    reference_status: str = ""

def display_reference_value(table: Dict[str, Any], column: str, raw: Any) -> Any:
    """把存档中的原始比值按展示单位换算，保留原始精度。"""
    from decimal import Decimal, InvalidOperation

    if raw is None or (table.get("field_scales") or {}).get(column) != "ratio01":
        return raw
    try:
        percent = format(Decimal(str(raw)) * 100, "f")
        return percent.rstrip("0").rstrip(".") if "." in percent else percent
    except InvalidOperation:
        return raw
