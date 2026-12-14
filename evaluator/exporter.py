# -*- coding: utf-8 -*-
"""导出 JSON / Excel / 离线 HTML 报告。"""
from __future__ import annotations

import json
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
    wb = Workbook()
    ws = wb.active
    ws.title = "概览"
    ws.append(["指标", "值"])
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
        ws.append([key, summary.get(key, run.get(key))])
    for key, value in (summary.get("timing_summary") or {}).items():
        ws.append([key, value])
    cases_ws = wb.create_sheet("题目")
    judgments = evaluation["case_judgments"]
    cases_ws.append(["题号", "状态", "最终结论", "人工平反", "一致性", "场景", "主要失败", "准确率", "覆盖率", "错误值", "缺失", "多余", "轮次", "完成状态", "首段回答ms", "完整响应ms", "SQL耗时ms", "时间筛选", "对齐问题"])
    for item in repo.list_cases(run_id):
        metrics = item.get("metrics") or {}
        judgment = judgments.get(item.get("case_id")) or {}
        cases_ws.append(
            [
                item.get("case_id"),
                item.get("status"),
                judgment.get("final_verdict"),
                judgment.get("manual_verdict"),
                judgment.get("consistency"),
                (repo.load_case_detail(run_id, item["case_id"]) or {}).get("result", {}).get("scene_big"),
                item.get("primary_failure"),
                metrics.get("accuracy") if item.get("status") not in {"REVIEW", "NOT_SCORED"} else None,
                metrics.get("coverage"),
                metrics.get("wrong_count"),
                metrics.get("missing_count"),
                metrics.get("unexpected_count"),
                item.get("turn_index"),
                item.get("completion_status"),
                (item.get("agent_timings") or {}).get("first_answer_ms"),
                (item.get("agent_timings") or {}).get("completed_ms"),
                item.get("sql_latency_ms") or None,
                json.dumps((item.get("alignment") or {}).get("reported_periods", [])),
                ", ".join((item.get("alignment") or {}).get("issues", [])),
            ]
        )
    diff_ws = wb.create_sheet("逐项差异")
    diff_ws.append(["题号", "坐标", "指标", "SQL值", "智能体值", "差值", "状态", "证据"])
    for item in repo.list_cases(run_id):
        detail = repo.load_case_detail(run_id, item["case_id"]) or {}
        result = detail.get("result") or {}
        for cmp in result.get("comparison_items") or []:
            diff_ws.append(
                [
                    item["case_id"],
                    json.dumps(cmp.get("coordinates") or {}, ensure_ascii=False),
                    cmp.get("metric"),
                    cmp.get("expected_value"),
                    cmp.get("actual_value"),
                    cmp.get("delta"),
                    cmp.get("status"),
                    (cmp.get("evidence") or "")[:200],
                ]
            )
    context_ws = wb.create_sheet("期间与证据")
    context_ws.append(["题号", "请求参数", "SQL参数", "期间与口径证据", "Agent原文", "执行SQL", "SQL结果", "平反备注"])
    for item in repo.list_cases(run_id):
        detail = repo.load_case_detail(run_id, item["case_id"]) or {}
        alignment = item.get("alignment") or {}
        sql = detail.get("sql_snapshot") or {}
        context_ws.append([item["case_id"], json.dumps(alignment.get("requested_params", {})),
                           json.dumps(sql.get("params", {})), alignment.get("evidence", ""),
                           (detail.get("agent_answer") or {}).get("text", ""), sql.get("executed_sql", ""),
                           json.dumps(sql.get("rows", []), ensure_ascii=False),
                           (detail.get("review") or {}).get("note", "")])
    recheck_ws = wb.create_sheet("SQL补查")
    recheck_ws.append(["题号", "补查时间", "用途", "参数", "执行SQL", "耗时ms", "错误", "结果行"])
    for item in repo.list_cases(run_id):
        detail = repo.load_case_detail(run_id, item["case_id"]) or {}
        for snapshot in detail.get("sql_rechecks", []):
            for row in snapshot.get("rows") or [None]:
                recheck_ws.append([item["case_id"], snapshot.get("finished_at"), snapshot.get("note"),
                                   json.dumps(snapshot.get("params", {}), ensure_ascii=False), snapshot.get("executed_sql"),
                                   snapshot.get("latency_ms"), snapshot.get("error"), json.dumps(row, ensure_ascii=False)])
    process_ws = wb.create_sheet("过程评测")
    process_ws.append(["题号", "过程结论", "调用次数", "空结果", "失败", "超时", "过程回顾", "过程观察", "过程问题"])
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
        process_ws.append(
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
    overview.append(["计划题数", evaluation.get("total_questions")])
    overview.append(["双边完成率", dual.get("both_completed_rate")])
    overview.append(["一致率", dual.get("consistency_rate")])
    overview.append(["A 胜数", winner_counts.get(DUAL_A_WIN, 0)])
    overview.append(["B 胜数", winner_counts.get(DUAL_B_WIN, 0)])
    overview.append(["一致平局数", winner_counts.get(DUAL_TIE_CONSISTENT, 0)])
    overview.append(["双差数", winner_counts.get(DUAL_BOTH_POOR, 0)])
    overview.append(["无法评估数", winner_counts.get(DUAL_UNEVALUABLE, 0)])
    overview.append(["平均耗时 A (ms)", dual.get("avg_latency_a_ms")])
    overview.append(["平均耗时 B (ms)", dual.get("avg_latency_b_ms")])

    compare_ws = wb.create_sheet("双智能体对比")
    compare_ws.append([
        "题号", "提问", "最终结论", "人工改判", "一致性",
        "A 完成状态", "B 完成状态", "A 耗时ms", "B 耗时ms",
        "总结", "A 摘要", "B 摘要", "人工备注",
    ])
    dims_ws = wb.create_sheet("维度对比")
    dims_ws.append(["题号", "维度", "一致状态", "占优方", "说明"])
    diffs_ws = wb.create_sheet("差异明细")
    diffs_ws.append(["题号", "差异类型", "严重级别", "字段/方面", "智能体 A 值", "智能体 B 值", "说明"])
    answers_ws = wb.create_sheet("双边回复原文")
    answers_ws.append(["题号", "提问", "智能体 A 原文", "智能体 B 原文"])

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
    overview.append(["批次", run_id])
    overview.append(["计划题数", evaluation["total_questions"]])
    overview.append(["请求完成率", evaluation["headline"]["pass_rate"]])
    overview.append(["报告合格率", evaluation["headline"]["accuracy"]])
    overview.append(["可评估率", evaluation["headline"]["assessability"]])
    cases = wb.create_sheet("报告题")
    cases.append(["题号", "提问", "最终结论", "响应状态", "完整响应ms", "期望期间", "期望组织", "平台文件记录", "智能体回复", "人工复核备注"])
    checks = wb.create_sheet("报告核验")
    checks.append(["题号", "检查项", "状态", "依据", "证据"])
    for case_id, judgment in evaluation["case_judgments"].items():
        detail = repo.load_case_detail(run_id, case_id) or {}
        payload = detail.get("report_evaluation") or {}
        result = detail.get("result") or {}
        cases.append([
            case_id, result.get("question"), judgment.get("final_verdict"), result.get("completion_status"),
            (result.get("agent_timings") or {}).get("completed_ms"), payload.get("expected_period"), payload.get("expected_scope"),
            "、".join(file["name"] for file in payload.get("artifacts") or []),
            (detail.get("agent_answer") or {}).get("text"), (detail.get("review") or {}).get("note"),
        ])
        for key, item in judgment["dimensions"].items():
            status = {"MATCH": "通过", "MISMATCH": "未满足", "UNKNOWN": "待核验"}.get(item.get("status"))
            checks.append([case_id, CHECK_LABELS.get(key, key), status, item.get("reason"), item.get("evidence")])


def _save_workbook(wb, dest):
    for sheet in wb:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for row in sheet:
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
    wb.save(dest)
    return dest


def export_html(repo: Repository, run_id: str, dest: Path) -> Path:
    from evaluator.report_html import build_report

    dest.write_text(build_report(repo, run_id, load_contracts()), encoding="utf-8")
    return dest
