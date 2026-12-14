"""从持久化的自动评估和人工复核聚合批次结论与检查指标。"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from evaluator.repository import load_reference_evidence
from evaluator.dual_evaluation import (
    DUAL_A_WIN,
    DUAL_B_WIN,
    DUAL_BOTH_POOR,
    DUAL_CONSISTENCY_LEVELS,
    DUAL_DIMENSIONS,
    DUAL_TIE_CONSISTENT,
    DUAL_UNEVALUABLE,
    DUAL_VERDICTS,
    dual_case_judgment,
)
from evaluator.models import CaseContract
from evaluator.report_evaluation import CHECK_LABELS
from evaluator.verdict import (
    PARTIAL,
    QUALIFIED,
    UNEVALUABLE,
    UNQUALIFIED,
    agent_produced_result,
    case_judgment,
    dimension_counts,
    headline_from_metrics,
)

DIMENSION_METRIC_LABELS = {
    "period": "期间一致率",
    "scope": "范围一致率",
    "grain": "粒度一致率",
    "field_coverage": "字段完整率",
    "row_coverage": "行覆盖一致率",
    "numeric_accuracy": "数值准确率",
    "unit_caliber": "单位口径一致率",
}


def _ratio(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else None


def _contracts_for_run(repo, run_id, contracts):
    path = Path(repo.runs_dir) / run_id / "contracts_snapshot.json"
    if path.exists():
        payload = json.loads(path.read_text(encoding="utf-8"))
        return {item["case_id"]: CaseContract.model_validate(item) for item in payload}
    return {contract.case_id: contract for contract in contracts}


def _case_detail(repo, run_id, case):
    detail = dict(case)
    case_dir = Path(repo.runs_dir) / run_id / "cases" / case["case_id"]
    if case.get("reference_source") in {"snapshot", "cli"}:
        detail["result"] = json.loads((case_dir / "result.json").read_text(encoding="utf-8"))
        load_reference_evidence(case_dir, detail)
        return detail
    for name in ("agent_answer.json", "agent_b_answer.json", "llm_evaluation.json",
                 "hybrid_evaluation.json", "report_evaluation.json", "dual_evaluation.json",
                 "reference_bundle.json", "alignment_summary.json", "result.json"):
        path = case_dir / name
        if path.exists():
            detail[name.removesuffix(".json")] = json.loads(path.read_text(encoding="utf-8"))
    if detail.get("llm_evaluation") is None and detail.get("hybrid_evaluation") is not None:
        detail["llm_evaluation"] = detail["hybrid_evaluation"]
    return detail


def _average(values):
    measured = [v for v in values if v is not None and v > 0]
    return round(sum(measured) / len(measured), 2) if measured else None


def dual_side_completed(status, answer_payload):
    failed_statuses = {"failed", "timeout", "uncertain", "not_sent", "cancelled", "interrupted", "unknown"}
    if status in failed_statuses:
        return False
    if answer_payload is not None:
        raw_resp = ((answer_payload.get("raw") or {}).get("response") or {})
        if isinstance(raw_resp, dict):
            if raw_resp.get("error"):
                return False
            if raw_resp.get("completion_status") in failed_statuses:
                return False
        return bool(str(answer_payload.get("text") or "").strip())
    return status == "completed"


_side_completed = dual_side_completed


def _dual_dimension_counts(judgments):
    metrics = {}
    for key, label in DUAL_DIMENSIONS.items():
        metrics[key] = {
            "matched": 0,
            "partial": 0,
            "mismatched": 0,
            "evaluable": 0,
            "rate": None,
            "a_win": 0,
            "b_win": 0,
            "label": label,
        }
    for judgment in judgments:
        dimensions = judgment.get("dimensions") or {}
        for key in DUAL_DIMENSIONS:
            entry = dimensions.get(key) or {}
            status = entry.get("status")
            winner = entry.get("winner")
            bucket = metrics[key]
            if status == "MATCH":
                bucket["matched"] += 1
            elif status == "PARTIAL":
                bucket["partial"] += 1
            elif status == "MISMATCH":
                bucket["mismatched"] += 1
            if winner == "A":
                bucket["a_win"] += 1
            elif winner == "B":
                bucket["b_win"] += 1
    for bucket in metrics.values():
        evaluable = bucket["matched"] + bucket["partial"] + bucket["mismatched"]
        bucket["evaluable"] = evaluable
        bucket["rate"] = _ratio(bucket["matched"], evaluable)
    return metrics


def _dual_evaluation_metrics(repo, run_id, cases, details, contract_map, run_info):
    summary = (run_info or {}).get("summary") or {}
    agent_a_name = summary.get("agent_name") or (run_info or {}).get("agent_name") or "智能体 A"
    agent_b_name = summary.get("secondary_agent_name") or (run_info or {}).get("secondary_agent_name") or "智能体 B"

    a_completed = b_completed = both_completed = evaluable = 0
    winner_counts = {verdict: 0 for verdict in DUAL_VERDICTS}
    consistency_counts = {level: 0 for level in DUAL_CONSISTENCY_LEVELS}
    latencies_a = []
    latencies_b = []
    case_judgments = {}

    for case, detail in zip(cases, details):
        res_payload = detail.get("result") or {}
        status_a = case.get("completion_status") or res_payload.get("completion_status")
        status_b = case.get("agent_b_completion_status") or res_payload.get("agent_b_completion_status")
        side_a_ok = _side_completed(status_a, detail.get("agent_answer"))
        side_b_ok = _side_completed(status_b, detail.get("agent_b_answer"))
        both_ok = side_a_ok and side_b_ok

        a_completed += int(side_a_ok)
        b_completed += int(side_b_ok)
        both_completed += int(both_ok)

        lat_a = case.get("agent_latency_ms") if case.get("agent_latency_ms") is not None else res_payload.get("agent_latency_ms")
        lat_b = case.get("agent_b_latency_ms") if case.get("agent_b_latency_ms") is not None else res_payload.get("agent_b_latency_ms")
        if lat_a:
            latencies_a.append(lat_a)
        if lat_b:
            latencies_b.append(lat_b)

        manual = case.get("manual_verdict") or (detail.get("review") or {}).get("verdict")
        judgment = dual_case_judgment(
            detail.get("dual_evaluation"),
            manual_verdict=manual,
            agent_a_completed=side_a_ok,
            agent_b_completed=side_b_ok,
        )
        judgment["generated"] = both_ok
        contract = contract_map.get(case["case_id"])
        judgment["scene_big"] = (contract.scene_big if contract else "") or case.get("scene_big") or ""
        case_judgments[case["case_id"]] = judgment

        winner_counts[judgment["final_verdict"]] = winner_counts.get(judgment["final_verdict"], 0) + 1
        consistency = judgment.get("consistency") or "UNKNOWN"
        consistency_counts[consistency] = consistency_counts.get(consistency, 0) + 1
        evaluable += int(judgment["evaluable"])

    total = len(cases)
    planned = _planned_question_count(repo, run_id)
    denominator = planned if planned else total
    consistency_known = (
        consistency_counts["CONSISTENT"]
        + consistency_counts["PARTIALLY_CONSISTENT"]
        + consistency_counts["INCONSISTENT"]
    )
    dimensions = _dual_dimension_counts(case_judgments.values())

    metrics = {
        "run_mode": "dual_agent",
        "total_questions": denominator,
        "planned_questions": denominator,
        "threshold": None,
        "final": {
            "generated_questions": both_completed,
            "pass_rate": _ratio(both_completed, denominator),
            "statuses": {verdict: winner_counts[verdict] for verdict in DUAL_VERDICTS},
        },
        "dual": {
            "agent_a_name": agent_a_name,
            "agent_b_name": agent_b_name,
            "a_completed": a_completed,
            "b_completed": b_completed,
            "both_completed": both_completed,
            "both_completed_rate": _ratio(both_completed, denominator),
            "winner_counts": {verdict: winner_counts[verdict] for verdict in DUAL_VERDICTS},
            "a_win_rate": _ratio(winner_counts[DUAL_A_WIN], evaluable),
            "b_win_rate": _ratio(winner_counts[DUAL_B_WIN], evaluable),
            "tie_rate": _ratio(winner_counts[DUAL_TIE_CONSISTENT], evaluable),
            "both_poor_rate": _ratio(winner_counts[DUAL_BOTH_POOR], evaluable),
            "consistency_counts": {level: consistency_counts[level] for level in DUAL_CONSISTENCY_LEVELS},
            "consistency_rate": _ratio(consistency_counts["CONSISTENT"], consistency_known),
            "evaluable_questions": evaluable,
            "avg_latency_a_ms": _average(latencies_a),
            "avg_latency_b_ms": _average(latencies_b),
        },
        "assessability": {
            "evaluable_questions": evaluable,
            "rate": _ratio(evaluable, total),
            "unevaluable_questions": winner_counts[DUAL_UNEVALUABLE],
        },
        "dimension_metrics": dimensions,
        "case_judgments": case_judgments,
    }
    metrics["category_pass_rate"] = _category_pass_rate(cases, case_judgments)
    metrics["headline"] = headline_from_metrics(metrics)
    return metrics


def _planned_question_count(repo, run_id):
    """计划测评题数：开跑时一次性写入的 contracts_snapshot，不随完成数增长。"""
    path = Path(repo.runs_dir) / run_id / "contracts_snapshot.json"
    if not path.exists():
        return None
    try:
        return len(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def run_evaluation_metrics(repo, run_id, contracts):
    cases = repo.list_cases(run_id)
    contract_map = _contracts_for_run(repo, run_id, contracts)
    run_info = repo.get_run(run_id) if hasattr(repo, "get_run") else None
    details = [_case_detail(repo, run_id, case) for case in cases]
    dual_run = (
        ((run_info or {}).get("summary") or {}).get("run_mode") == "dual_agent"
        or (run_info or {}).get("run_mode") == "dual_agent"
        or any(
            detail.get("dual_evaluation") is not None or detail.get("agent_b_answer") is not None
            for detail in details
        )
    )
    if dual_run:
        return _dual_evaluation_metrics(repo, run_id, cases, details, contract_map, run_info)

    report_run = any(contract.report_spec for contract in contract_map.values())
    generated = qualified = evaluable = 0
    verdict_counts = {QUALIFIED: 0, PARTIAL: 0, UNQUALIFIED: 0, UNEVALUABLE: 0}
    case_judgments = {}

    for case, detail in zip(cases, details):
        produced = case.get("completion_status") == "completed" if report_run else agent_produced_result(case, detail)
        generated += int(produced)
        manual = case.get("manual_verdict") or (detail.get("review") or {}).get("verdict")
        result_payload = detail.get("result") or {}
        not_scored_reason = (
            result_payload.get("not_scored_reason")
            if result_payload.get("reference_source") in {"snapshot", "cli"}
            else None
        )
        judgment = case_judgment(
            detail.get("report_evaluation") or detail.get("llm_evaluation"),
            manual_verdict=manual,
            not_scored_reason=not_scored_reason,
        )
        judgment["generated"] = produced
        judgment["scene_big"] = (contract_map.get(case["case_id"]).scene_big if contract_map.get(case["case_id"]) else "") or case.get("scene_big") or ""
        case_judgments[case["case_id"]] = judgment
        verdict_counts[judgment["final_verdict"]] = verdict_counts.get(judgment["final_verdict"], 0) + 1
        evaluable += int(judgment["evaluable"])
        qualified += int(judgment["qualified"])

    dimensions = dimension_counts(case_judgments.values())
    for key, bucket in dimensions.items():
        bucket["label"] = DIMENSION_METRIC_LABELS.get(key, key)

    primary_distribution = Counter()
    issue_distribution = Counter()
    for judgment in case_judgments.values():
        codes = list(dict.fromkeys(judgment.get("issue_codes") or []))
        for code in codes:
            issue_distribution[code] += 1
        if judgment["final_verdict"] in {PARTIAL, UNQUALIFIED}:
            code = judgment.get("primary_issue_code")
            if code:
                primary_distribution[code] += 1

    total = len(cases)
    planned = _planned_question_count(repo, run_id)
    denominator = planned if planned else total
    metrics = {
        "total_questions": denominator,
        "planned_questions": denominator,
        "threshold": None,
        "final": {
            "generated_questions": generated,
            "pass_rate": _ratio(generated, denominator),
            "statuses": {
                QUALIFIED: verdict_counts[QUALIFIED],
                PARTIAL: verdict_counts[PARTIAL],
                UNQUALIFIED: verdict_counts[UNQUALIFIED],
                UNEVALUABLE: verdict_counts[UNEVALUABLE],
            },
        },
        "report" if report_run else "numeric": {
            "qualified_questions": qualified,
            "partial_questions": verdict_counts[PARTIAL],
            "evaluable_questions": evaluable,
            "accuracy": _ratio(qualified, evaluable),
        },
        "assessability": {
            "evaluable_questions": evaluable,
            "rate": _ratio(evaluable, total),
            "unevaluable_questions": verdict_counts[UNEVALUABLE],
        },
        "dimension_metrics": dimensions,
        "primary_issue_distribution": dict(primary_distribution),
        "issue_distribution": dict(issue_distribution),
        "case_judgments": case_judgments,
    }
    metrics["category_pass_rate"] = _category_pass_rate(cases, case_judgments)
    if report_run:
        checks = {key: Counter() for key in CHECK_LABELS}
        for judgment in case_judgments.values():
            for key, check in judgment["dimensions"].items():
                if key in checks:
                    checks[key][check["status"]] += 1
        metrics["report"]["checks"] = [
            {"label": CHECK_LABELS[key], "passed": counts["MATCH"],
             "failed": counts["MISMATCH"], "unknown": counts["UNKNOWN"]}
            for key, counts in checks.items() if counts
        ]
    summary = (run_info or {}).get("summary") or {}
    reference_source = str(summary.get("reference_source") or "sql")
    if reference_source != "sql":
        grade_dist = Counter(
            judgment.get("display_grade") for judgment in case_judgments.values()
            if judgment.get("display_grade")
        )
        metrics["reference"] = {
            "source": reference_source,
            "set_id": summary.get("reference_set_id") or "",
            "set_name": summary.get("reference_set_name") or "",
            "set_digest": summary.get("reference_set_digest") or "",
            "judge_mode": summary.get("judge_mode") or "v2",
            "status_counts": dict(summary.get("reference_status_counts") or {}),
            "display_grade_distribution": dict(grade_dist),
            "anti_fabrication": dict(summary.get("anti_fabrication") or {}),
            "consistency_groups": list(summary.get("consistency_groups") or []),
        }
    metrics["headline"] = headline_from_metrics(metrics)
    if reference_source != "sql":
        metrics["headline"]["reference_source"] = reference_source
        metrics["headline"]["reference_set_id"] = metrics["reference"]["set_id"]
        metrics["headline"]["judge_mode"] = metrics["reference"]["judge_mode"]
        metrics["headline"]["display_grade_distribution"] = metrics["reference"]["display_grade_distribution"]
        metrics["headline"]["anti_fabrication_score"] = metrics["reference"]["anti_fabrication"].get("score")
    return metrics


CATEGORY_LABELS = {
    "CX": "产销差专题",
    "LS": "漏损率专题",
    "DMA": "小区DMA专题",
    "JL": "探漏与维抢修专题",
    "BJ": "异常报警与设施专题",
    "TMP": "临时题",
    "RPT": "智能体输出报告",
}


def _category_key(case_id):
    prefix = str(case_id or "").split("-")[0]
    return prefix if prefix in CATEGORY_LABELS else "other"


def _category_pass_rate(cases, case_judgments):
    buckets = {}
    for case in cases:
        key = _category_key(case.get("case_id"))
        bucket = buckets.setdefault(key, {"total": 0, "qualified": 0, "label": CATEGORY_LABELS.get(key, "其他")})
        bucket["total"] += 1
        if (case_judgments.get(case["case_id"]) or {}).get("qualified"):
            bucket["qualified"] += 1
    for bucket in buckets.values():
        bucket["pass_rate"] = _ratio(bucket["qualified"], bucket["total"])
    return buckets
