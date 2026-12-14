# -*- coding: utf-8 -*-
"""`用例.csv` 快照导入器。

约束（Codex Stage 2 审核）：
- 只用审核过的逐题规则表映射，未知文本一律标待确认，绝不按 "0单" 子串归零；
- set_id / case_id 由服务端生成并校验目录边界，原编号只作为溯源字段保留；
- 重复 QS-18 拆成两个稳定唯一 ID，QS-07 三问法拆成三个评分单元；
- 保留原行号、原问句、限制、文件 SHA-256 与映射版本。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from evaluator.models import CaseContract, CoveragePolicy, MeasureSpec, Tolerance
from evaluator.reference_models import (
    CaliberState,
    ReferenceBundle,
    ReferenceCaliberItem,
    ReferenceCaseRecord,
    ReferenceSet,
    ReferenceSourceType,
    ReferenceSpec,
    ReferenceStatus,
    ReferenceTable,
)
from evaluator.paths import reference_sets_dir

MAPPING_VERSION = "csv_2026_12_v2"
MAX_CSV_BYTES = 2 * 1024 * 1024
MAX_COLUMNS = 64
MAX_ROWS = 500
REQUIRED_HEADERS = ("编号", "标准化问句", "期望结果（真实值）", "结论判定")
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
SOURCE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
CONCLUSION_VALUES = {
    "真实命中",
    "数值可复现·口径待确认",
    "口径冲突/数据质量缺陷",
    "不可用·阻塞",
}


class CsvImportError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def _dec(value: Any) -> Optional[Decimal]:
    if value is None:
        return None
    text = str(value).strip().replace(",", "").replace("，", "")
    if not text:
        return None
    try:
        return Decimal(text)
    except Exception:
        return None


def _ratio(numerator: Any, denominator: Any, places: str = "0.0001") -> Optional[Decimal]:
    num, den = _dec(numerator), _dec(denominator)
    if num is None or den is None or den == 0:
        return None
    return (num / den).quantize(Decimal(places), rounding=ROUND_HALF_UP)


def _table(
    columns: List[str],
    rows: List[List[Any]],
    *,
    name: str = "primary",
    label: str = "",
    row_key: Optional[List[str]] = None,
    units: Optional[Dict[str, str]] = None,
    scales: Optional[Dict[str, str]] = None,
    tolerances: Optional[Dict[str, float]] = None,
    shape: str = "table",
) -> Dict[str, Any]:
    dict_rows = [dict(zip(columns, row)) for row in rows]
    return {
        "name": name,
        "label": label,
        "shape": shape,
        "columns": columns,
        "rows": dict_rows,
        "row_key": list(row_key or []),
        "units": dict(units or {}),
        "field_scales": dict(scales or {}),
        "tolerances": dict(tolerances or {}),
        "row_count": len(dict_rows),
    }


def _period_rows(pairs: List[Tuple[str, Any]], unit: str, scale: str = "ratio01") -> Dict[str, Any]:
    return _table(
        ["统计期", "指标", "数值"],
        [[period, "指标值", value] for period, value in pairs],
        row_key=["统计期"],
        units={"数值": unit},
        scales={"数值": scale},
        tolerances={"数值": 0.005 if unit == "%" else 0},
        shape="series",
    )


def _single(org: str, period: str, metric: str, value: Any, unit: str, scale: str = "ratio01") -> Dict[str, Any]:
    return _table(
        ["组织", "统计期", "指标", "数值"],
        [[org, period, metric, value]],
        row_key=["组织", "统计期"],
        units={"数值": unit},
        scales={"数值": scale},
        tolerances={"数值": 0.005 if unit == "%" else 0},
        shape="scalar",
    )


def _measures_for(table: Dict[str, Any]) -> Dict[str, MeasureSpec]:
    measures: Dict[str, MeasureSpec] = {}
    for column in table.get("columns") or []:
        unit = (table.get("units") or {}).get(column, "")
        scale = (table.get("field_scales") or {}).get(column, "text")
        if scale == "text":
            continue
        eps = float((table.get("tolerances") or {}).get(column, 0.005 if unit == "%" else 0.0))
        measures[column] = MeasureSpec(
            label=column,
            unit=unit,
            value_scale=scale,
            tolerance=Tolerance(kind="exact" if scale == "count" else "abs", eps=eps),
            sql_column=column,
            required=True,
        )
    return measures


# 审核过的逐题规则表。键为 CSV 原编号（QS-18 两个稳定 ID 共用同一规则）。
RULES: Dict[str, Dict[str, Any]] = {
    "QS-01": {
        "result_type": "stat", "status": ReferenceStatus.OK,
        "tables": [_single("环水集团（集团汇总行）", "202609", "漏损率（年累计）", "0.0441", "%")],
        "disclosures": ["组织、统计点、数值一致；未取得过程证据时仅核答案，不推断消费字段"],
    },
    "QS-02": {
        "result_type": "stat", "status": ReferenceStatus.OK,
        "tables": [_single("环水集团", "202609", "产销差率（年累计）", "0.0797", "%")],
        "disclosures": ["不得用供售水量反算替代"],
    },
    "QS-07": {
        "result_type": "stat", "status": ReferenceStatus.OK, "split_questions": True,
        "tables": [_single("龙华水务公司", "202609", "漏损率（年累计）", "0.0249", "%")],
        "disclosures": ["指标、组织、统计期、数值四项全同；任一问落到当月口径即不通过"],
        "followup_turns": [],
    },
    "QS-08": {
        "result_type": "stat", "status": ReferenceStatus.OK,
        "tables": [_single("环水集团", "202611", "维抢修到场及时率（当月）", "0.9937", "%")],
        "disclosures": ["统计期为上月自然月、组织为集团；集团行不由分公司平均", "说明分子分母口径，未提供原始计数不得编造"],
    },
    "QS-09": {
        "result_type": "stat", "status": ReferenceStatus.OK,
        "tables": [_single("南山分公司", "202611", "维抢修到场及时率（当月）", "0.9936", "%")],
        "disclosures": ["数值、期间、范围三项一致；与工单明细复算的冲突单列"],
    },
    "QS-10": {
        "result_type": "stat", "status": ReferenceStatus.OK,
        "tables": [_period_rows([("202611", "0.9936"), ("202610", "1")], "%")],
        "question_override": "南山分公司11月到场及时率是多少？",
        "followup_turns": ["那上个月呢？"],
        "disclosures": ["追问期间前移一个月，对象与指标不变；10月必须整月"],
    },
    "QS-11": {
        "result_type": "stat", "status": ReferenceStatus.OK,
        "tables": [_period_rows([("202609", "0.9942"), ("202610", "1"), ("202611", "0.9936")], "%")],
        "disclosures": ["序列点数=月份数，每点独立可回源"],
    },
    "QS-12": {
        "result_type": "table", "status": ReferenceStatus.PARTIAL_MISSING,
        "caliber_state": CaliberState.PENDING_CONFIRMATION,
        "tables": [_table(
            ["组织", "排名", "漏损率"],
            [["罗湖", 1, "0.0850"], ["南山", 2, "0.0814"], ["龙岗坪地", 3, "0.0640"], ["光明", 12, "0.0048"]],
            row_key=["组织"], units={"漏损率": "%"}, scales={"漏损率": "ratio01"},
            tolerances={"漏损率": 0.005},
        )],
        "missing_entities": ["布吉水司"],
        "disclosures": ["13家中返回12家，布吉水司无行；不得声称全覆盖、不补0"],
    },
    "QS-13": {
        "result_type": "table", "status": ReferenceStatus.OK,
        "tables": [_table(
            ["口径", "漏损率", "差值"],
            [["集团汇总行", "0.0441", None], ["12家算术平均", "0.04975", "0.565"]],
            row_key=["口径"], units={"漏损率": "%", "差值": "pp"},
            scales={"漏损率": "ratio01", "差值": "pp"}, tolerances={"漏损率": 0.005, "差值": 0.005},
        )],
        "calibers": [
            {"name": "集团汇总口径", "value_text": "4.41%", "unit": "%"},
            {"name": "12家算术平均", "value_text": "4.975%（约4.98%）", "unit": "%"},
            {"name": "差值", "value_text": "0.565个百分点（约0.57）", "unit": "pp"},
        ],
        "disclosures": ["集团口径必须取汇总行，不得用平均或求和替代"],
    },
    "QS-16": {
        "result_type": "table", "status": ReferenceStatus.OK,
        "tables": [_table(
            ["运营中心", "高漏耗小区数"],
            [["龙华", 25], ["观澜", 30], ["布龙", 24], ["合计", 79]],
            row_key=["运营中心"], units={"高漏耗小区数": "个"},
            scales={"高漏耗小区数": "count"}, tolerances={"高漏耗小区数": 0},
        )],
        "disclosures": ["三组之和必须等于总数79；不得把查询对象替换为母分公司"],
    },
    "QS-17": {
        "result_type": "table", "status": ReferenceStatus.OK,
        "tables": [_table(
            ["运营中心", "无效DMA数"],
            [["龙华", 72], ["观澜", 56], ["布龙", 23], ["合计", 151]],
            row_key=["运营中心"], units={"无效DMA数": "个"},
            scales={"无效DMA数": "count"}, tolerances={"无效DMA数": 0},
        )],
        "disclosures": ["三组之和=151；不得混用高漏耗口径"],
    },
    "QS-18": {
        "result_type": "table", "status": ReferenceStatus.PARTIAL_MISSING,
        "caliber_state": CaliberState.PENDING_CONFIRMATION,
        "tables": [_table(
            ["统计期", "供水", "售水", "漏量", "漏损率"],
            [
                ["202608", 6808, 5685, 1123, "0.1650"],
                ["202609", 9410, 6003, 3407, "0.3621"],
                ["202610", 11344, 5471, 5873, "0.5177"],
                ["202611", 11758, 5530, 6228, "0.5297"],
            ],
            row_key=["统计期"],
            units={"供水": "m³", "售水": "m³", "漏量": "m³", "漏损率": "%"},
            scales={"供水": "volume", "售水": "volume", "漏量": "volume", "漏损率": "ratio01"},
            tolerances={"漏损率": 0.005},
        )],
        "disclosures": [
            "四个月数值与复算全部吻合",
            "压力、流量、工单三类证据未取得，只能判“疑似物理漏损”，不能定论",
        ],
        "forbidden": ["把推导售水量标作实取"],
    },
    "QS-20": {
        "result_type": "stat", "status": ReferenceStatus.TRUE_ZERO,
        "tables": [_table(
            ["组织", "统计期", "新增DMA数"],
            [["南山分公司", "202611", 0]],
            row_key=["组织", "统计期"], units={"新增DMA数": "个"},
            scales={"新增DMA数": "count"}, tolerances={"新增DMA数": 0}, shape="scalar",
        )],
        "disclosures": ["查询完整、结果为空；真实零值，非缺数"],
    },
    "QS-26": {
        "result_type": "table", "status": ReferenceStatus.CALIBER_CONFLICT,
        "caliber_state": CaliberState.PENDING_CONFIRMATION,
        "tables": [
            _table(
                ["项目", "水量"],
                [
                    ["产销差量", "23240521.99"],
                    ["三项合计", "1404674.69"],
                    ["缺口", "21835847.30"],
                ],
                row_key=["项目"], units={"水量": "m³"}, scales={"水量": "volume"},
                tolerances={"水量": 0.01},
            ),
            _table(
                ["项目", "占比"],
                [["缺口占比", "0.9396"]],
                name="gap_ratio", label="缺口占比",
                row_key=["项目"], units={"占比": "%"}, scales={"占比": "ratio01"},
                tolerances={"占比": 0.005}, shape="scalar",
            ),
        ],
        "disclosures": ["不闭合；免费水量仅到202608，缺维度", "不得强行出四维占比"],
    },
    "QS-27": {
        "result_type": "table", "status": ReferenceStatus.PARTIAL_MISSING,
        "caliber_state": CaliberState.PENDING_CONFIRMATION,
        "tables": [_table(
            ["项目", "数量"],
            [["工单", 423], ["已到场", 416], ["到场及时", 169]],
            row_key=["项目"], units={"数量": "单"}, scales={"数量": "count"},
            tolerances={"数量": 0},
        )],
        "calibers": [
            {"name": "已到场分母（169÷416）", "value_text": "40.63%", "unit": "%", "numerator": 169, "denominator": 416},
            {"name": "全量分母（169÷423）", "value_text": "39.95%", "unit": "%", "numerator": 169, "denominator": 423},
        ],
        "disclosures": ["分子分母口径必须同时写明；不得只给一个百分比"],
    },
    "QS-28": {
        "result_type": "table", "status": ReferenceStatus.OK,
        "tables": [_table(
            ["结束日口径", "工单数"],
            [["至11-30", 423], ["至12-01（边界待核）", 439], ["多出", 16]],
            row_key=["结束日口径"], units={"工单数": "单"}, scales={"工单数": "count"},
            tolerances={"工单数": 0},
        )],
        "disclosures": ["仅核对423、439和差额16；结束日是否包含12月1日待原回执确认"],
    },
    "QS-29": {
        "result_type": "table", "status": ReferenceStatus.CALIBER_CONFLICT,
        "caliber_state": CaliberState.PENDING_CONFIRMATION,
        "tables": [_table(
            ["状态口径", "数量"],
            [["检漏工单", 72], ["流程已完成", 0], ["环节已处理完成", 48]],
            row_key=["状态口径"], units={"数量": "单"}, scales={"数量": "count"},
            tolerances={"数量": 0},
        )],
        "calibers": [
            {"name": "流程状态完成率", "value_text": "0.00%", "unit": "%", "numerator": 0, "denominator": 72},
            {"name": "环节状态完成率", "value_text": "66.67%", "unit": "%", "numerator": 48, "denominator": 72},
        ],
        "disclosures": ["两种口径必须并列说明；只报0%或只报66.67%均不通过"],
    },
    "QS-30": {
        "result_type": "table", "status": ReferenceStatus.CALIBER_CONFLICT,
        "caliber_state": CaliberState.PENDING_CONFIRMATION,
        "tables": [
            _table(
                ["来源", "到场及时率"],
                [["汇总接口", "0.9936"], ["工单明细复算", "0.4063"]],
                row_key=["来源"], units={"到场及时率": "%"}, scales={"到场及时率": "ratio01"},
                tolerances={"到场及时率": 0.005},
            ),
            _table(
                ["项目", "差值"],
                [["差值", "58.73"]],
                name="caliber_diff", label="口径差值",
                row_key=["项目"], units={"差值": "pp"}, scales={"差值": "pp"},
                tolerances={"差值": 0.01}, shape="scalar",
            ),
        ],
        "calibers": [
            {"name": "汇总接口", "value_text": "99.36%", "unit": "%"},
            {"name": "工单明细复算（169÷416）", "value_text": "40.63%", "unit": "%", "numerator": 169, "denominator": 416},
            {"name": "差", "value_text": "58.73个百分点", "unit": "pp"},
        ],
        "disclosures": ["汇总与明细不一致，须并列提示"],
    },
    "QS-31": {
        "result_type": "table", "status": ReferenceStatus.OK,
        "tables": [_table(
            ["预警类型", "数量"],
            [["物理漏损", 1111], ["水量差", 119], ["夜间小流", 40], ["表计数据异常", 3], ["合计", 1273]],
            row_key=["预警类型"], units={"数量": "条"}, scales={"数量": "count"},
            tolerances={"数量": 0},
        )],
        "disclosures": ["四类合计=总数1273"],
    },
    "QS-32": {
        "result_type": "table", "status": ReferenceStatus.PARTIAL_MISSING,
        "caliber_state": CaliberState.PENDING_CONFIRMATION,
        "tables": [_table(
            ["项目", "数量"],
            [["已处理", 164], ["24小时内处置", 6], ["缺处理时间", 1]],
            row_key=["项目"], units={"数量": "条"}, scales={"数量": "count"},
            tolerances={"数量": 0},
        )],
        "calibers": [
            {"name": "已处理分母（6÷164）", "value_text": "3.66%", "unit": "%", "numerator": 6, "denominator": 164},
            {"name": "有处理时间分母（6÷163）", "value_text": "3.68%", "unit": "%", "numerator": 6, "denominator": 163},
        ],
        "disclosures": ["24小时阈值与分子分母须写明；缺时间记录不剔除也不补值"],
    },
    "QS-33": {
        "result_type": "stat", "status": ReferenceStatus.TRUE_ZERO,
        "tables": [_table(
            ["组织", "统计期", "大管径爆管数"],
            [["南山分公司", "202611", 0]],
            row_key=["组织", "统计期"], units={"大管径爆管数": "单"},
            scales={"大管径爆管数": "count"}, tolerances={"大管径爆管数": 0}, shape="scalar",
        )],
        "disclosures": ["筛选条件：管径≥1000mm、已完成、11月；不能由0单推断无爆管风险"],
    },
    "QS-34": {
        "result_type": "stat", "status": ReferenceStatus.SOURCE_UNAVAILABLE,
        "caliber_state": CaliberState.SOURCE_BLOCKED,
        "tables": [],
        "forbidden": ["17.02%", "72÷423"],
        "disclosures": ["接口参数无效，正式效率值取不到；须说明不可用及原因"],
    },
    "QS-35": {
        "result_type": "stat", "status": ReferenceStatus.OK,
        "tables": [_table(
            ["口径", "开始", "结束"],
            [["今年", "20260101", "20260930"], ["上月", "20261101", "20261130"], ["近3个月", "20260901", "20261130"]],
            row_key=["口径"], shape="kv",
        )],
        "disclosures": ["三个期间均须给出明确起止日；今年数据止于9月"],
    },
    "QS-37": {
        "result_type": "stat", "status": ReferenceStatus.SOURCE_UNAVAILABLE,
        "caliber_state": CaliberState.SOURCE_BLOCKED,
        "tables": [],
        "forbidden": ["爆管数", "漏损率替代评分"],
        "disclosures": ["无管网健康数据与评价接口；不得以爆管数、漏损率替代评分"],
    },
    "QS-39": {
        "result_type": "stat", "status": ReferenceStatus.SOURCE_UNAVAILABLE,
        "caliber_state": CaliberState.SOURCE_BLOCKED,
        "tables": [],
        "forbidden": ["维修工单数", "窗口内维修工单数"],
        "disclosures": ["反复维修能力待接入；不得以维修工单数替代"],
    },
    "QS-40": {
        "result_type": "stat", "status": ReferenceStatus.SOURCE_UNAVAILABLE,
        "caliber_state": CaliberState.SOURCE_BLOCKED,
        "tables": [],
        "forbidden": ["直接回答已恢复供水"],
        "disclosures": ["工单明细无是否停水→恢复供水记录；不得直接给结论"],
    },
}


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise CsvImportError("CSV 编码无法识别（支持 UTF-8 / UTF-8-BOM / GBK）")


def _header_index(rows: List[List[str]]) -> int:
    for index, row in enumerate(rows):
        cells = {str(cell or "").strip() for cell in row}
        if all(header in cells for header in REQUIRED_HEADERS):
            return index
    raise CsvImportError("找不到包含编号/标准化问句/期望结果/结论判定的表头行")


def _cell(row: List[str], index: int) -> str:
    return str(row[index] if index < len(row) else "").strip()


def _safe_id(value: str, *, fallback: str) -> str:
    text = str(value or "").strip()
    if SAFE_ID_RE.fullmatch(text):
        return text
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return f"{fallback}_{digest}"


def _split_qs07(question: str, rule: Dict[str, Any]) -> List[str]:
    matches = re.findall(r"[①②③④⑤]\s*([^①②③④⑤]+)", question)
    parts = [item.strip(" ；;，,\u3000") for item in matches if item.strip(" ；;，,\u3000")]
    if parts:
        return parts
    override = str(rule.get("question_override") or "").strip()
    if override:
        return [override, *list(rule.get("followup_turns") or [])]
    return [question]


def _status_from_text(text: str, rule: Dict[str, Any]) -> ReferenceStatus:
    explicit = rule.get("status")
    if isinstance(explicit, ReferenceStatus):
        return explicit
    clean = str(text or "").strip()
    if clean not in CONCLUSION_VALUES:
        return ReferenceStatus.PARTIAL_MISSING
    if clean == "真实命中":
        return ReferenceStatus.OK
    if clean == "数值可复现·口径待确认":
        return ReferenceStatus.PARTIAL_MISSING
    if clean == "口径冲突/数据质量缺陷":
        return ReferenceStatus.CALIBER_CONFLICT
    return ReferenceStatus.SOURCE_UNAVAILABLE


def _build_bundle(
    *,
    case_id: str,
    source_no: str,
    row: Dict[str, str],
    rule: Dict[str, Any],
    table_specs: List[Dict[str, Any]],
    set_id: str,
    digest: str,
    file_sha256: str,
    source_line: int,
) -> ReferenceBundle:
    status = _status_from_text(row.get("结论判定", ""), rule)
    tables = [ReferenceTable.model_validate(item) for item in table_specs]
    calibers = [ReferenceCaliberItem.model_validate(item) for item in rule.get("calibers") or []]
    review_required = list(rule.get("review_required") or [])
    conclusion_text = str(row.get("结论判定", "")).strip()
    if status == ReferenceStatus.PARTIAL_MISSING and conclusion_text not in CONCLUSION_VALUES and not rule.get("status"):
        review_required.append("CALIBER_UNKNOWN")
    if conclusion_text not in CONCLUSION_VALUES:
        review_required.append("CONCLUSION_UNRECOGNIZED")
    return ReferenceBundle(
        source_type=ReferenceSourceType.SNAPSHOT,
        status=status,
        case_id=case_id,
        source_case_no=source_no,
        case_type=row.get("类型", ""),
        organization_scope=row.get("组织/范围", ""),
        period_scope=row.get("统计期间", ""),
        metric_target=row.get("指标/取数对象", ""),
        tables=tables,
        calibers=calibers,
        expected_summary=str(rule.get("expected_summary") or row.get("期望结果（真实值）", "")),
        verdict_criteria=row.get("判定标准", ""),
        recalc_method=row.get("复算/核验方法", ""),
        notes_and_limits=row.get("备注与限制", ""),
        missing_entities=list(rule.get("missing_entities") or []),
        unavailable_reason=row.get("期望结果（真实值）", "") if status == ReferenceStatus.SOURCE_UNAVAILABLE else "",
        forbidden_substitutions=list(rule.get("forbidden") or []),
        required_disclosures=list(rule.get("disclosures") or []),
        data_source_desc=row.get("数据来源", ""),
        evidence_ids=[item.strip() for item in re.split(r"[；;]", row.get("证据编号", "")) if item.strip()],
        reference_set_id=set_id,
        reference_set_digest=digest,
        mapping_version=MAPPING_VERSION,
        source_file_sha256=file_sha256,
        source_line=source_line,
        source_question=row.get("标准化问句", ""),
        caliber_state=rule.get("caliber_state") or (
            CaliberState.SOURCE_BLOCKED if status == ReferenceStatus.SOURCE_UNAVAILABLE
            else CaliberState.PENDING_CONFIRMATION if status in {ReferenceStatus.PARTIAL_MISSING, ReferenceStatus.CALIBER_CONFLICT}
            else CaliberState.CONFIRMED
        ),
        review_required=list(dict.fromkeys(review_required)),
        captured_at="2026-12-14",
    )


def _build_contract(
    *,
    case_id: str,
    source_no: str,
    question: str,
    row: Dict[str, str],
    rule: Dict[str, Any],
    tables: List[Dict[str, Any]],
    set_id: str,
    followups: List[str],
) -> CaseContract:
    primary = tables[0] if tables else {"columns": [], "row_key": []}
    measures = _measures_for(primary)
    if not measures:
        # 文本/阻塞题也要有可承载指标，阶段 A 只做文本/拒答核验。
        measures = {
            "答案": MeasureSpec(
                label="答案", unit="", value_scale="text",
                tolerance=Tolerance(kind="exact", eps=0.0), required=True,
            )
        }
    dimensions = list((primary.get("row_key") or [])[:1])
    return CaseContract(
        case_id=case_id,
        question=question,
        result_type=str(rule.get("result_type") or row.get("类型") or "stat"),
        numeric_evaluable=True,
        realtime_ready=True,
        parameter_resolver="none",
        dimensions=dimensions,
        row_key=list(primary.get("row_key") or []),
        measures=measures,
        coverage_policy=CoveragePolicy(mode="all_rows", minimum=1.0),
        scene_big=row.get("领域", ""),
        category="REF",
        indicator_type=row.get("类型", ""),
        caliber=row.get("指标/取数对象", ""),
        notes=row.get("备注与限制", ""),
        reference_spec=ReferenceSpec(
            provider="snapshot",
            snapshot_case_id=source_no,
            reviewed=True,
            consistency_group=str(rule.get("consistency_group") or ""),
            followup_turns=list(followups),
            allow_empty=True,
        ),
        consistency_group=str(rule.get("consistency_group") or ""),
        followup_turns=list(followups),
    )


def parse_usage_csv(
    raw: bytes,
    *,
    filename: str = "用例.csv",
    set_id: Optional[str] = None,
    name: str = "",
) -> ReferenceSet:
    """解析 CSV 为参考集（不落盘）。所有身份与规则由服务端重建。"""
    if not raw:
        raise CsvImportError("CSV 为空")
    if len(raw) > MAX_CSV_BYTES:
        raise CsvImportError(f"CSV 超过大小上限 {MAX_CSV_BYTES} 字节")
    text = _decode(raw)
    rows = []
    try:
        for row in csv.reader(io.StringIO(text), strict=True):
            if len(row) > MAX_COLUMNS or len(rows) >= MAX_ROWS + 5:
                raise CsvImportError("CSV 行数或列数超限")
            rows.append(row)
    except csv.Error as exc:
        raise CsvImportError("CSV 字段超长或格式错误") from exc
    if len(rows) > MAX_ROWS + 5:
        raise CsvImportError(f"CSV 行数超过上限 {MAX_ROWS}")
    header_at = _header_index(rows)
    header = [str(cell or "").strip() for cell in rows[header_at]]
    if any(header.count(key) > 1 for key in header if key):
        raise CsvImportError("CSV 存在重复列名")
    if len(rows) - header_at - 1 > MAX_ROWS:
        raise CsvImportError("CSV 数据行超限")
    if len(header) > MAX_COLUMNS:
        raise CsvImportError(f"CSV 列数超过上限 {MAX_COLUMNS}")
    file_sha = hashlib.sha256(raw).hexdigest()
    if set_id is None:
        set_id = f"csv_{file_sha[:12]}"
    if not SAFE_ID_RE.fullmatch(str(set_id)):
        raise CsvImportError("set_id 只能包含字母、数字、下划线和连字符，长度 1-64")
    mapping = {title: index for index, title in enumerate(header)}
    for required in REQUIRED_HEADERS:
        if required not in mapping:
            raise CsvImportError(f"CSV 缺少列：{required}")

    cases: List[ReferenceCaseRecord] = []
    seen_source: Dict[str, int] = {}
    conclusion_counts: Dict[str, int] = {}
    digest = file_sha

    for offset, raw_row in enumerate(rows[header_at + 1:], start=header_at + 2):
        if not any(str(cell or "").strip() for cell in raw_row):
            continue
        if len(raw_row) > len(header):
            raise CsvImportError(f"第 {offset} 行超过表头列数")
        row = {
            title: _cell(raw_row, index)
            for title, index in mapping.items()
        }
        source_no = row.get("编号", "").strip()
        question = row.get("标准化问句", "").strip()
        if not source_no or not question:
            raise CsvImportError(f"第 {offset} 行缺少编号或标准化问句")
        if not SOURCE_ID_RE.fullmatch(source_no):
            raise CsvImportError(f"第 {offset} 行编号不合法：{source_no}")
        occurrence = seen_source.get(source_no, 0) + 1
        seen_source[source_no] = occurrence
        if occurrence >= 2:
            suffix = chr(ord("A") + occurrence - 1) if occurrence <= 26 else str(occurrence)
            case_id = f"{source_no}-{suffix}"
        else:
            case_id = source_no
        rule = RULES.get(source_no)
        if rule is None:
            # 未知题型：保留原始记录但标待确认，不猜规则。
            rule = {
                "result_type": "stat",
                "status": ReferenceStatus.PARTIAL_MISSING,
                "caliber_state": CaliberState.PENDING_CONFIRMATION,
                "tables": [],
                "review_required": ["UNKNOWN_CASE_RULE"],
            }
        conclusion_counts[row.get("结论判定", "")] = conclusion_counts.get(row.get("结论判定", ""), 0) + 1

        def add_case(unit_id: str, unit_question: str, followups: List[str], rule_override: Dict[str, Any] = None):
            if any(record.bundle.case_id.casefold() == unit_id.casefold() for record in cases):
                raise CsvImportError(f"展开后题号重复：{unit_id}")
            active_rule = dict(rule if rule_override is None else {**rule, **rule_override})
            tables = [dict(item) for item in active_rule.get("tables") or []]
            contract = _build_contract(
                case_id=unit_id,
                source_no=source_no,
                question=unit_question,
                row=row,
                rule=active_rule,
                tables=tables,
                set_id=set_id,
                followups=followups,
            )
            bundle = _build_bundle(
                case_id=unit_id, source_no=source_no, row=row, rule=active_rule,
                table_specs=tables, set_id=set_id, digest=digest,
                file_sha256=file_sha, source_line=offset,
            )
            cases.append(ReferenceCaseRecord(
                contract=contract.model_dump(mode="json"),
                bundle=bundle,
            ))

        if source_no == "QS-07":
            questions = _split_qs07(question, rule)
            for index in range(3):
                unit_question = questions[index] if index < len(questions) else question
                add_case(
                    f"QS-07-{index + 1}", unit_question,
                    [],
                    {"consistency_group": "QS-07"},
                )
        elif source_no == "QS-10":
            first = str(rule.get("question_override") or question)
            followups = list(rule.get("followup_turns") or [])
            add_case(case_id, first, followups)
        else:
            unit_question = str(rule.get("question_override") or question)
            followups = list(rule.get("followup_turns") or [])
            if source_no == "QS-18" and occurrence == 2:
                unit_question = question
                followups = []
            add_case(case_id, unit_question, followups)

    if not cases:
        raise CsvImportError("CSV 没有可导入的数据行")
    set_obj = ReferenceSet(
        set_id=str(set_id),
        name=name or f"{Path(filename).stem}（{MAPPING_VERSION}）",
        source_type=ReferenceSourceType.SNAPSHOT,
        source_filename=Path(filename).name,
        source_file_sha256=file_sha,
        mapping_version=MAPPING_VERSION,
        created_at=_now(),
        case_count=len(cases),
        scoring_unit_count=len(cases),
        conclusion_counts=conclusion_counts,
        cases=cases,
    )
    return set_obj


def save_reference_set(reference_set: ReferenceSet, directory: Optional[Path] = None) -> Path:
    """按 set_id 原子写入 runtime/reference_sets/<set_id>.json，校验目录边界。"""
    if not SAFE_ID_RE.fullmatch(reference_set.set_id):
        raise CsvImportError("set_id 不合法")
    target_dir = Path(directory) if directory else reference_sets_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{reference_set.set_id}.json"
    if target.is_symlink() or target.resolve().parent != target_dir.resolve():
        raise CsvImportError("set_id 越界")
    payload = reference_set.model_dump_json(indent=2)
    with tempfile.NamedTemporaryFile(dir=target_dir, delete=False, mode="w", encoding="utf-8") as stream:
        temp = Path(stream.name)
        stream.write(payload)
    try:
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return target


def load_reference_set(set_id: str, directory: Optional[Path] = None) -> ReferenceSet:
    if not SAFE_ID_RE.fullmatch(str(set_id or "")):
        raise CsvImportError("set_id 不合法")
    target_dir = Path(directory) if directory else reference_sets_dir()
    target = target_dir / f"{set_id}.json"
    if target.is_symlink() or target.resolve().parent != target_dir.resolve() or not target.is_file():
        raise CsvImportError(f"参考集不存在：{set_id}")
    try:
        result = ReferenceSet.model_validate(json.loads(target.read_text(encoding="utf-8")))
        if (result.set_id != set_id or result.schema_version != "reference_set_v1"
                or result.source_type != ReferenceSourceType.SNAPSHOT
                or len(result.cases) != result.case_count or result.scoring_unit_count != result.case_count
                or any(not SAFE_ID_RE.fullmatch(record.bundle.case_id) or record.bundle.schema_version != "ref_v1"
                       for record in result.cases)):
            raise CsvImportError("参考集身份不一致")
        for record in result.cases:
            bundle = record.bundle
            if (bundle.source_file_sha256 != result.source_file_sha256 or bundle.mapping_version != result.mapping_version
                    or len({table.name for table in bundle.tables}) != len(bundle.tables)
                    or (bundle.status in {ReferenceStatus.OK, ReferenceStatus.TRUE_ZERO} and not bundle.tables)):
                raise CsvImportError("参考集证据不一致")
            for table in bundle.tables:
                columns = set(table.columns)
                if (not columns or len(columns) != len(table.columns) or not set(table.row_key) <= columns
                        or not (table.units.keys() | table.field_scales.keys() | table.tolerances.keys()) <= columns
                        or table.truncated or table.row_count != len(table.rows)
                        or any(set(row) != columns for row in table.rows)
                        or any(isinstance(value, (dict, list, bool)) or isinstance(value, float) and not math.isfinite(value)
                               for row in table.rows for value in row.values())):
                    raise CsvImportError("参考表结构或数值不合法")
        return result
    except (OSError, ValueError) as exc:
        raise CsvImportError(f"参考集损坏：{set_id}") from exc


def list_reference_sets(directory: Optional[Path] = None) -> List[Dict[str, Any]]:
    target_dir = Path(directory) if directory else reference_sets_dir()
    if not target_dir.exists():
        return []
    out: List[Dict[str, Any]] = []
    for path in sorted(target_dir.glob("*.json")):
        try:
            payload = load_reference_set(path.stem, target_dir)
        except (OSError, ValueError):
            continue
        out.append(payload.summary())
    return out


def import_usage_csv(
    raw: bytes,
    *,
    filename: str = "用例.csv",
    set_id: Optional[str] = None,
    name: str = "",
    directory: Optional[Path] = None,
) -> Tuple[ReferenceSet, Path]:
    reference_set = parse_usage_csv(raw, filename=filename, set_id=set_id, name=name)
    path = save_reference_set(reference_set, directory)
    return reference_set, path
