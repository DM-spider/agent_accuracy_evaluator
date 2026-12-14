# -*- coding: utf-8 -*-
"""双智能体 Orchestrator 并发编排、双边落盘与指标聚合测试。"""
from __future__ import annotations

import json
import threading
import time
from typing import Any, Dict, List, Optional

from evaluator.dual_evaluation import (
    DUAL_A_WIN,
    DUAL_B_WIN,
    DUAL_BOTH_POOR,
    DUAL_DIMENSIONS,
    DUAL_TIE_CONSISTENT,
    DUAL_UNEVALUABLE,
)
from evaluator.evaluation_metrics import run_evaluation_metrics
from evaluator.models import AgentAnswer, CaseContract, RunStatus
from evaluator.orchestrator import Orchestrator
from evaluator.repository import Repository
from evaluator.run_context import build_run_context


def _make_contract(
    case_id: str,
    question: str = "测试问题",
    *,
    numeric_evaluable: bool = False,
    realtime_ready: bool = False,
    scene_big: str = "产销差专题",
) -> CaseContract:
    return CaseContract(
        case_id=case_id,
        question=question,
        result_type="analysis",
        numeric_evaluable=numeric_evaluable,
        realtime_ready=realtime_ready,
        sql_template="",
        scene_big=scene_big,
    )


def _dual_ctx(run_id: str = "dual_run_001", agent_a: str = "智能体甲", agent_b: str = "智能体乙"):
    ctx = build_run_context("2026-08-17", agent_name=agent_a)
    return ctx.model_copy(
        update={
            "run_id": run_id,
            "run_mode": "dual_agent",
            "secondary_agent_name": agent_b,
        }
    )


def _dims_dict(status: str = "MATCH", winner: str = "TIE"):
    return {key: {"status": status, "winner": winner, "reason": f"{key}-{status}"} for key in DUAL_DIMENSIONS}


class FakeDualJudge:
    provider = "fake-dual"
    model = "fake-judge-v1"
    enabled = True
    configured = True
    max_input_chars = 500_000
    min_confidence = 0.0

    def __init__(self, outcomes: Optional[Dict[str, Dict[str, Any]]] = None):
        self.outcomes = outcomes or {}
        self.calls: List[str] = []

    def complete_json(self, messages, *, max_tokens=None):
        user_content = messages[-1]["content"]
        matched_id = ""
        for cid in self.outcomes:
            if f'"case_id": "{cid}"' in user_content:
                matched_id = cid
                break
        self.calls.append(matched_id)
        spec = self.outcomes.get(matched_id) or {}
        winner = spec.get("winner", DUAL_TIE_CONSISTENT)
        consistency = spec.get("consistency", "CONSISTENT" if winner == DUAL_TIE_CONSISTENT else "INCONSISTENT")
        dims = spec.get("dimensions") or _dims_dict(
            status="MATCH" if consistency == "CONSISTENT" else "MISMATCH",
            winner="A" if winner == DUAL_A_WIN else "B" if winner == DUAL_B_WIN else "TIE" if winner == DUAL_TIE_CONSISTENT else "NEITHER",
        )
        return {
            "winner": winner,
            "consistency": consistency,
            "confidence": spec.get("confidence", 0.92),
            "summary": spec.get("summary", f"结论：{winner}"),
            "agent_a_summary": "A 摘要",
            "agent_b_summary": "B 摘要",
            "dimensions": dims,
            "differences": spec.get("differences", []),
            "needs_human_review": False,
        }


class BarrierDualClient:
    """用 threading.Barrier 验证同一题下 A/B 确实并发发问，且题目间严格串行。"""

    def __init__(
        self,
        side: str,
        barrier: threading.Barrier,
        answers: Dict[str, str],
        events: List[tuple],
        lock: threading.Lock,
        latency_ms: int = 100,
    ):
        self.side = side
        self.barrier = barrier
        self.answers = answers
        self.events = events
        self.lock = lock
        self.latency_ms = latency_ms
        self.asked: List[str] = []

    def ask(self, case: CaseContract, run_context) -> AgentAnswer:
        with self.lock:
            self.events.append(("start", case.case_id, self.side, time.monotonic()))
        # 若不是并发执行，这里会 TimeoutError
        self.barrier.wait(timeout=3.0)
        self.asked.append(case.case_id)
        with self.lock:
            self.events.append(("end", case.case_id, self.side, time.monotonic()))
        return AgentAnswer(
            case_id=case.case_id,
            question=case.question,
            text=self.answers[case.case_id],
            latency_ms=self.latency_ms,
            completion_status="completed",
            http_url=f"http://agent-{self.side}/ask",
            http_status=200,
            request_body={"question": case.question, "side": self.side},
            response_body={
                "answer": self.answers[case.case_id],
                "process": [
                    {
                        "kind": "function_call",
                        "t_ms": 100,
                        "payload": {
                            "type": "function_call",
                            "name": "exec",
                            "call_id": f"call-{self.side}",
                            "arguments": json.dumps({"command": "leakage-agent-cli invoke query_metric"}, ensure_ascii=False),
                        },
                    },
                    {
                        "kind": "function_call_output",
                        "t_ms": 260,
                        "payload": {
                            "type": "function_call_output",
                            "call_id": f"call-{self.side}",
                            "output": json.dumps(
                                {"content": [{"type": "text", "text": "totalRows: 3"}], "details": {"status": "completed", "exitCode": 0}},
                                ensure_ascii=False,
                            ),
                        },
                    },
                ],
            },
            timings={"completed_ms": float(self.latency_ms), "first_answer_ms": 40.0},
        )


def test_dual_orchestrator_runs_concurrently_and_persists_both_sides(tmp_path):
    repo = Repository(db_path=tmp_path / "e.db", runs_dir=tmp_path / "runs")
    # 包含非数值黄金题（numeric_evaluable=False, realtime_ready=False, 无 SQL）和临时题 TMP-001
    contracts = [
        _make_contract("CX-001", "本月产销差率分析？", numeric_evaluable=False, realtime_ready=False),
        _make_contract("TMP-001", "临时追问：宝安区漏损情况如何？", numeric_evaluable=False, realtime_ready=False, scene_big="临时题"),
    ]
    barrier = threading.Barrier(2)
    events: List[tuple] = []
    lock = threading.Lock()
    client_a = BarrierDualClient(
        "a", barrier, {"CX-001": "A 回答产销差 5.5%", "TMP-001": "A 回答宝安区漏损正常"}, events, lock, latency_ms=150
    )
    client_b = BarrierDualClient(
        "b", barrier, {"CX-001": "B 回答产销差 5.5%", "TMP-001": "B 回答宝安区漏损偏高"}, events, lock, latency_ms=250
    )
    judge = FakeDualJudge(
        {
            "CX-001": {"winner": DUAL_TIE_CONSISTENT, "consistency": "CONSISTENT"},
            "TMP-001": {"winner": DUAL_A_WIN, "consistency": "INCONSISTENT"},
        }
    )
    orch = Orchestrator(
        repo,
        contracts,
        agent_client=client_a,
        secondary_agent_client=client_b,
        sql_executor=None,  # 无需数据库连接
        llm_evaluator=judge,
        run_mode="dual_agent",
        enable_watermark=True,
    )
    ctx = _dual_ctx("dual_concurrent_1")
    summary = orch.start_run(ctx, ["CX-001", "TMP-001"], include_non_numeric=False)

    assert summary.status is RunStatus.COMPLETED
    assert summary.run_mode == "dual_agent"
    assert summary.secondary_agent_name == "智能体乙"
    assert summary.total_cases == 2
    assert client_a.asked == ["CX-001", "TMP-001"]
    assert client_b.asked == ["CX-001", "TMP-001"]

    # 验证题目间串行：CX-001 双边 end 都在 TMP-001 双边 start 之前
    cx_ends = [t for kind, cid, _, t in events if kind == "end" and cid == "CX-001"]
    tmp_starts = [t for kind, cid, _, t in events if kind == "start" and cid == "TMP-001"]
    assert max(cx_ends) <= min(tmp_starts)

    # 验证全部双边文件落盘
    for cid in ("CX-001", "TMP-001"):
        case_dir = repo.run_dir(ctx.run_id) / "cases" / cid
        for fname in (
            "agent_answer.json",
            "agent_b_answer.json",
            "process.json",
            "process_b.json",
            "trace.jsonl",
            "trace_b.jsonl",
            "dual_evaluation.json",
            "result.json",
        ):
            assert (case_dir / fname).exists(), f"{cid}/{fname} 缺失"

    # 验证 Repository 读取
    runs = repo.list_runs()
    assert runs[0]["run_mode"] == "dual_agent"
    assert runs[0]["secondary_agent_name"] == "智能体乙"

    listed = {c["case_id"]: c for c in repo.list_cases(ctx.run_id)}
    assert listed["CX-001"]["agent_b_latency_ms"] == 250
    assert listed["CX-001"]["agent_b_completion_status"] == "completed"
    assert listed["CX-001"]["agent_b_timings"]["completed_ms"] == 250.0

    detail = repo.load_case_detail(ctx.run_id, "CX-001")
    assert detail["agent_answer"]["text"] == "A 回答产销差 5.5%"
    assert detail["agent_b_answer"]["text"] == "B 回答产销差 5.5%"
    assert detail["process"]["tool_covered_ms"] == 160.0
    assert detail["process_b"]["tool_covered_ms"] == 160.0
    assert detail["dual_evaluation"]["evaluation"]["winner"] == DUAL_TIE_CONSISTENT

    # 验证旧 process_b.json 缺少 tool_covered_ms 时 load_case_detail 自动补全
    proc_b_path = repo.run_dir(ctx.run_id) / "cases" / "CX-001" / "process_b.json"
    raw_proc_b = json.loads(proc_b_path.read_text(encoding="utf-8"))
    raw_proc_b.pop("tool_covered_ms", None)
    proc_b_path.write_text(json.dumps(raw_proc_b, ensure_ascii=False), encoding="utf-8")
    reloaded = repo.load_case_detail(ctx.run_id, "CX-001")
    assert reloaded["process_b"]["tool_covered_ms"] == 160.0


def test_single_side_block_or_exception_does_not_interrupt_other_side(tmp_path):
    class GoodClient:
        def __init__(self, prefix: str):
            self.prefix = prefix
            self.asked: List[str] = []

        def ask(self, case: CaseContract, run_context) -> AgentAnswer:
            self.asked.append(case.case_id)
            return AgentAnswer(
                case_id=case.case_id,
                question=case.question,
                text=f"{self.prefix}-{case.case_id}",
                latency_ms=100,
                completion_status="completed",
            )

    class CrashingClient:
        def __init__(self):
            self.asked: List[str] = []

        def ask(self, case: CaseContract, run_context) -> AgentAnswer:
            self.asked.append(case.case_id)
            raise RuntimeError("socket reset on B")

    repo = Repository(db_path=tmp_path / "e.db", runs_dir=tmp_path / "runs")
    contracts = [_make_contract("Q1"), _make_contract("Q2")]
    client_a = GoodClient("A")
    client_b = CrashingClient()
    judge = FakeDualJudge()

    orch = Orchestrator(
        repo,
        contracts,
        agent_client=client_a,
        secondary_agent_client=client_b,
        llm_evaluator=judge,
        run_mode="dual_agent",
    )
    ctx = _dual_ctx("dual_one_side_block")
    summary = orch.start_run(ctx, ["Q1", "Q2"])

    # 仅 B 阻断时：A 仍完成全部题目；B 第 2 题不再发送（not_sent）；批次为 COMPLETED
    assert client_a.asked == ["Q1", "Q2"]
    assert client_b.asked == ["Q1"]
    assert orch.session_blocked_a is False
    assert orch.session_blocked_b is True
    assert orch.session_blocked is True
    assert summary.status is RunStatus.COMPLETED
    assert summary.timing_summary["session_blocked_a"] is False
    assert summary.timing_summary["session_blocked_b"] is True

    by = {c["case_id"]: c for c in repo.list_cases(ctx.run_id)}
    assert by["Q1"]["completion_status"] == "completed"
    assert by["Q1"]["agent_b_completion_status"] == "failed"
    assert by["Q2"]["completion_status"] == "completed"
    assert by["Q2"]["agent_b_completion_status"] == "not_sent"
    # 两题均为 A 胜，且不需要调用 LLM
    assert judge.calls == []
    for cid in ("Q1", "Q2"):
        detail = repo.load_case_detail(ctx.run_id, cid)
        assert detail["dual_evaluation"]["evaluation"]["winner"] == DUAL_A_WIN


def test_both_sides_blocked_marks_run_interrupted(tmp_path):
    class HaltingClient:
        def __init__(self):
            self.asked: List[str] = []
            self.halted = False

        def ask(self, case: CaseContract, run_context) -> AgentAnswer:
            self.asked.append(case.case_id)
            self.halted = True
            return AgentAnswer(
                case_id=case.case_id,
                question=case.question,
                text="",
                error="stream_timeout",
                completion_status="unknown",
            )

    repo = Repository(db_path=tmp_path / "e.db", runs_dir=tmp_path / "runs")
    contracts = [_make_contract("Q1"), _make_contract("Q2")]
    ca, cb = HaltingClient(), HaltingClient()
    orch = Orchestrator(
        repo,
        contracts,
        agent_client=ca,
        secondary_agent_client=cb,
        llm_evaluator=FakeDualJudge(),
        run_mode="dual_agent",
    )
    ctx = _dual_ctx("dual_both_blocked")
    summary = orch.start_run(ctx, ["Q1", "Q2"])

    assert summary.status is RunStatus.INTERRUPTED
    assert orch.session_blocked_a is True
    assert orch.session_blocked_b is True
    assert ca.asked == ["Q1"]
    assert cb.asked == ["Q1"]
    by = {c["case_id"]: c for c in repo.list_cases(ctx.run_id)}
    assert by["Q1"]["status"] == "NOT_SCORED"
    assert by["Q2"]["status"] == "NOT_SCORED"
    assert by["Q2"]["completion_status"] == "not_sent"
    assert by["Q2"]["agent_b_completion_status"] == "not_sent"


def test_dual_evaluation_metrics_and_manual_override_recalculation(tmp_path):
    class SimpleClient:
        def __init__(self, answers: Dict[str, Optional[str]], latency_ms: int):
            self.answers = answers
            self.latency_ms = latency_ms

        def ask(self, case: CaseContract, run_context) -> AgentAnswer:
            text = self.answers.get(case.case_id)
            if text is None:
                return AgentAnswer(
                    case_id=case.case_id,
                    question=case.question,
                    text="",
                    error="empty",
                    completion_status="completed",
                )
            return AgentAnswer(
                case_id=case.case_id,
                question=case.question,
                text=text,
                latency_ms=self.latency_ms,
                completion_status="completed",
            )

    repo = Repository(db_path=tmp_path / "e.db", runs_dir=tmp_path / "runs")
    contracts = [
        _make_contract("CX-01"),
        _make_contract("CX-02"),
        _make_contract("LS-01"),
        _make_contract("DMA-01"),
        _make_contract("BJ-01"),
    ]
    client_a = SimpleClient(
        {"CX-01": "A1", "CX-02": "A2", "LS-01": "A3", "DMA-01": "A4", "BJ-01": None},
        latency_ms=200,
    )
    client_b = SimpleClient(
        {"CX-01": "B1", "CX-02": "B2", "LS-01": "B3", "DMA-01": "B4", "BJ-01": None},
        latency_ms=400,
    )
    judge = FakeDualJudge(
        {
            "CX-01": {
                "winner": DUAL_A_WIN,
                "consistency": "PARTIALLY_CONSISTENT",
                "dimensions": {
                    "period": {"status": "MATCH", "winner": "TIE", "reason": ""},
                    "scope": {"status": "MATCH", "winner": "TIE", "reason": ""},
                    "caliber_unit": {"status": "PARTIAL", "winner": "A", "reason": ""},
                    "numeric_consistency": {"status": "MISMATCH", "winner": "A", "reason": ""},
                    "completeness": {"status": "MISMATCH", "winner": "A", "reason": ""},
                    "clarity_actionability": {"status": "MATCH", "winner": "A", "reason": ""},
                },
            },
            "CX-02": {
                "winner": DUAL_B_WIN,
                "consistency": "INCONSISTENT",
                "dimensions": _dims_dict("MISMATCH", "B"),
            },
            "LS-01": {
                "winner": DUAL_TIE_CONSISTENT,
                "consistency": "CONSISTENT",
                "dimensions": _dims_dict("MATCH", "TIE"),
            },
            "DMA-01": {
                "winner": DUAL_BOTH_POOR,
                "consistency": "INCONSISTENT",
                "dimensions": _dims_dict("MISMATCH", "NEITHER"),
            },
        }
    )
    orch = Orchestrator(
        repo,
        contracts,
        agent_client=client_a,
        secondary_agent_client=client_b,
        llm_evaluator=judge,
        run_mode="dual_agent",
    )
    ctx = _dual_ctx("dual_metrics_1", agent_a="水务甲", agent_b="水务乙")
    orch.start_run(ctx, [c.case_id for c in contracts])

    metrics = run_evaluation_metrics(repo, ctx.run_id, contracts)
    assert metrics["run_mode"] == "dual_agent"
    assert metrics["total_questions"] == 5
    assert metrics["planned_questions"] == 5
    assert metrics["final"]["generated_questions"] == 4
    assert metrics["final"]["pass_rate"] == 0.8
    assert metrics["final"]["statuses"] == {
        DUAL_A_WIN: 1,
        DUAL_B_WIN: 1,
        DUAL_TIE_CONSISTENT: 1,
        DUAL_BOTH_POOR: 1,
        DUAL_UNEVALUABLE: 1,
    }

    dual = metrics["dual"]
    assert dual["agent_a_name"] == "水务甲"
    assert dual["agent_b_name"] == "水务乙"
    assert dual["a_completed"] == 4
    assert dual["b_completed"] == 4
    assert dual["both_completed"] == 4
    assert dual["both_completed_rate"] == 0.8
    assert dual["evaluable_questions"] == 4
    assert dual["a_win_rate"] == 0.25
    assert dual["b_win_rate"] == 0.25
    assert dual["tie_rate"] == 0.25
    assert dual["both_poor_rate"] == 0.25
    assert dual["consistency_counts"] == {
        "CONSISTENT": 1,
        "PARTIALLY_CONSISTENT": 1,
        "INCONSISTENT": 2,
        "UNKNOWN": 1,
    }
    assert dual["consistency_rate"] == 0.25
    assert dual["avg_latency_a_ms"] == 200.0
    assert dual["avg_latency_b_ms"] == 400.0

    assert metrics["assessability"] == {
        "evaluable_questions": 4,
        "rate": 0.8,
        "unevaluable_questions": 1,
    }

    # 6 个维度均存在且含标签与胜负统计
    dims = metrics["dimension_metrics"]
    assert set(dims.keys()) == set(DUAL_DIMENSIONS.keys())
    assert dims["period"]["label"] == "期间对齐"
    assert dims["period"]["matched"] == 2
    assert dims["period"]["mismatched"] == 2
    assert dims["period"]["evaluable"] == 4
    assert dims["period"]["rate"] == 0.5
    assert dims["numeric_consistency"]["a_win"] == 1
    assert dims["numeric_consistency"]["b_win"] == 1

    # headline 兼容双智能体字段及旧键名
    headline = metrics["headline"]
    assert headline["run_mode"] == "dual_agent"
    assert headline["pass_rate"] == 0.8
    assert headline["consistency_rate"] == 0.25
    assert headline["a_win_rate"] == 0.25
    assert headline["b_win_rate"] == 0.25
    assert headline["a_win"] == 1
    assert headline["b_win"] == 1
    assert headline["tie_consistent"] == 1
    assert headline["both_poor"] == 1
    assert "accuracy" in headline and "assessability" in headline

    # 人工平反重算：把 DMA-01 从 BOTH_POOR 改为 A_WIN，把 BJ-01 从 UNEVALUABLE 改为 TIE_CONSISTENT
    repo.save_verdict(ctx.run_id, "DMA-01", "A_WIN", "复核确认 A 回答更准确")
    repo.save_verdict(ctx.run_id, "BJ-01", "一致平局", "线下核验双方结论一致")

    recalculated = run_evaluation_metrics(repo, ctx.run_id, contracts)
    assert recalculated["assessability"]["evaluable_questions"] == 5
    assert recalculated["assessability"]["rate"] == 1.0
    assert recalculated["dual"]["winner_counts"] == {
        DUAL_A_WIN: 2,
        DUAL_B_WIN: 1,
        DUAL_TIE_CONSISTENT: 2,
        DUAL_BOTH_POOR: 0,
        DUAL_UNEVALUABLE: 0,
    }
    assert recalculated["dual"]["a_win_rate"] == 0.4
    assert recalculated["dual"]["b_win_rate"] == 0.2
    assert recalculated["dual"]["tie_rate"] == 0.4
    assert recalculated["dual"]["both_poor_rate"] == 0.0
    assert recalculated["dual"]["consistency_counts"]["CONSISTENT"] == 2
    assert recalculated["dual"]["consistency_rate"] == 0.4
    assert recalculated["case_judgments"]["DMA-01"]["manual_verdict"] == DUAL_A_WIN
    assert recalculated["case_judgments"]["DMA-01"]["final_verdict"] == DUAL_A_WIN
    assert recalculated["case_judgments"]["BJ-01"]["final_verdict"] == DUAL_TIE_CONSISTENT
    assert recalculated["headline"]["a_win"] == 2
    assert recalculated["headline"]["tie_consistent"] == 2
    assert recalculated["headline"]["both_poor"] == 0
