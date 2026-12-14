# -*- coding: utf-8 -*-
"""同一 RunContext 下并发执行智能体、SQL，并调用 LLM 评估单题结论。"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional, Sequence

from evaluator.answer_context import align_answer, params_for_period
from evaluator.adhoc import is_adhoc_case
from evaluator.hybrid_evaluation import HybridJudge, HYBRID_PROMPT_VERSION, DEFAULT_MIN_CONFIDENCE
from evaluator.table_alignment import build_alignment_summary
from evaluator.reference_models import (
    HybridEvaluationArtifact,
    ReferenceBundle,
    ReferenceSourceType,
    ReferenceStatus,
)
from evaluator.dual_evaluation import (
    DUAL_A_WIN,
    DUAL_B_WIN,
    DUAL_BOTH_POOR,
    DUAL_TIE_CONSISTENT,
    DUAL_UNEVALUABLE,
    evaluate_dual_answers,
)
from evaluator.llm_evidence import DEFAULT_MAX_INPUT_CHARS, build_evaluation_evidence
from evaluator.llm_evaluation import apply_reconciliation, unevaluable_artifact, validate_numeric_differences
from evaluator.performance_trace import retain_earlier_performance
from evaluator.reconcile import reconcile
from evaluator.process_trace import build_process
from evaluator.models import (
    AgentAnswer,
    CaseContract,
    CaseMetrics,
    CaseResult,
    CaseStatus,
    EvaluationVerdict,
    LlmEvaluationArtifact,
    RunContext,
    RunStatus,
    RunSummary,
    SqlSnapshot,
)
from evaluator.repository import Repository
from evaluator.report_evaluation import check, clarification_reply, evaluate_report, report_dates
from evaluator.run_context import params_for_resolver, template_params, ym_shift
from evaluator.scorer import (
    VERDICT_TO_STATUS,
    result_from_hybrid_evaluation,
    result_from_llm_evaluation,
    score_case,
    score_run,
)
from evaluator.sql_executor import SqlExecutor
from evaluator.stream_client import StreamAgentClient
from evaluator.watermark import capture_watermark, tables_in_sql, watermark_changed


def _now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def _agent_raw(answer: Optional[AgentAnswer]) -> Optional[Dict[str, Any]]:
    if answer is None:
        return None
    # 过程明细单独落 process.json，不复制进 agent_answer.json。
    response = dict(answer.response_body or {})
    response.pop("process", None)
    response.pop("process_truncated", None)
    response.pop("performance_truncated", None)
    return {
        "http": {
            "method": "POST",
            "url": answer.http_url,
            "status": answer.http_status,
        },
        "request": answer.request_body,
        "response": response,
    }


def _measure_columns(spec) -> List[str]:
    return [column for column in [spec.sql_column, *spec.aliases] if column]


def _missing_required_measures(contract: CaseContract, snapshot: SqlSnapshot) -> set:
    required = {key: spec for key, spec in contract.measures.items() if spec.required}
    if not required:
        return set()
    missing = set()
    for key, spec in required.items():
        found = False
        for row in snapshot.rows or []:
            for column in [key, *_measure_columns(spec)]:
                if column in row and row[column] not in (None, ""):
                    found = True
                    break
            if found:
                break
        if not found:
            missing.add(key)
    return missing


def _empty_sql(contract: CaseContract, snapshot: SqlSnapshot) -> bool:
    if snapshot.error or not snapshot.rows:
        return True
    return bool(_missing_required_measures(contract, snapshot))


def _fallback_sql(executor, contract, run_context, params, snapshot, alignment):
    if snapshot.error or not _empty_sql(contract, snapshot) or not isinstance(params.get("period"), int):
        return snapshot, params
    candidate_period = ym_shift(params["period"], -1)
    candidate = template_params(contract.sql_template, params_for_period(contract, run_context, candidate_period))
    probe = executor.query(contract.sql_template, candidate)
    alignment.setdefault("sql_attempts", []).append({
        "params": candidate,
        "status": "error" if probe.error else "empty" if _empty_sql(contract, probe) else "ok",
        "row_count": probe.row_count,
    })
    if not probe.error and not _empty_sql(contract, probe):
        alignment["sql_params"] = candidate
        alignment["period_source"] = "database_fallback"
        alignment["period_confidence"] = "inferred"
        alignment["period_changed"] = True
        alignment.setdefault("issues", []).append("DATABASE_PERIOD_FALLBACK")
        return probe, candidate
    return snapshot, params


class Orchestrator:
    def __init__(
        self,
        repo: Repository,
        contracts: Sequence[CaseContract],
        agent_client: Any = None,
        sql_executor: Optional[SqlExecutor] = None,
        llm_evaluator: Any = None,
        *,
        secondary_agent_client: Any = None,
        run_mode: str = "sql_benchmark",
        concurrency: int = 3,
        enable_watermark: bool = True,
        timestamp_columns: Optional[List[str]] = None,
        reference_provider: Any = None,
    ):
        self.repo = repo
        self.contracts = list(contracts)
        self.contracts_by_id = {c.case_id: c for c in self.contracts}
        self.agent_client = agent_client
        self.secondary_agent_client = secondary_agent_client
        self.run_mode = run_mode or "sql_benchmark"
        self.sql_executor = sql_executor
        self.llm_evaluator = llm_evaluator
        self.concurrency = max(1, concurrency)
        self.enable_watermark = enable_watermark
        self.timestamp_columns = timestamp_columns
        self.reference_provider = reference_provider
        self._lock = threading.Lock()
        self.progress: Dict[str, Dict[str, Any]] = {}
        self.session_blocked = False
        self.session_blocked_a = False
        self.session_blocked_b = False

    def start_run(
        self,
        run_context: RunContext,
        case_ids: Optional[Sequence[str]] = None,
        *,
        include_non_numeric: bool = True,
    ) -> RunSummary:
        is_dual = self.run_mode == "dual_agent" or run_context.run_mode == "dual_agent"
        effective_mode = "dual_agent" if is_dual else (run_context.run_mode or self.run_mode)
        reference_source = run_context.reference_source or "sql"
        if is_dual and reference_source != "sql":
            raise ValueError("dual_agent 不支持混合数据基准来源")
        self.session_blocked = False
        self.session_blocked_a = False
        self.session_blocked_b = False
        selected = self._select_cases(case_ids, include_non_numeric)
        summary = RunSummary(
            run_id=run_context.run_id,
            status=RunStatus.RUNNING,
            started_at=_now(),
            anchor_time=run_context.anchor_time.isoformat(),
            timezone=run_context.timezone,
            agent_name=run_context.agent_name,
            secondary_agent_name=run_context.secondary_agent_name,
            run_mode=effective_mode,
            total_cases=len(selected),
            progress_done=0,
            progress_total=len(selected),
            consistency_threshold=run_context.consistency_threshold,
            reference_source=reference_source,
            reference_set_id=run_context.reference_set_id,
            reference_set_digest=run_context.reference_set_digest,
            reference_set_name=run_context.reference_set_name,
            judge_mode=run_context.judge_mode or ("v2" if reference_source != "sql" else "v1"),
        )
        self.repo.create_run(summary)
        legacy = reference_source == "sql"
        ctx_keys = {"reference_source", "reference_set_id", "reference_set_digest", "reference_set_name", "judge_mode"}
        contract_keys = {"reference_spec", "consistency_group", "followup_turns"}
        self.repo.write_json(run_context.run_id, "run_context.json", run_context.model_dump(
            mode="json", exclude=ctx_keys if legacy else None,
        ))
        self.repo.write_json(
            run_context.run_id,
            "contracts_snapshot.json",
            [c.model_dump(mode="json", exclude=contract_keys if legacy else None) for c in selected],
        )
        sequential_mode = (
            is_dual
            or reference_source != "sql"
            or bool(getattr(self.agent_client, "sequential", False))
        )
        with self._lock:
            self.progress[run_context.run_id] = {
                "done": 0,
                "total": len(selected),
                "status": "RUNNING",
                "current": None,
                "current_index": None,
                "current_question": None,
                "queue": [c.case_id for c in selected],
                "finished": [],
                "active_cases": {},
                "sequential": sequential_mode,
            }
        results: List[CaseResult] = []
        started_at = summary.started_at
        pending = [c.case_id for c in selected]
        try:
            if is_dual:
                for turn, contract in enumerate(selected, 1):
                    with self._lock:
                        prog = self.progress[run_context.run_id]
                        prog["current"] = contract.case_id
                        prog["current_index"] = turn
                        prog["current_question"] = contract.question
                    result = self._run_dual_one(run_context, contract, turn)
                    results.append(result)
                    pending.remove(contract.case_id)
                    with self._lock:
                        prog = self.progress[run_context.run_id]
                        prog["done"] = len(results)
                        prog["finished"] = [item.case_id for item in results]
            elif sequential_mode:
                for turn, contract in enumerate(selected, 1):
                    with self._lock:
                        prog = self.progress[run_context.run_id]
                        prog["current"] = contract.case_id
                        prog["current_index"] = turn
                        prog["current_question"] = contract.question
                    if self.session_blocked:
                        if contract.report_spec:
                            result = self._skip_report(run_context, contract, turn, "REPORT_REQUEST_FAILED",
                                                       "会话状态待确认，本题未发送。")
                        else:
                            result = score_case(contract, not_scored_reason="NOT_SENT_SESSION_BLOCKED")
                            result.turn_index = turn
                            if reference_source != "sql":
                                result.reference_source = reference_source
                                result.completion_status = "not_sent"
                                result.primary_failure = result.not_scored_reason
                                result.error_types = [result.not_scored_reason]
                                result.plain_explanation = "会话状态待确认，本题未发送。"
                            self.repo.save_case(run_context.run_id, result)
                    else:
                        result = self._run_one(run_context, contract, turn)
                        if result.completion_status not in {"completed", "not_sent"}:
                            self.session_blocked = True
                        if getattr(self.agent_client, "halted", False):
                            self.session_blocked = True
                    results.append(result)
                    pending.remove(contract.case_id)
                    with self._lock:
                        prog = self.progress[run_context.run_id]
                        prog["done"] = len(results)
                        prog["finished"] = [item.case_id for item in results]
            else:
                with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
                    futures = {pool.submit(self._run_one, run_context, contract): contract.case_id for contract in selected}
                    for future in as_completed(futures):
                        result = future.result()
                        results.append(result)
                        pending = [cid for cid in pending if cid != result.case_id]
                        with self._lock:
                            prog = self.progress[run_context.run_id]
                            prog["done"] += 1
                            prog["current"] = result.case_id
                            prog["finished"] = [item.case_id for item in results]
        except Exception:
            self.repo.mark_interrupted(run_context.run_id, pending)
            summary.status = RunStatus.INTERRUPTED
            summary.finished_at = _now()
            self.repo.update_run(summary)
            with self._lock:
                self.progress[run_context.run_id].update(status="INTERRUPTED", active_cases={})
            raise
        order = {c.case_id: i for i, c in enumerate(selected)}
        results.sort(key=lambda r: order.get(r.case_id, 999))
        if is_dual:
            final_status = RunStatus.INTERRUPTED if (self.session_blocked_a and self.session_blocked_b) else RunStatus.COMPLETED
        else:
            final_status = RunStatus.INTERRUPTED if self.session_blocked else RunStatus.COMPLETED
        summary = score_run(
            run_context.run_id,
            results,
            agent_name=run_context.agent_name,
            anchor_time=run_context.anchor_time.isoformat(),
            timezone_name=run_context.timezone,
            watermark_stable=True if is_dual else all("WATERMARK_CHANGED" not in r.error_types for r in results),
            status=final_status,
            consistency_threshold=run_context.consistency_threshold,
        )
        self._attach_reference_summary(summary, run_context, selected, results)
        summary.run_mode = effective_mode
        summary.secondary_agent_name = run_context.secondary_agent_name
        if is_dual:
            b_latencies = [r.agent_b_latency_ms for r in results if r.agent_b_latency_ms > 0]
            summary.timing_summary.update(
                {
                    "agent_b_completed_count": sum(r.agent_b_completion_status == "completed" for r in results),
                    "agent_b_completed_avg_ms": round(sum(b_latencies) / len(b_latencies), 2) if b_latencies else None,
                    "session_blocked_a": self.session_blocked_a,
                    "session_blocked_b": self.session_blocked_b,
                }
            )
        summary.started_at = started_at
        summary.finished_at = _now()
        summary.progress_done = len(results)
        summary.progress_total = len(selected)
        self.repo.update_run(summary)
        from evaluator.evaluation_metrics import run_evaluation_metrics
        from evaluator.verdict import headline_from_metrics
        self.repo.save_headline_metrics(
            run_context.run_id, headline_from_metrics(run_evaluation_metrics(self.repo, run_context.run_id, selected)))
        with self._lock:
            self.progress[run_context.run_id] = {
                "done": len(results),
                "total": len(selected),
                "status": summary.status.value,
                "current": None,
                "current_index": None,
                "current_question": None,
                "queue": [c.case_id for c in selected],
                "finished": [item.case_id for item in results],
                "sequential": sequential_mode,
            }
        return summary

    def get_progress(self, run_id: str) -> Dict[str, Any]:
        with self._lock:
            payload = dict(self.progress.get(run_id) or {})
            active = payload.pop("active_cases", {})
            now = time.perf_counter()
            payload["active_cases"] = [
                {"case_id": case_id, "phase": phase, "ask_started_at": started_at,
                 "ask_elapsed_ms": round((now - started) * 1000) if started is not None else None}
                for case_id, (phase, started_at, started) in active.items()
            ]
        queue = list(payload.get("queue") or [])
        finished = list(payload.get("finished") or [])
        current = payload.get("current")
        active_ids = {item["case_id"] for item in payload["active_cases"]}
        payload["pending"] = [case_id for case_id in queue
                              if case_id not in finished and case_id not in active_ids and case_id != current]
        if current and payload.get("current_question") is None:
            contract = self.contracts_by_id.get(current)
            payload["current_question"] = contract.question if contract else None
        return payload

    def _attach_reference_summary(
        self,
        summary: RunSummary,
        run_context: RunContext,
        selected: Sequence[CaseContract],
        results: Sequence[CaseResult],
    ) -> None:
        source = run_context.reference_source or "sql"
        summary.reference_source = source
        summary.reference_set_id = run_context.reference_set_id
        summary.reference_set_digest = run_context.reference_set_digest
        summary.reference_set_name = run_context.reference_set_name
        summary.judge_mode = run_context.judge_mode or ("v2" if source != "sql" else "v1")
        if source == "sql":
            return
        status_counts: Dict[str, int] = {}
        grade_dist: Dict[str, int] = {}
        for result in results:
            if result.reference_status:
                status_counts[result.reference_status] = status_counts.get(result.reference_status, 0) + 1
            if result.display_grade:
                grade_dist[result.display_grade] = grade_dist.get(result.display_grade, 0) + 1
        summary.reference_status_counts = status_counts
        summary.display_grade_distribution = grade_dist
        checked = [r for r in results if r.reference_status == ReferenceStatus.SOURCE_UNAVAILABLE.value]
        failed = [r for r in checked if r.status == CaseStatus.FAIL]
        review = [r for r in checked if r.status not in {CaseStatus.FAIL, CaseStatus.PASS}]
        passed = [r for r in checked if r.status == CaseStatus.PASS]
        summary.anti_fabrication = {
            "checked": len(checked),
            "passed": len(passed),
            "failed": len(failed),
            "review": len(review),
            "score": round(len(passed) / (len(passed) + len(failed)), 4) if (passed or failed) else None,
        }
        groups: Dict[str, List[CaseResult]] = {}
        by_id = {c.case_id: c for c in selected}
        for result in results:
            contract = by_id.get(result.case_id)
            group = (getattr(contract, "consistency_group", "") or "") if contract else ""
            if not group and contract and contract.reference_spec:
                group = contract.reference_spec.consistency_group
            if group:
                groups.setdefault(group, []).append(result)
        summary.consistency_groups = [
            {
                "group": group,
                "case_ids": [r.case_id for r in members],
                "display_grades": [r.display_grade for r in members],
                "statuses": [r.status.value for r in members],
                "consistent": (
                    (len(members) == 3 if group == "QS-07" else len(members) >= 2)
                    and all(r.display_grade in {"PASS_EXACT", "PASS_WITH_SUPPLEMENT"} for r in members)
                ),
            }
            for group, members in groups.items()
        ]

    def _select_cases(self, case_ids: Optional[Sequence[str]], include_non_numeric: bool) -> List[CaseContract]:
        if case_ids:
            missing = [cid for cid in case_ids if cid not in self.contracts_by_id]
            if missing:
                raise KeyError(f"unknown case_id: {missing}")
            return [self.contracts_by_id[cid] for cid in case_ids]
        if include_non_numeric:
            return [c for c in self.contracts if not is_adhoc_case(c.case_id)]
        return [c for c in self.contracts if c.numeric_evaluable and not is_adhoc_case(c.case_id)]

    def _evaluate_with_llm(
        self,
        run_context: RunContext,
        contract: CaseContract,
        extract_text: str,
        sql_snapshot: Optional[SqlSnapshot],
        alignment: Dict[str, Any],
        reconciliation: Optional[Dict[str, Any]] = None,
        answer_text: str = "",
    ):
        max_chars = int(getattr(self.llm_evaluator, "max_input_chars", DEFAULT_MAX_INPUT_CHARS) or DEFAULT_MAX_INPUT_CHARS)
        evidence = build_evaluation_evidence(
            contract,
            answer_text=extract_text,
            sql_snapshot=sql_snapshot,
            alignment=alignment,
            reconciliation=reconciliation,
            max_input_chars=max_chars,
        )
        model = str(getattr(self.llm_evaluator, "model", "") or "")
        prompt_version = str(getattr(self.llm_evaluator, "prompt_version", "v1") or "v1")
        reusable = self.repo.find_reusable_llm_evaluation(
            run_context.run_id,
            contract.case_id,
            input_hash=evidence.input_hash,
            model=model,
            prompt_version=prompt_version,
        )
        if reusable:
            return apply_reconciliation(contract, LlmEvaluationArtifact.model_validate(reusable), reconciliation, answer_text=answer_text), True
        if self.llm_evaluator is None:
            return apply_reconciliation(contract, unevaluable_artifact(
                "LLM_CALL_FAILED",
                "评估 LLM 未配置，本题无法自动评估",
                input_hash=evidence.input_hash,
            ), reconciliation, answer_text=answer_text), False
        try:
            artifact = self.llm_evaluator.evaluate(evidence, contract)
        except Exception as exc:  # 单题 LLM 失败不能中断整批
            return apply_reconciliation(contract, unevaluable_artifact(
                "LLM_CALL_FAILED",
                f"评估 LLM 调用异常：{type(exc).__name__}",
                input_hash=evidence.input_hash,
                error=type(exc).__name__,
            ), reconciliation, answer_text=answer_text), False
        return apply_reconciliation(contract, validate_numeric_differences(contract, artifact), reconciliation, answer_text=answer_text), False

    def _set_case_phase(self, run_context, contract, phase, started_at=None, started=None):
        with self._lock:
            progress = self.progress.get(run_context.run_id)
            if progress and progress["status"] == "RUNNING":
                progress["active_cases"][contract.case_id] = (phase, started_at, started)

    def _ask_agent(self, contract, run_context):
        def on_request_start(started_at, started):
            self._set_case_phase(run_context, contract, "asking", started_at, started)

        if self.agent_client is None:
            return AgentAnswer(case_id=contract.case_id, question=contract.question, error="agent client missing")
        try:
            if isinstance(self.agent_client, StreamAgentClient):
                return self.agent_client.ask(contract, run_context, on_request_start=on_request_start)
            on_request_start(_now(), time.perf_counter())
            return self.agent_client.ask(contract, run_context)
        finally:
            self._set_case_phase(run_context, contract, "evaluating")

    def _ask_dual_side(self, client: Any, contract: CaseContract, run_context: RunContext) -> AgentAnswer:
        if client is None:
            return AgentAnswer(
                case_id=contract.case_id,
                question=contract.question,
                error="agent client missing",
                completion_status="failed",
            )
        try:
            if isinstance(client, StreamAgentClient):
                return client.ask(contract, run_context)
            return client.ask(contract, run_context)
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            secret = getattr(client, "login_session", "")
            if isinstance(secret, str) and secret:
                err_msg = err_msg.replace(secret, "[REDACTED]")
            return AgentAnswer(
                case_id=contract.case_id,
                question=contract.question,
                error=err_msg[:500],
                completion_status="failed",
            )

    def _build_process_with_narrative(self, answer: Optional[AgentAnswer], question: str) -> Optional[Dict[str, Any]]:
        if answer is None:
            return None
        process_payload = build_process(answer)
        if process_payload:
            from evaluator.process_narrative import narrate, needs_narrative
            if needs_narrative(process_payload):
                narrative = narrate(self.llm_evaluator, process_payload, question)
                if narrative:
                    process_payload["narrative"] = narrative
        return process_payload

    def _run_dual_one(self, run_context: RunContext, contract: CaseContract, turn: int) -> CaseResult:
        self._set_case_phase(run_context, contract, "preparing")
        try:
            return self._evaluate_dual_case(run_context, contract, turn)
        finally:
            with self._lock:
                progress = self.progress.get(run_context.run_id)
                if progress:
                    progress.get("active_cases", {}).pop(contract.case_id, None)

    def _evaluate_dual_case(self, run_context: RunContext, contract: CaseContract, turn: int) -> CaseResult:
        logs: Dict[str, Any] = {"run_mode": "dual_agent", "exceptions": []}
        answer_a: Optional[AgentAnswer] = None
        answer_b: Optional[AgentAnswer] = None

        self._set_case_phase(run_context, contract, "asking", _now(), time.perf_counter())
        send_a = not self.session_blocked_a
        send_b = not self.session_blocked_b

        if send_a or send_b:
            with ThreadPoolExecutor(max_workers=2) as pool:
                fut_a = pool.submit(self._ask_dual_side, self.agent_client, contract, run_context) if send_a else None
                fut_b = (
                    pool.submit(self._ask_dual_side, self.secondary_agent_client, contract, run_context)
                    if send_b
                    else None
                )
                if fut_a is not None:
                    answer_a = fut_a.result()
                if fut_b is not None:
                    answer_b = fut_b.result()

        if send_a:
            if answer_a is not None and answer_a.completion_status not in {"completed", "not_sent"}:
                self.session_blocked_a = True
            if getattr(self.agent_client, "halted", False):
                self.session_blocked_a = True
        if send_b:
            if answer_b is not None and answer_b.completion_status not in {"completed", "not_sent"}:
                self.session_blocked_b = True
            if getattr(self.secondary_agent_client, "halted", False):
                self.session_blocked_b = True
        self.session_blocked = self.session_blocked_a or self.session_blocked_b

        if answer_a and answer_a.error:
            logs["agent_a_error"] = answer_a.error
        elif not send_a:
            logs["agent_a_error"] = "SESSION_BLOCKED: previous turn did not complete"
        if answer_b and answer_b.error:
            logs["agent_b_error"] = answer_b.error
        elif not send_b:
            logs["agent_b_error"] = "SESSION_BLOCKED: previous turn did not complete"

        self._set_case_phase(run_context, contract, "evaluating")
        agent_a_name = run_context.agent_name or "智能体 A"
        agent_b_name = run_context.secondary_agent_name or "智能体 B"
        dual_artifact = evaluate_dual_answers(
            self.llm_evaluator,
            contract,
            answer_a,
            answer_b,
            agent_a_name=agent_a_name,
            agent_b_name=agent_b_name,
        )
        winner = dual_artifact.evaluation.winner

        a_ok = bool(answer_a and not answer_a.error and answer_a.completion_status == "completed" and (answer_a.text or "").strip())
        b_ok = bool(answer_b and not answer_b.error and answer_b.completion_status == "completed" and (answer_b.text or "").strip())

        error_types: List[str] = []
        not_scored_reason: Optional[str] = None
        primary_failure: Optional[str] = None
        if winner in {DUAL_A_WIN, DUAL_B_WIN, DUAL_TIE_CONSISTENT}:
            status = CaseStatus.PASS
        elif winner == DUAL_BOTH_POOR:
            status = CaseStatus.FAIL
            primary_failure = DUAL_BOTH_POOR
            error_types.append(DUAL_BOTH_POOR)
        else:
            if not a_ok and not b_ok:
                status = CaseStatus.NOT_SCORED
                not_scored_reason = (
                    "NOT_SENT_SESSION_BLOCKED" if (answer_a is None and answer_b is None) else "BOTH_AGENTS_FAILED"
                )
                primary_failure = not_scored_reason
                error_types.append(not_scored_reason)
            else:
                status = CaseStatus.REVIEW
                primary_failure = dual_artifact.error or DUAL_UNEVALUABLE
                if dual_artifact.error:
                    error_types.append(dual_artifact.error)

        result = CaseResult(
            case_id=contract.case_id,
            question=contract.question,
            scene_big=contract.scene_big,
            result_type=contract.result_type,
            numeric_evaluable=contract.numeric_evaluable,
            status=status,
            not_scored_reason=not_scored_reason,
            primary_failure=primary_failure,
            error_types=error_types,
            metrics=CaseMetrics(
                accuracy=1.0 if winner == DUAL_TIE_CONSISTENT else None,
                auto_resolved=status not in {CaseStatus.REVIEW, CaseStatus.NOT_SCORED},
            ),
            agent_latency_ms=answer_a.latency_ms if answer_a else 0,
            retries=answer_a.retries if answer_a else 0,
            turn_index=turn,
            completion_status=answer_a.completion_status if answer_a else "not_sent",
            agent_timings=answer_a.timings if answer_a else {},
            agent_b_latency_ms=answer_b.latency_ms if answer_b else 0,
            agent_b_retries=answer_b.retries if answer_b else 0,
            agent_b_completion_status=answer_b.completion_status if answer_b else "not_sent",
            agent_b_timings=answer_b.timings if answer_b else {},
        )

        process_a = self._build_process_with_narrative(answer_a, contract.question)
        process_b = self._build_process_with_narrative(answer_b, contract.question)
        self.repo.save_case(
            run_context.run_id,
            result,
            agent_text=answer_a.text if answer_a else "",
            agent_raw=_agent_raw(answer_a),
            logs=logs,
            process_payload=process_a,
            agent_b_text=answer_b.text if answer_b else "",
            agent_b_raw=_agent_raw(answer_b),
            process_b_payload=process_b,
            dual_evaluation=dual_artifact,
        )
        return result

    def _stamp_reference_result(
        self, result: CaseResult, bundle: ReferenceBundle, source: str
    ) -> CaseResult:
        result.reference_source = source
        result.reference_status = bundle.status.value
        result.caliber_state = bundle.caliber_state.value
        result.reference_item_count = sum(
            1 for table in bundle.tables for row in table.rows
            for field in table.columns if field not in table.row_key and row.get(field) not in (None, "")
        )
        return result

    def _fetch_error_bundle(self, contract: CaseContract, source: str, error: str) -> ReferenceBundle:
        try:
            source_type = ReferenceSourceType(source)
        except ValueError:
            source_type = ReferenceSourceType.SNAPSHOT
        return ReferenceBundle(
            source_type=source_type,
            status=ReferenceStatus.FETCH_ERROR,
            case_id=contract.case_id,
            error=error[:500],
            captured_at=_now(),
            review_required=["REFERENCE_FETCH_FAILED"],
        )

    def _ask_reference_agent(self, contract: CaseContract, run_context: RunContext) -> tuple:
        followups = list(contract.followup_turns or [])
        if not followups and contract.reference_spec:
            followups = list(contract.reference_spec.followup_turns or [])
        questions = [contract.question, *followups]
        answers: List[AgentAnswer] = []
        for index, question in enumerate(questions):
            ask_contract = contract if index == 0 else contract.model_copy(update={"question": question})
            try:
                answer = self._ask_agent(ask_contract, run_context)
            except Exception as exc:
                answer = AgentAnswer(case_id=contract.case_id, question=question,
                                     error=type(exc).__name__, completion_status="failed")
            if answer.completion_status == "completed" and (answer.error or not (answer.text or "").strip()):
                answer.completion_status = "failed"
            answers.append(answer)
            if answer.error or answer.completion_status != "completed" or not (answer.text or "").strip():
                return answer, answers
        first = answers[0]
        if len(answers) == 1:
            return first, answers
        combined = "\n\n".join(
            f"[第{index + 1}轮] {(answer.text or '').strip()}" for index, answer in enumerate(answers)
        )
        return AgentAnswer(
            case_id=contract.case_id,
            question=contract.question,
            text=combined,
            latency_ms=sum(item.latency_ms for item in answers),
            retries=sum(item.retries for item in answers),
            model=first.model,
            http_url=first.http_url,
            http_status=answers[-1].http_status,
            request_body=first.request_body,
            response_body=first.response_body,
            completion_status="completed",
            timings=first.timings,
        ), answers

    def _evaluate_reference_case(
        self, run_context: RunContext, contract: CaseContract, turn: int, source: str
    ) -> CaseResult:
        logs: Dict[str, Any] = {
            "judge_mode": "v2", "reference_source": source, "turns": [], "exceptions": [],
        }
        bundle: Optional[ReferenceBundle] = None
        if self.reference_provider is None:
            bundle = self._fetch_error_bundle(contract, source, "参考基准 provider 未配置")
        else:
            try:
                bundle = self.reference_provider.resolve(contract, run_context)
            except Exception as exc:
                logs["exceptions"].append(type(exc).__name__)
                bundle = self._fetch_error_bundle(contract, source, type(exc).__name__)
        if bundle.case_id != contract.case_id or bundle.source_type.value != source:
            bundle = self._fetch_error_bundle(contract, source, "基准身份与题目不一致")
        if source == "snapshot" and bundle.mapping_version.startswith("csv_2026_12_"):
            if run_context.anchor_time.strftime("%Y-%m") != "2026-12":
                bundle.review_required.append("超出快照取证月份，需核对相对期间")
            if bundle.source_case_no == "QS-07" and getattr(self.agent_client, "sequential", False):
                bundle.review_required.append("共享会话无法验证三问上下文隔离")
        has_followups = contract.followup_turns or (contract.reference_spec and contract.reference_spec.followup_turns)
        unsupported = has_followups and not getattr(self.agent_client, "supports_followups", False)
        if bundle.status == ReferenceStatus.FETCH_ERROR or unsupported:
            fetch_failed = bundle.status == ReferenceStatus.FETCH_ERROR
            reason = "REFERENCE_FETCH_FAILED" if fetch_failed else "FOLLOWUP_UNSUPPORTED"
            result = CaseResult(
                case_id=contract.case_id,
                question=contract.question,
                scene_big=contract.scene_big,
                result_type=contract.result_type,
                numeric_evaluable=contract.numeric_evaluable,
                status=CaseStatus.NOT_SCORED,
                not_scored_reason=reason,
                primary_failure=reason,
                error_types=[reason],
                completion_status="not_sent",
                plain_explanation=("参考基准取数失败，本题自动不可评，不归咎智能体答错。" if fetch_failed
                                   else "当前智能体不支持同一会话连续追问，本题未发送。"),
            )
            result.turn_index = turn
            self._stamp_reference_result(result, bundle, source)
            result.alignment = {
                "judge_mode": "v2", "reference_source": source,
                "reference_status": bundle.status.value,
                "reference_error": bundle.error,
            }
            self.repo.save_case(
                run_context.run_id, result,
                logs=logs, reference_bundle=bundle,
            )
            return result

        agent_answer, turn_answers = self._ask_reference_agent(contract, run_context)
        logs["turns"] = [
            {
                "question": answer.question,
                "text": answer.text,
                "status": answer.completion_status,
                "latency_ms": answer.latency_ms,
                "error": answer.error,
            }
            for answer in turn_answers
        ]
        if agent_answer.error or agent_answer.completion_status != "completed" or not (agent_answer.text or "").strip():
            logs["agent_error"] = agent_answer.error
            result = CaseResult(
                case_id=contract.case_id,
                question=contract.question,
                scene_big=contract.scene_big,
                result_type=contract.result_type,
                numeric_evaluable=contract.numeric_evaluable,
                status=CaseStatus.NOT_SCORED,
                not_scored_reason="AGENT_FAIL",
                primary_failure="AGENT_FAIL",
                error_types=["AGENT_FAIL"],
                plain_explanation="智能体回答未完成，本题自动不可评，不归咎错答。",
            )
            result.turn_index = turn
            self._stamp_reference_result(result, bundle, source)
            result.alignment = {
                "judge_mode": "v2", "reference_source": source,
                "reference_status": bundle.status.value,
            }
            return self._save_result(
                run_context, result, agent_answer, None, logs, result.alignment, turn,
                reference_bundle=bundle,
            )

        text = agent_answer.text or ""
        alignment_summary = build_alignment_summary(bundle, contract, text)
        min_confidence = float(getattr(self.llm_evaluator, "min_confidence", DEFAULT_MIN_CONFIDENCE) or DEFAULT_MIN_CONFIDENCE)
        judge = HybridJudge(self.llm_evaluator, min_confidence=max(0.0, min_confidence))
        input_hash = judge.input_hash(bundle, contract, alignment_summary, text)
        model = str(getattr(self.llm_evaluator, "model", "") or "")
        reusable = self.repo.find_reusable_llm_evaluation(
            run_context.run_id,
            contract.case_id,
            input_hash=input_hash,
            model=model,
            prompt_version=HYBRID_PROMPT_VERSION,
        )
        if reusable:
            artifact = HybridEvaluationArtifact.model_validate(reusable)
        else:
            artifact = judge.evaluate(bundle, contract, alignment_summary, text)
        result = result_from_hybrid_evaluation(contract, artifact, bundle)
        result.turn_index = turn
        result.alignment = {
            "judge_mode": "v2",
            "reference_source": source,
            "reference_status": bundle.status.value,
            "caliber_state": bundle.caliber_state.value,
            "alignment_counts": {
                "matched": alignment_summary.matched_count,
                "deviated": alignment_summary.deviated_count,
                "missing": alignment_summary.missing_count,
                "extra_rows": alignment_summary.extra_row_count,
                "extra_columns": alignment_summary.extra_column_count,
                "ambiguous": alignment_summary.ambiguous_count,
                "coverage_rate": alignment_summary.coverage_rate,
                "value_accuracy_rate": alignment_summary.value_accuracy_rate,
            },
            "signals": alignment_summary.signals.model_dump(mode="json"),
        }
        logs["llm"] = {
            "reused": bool(reusable),
            "input_hash": input_hash,
            "prompt_version": HYBRID_PROMPT_VERSION,
            "error": artifact.error,
            "validation_notes": artifact.validation_notes[:10],
        }
        return self._save_result(
            run_context, result, agent_answer, None, logs, result.alignment, turn,
            reference_bundle=bundle,
            alignment_summary=alignment_summary,
            hybrid_evaluation=artifact,
        )

    def _run_one(self, run_context: RunContext, contract: CaseContract, turn: int = 0) -> CaseResult:
        self._set_case_phase(run_context, contract, "preparing")
        try:
            return self._evaluate_case(run_context, contract, turn)
        finally:
            with self._lock:
                progress = self.progress.get(run_context.run_id)
                if progress:
                    progress.get("active_cases", {}).pop(contract.case_id, None)

    def _evaluate_case(self, run_context: RunContext, contract: CaseContract, turn: int) -> CaseResult:
        if contract.report_spec:
            return self._run_report(run_context, contract, turn)
        provider_name = ""
        if run_context.reference_source in {"snapshot", "cli"}:
            provider_name = run_context.reference_source
        elif contract.reference_spec and contract.reference_spec.provider in {"snapshot", "cli"}:
            raise ValueError("禁止在 SQL 批次中使用数据接口题目")
        if provider_name:
            return self._evaluate_reference_case(run_context, contract, turn, provider_name)
        logs: Dict[str, Any] = {"retries": 0, "exceptions": []}
        if not contract.numeric_evaluable:
            result = score_case(contract, not_scored_reason="NON_NUMERIC")
            result.turn_index = turn
            self.repo.save_case(run_context.run_id, result, logs=logs)
            return result
        if not contract.realtime_ready:
            result = score_case(contract, not_scored_reason="SQL_NOT_REALTIME_READY")
            result.turn_index = turn
            self.repo.save_case(run_context.run_id, result, logs=logs)
            return result

        sql_snapshot: Optional[SqlSnapshot] = None
        agent_answer: Optional[AgentAnswer] = None
        alignment: Dict[str, Any] = {}
        watermark_flag = False
        extract_text = ""
        try:
            params = template_params(
                contract.sql_template,
                params_for_resolver(run_context, contract.parameter_resolver),
            )
            tables = tables_in_sql(contract.sql_template or "")
            before = after = None
            if self.enable_watermark and self.sql_executor:
                before = capture_watermark(self.sql_executor, tables, self.timestamp_columns)

            agent_answer = self._ask_agent(contract, run_context)
            agent_failed = bool(agent_answer.error or agent_answer.completion_status != "completed")
            extract_text = agent_answer.text or ""
            if agent_failed:
                logs["agent_error"] = agent_answer.error
            else:
                # 期间对齐用保守的主回答块；数值比对要用完整答案，否则先出现的
                # 过程表会把后面的结果表整段裁掉（见答案比对优化方案 R1）。
                alignment, answer_block = align_answer(
                    contract, run_context, agent_answer.text,
                    (agent_answer.response_body or {}).get("time_hints"),
                )
                extract_text = answer_block
                if alignment.get("sql_params"):
                    params = alignment["sql_params"]
                else:
                    alignment["executed_params"] = params
            if self.sql_executor is not None and self.sql_executor.connect is not None:
                self._set_case_phase(run_context, contract, "sql")
                sql_snapshot = self.sql_executor.query(contract.sql_template, params)
                alignment["sql_attempts"] = [{"params": params, "status": "error" if sql_snapshot.error else "empty" if _empty_sql(contract, sql_snapshot) else "ok", "row_count": sql_snapshot.row_count}]
                sql_snapshot, params = _fallback_sql(
                    self.sql_executor, contract, run_context, params, sql_snapshot, alignment
                )
            else:
                sql_snapshot = SqlSnapshot(sql_template=contract.sql_template, params=params,
                                           error="database connection is not configured")

            if self.enable_watermark and self.sql_executor:
                after = capture_watermark(self.sql_executor, tables, self.timestamp_columns)
                watermark_flag = watermark_changed(before, after)
                if sql_snapshot:
                    sql_snapshot.watermark_before = before
                    sql_snapshot.watermark_after = after
                    sql_snapshot.watermark_changed = watermark_flag
        except Exception as exc:
            logs["exceptions"].append(type(exc).__name__)
            result = score_case(contract, not_scored_reason="SQL_FAIL")
            return self._save_result(run_context, result, agent_answer, sql_snapshot, logs, alignment, turn)
        self._set_case_phase(run_context, contract, "evaluating")
        if agent_answer and (agent_answer.error or agent_answer.completion_status != "completed"):
            result = score_case(contract, not_scored_reason="AGENT_FAIL")
            return self._save_result(run_context, result, agent_answer, sql_snapshot, logs, alignment, turn)
        if sql_snapshot and sql_snapshot.error:
            result = score_case(contract, not_scored_reason="SQL_FAIL")
            logs["sql_error"] = sql_snapshot.error
            return self._save_result(run_context, result, agent_answer, sql_snapshot, logs, alignment, turn)
        if watermark_flag:
            result = score_case(contract, not_scored_reason="WATERMARK_CHANGED")
            return self._save_result(run_context, result, agent_answer, sql_snapshot, logs, alignment, turn)

        if alignment.get("period_source") == "database_fallback":
            alignment["sql_period"] = (alignment.get("sql_params") or {}).get("period")
            alignment["alignment_status"] = "ALIGNED_WITH_FALLBACK"
            alignment["fallback_reason"] = alignment.get("fallback_reason") or "requested_period_no_data"
            alignment["effective_period"] = alignment.get("effective_period") or alignment.get("sql_period")

        # 程序先按契约容差逐行比对，数值对错由它决定；LLM 只补充语义层判断。
        report = reconcile(contract, agent_answer.text if agent_answer else "", sql_snapshot.rows if sql_snapshot else [], params)
        alignment["reconciliation"] = {
            key: report.get(key)
            for key in ("available", "reason", "schema_version", "sql_rows", "answer_rows", "matched_rows",
                        "checked_values", "hit_values", "row_hit_rate", "value_hit_rate",
                        "counts", "coverage", "value_recall", "absent_rate")
        }
        alignment["reconciliation"]["missing_rows"] = [item.get("key") for item in report.get("missing_rows") or []][:12]
        alignment["reconciliation"]["extra_rows"] = [item.get("key") for item in report.get("extra_rows") or []][:12]
        alignment["reconciliation"]["items"] = (report.get("items") or [])[:60]

        # 结论来源：程序比对 + LLM 结构化评估；失败保存 UNEVALUABLE。
        artifact, reused = self._evaluate_with_llm(
            run_context, contract, extract_text, sql_snapshot, alignment, report,
            answer_text=agent_answer.text if agent_answer else "",
        )
        if not reused:
            self.repo.save_llm_evaluation(run_context.run_id, contract.case_id, artifact)
        result = result_from_llm_evaluation(contract, artifact)
        return self._save_result(run_context, result, agent_answer, sql_snapshot, logs, alignment, turn)

    def _skip_report(self, run_context, contract, turn, issue, reason):
        spec = contract.report_spec
        keys = list(spec.checks)
        if spec.delivery != "inline":
            keys.append("delivery")
        if spec.source_case_id:
            keys.append("reuse")
        evaluation = {
            "overall_verdict": "UNEVALUABLE", "summary": reason, "primary_issue_code": issue,
            "issue_codes": [issue], "expected_period": report_dates(run_context, spec.period), "artifacts": [],
            "dimensions": {key: check("UNKNOWN", reason) for key in keys},
        }
        if spec.scope:
            evaluation["expected_scope"] = spec.scope
        return self._save_report(run_context, contract, turn, None, evaluation)

    def _run_report(self, run_context, contract, turn):
        spec = contract.report_spec
        source = ""
        if spec.source_case_id:
            prior = self.repo.load_case_detail(run_context.run_id, spec.source_case_id) or {}
            prior_evaluation = prior.get("report_evaluation") or {}
            prior_answer = prior.get("agent_answer") or {}
            source = prior_answer.get("text") or ""
            if prior_evaluation.get("body_file"):
                raw = (prior_answer.get("raw") or {}).get("response") or {}
                source = next((item.get("content") for item in raw.get("report_artifacts", [])
                               if item.get("name") == prior_evaluation["body_file"] and item.get("content")), "")
            if (not source or (prior.get("result") or {}).get("completion_status") != "completed"
                    or ((prior_evaluation.get("dimensions") or {}).get("body") or {}).get("status") != "MATCH"):
                return self._skip_report(run_context, contract, turn, "REPORT_SOURCE_UNAVAILABLE",
                                         "前置专项尚无经核验的正文，本题未发送。")
        answer = self._ask_agent(contract, run_context)
        evaluation, clarification = evaluate_report(self.llm_evaluator, contract, run_context, answer, source)
        if clarification and ((evaluation.get("dimensions") or {}).get("body") or {}).get("status") != "MATCH":
            reply = clarification_reply(clarification, spec, run_context, answer.text)
            if reply:
                first_answer = answer
                followup = contract.model_copy(update={"question": reply})
                answer = self._ask_agent(followup, run_context)
                retain_earlier_performance(first_answer.response_body, answer.response_body)
                evaluation, _ = evaluate_report(
                    self.llm_evaluator, contract, run_context, answer, source,
                    first_answer=first_answer, resolve_clarification=False,
                )
                evaluation["clarification"] = {"asked": first_answer.text, "reply": reply}
        return self._save_report(run_context, contract, turn, answer, evaluation)

    def _save_report(self, run_context, contract, turn, answer, evaluation):
        verdict = EvaluationVerdict(evaluation["overall_verdict"])
        result = CaseResult(case_id=contract.case_id, question=contract.question, scene_big=contract.scene_big,
                            result_type=contract.result_type, numeric_evaluable=False, status=VERDICT_TO_STATUS[verdict],
                            primary_failure=evaluation["primary_issue_code"], error_types=evaluation["issue_codes"])
        logs = {"agent_error": answer.error} if answer and answer.error else {}
        return self._save_result(run_context, result, answer, None, logs, {}, turn, report_evaluation=evaluation)

    def _save_result(
        self, run_context, result, agent_answer, sql_snapshot, logs, alignment, turn,
        report_evaluation=None, reference_bundle=None, alignment_summary=None,
        hybrid_evaluation=None,
    ):
        result.agent_latency_ms = agent_answer.latency_ms if agent_answer else 0
        result.sql_latency_ms = sql_snapshot.latency_ms if sql_snapshot else 0
        result.retries = agent_answer.retries if agent_answer else 0
        result.turn_index = turn
        result.completion_status = agent_answer.completion_status if agent_answer else "not_sent"
        result.agent_timings = agent_answer.timings if agent_answer else {}
        result.alignment = alignment
        process_payload = build_process(agent_answer) if agent_answer else None
        if process_payload and (run_context.reference_source or "sql") == "sql":
            from evaluator.process_narrative import narrate, needs_narrative
            if needs_narrative(process_payload):
                narrative = narrate(self.llm_evaluator, process_payload, result.question)
                if narrative:
                    process_payload["narrative"] = narrative
        self.repo.save_case(
            run_context.run_id,
            result,
            agent_text=agent_answer.text if agent_answer else "",
            agent_raw=_agent_raw(agent_answer),
            sql_payload=sql_snapshot.model_dump(mode="json") if sql_snapshot else None,
            logs=logs,
            process_payload=process_payload,
            report_evaluation=report_evaluation,
            reference_bundle=reference_bundle,
            alignment_summary=alignment_summary,
            hybrid_evaluation=hybrid_evaluation,
        )
        return result
