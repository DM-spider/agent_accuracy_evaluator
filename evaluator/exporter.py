# -*- coding: utf-8 -*-
"""导出 JSON / Excel / 离线 HTML 报告。"""
from __future__ import annotations

import json
from evaluator.reference_models import display_reference_value
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from evaluator.contract_loader import load_contracts
from evaluator.dual_evaluation import (
    DUAL_A_WIN,
    DUAL_B_WIN,
    DUAL_BOTH_POOR,
    DUAL_DIMENSIONS,
    DUAL_TIE_CONSISTENT,
    DUAL_UNEVALUABLE,
)
from evaluator.evaluation_metrics import run_evaluation_metrics
from evaluator.process_review import review_from_process
from evaluator.report_evaluation import CHECK_LABELS
from evaluator.repository import Repository


def _reference_run(summary: dict) -> bool:
    return str((summary or {}).get("reference_source") or "sql") != "sql"


def _hybrid_evaluation(detail: dict) -> dict:
    payload = detail.get("hybrid_evaluation") or detail.get("llm_evaluation") or {}
    return payload.get("evaluation") if isinstance(payload.get("evaluation"), dict) else payload


def _difference_rows(detail: dict) -> list:
    """优先按 item_id 合并 table_diff_judgments 与 differences，旧批次回退 comparison_items。"""
    result = detail.get("result") or {}
    evaluation = _hybrid_evaluation(detail)
    judgments = {
        str(item.get("item_id") or ""): item
        for item in (evaluation.get("table_diff_judgments") or [])
        if item.get("item_id")
    }
    merged: dict = {}
    order: list = []

    def _merge(item_id: str, payload: dict) -> None:
        key = item_id or f"anon-{len(order)}"
        if key not in merged:
            merged[key] = {}
            order.append(key)
        for field, value in payload.items():
            if value is not None and (merged[key].get(field) in (None, "", {}) or field in {"impact", "necessity"}):
                merged[key][field] = value

    for diff in evaluation.get("differences") or []:
        item_id = str(diff.get("item_id") or diff.get("id") or "")
        _merge(item_id, _difference_view(diff))
    for item_id, judgment in judgments.items():
        _merge(item_id, _difference_view(judgment, item_id=item_id))
    tables = {table.get("name", "primary"): table for table in (detail.get("reference_bundle") or {}).get("tables", [])}
    for item in (detail.get("alignment_summary") or {}).get("items", []):
        row = merged.get(item.get("item_id"))
        if row is None:
            continue
        field = item.get("field")
        table = tables.get(item.get("table"), {})
        row["coordinates"] = {"table": item.get("table"), "key": item.get("key"), "field": field}
        row["reference_value"] = display_reference_value(table, field, item.get("reference_value"))
        row["metric"] = field or row.get("metric")
    rows = [merged[key] for key in order]
    if not rows and result.get("comparison_items"):
        rows = [
            {
                "item_id": "",
                "coordinates": cmp.get("coordinates") or {},
                "metric": cmp.get("metric") or "",
                "reference_value": cmp.get("expected_value"),
                "agent_value": cmp.get("actual_value"),
                "delta": cmp.get("delta"),
                "status": cmp.get("status") or "",
                "necessity": "",
                "impact": "",
                "evidence": cmp.get("evidence") or "",
            }
            for cmp in result.get("comparison_items") or []
        ]
    return rows


def _difference_view(payload: dict, *, item_id: str = "") -> dict:
    return {
        "item_id": item_id or payload.get("item_id") or payload.get("id") or "",
        "coordinates": payload.get("coordinates") or payload.get("coordinate") or {
            "key": payload.get("key") or "",
            "field": payload.get("field") or "",
        },
        "metric": payload.get("field") or payload.get("item_label") or payload.get("metric") or "",
        "reference_value": (
            payload.get("reference_value")
            if payload.get("reference_value") is not None
            else payload.get("sql_value")
        ),
        "agent_value": payload.get("agent_value"),
        "delta": payload.get("delta"),
        "status": payload.get("type") or payload.get("category") or "",
        "necessity": payload.get("necessity") or "",
        "impact": payload.get("impact") or "",
        "evidence": payload.get("evidence") or "",
    }


def export_json(repo: Repository, run_id: str, dest: Path) -> Path:
    run = repo.get_run(run_id)
    cases = []
    for item in repo.list_cases(run_id):
        detail = repo.load_case_detail(run_id, item["case_id"]) or item
        cases.append(detail)
    payload = {"run": run, "cases": cases}
    dest.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return dest


def export_xlsx(repo: Repository, run_id: str, dest: Path) -> Path:
    run = repo.get_run(run_id) or {}
    summary = run.get("summary") or {}
    evaluation = run_evaluation_metrics(repo, run_id, load_contracts())
    reference_run = _reference_run(summary)
    wb = Workbook()
    ws = wb.active
    ws.title = "概览"
    _append_safe(ws, ["指标", "值"])
    if evaluation.get("run_mode") == "dual_agent" or "dual" in evaluation:
        _write_dual_sheets(wb, repo, run_id, evaluation)
        return _save_workbook(wb, dest)
    if "report" in evaluation:
        _write_report_sheets(wb, repo, run_id, evaluation)
        return _save_workbook(wb, dest)
    for key in (
        "run_id",
        "status",
        "consistency_threshold",
        "case_pass_rate",
        "numeric_accuracy",
        "assessability_rate",
        "numeric_coverage",
        "row_coverage",
        "unexpected_rate",
        "auto_parse_rate",
        "scored_cases",
        "not_scored_cases",
        "pass_cases",
        "fail_cases",
        "review_cases",
    ):
        _append_safe(ws, [key, summary.get(key, run.get(key))])
    for key, value in (summary.get("timing_summary") or {}).items():
        _append_safe(ws, [key, value])
    if reference_run:
        _append_safe(ws, ["reference_source", summary.get("reference_source")])
        _append_safe(ws, ["reference_set_id", summary.get("reference_set_id")])
        _append_safe(ws, ["reference_set_name", summary.get("reference_set_name")])
        _append_safe(ws, ["reference_set_digest", summary.get("reference_set_digest")])
        _append_safe(ws, ["judge_mode", summary.get("judge_mode") or "v2"])
        _append_safe(ws, ["reference_status_counts", json.dumps(summary.get("reference_status_counts") or {}, ensure_ascii=False)])
        _append_safe(ws, ["display_grade_distribution", json.dumps(summary.get("display_grade_distribution") or {}, ensure_ascii=False)])
        _append_safe(ws, ["anti_fabrication", json.dumps(summary.get("anti_fabrication") or {}, ensure_ascii=False)])
        _append_safe(ws, ["consistency_groups", json.dumps(summary.get("consistency_groups") or [], ensure_ascii=False)])
    cases_ws = wb.create_sheet("题目")
    judgments = evaluation["case_judgments"]
    case_header = ["题号", "状态", "最终结论", "人工平反", "一致性", "场景", "主要失败", "准确率", "覆盖率", "错误值", "缺失", "多余", "轮次", "完成状态", "首段回答ms", "完整响应ms", "SQL耗时ms", "时间筛选", "对齐问题"]
    if reference_run:
        case_header += ["基准来源", "基准状态", "口径状态", "展示结论", "通俗说明", "基准条目数"]
    _append_safe(cases_ws, case_header)
    for item in repo.list_cases(run_id):
        metrics = item.get("metrics") or {}
        judgment = judgments.get(item.get("case_id")) or {}
        detail = repo.load_case_detail(run_id, item["case_id"]) or {}
        result = detail.get("result") or {}
        alignment_info = item.get("alignment") or result.get("alignment") or {}
        coverage = metrics.get("coverage")
        if coverage is None:
            coverage = (alignment_info.get("alignment_counts") or {}).get("coverage_rate")
        if coverage is None:
            coverage = (alignment_info.get("reconciliation") or {}).get("coverage")
        wrong_count = metrics.get("wrong_count")
        missing_count = metrics.get("missing_count")
        unexpected_count = metrics.get("unexpected_count")
        if reference_run:
            counts = alignment_info.get("alignment_counts") or {}
            if not wrong_count:
                wrong_count = counts.get("deviated", wrong_count)
            if not missing_count:
                missing_count = counts.get("missing", missing_count)
            if not unexpected_count:
                unexpected_count = (counts.get("extra_rows") or 0) + (counts.get("extra_columns") or 0)
        case_row = [
                item.get("case_id"),
                item.get("status"),
                judgment.get("final_verdict"),
                judgment.get("manual_verdict"),
                judgment.get("consistency"),
                result.get("scene_big"),
                item.get("primary_failure"),
                metrics.get("accuracy") if item.get("status") not in {"REVIEW", "NOT_SCORED"} else None,
                coverage,
                wrong_count,
                missing_count,
                unexpected_count,
                item.get("turn_index"),
                item.get("completion_status"),
                (item.get("agent_timings") or {}).get("first_answer_ms"),
                (item.get("agent_timings") or {}).get("completed_ms"),
                item.get("sql_latency_ms") or None,
                json.dumps((item.get("alignment") or {}).get("reported_periods", [])),
                ", ".join((item.get("alignment") or {}).get("issues", [])),
            ]
        if reference_run:
            case_row += [
                result.get("reference_source") or summary.get("reference_source"),
                result.get("reference_status"),
                result.get("caliber_state"),
                result.get("display_grade") or judgment.get("display_grade"),
                result.get("plain_explanation") or judgment.get("plain_explanation"),
                result.get("reference_item_count"),
            ]
        _append_safe(cases_ws, case_row)
    diff_ws = wb.create_sheet("逐项差异")
    diff_header = ["题号", "坐标", "指标", "基准值" if reference_run else "SQL值", "智能体值", "差值", "状态", "证据"]
    if reference_run:
        diff_header += ["条目ID", "必要性", "影响"]
    _append_safe(diff_ws, diff_header)
    for item in repo.list_cases(run_id):
        detail = repo.load_case_detail(run_id, item["case_id"]) or {}
        for diff in _difference_rows(detail):
            diff_row = [
                item["case_id"],
                json.dumps(diff.get("coordinates") or {}, ensure_ascii=False),
                diff.get("metric"),
                diff.get("reference_value"),
                diff.get("agent_value"),
                diff.get("delta"),
                diff.get("status"),
                (diff.get("evidence") or "")[:200],
            ]
            if reference_run:
                diff_row += [diff.get("item_id"), diff.get("necessity"), diff.get("impact")]
            _append_safe(diff_ws, diff_row)
    if reference_run:
        evidence_ws = wb.create_sheet("基准证据")
        _append_safe(evidence_ws, [
            "题号", "来源", "参考集ID", "基准状态", "口径状态", "表", "行键", "字段",
            "基准值", "单位", "阶段A状态", "匹配置信度", "答案证据",
        ])
        for item in repo.list_cases(run_id):
            detail = repo.load_case_detail(run_id, item["case_id"]) or {}
            bundle = detail.get("reference_bundle") or {}
            alignment = detail.get("alignment_summary") or {}
            tables_by_name = {
                table.get("name") or "primary": table
                for table in (bundle.get("tables") or [])
            }
            for aligned in alignment.get("items") or []:
                ref_table = tables_by_name.get(aligned.get("table"), {})
                _append_safe(evidence_ws, [
                    item["case_id"],
                    bundle.get("source_type") or summary.get("reference_source"),
                    bundle.get("reference_set_id") or summary.get("reference_set_id"),
                    bundle.get("status"),
                    bundle.get("caliber_state"),
                    aligned.get("table"),
                    aligned.get("key"),
                    aligned.get("field"),
                    display_reference_value(ref_table, aligned.get("field"), aligned.get("reference_value")),
                    (ref_table.get("units") or {}).get(aligned.get("field") or ""),
                    aligned.get("status"),
                    aligned.get("match_confidence"),
                    (aligned.get("answer_span") or "")[:200],
                ])
    context_ws = wb.create_sheet("期间与证据")
    _append_safe(context_ws, ["题号", "请求参数", "SQL参数", "期间与口径证据", "Agent原文", "执行SQL", "SQL结果", "平反备注"])
    for item in repo.list_cases(run_id):
        detail = repo.load_case_detail(run_id, item["case_id"]) or {}
        alignment = item.get("alignment") or {}
        sql = detail.get("sql_snapshot") or {}
        _append_safe(context_ws, [item["case_id"], json.dumps(alignment.get("requested_params", {})),
                           json.dumps(sql.get("params", {})), alignment.get("evidence", ""),
                           (detail.get("agent_answer") or {}).get("text", ""), sql.get("executed_sql", ""),
                           json.dumps(sql.get("rows", []), ensure_ascii=False),
                           (detail.get("review") or {}).get("note", "")])
    if not reference_run:
        recheck_ws = wb.create_sheet("SQL补查")
        _append_safe(recheck_ws, ["题号", "补查时间", "用途", "参数", "执行SQL", "耗时ms", "错误", "结果行"])
        for item in repo.list_cases(run_id):
            detail = repo.load_case_detail(run_id, item["case_id"]) or {}
            for snapshot in detail.get("sql_rechecks", []):
                for row in snapshot.get("rows") or [None]:
                    _append_safe(recheck_ws, [item["case_id"], snapshot.get("finished_at"), snapshot.get("note"),
                                       json.dumps(snapshot.get("params", {}), ensure_ascii=False), snapshot.get("executed_sql"),
                                       snapshot.get("latency_ms"), snapshot.get("error"), json.dumps(row, ensure_ascii=False)])
    process_ws = wb.create_sheet("过程评测")
    _append_safe(process_ws, ["题号", "过程结论", "调用次数", "空结果", "失败", "超时", "过程回顾", "过程观察", "过程问题"])
    verdict_labels = {
        "PROCESS_HEALTHY": "过程正常",
        "PROCESS_ATTENTION": "建议关注",
        "PROCESS_RISK": "存在明显问题",
        "PROCESS_UNKNOWN": "证据不足",
    }
    for item in repo.list_cases(run_id):
        detail = repo.load_case_detail(run_id, item["case_id"]) or {}
        process = detail.get("process") or {}
        if not process:
            continue
        review = review_from_process(
            process,
            str((detail.get("agent_answer") or {}).get("text") or ""),
            (detail.get("result") or {}).get("agent_timings") or {},
        )
        stats = review.get("stats") or {}
        _append_safe(process_ws,
            [
                item["case_id"],
                verdict_labels.get(review.get("verdict"), review.get("verdict")),
                stats.get("tool_calls"),
                stats.get("empty"),
                stats.get("errors"),
                stats.get("timeouts"),
                "；".join((process.get("narrative") or {}).get("walk") or []),
                "；".join(review.get("observations") or []),
                "；".join(
                    f"{finding.get('severity_label', '')}·{finding.get('title', '')}"
                    for finding in review.get("findings") or []
                ),
            ]
        )
    return _save_workbook(wb, dest)


EXCEL_MAX_CELL_CHARS = 32767


def _sanitize_excel_text(text: str) -> str:
    cleaned = ILLEGAL_CHARACTERS_RE.sub("", text)
    # 防止 CSV/Excel 公式注入：用户或智能体文本一旦以公式引导符开头，按文本写入。
    if cleaned.lstrip().startswith(("=", "+", "-", "@")) or cleaned.startswith(("\t", "\r")):
        cleaned = "'" + cleaned
    if len(cleaned) > EXCEL_MAX_CELL_CHARS:
        cleaned = cleaned[: EXCEL_MAX_CELL_CHARS - 7] + "...(截断)"
    return cleaned


def _cell_value(value):
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, str):
        return _sanitize_excel_text(value)
    return _sanitize_excel_text(json.dumps(value, ensure_ascii=False, default=str))


def _append_safe(ws, values):
    ws.append([_cell_value(v) for v in values])


def _write_dual_sheets(wb, repo, run_id, evaluation):
    dual = evaluation.get("dual") or {}
    winner_counts = dual.get("winner_counts") or {}
    overview = wb.active
    _append_safe(overview, ["批次", run_id])
    _append_safe(overview, ["智能体 A", dual.get("agent_a_name") or "智能体 A"])
    _append_safe(overview, ["智能体 B", dual.get("agent_b_name") or "智能体 B"])
    _append_safe(overview, ["计划题数", evaluation.get("total_questions")])
    _append_safe(overview, ["双边完成率", dual.get("both_completed_rate")])
    _append_safe(overview, ["一致率", dual.get("consistency_rate")])
    _append_safe(overview, ["A 胜数", winner_counts.get(DUAL_A_WIN, 0)])
    _append_safe(overview, ["B 胜数", winner_counts.get(DUAL_B_WIN, 0)])
    _append_safe(overview, ["一致平局数", winner_counts.get(DUAL_TIE_CONSISTENT, 0)])
    _append_safe(overview, ["双差数", winner_counts.get(DUAL_BOTH_POOR, 0)])
    _append_safe(overview, ["无法评估数", winner_counts.get(DUAL_UNEVALUABLE, 0)])
    _append_safe(overview, ["平均耗时 A (ms)", dual.get("avg_latency_a_ms")])
    _append_safe(overview, ["平均耗时 B (ms)", dual.get("avg_latency_b_ms")])

    compare_ws = wb.create_sheet("双智能体对比")
    _append_safe(compare_ws, [
        "题号", "提问", "最终结论", "人工改判", "一致性",
        "A 完成状态", "B 完成状态", "A 耗时ms", "B 耗时ms",
        "总结", "A 摘要", "B 摘要", "人工备注",
    ])
    dims_ws = wb.create_sheet("维度对比")
    _append_safe(dims_ws, ["题号", "维度", "一致状态", "占优方", "说明"])
    diffs_ws = wb.create_sheet("差异明细")
    _append_safe(diffs_ws, ["题号", "差异类型", "严重级别", "字段/方面", "智能体 A 值", "智能体 B 值", "说明"])
    answers_ws = wb.create_sheet("双边回复原文")
    _append_safe(answers_ws, ["题号", "提问", "智能体 A 原文", "智能体 B 原文"])

    status_labels = {
        "MATCH": "一致",
        "PARTIAL": "部分一致",
        "MISMATCH": "不一致",
        "UNKNOWN": "待确认",
        "NA": "不适用",
    }
    winner_labels = {
        "A": "智能体 A",
        "B": "智能体 B",
        "TIE": "平局",
        "NEITHER": "双差",
        "UNKNOWN": "未知",
    }
    judgments = evaluation.get("case_judgments") or {}
    for item in repo.list_cases(run_id):
        case_id = item["case_id"]
        detail = repo.load_case_detail(run_id, case_id) or {}
        result = detail.get("result") or {}
        judgment = judgments.get(case_id) or {}
        question = result.get("question") or item.get("question") or ""
        status_a = item.get("completion_status") or result.get("completion_status")
        status_b = item.get("agent_b_completion_status") or result.get("agent_b_completion_status")
        latency_a = item.get("agent_latency_ms") if item.get("agent_latency_ms") is not None else result.get("agent_latency_ms")
        latency_b = item.get("agent_b_latency_ms") if item.get("agent_b_latency_ms") is not None else result.get("agent_b_latency_ms")
        note = (detail.get("review") or {}).get("note") or item.get("review_note") or ""

        _append_safe(compare_ws, [
            case_id,
            question,
            judgment.get("final_verdict"),
            judgment.get("manual_verdict"),
            judgment.get("consistency"),
            status_a,
            status_b,
            latency_a,
            latency_b,
            judgment.get("summary") or "",
            judgment.get("agent_a_summary") or "",
            judgment.get("agent_b_summary") or "",
            note,
        ])

        dimensions = judgment.get("dimensions") or {}
        for dim_key, dim_label in DUAL_DIMENSIONS.items():
            entry = dimensions.get(dim_key) or {}
            _append_safe(dims_ws, [
                case_id,
                dim_label,
                status_labels.get(entry.get("status"), entry.get("status") or ""),
                winner_labels.get(entry.get("winner"), entry.get("winner") or ""),
                entry.get("reason") or "",
            ])

        dual_eval = detail.get("dual_evaluation") or {}
        eval_body = dual_eval.get("evaluation") if isinstance(dual_eval.get("evaluation"), dict) else dual_eval
        for diff in (eval_body.get("differences") or []) if isinstance(eval_body, dict) else []:
            _append_safe(diffs_ws, [
                case_id,
                diff.get("type") or "",
                diff.get("severity") or "",
                diff.get("field") or "",
                diff.get("agent_a_value"),
                diff.get("agent_b_value"),
                diff.get("explanation") or "",
            ])

        _append_safe(answers_ws, [
            case_id,
            question,
            (detail.get("agent_answer") or {}).get("text") or "",
            (detail.get("agent_b_answer") or {}).get("text") or "",
        ])


def _write_report_sheets(wb, repo, run_id, evaluation):
    overview = wb.active
    _append_safe(overview, ["批次", run_id])
    _append_safe(overview, ["计划题数", evaluation["total_questions"]])
    _append_safe(overview, ["请求完成率", evaluation["headline"]["pass_rate"]])
    _append_safe(overview, ["报告合格率", evaluation["headline"]["accuracy"]])
    _append_safe(overview, ["可评估率", evaluation["headline"]["assessability"]])
    cases = wb.create_sheet("报告题")
    _append_safe(cases, ["题号", "提问", "最终结论", "响应状态", "完整响应ms", "期望期间", "期望组织", "平台文件记录", "智能体回复", "人工复核备注"])
    checks = wb.create_sheet("报告核验")
    _append_safe(checks, ["题号", "检查项", "状态", "依据", "证据"])
    for case_id, judgment in evaluation["case_judgments"].items():
        detail = repo.load_case_detail(run_id, case_id) or {}
        payload = detail.get("report_evaluation") or {}
        result = detail.get("result") or {}
        _append_safe(cases, [
            case_id, result.get("question"), judgment.get("final_verdict"), result.get("completion_status"),
            (result.get("agent_timings") or {}).get("completed_ms"), payload.get("expected_period"), payload.get("expected_scope"),
            "、".join(file["name"] for file in payload.get("artifacts") or []),
            (detail.get("agent_answer") or {}).get("text"), (detail.get("review") or {}).get("note"),
        ])
        for key, item in judgment["dimensions"].items():
            status = {"MATCH": "通过", "MISMATCH": "未满足", "UNKNOWN": "待核验"}.get(item.get("status"))
            _append_safe(checks, [case_id, CHECK_LABELS.get(key, key), status, item.get("reason"), item.get("evidence")])


def _save_workbook(wb, dest):
    for sheet in wb:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for row in sheet:
            for cell in row:
                if isinstance(cell.value, str):
                    cell.value = _sanitize_excel_text(cell.value)
                    cell.data_type = "s"
    wb.save(dest)
    return dest


def export_html(repo: Repository, run_id: str, dest: Path) -> Path:
    from evaluator.report_html import build_report

    dest.write_text(build_report(repo, run_id, load_contracts()), encoding="utf-8")
    return dest
