# -*- coding: utf-8 -*-
"""SQLite 索引 + runtime/runs 大对象落盘。"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from evaluator.models import CaseResult, LlmEvaluationArtifact, RunSummary
from evaluator.reference_models import HybridEvaluationArtifact
from evaluator.paths import db_path as default_db_path, ensure_runtime, runs_dir as default_runs_dir
from evaluator.process_trace import add_timeline_timing


def process_for_disk(payload: Dict[str, Any]) -> Dict[str, Any]:
    """process.json 只留展示所需的归一化结果。

    steps/thoughts/notes 与 timeline 内容重复，trace 单独写 jsonl，
    不重复落盘，避免详情接口每次读一份两倍大的文件。
    """
    data = dict(payload or {})
    data.pop("trace", None)
    for key in ("steps", "thoughts", "notes"):
        data.pop(key, None)
    return data


SCHEMA = """
CREATE TABLE IF NOT EXISTS evaluation_runs (
    run_id TEXT PRIMARY KEY,
    status TEXT,
    started_at TEXT,
    finished_at TEXT,
    anchor_time TEXT,
    timezone TEXT,
    agent_name TEXT,
    summary_json TEXT,
    created_at TEXT,
    consistency_threshold REAL DEFAULT 0.6
);
CREATE TABLE IF NOT EXISTS case_runs (
    run_id TEXT,
    case_id TEXT,
    status TEXT,
    not_scored_reason TEXT,
    primary_failure TEXT,
    metrics_json TEXT,
    error_types TEXT,
    agent_latency_ms INTEGER,
    sql_latency_ms INTEGER,
    retries INTEGER,
    reviewed INTEGER DEFAULT 0,
    PRIMARY KEY (run_id, case_id)
);
CREATE TABLE IF NOT EXISTS review_notes (
    run_id TEXT,
    case_id TEXT,
    reviewed INTEGER,
    note TEXT,
    updated_at TEXT,
    verdict TEXT,
    PRIMARY KEY (run_id, case_id)
);
CREATE TABLE IF NOT EXISTS llm_evaluations (
    run_id TEXT,
    case_id TEXT,
    input_hash TEXT,
    verdict TEXT,
    primary_issue_code TEXT,
    confidence REAL,
    model TEXT,
    prompt_version TEXT,
    result_path TEXT,
    created_at TEXT,
    PRIMARY KEY (run_id, case_id)
);
CREATE TABLE IF NOT EXISTS platform_sessions (
    ref TEXT PRIMARY KEY,
    profile_id TEXT NOT NULL,
    owner_key TEXT,
    session_id TEXT UNIQUE,
    task_id TEXT,
    task_name TEXT,
    retired INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
"""


LEGACY_CASE_V2_FIELDS = (
    "reference_source", "reference_status", "caliber_state",
    "display_grade", "plain_explanation", "reference_item_count",
)
LEGACY_SUMMARY_V2_FIELDS = (
    "reference_source", "reference_set_id", "reference_set_digest", "reference_set_name",
    "judge_mode", "reference_status_counts", "display_grade_distribution",
    "anti_fabrication", "consistency_groups",
)


def case_result_payload(result: CaseResult) -> Dict[str, Any]:
    """旧 SQL 链路不写出 v2 默认字段，避免旧 extra=forbid 读取器拒绝。"""
    payload = result.model_dump(mode="json")
    if result.reference_source == "sql" and not result.reference_status and not result.display_grade:
        for key in LEGACY_CASE_V2_FIELDS:
            payload.pop(key, None)
    return payload


def run_summary_payload(summary: RunSummary) -> Dict[str, Any]:
    payload = summary.model_dump(mode="json")
    if summary.reference_source == "sql" and summary.judge_mode == "v1" and not summary.reference_set_id:
        for key in LEGACY_SUMMARY_V2_FIELDS:
            payload.pop(key, None)
    return payload


def load_reference_evidence(case_dir: Path, detail: Dict[str, Any]) -> None:
    """详情与指标使用同一份已核验的证据。损坏时仅覆盖读视图，保留原档。"""
    result = detail.get("result") or {}
    if result.get("reference_source") not in {"snapshot", "cli"}:
        return
    digests = (result.get("alignment") or {}).get("evidence_sha256") or {}
    if result.get("not_scored_reason") == "NOT_SENT_SESSION_BLOCKED":
        return
    expected = ["reference_bundle"]
    if result.get("not_scored_reason") == "AGENT_FAIL" and (case_dir / "agent_answer.json").exists():
        expected.append("agent_answer")
    if result.get("status") != "NOT_SCORED":
        expected.extend(["alignment_summary", "hybrid_evaluation", "agent_answer"])
    try:
        for key in expected:
            raw = (case_dir / f"{key}.json").read_bytes()
            if digests and hashlib.sha256(raw).hexdigest() != digests.get(key):
                raise ValueError("digest mismatch")
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("invalid evidence")
            if key == "hybrid_evaluation":
                data.pop("raw_response", None)
                detail["llm_evaluation"] = data
            detail[key] = data
        return
    except (ValueError, OSError):
        reason = "冻结证据缺失或损坏，请人工复核"
    evaluation = {
        "schema_version": "v2", "overall_verdict": "UNEVALUABLE", "display_grade": "NEEDS_REVIEW",
        "summary": reason, "plain_explanation": reason, "needs_human_review": True,
        "primary_issue_code": "EVIDENCE_AMBIGUOUS", "issue_codes": ["EVIDENCE_AMBIGUOUS"],
    }
    detail["llm_evaluation"] = detail["hybrid_evaluation"] = {"evaluation": evaluation}
    for target in (result, detail):
        target.update(status="REVIEW", display_grade="NEEDS_REVIEW", plain_explanation=reason,
                      primary_failure="EVIDENCE_AMBIGUOUS")


def _write_json_atomic(path: Path, payload: Any, *, indent: int = 2) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=indent, default=str), encoding="utf-8")
    os.replace(temp, path)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)


def _artifact_payload(artifact: Any) -> Dict[str, Any]:
    if hasattr(artifact, "model_dump"):
        return artifact.model_dump(mode="json")
    return dict(artifact or {})


def _artifact_verdict(artifact: Any) -> str:
    evaluation = getattr(artifact, "evaluation", None) or {}
    verdict = getattr(evaluation, "overall_verdict", None)
    if verdict is None and isinstance(evaluation, dict):
        verdict = evaluation.get("overall_verdict")
    return verdict.value if hasattr(verdict, "value") else str(verdict or "")

def _now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


class Repository:
    def __init__(self, db_path: Optional[Path] = None, runs_dir: Optional[Path] = None):
        ensure_runtime()
        self.db_path = Path(db_path or default_db_path())
        self.runs_dir = Path(runs_dir or default_runs_dir())
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            self._migrate(conn)

    def _migrate(self, conn: sqlite3.Connection) -> None:
        run_cols = {row[1] for row in conn.execute("PRAGMA table_info(evaluation_runs)")}
        if "consistency_threshold" not in run_cols:
            conn.execute("ALTER TABLE evaluation_runs ADD COLUMN consistency_threshold REAL DEFAULT 0.6")
        note_cols = {row[1] for row in conn.execute("PRAGMA table_info(review_notes)")}
        if "verdict" not in note_cols:
            conn.execute("ALTER TABLE review_notes ADD COLUMN verdict TEXT")
        session_cols = {row[1] for row in conn.execute("PRAGMA table_info(platform_sessions)")}
        if "retired" not in session_cols:
            conn.execute("ALTER TABLE platform_sessions ADD COLUMN retired INTEGER NOT NULL DEFAULT 0")
        if "owner_key" not in session_cols:
            conn.execute("ALTER TABLE platform_sessions ADD COLUMN owner_key TEXT")
            session_cols.add("owner_key")
        session_schema = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'platform_sessions'"
        ).fetchone()[0]
        if "task_id TEXT UNIQUE" in session_schema or "space_name" in session_cols or "task_name" not in session_cols:
            conn.execute("ALTER TABLE platform_sessions RENAME TO platform_sessions_old")
            conn.execute(
                """CREATE TABLE platform_sessions (
                    ref TEXT PRIMARY KEY,
                    profile_id TEXT NOT NULL,
                    owner_key TEXT,
                    session_id TEXT UNIQUE,
                    task_id TEXT,
                    task_name TEXT,
                    retired INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )"""
            )
            task_name_source = "space_name" if "space_name" in session_cols else "NULL"
            owner_key_source = "owner_key" if "owner_key" in session_cols else "NULL"
            retired_source = "CASE WHEN space_name IS NOT NULL THEN 1 ELSE retired END" \
                if "space_name" in session_cols else "retired"
            conn.execute(
                f"""INSERT INTO platform_sessions
                    (ref, profile_id, owner_key, session_id, task_id, task_name, retired, created_at)
                    SELECT ref, profile_id, {owner_key_source}, session_id, task_id,
                           {task_name_source}, {retired_source}, created_at
                    FROM platform_sessions_old"""
            )
            conn.execute("DROP TABLE platform_sessions_old")
        conn.execute("DROP TABLE IF EXISTS platform_default_spaces")
        conn.execute(
            """UPDATE platform_sessions
               SET retired = 1
               WHERE task_name = '个人空间' OR task_name LIKE '[个人空间]%'"""
        )

    def reserve_platform_session(self, ref: str, profile_id: str, owner_key: Optional[str] = None) -> bool:
        with self._connect() as conn:
            return conn.execute(
                """INSERT OR IGNORE INTO platform_sessions
                   (ref, profile_id, owner_key, created_at)
                   VALUES (?, ?, ?, ?)""",
                (ref, profile_id, owner_key, _now()),
            ).rowcount == 1

    def finish_platform_session(self, ref: str, task_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE platform_sessions SET task_id = ? WHERE ref = ?",
                (task_id, ref),
            )

    def bind_platform_session(self, ref: str, session_id: str) -> None:
        with self._connect() as conn:
            updated = conn.execute(
                "UPDATE platform_sessions SET session_id = ? WHERE ref = ? AND (session_id IS NULL OR session_id = ?)",
                (session_id, ref, session_id),
            )
            if updated.rowcount != 1:
                raise ValueError("SESSION_MISMATCH")

    def retire_platform_session(self, ref: str) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE platform_sessions SET retired = 1 WHERE ref = ? AND session_id IS NULL", (ref,))

    def discard_platform_reservation(self, ref: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM platform_sessions WHERE ref = ? AND session_id IS NULL", (ref,))

    def get_platform_session(self, ref: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM platform_sessions WHERE ref = ?", (ref,)).fetchone()
        return dict(row) if row else None

    def list_platform_sessions(self, profile_id: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("""SELECT * FROM platform_sessions
                                   WHERE task_id IS NOT NULL AND retired = 0 AND profile_id = ?
                                   ORDER BY created_at DESC""",
                                (profile_id,))
            return [dict(row) for row in rows]

    def list_platform_sessions_for_owner(self, profile_id: str, owner_key: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            if owner_key:
                rows = conn.execute(
                    """SELECT * FROM platform_sessions
                       WHERE task_id IS NOT NULL AND retired = 0
                         AND (profile_id = ? OR owner_key = ?)
                       ORDER BY created_at DESC""",
                    (profile_id, owner_key),
                )
            else:
                rows = conn.execute(
                    """SELECT * FROM platform_sessions
                       WHERE task_id IS NOT NULL AND retired = 0 AND profile_id = ?
                       ORDER BY created_at DESC""",
                    (profile_id,),
                )
            return [dict(row) for row in rows]

    def run_dir(self, run_id: str) -> Path:
        path = self.runs_dir / run_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def write_json(self, run_id: str, name: str, payload: Any) -> str:
        path = self.run_dir(run_id) / name
        _write_json_atomic(path, payload)
        return str(path)

    def create_run(self, summary: RunSummary) -> None:
        with self._connect() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO evaluation_runs
                (run_id, status, started_at, finished_at, anchor_time, timezone, agent_name,
                 summary_json, created_at, consistency_threshold)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    summary.run_id,
                    summary.status.value,
                    summary.started_at,
                    summary.finished_at,
                    summary.anchor_time,
                    summary.timezone,
                    summary.agent_name,
                    json.dumps(run_summary_payload(summary), ensure_ascii=False, default=str),
                    _now(),
                    summary.consistency_threshold,
                ),
            )

    def update_run(self, summary: RunSummary) -> None:
        self.create_run(summary)

    def list_runs(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT run_id, status, started_at, finished_at, agent_name, summary_json, consistency_threshold FROM evaluation_runs ORDER BY created_at DESC"
            ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            summary = json.loads(item["summary_json"]) if item.get("summary_json") else {}
            if item.get("summary_json"):
                item["summary"] = summary
            item["run_mode"] = summary.get("run_mode", "sql_benchmark")
            item["secondary_agent_name"] = summary.get("secondary_agent_name", "")
            out.append(item)
        return out

    def get_run(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM evaluation_runs WHERE run_id=?", (run_id,)).fetchone()
        if not row:
            return None
        data = dict(row)
        data["summary"] = json.loads(data["summary_json"]) if data.get("summary_json") else {}
        data["run_mode"] = data["summary"].get("run_mode", "sql_benchmark")
        data["secondary_agent_name"] = data["summary"].get("secondary_agent_name", "")
        return data

    def save_case(
        self,
        run_id: str,
        result: CaseResult,
        *,
        agent_text: str = "",
        agent_raw: Any = None,
        sql_payload: Any = None,
        logs: Any = None,
        process_payload: Any = None,
        report_evaluation: Any = None,
        agent_b_text: str = "",
        agent_b_raw: Any = None,
        process_b_payload: Any = None,
        dual_evaluation: Any = None,
        reference_bundle: Any = None,
        alignment_summary: Any = None,
        hybrid_evaluation: Any = None,
    ) -> None:
        case_dir = self.run_dir(run_id) / "cases" / result.case_id
        case_dir.mkdir(parents=True, exist_ok=True)
        if agent_text or agent_raw is not None:
            payload = {"text": agent_text, "raw": agent_raw}
            _write_json_atomic(case_dir / "agent_answer.json", payload)
        if agent_b_text or agent_b_raw is not None:
            payload_b = {"text": agent_b_text, "raw": agent_b_raw}
            _write_json_atomic(case_dir / "agent_b_answer.json", payload_b)
        if sql_payload is not None:
            _write_json_atomic(case_dir / "sql_snapshot.json", sql_payload)
        if logs is not None:
            _write_json_atomic(case_dir / "logs.json", logs)
        if process_payload is not None:
            self._save_process(case_dir, process_payload)
        if process_b_payload is not None:
            self._save_process(case_dir, process_b_payload, process_name="process_b.json", trace_name="trace_b.jsonl")
        if report_evaluation is not None:
            _write_json_atomic(case_dir / "report_evaluation.json", report_evaluation)
        if dual_evaluation is not None:
            _write_json_atomic(case_dir / "dual_evaluation.json", _artifact_payload(dual_evaluation))
        if reference_bundle is not None:
            _write_json_atomic(case_dir / "reference_bundle.json", _artifact_payload(reference_bundle))
        if alignment_summary is not None:
            _write_json_atomic(case_dir / "alignment_summary.json", _artifact_payload(alignment_summary))
        if hybrid_evaluation is not None:
            payload = _artifact_payload(hybrid_evaluation)
            existing = case_dir / "hybrid_evaluation.json"
            if existing.exists():
                try:
                    previous = json.loads(existing.read_text(encoding="utf-8"))
                except ValueError:
                    previous = {}
                evaluation_id = f"{result.case_id}-{previous.get('input_hash') or 'unknown'}-{previous.get('created_at') or _now()}"
                evaluation_id = evaluation_id.replace(":", "").replace(" ", "_").replace("/", "_").replace("+", "_")[:120]
                history_dir = self.run_dir(run_id) / "llm_evaluations"
                history_dir.mkdir(parents=True, exist_ok=True)
                _write_json_atomic(history_dir / f"{evaluation_id}.json", previous)
            _write_json_atomic(existing, payload)
        if reference_bundle is not None and result.status.value != "NOT_SCORED":
            result.alignment["evidence_sha256"] = {
                key: hashlib.sha256((case_dir / f"{key}.json").read_bytes()).hexdigest()
                for key in ("reference_bundle", "alignment_summary", "agent_answer", "hybrid_evaluation")
                if (case_dir / f"{key}.json").exists()
            }
        _write_text_atomic(case_dir / "result.json", json.dumps(case_result_payload(result), ensure_ascii=False, indent=2, default=str))

        with self._connect() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO case_runs
                (run_id, case_id, status, not_scored_reason, primary_failure, metrics_json, error_types,
                 agent_latency_ms, sql_latency_ms, retries, reviewed)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    result.case_id,
                    result.status.value,
                    result.not_scored_reason,
                    result.primary_failure,
                    result.metrics.model_dump_json(),
                    json.dumps(result.error_types, ensure_ascii=False),
                    result.agent_latency_ms,
                    result.sql_latency_ms,
                    result.retries,
                    1 if result.reviewed else 0,
                ),
            )
            if hybrid_evaluation is not None:
                payload = _artifact_payload(hybrid_evaluation)
                evaluation = payload.get("evaluation") or {}
                conn.execute(
                    """INSERT OR REPLACE INTO llm_evaluations
                    (run_id, case_id, input_hash, verdict, primary_issue_code, confidence, model,
                     prompt_version, result_path, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        run_id,
                        result.case_id,
                        payload.get("input_hash"),
                        str(evaluation.get("overall_verdict") or ""),
                        evaluation.get("primary_issue_code"),
                        evaluation.get("confidence"),
                        payload.get("model"),
                        payload.get("prompt_version"),
                        str(case_dir / "hybrid_evaluation.json"),
                        payload.get("created_at"),
                    ),
                )

    def _save_process(
        self,
        case_dir: Path,
        payload: Dict[str, Any],
        *,
        process_name: str = "process.json",
        trace_name: str = "trace.jsonl",
    ) -> None:
        """过程明细单独落盘：原始轨迹写 jsonl，展示用归一化结果写 process.json。"""
        trace = payload.get("trace") or []
        (case_dir / process_name).write_text(
            json.dumps(process_for_disk(payload), ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
        if trace:
            lines = [json.dumps(item, ensure_ascii=False, default=str) for item in trace]
            (case_dir / trace_name).write_text("\n".join(lines) + "\n", encoding="utf-8")

    def save_llm_evaluation(self, run_id: str, case_id: str, artifact: Any) -> str:
        """写入唯一权威评估文件；v1 与 v2 分文件保存，覆盖前归档旧版本。"""
        case_dir = self.run_dir(run_id) / "cases" / case_id
        case_dir.mkdir(parents=True, exist_ok=True)
        is_hybrid = isinstance(artifact, HybridEvaluationArtifact) or str(getattr(artifact, "prompt_version", "")) == "v2_hybrid"
        filename = "hybrid_evaluation.json" if is_hybrid else "llm_evaluation.json"
        path = case_dir / filename
        if path.exists():
            try:
                previous = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                previous = {}
            evaluation_id = f"{case_id}-{previous.get('input_hash') or 'unknown'}-{previous.get('created_at') or _now()}"
            evaluation_id = evaluation_id.replace(":", "").replace(" ", "_").replace("/", "_").replace("+", "_")[:120]
            history_dir = self.run_dir(run_id) / "llm_evaluations"
            history_dir.mkdir(parents=True, exist_ok=True)
            _write_json_atomic(history_dir / f"{evaluation_id}.json", previous)
        payload = _artifact_payload(artifact)
        _write_json_atomic(path, payload)
        evaluation = payload.get("evaluation") or {}
        with self._connect() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO llm_evaluations
                (run_id, case_id, input_hash, verdict, primary_issue_code, confidence, model,
                 prompt_version, result_path, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    case_id,
                    payload.get("input_hash") or "",
                    str(evaluation.get("overall_verdict") or ""),
                    evaluation.get("primary_issue_code"),
                    evaluation.get("confidence"),
                    payload.get("model") or "",
                    payload.get("prompt_version") or "",
                    str(path),
                    payload.get("created_at") or "",
                ),
            )
        return str(path)

    def load_llm_evaluation(self, run_id: str, case_id: str, *, include_raw: bool = False) -> Optional[Dict[str, Any]]:
        case_dir = self.run_dir(run_id) / "cases" / case_id
        for name in ("llm_evaluation.json", "hybrid_evaluation.json"):
            path = case_dir / name
            if not path.exists():
                continue
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not include_raw:
                payload.pop("raw_response", None)
            return payload
        return None

    def find_reusable_llm_evaluation(
        self, run_id: str, case_id: str, *, input_hash: str, model: str, prompt_version: str
    ) -> Optional[Dict[str, Any]]:
        current = self.load_llm_evaluation(run_id, case_id)
        if not current:
            return None
        if prompt_version == "v2_hybrid":
            # v2 失败/不可评结果不复用，避免把调用失败缓存成结论。
            if current.get("error"):
                return None
            verdict = str((current.get("evaluation") or {}).get("overall_verdict") or "")
            if verdict == "UNEVALUABLE":
                return None
        if (
            current.get("input_hash") == input_hash
            and current.get("model") == model
            and current.get("prompt_version") == prompt_version
        ):
            return current
        return None

    def list_cases(self, run_id: str) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM case_runs WHERE run_id=? ORDER BY case_id",
                (run_id,),
            ).fetchall()
            notes = {
                r["case_id"]: r
                for r in conn.execute("SELECT * FROM review_notes WHERE run_id=?", (run_id,)).fetchall()
            }
        out = []
        for row in rows:
            item = dict(row)
            item["metrics"] = json.loads(item["metrics_json"]) if item.get("metrics_json") else {}
            item["error_types"] = json.loads(item["error_types"]) if item.get("error_types") else []
            result_path = self.runs_dir / run_id / "cases" / item["case_id"] / "result.json"
            if result_path.exists():
                result = json.loads(result_path.read_text(encoding="utf-8"))
                for key in (
                    "turn_index", "completion_status", "agent_timings", "alignment",
                    "reference_source", "reference_status", "caliber_state",
                    "display_grade", "plain_explanation", "reference_item_count",
                ):
                    if key in result:
                        item[key] = result.get(key)
                for key in ("agent_b_latency_ms", "agent_b_retries", "agent_b_completion_status", "agent_b_timings"):
                    if key in result:
                        item[key] = result.get(key)
            note = notes.get(item["case_id"])
            if note:
                item["reviewed"] = bool(note["reviewed"])
                item["review_note"] = note["note"]
                item["manual_verdict"] = note["verdict"]
            out.append(item)
        snapshot = self.runs_dir / run_id / "contracts_snapshot.json"
        if snapshot.exists():
            order = {c["case_id"]: i for i, c in enumerate(json.loads(snapshot.read_text(encoding="utf-8")))}
            out.sort(key=lambda item: order.get(item["case_id"], 999))
        return out

    def load_case_detail(self, run_id: str, case_id: str) -> Optional[Dict[str, Any]]:
        cases = {c["case_id"]: c for c in self.list_cases(run_id)}
        if case_id not in cases:
            return None
        case_dir = self.run_dir(run_id) / "cases" / case_id
        detail = dict(cases[case_id])
        detail["sql_rechecks"] = [json.loads(p.read_text(encoding="utf-8")) for p in sorted((case_dir / "sql_rechecks").glob("*.json"))]
        for name in ("result.json", "agent_answer.json", "agent_b_answer.json", "sql_snapshot.json",
                     "llm_evaluation.json", "hybrid_evaluation.json", "reference_bundle.json",
                     "alignment_summary.json", "report_evaluation.json", "dual_evaluation.json",
                     "logs.json", "process.json", "process_b.json"):
            if detail.get("reference_source") in {"snapshot", "cli"} and name in {
                "reference_bundle.json", "alignment_summary.json", "hybrid_evaluation.json", "llm_evaluation.json",
                "agent_answer.json", "sql_snapshot.json",
            }:
                continue
            path = case_dir / name
            key = name.replace(".json", "")
            if path.exists():
                payload = json.loads(path.read_text(encoding="utf-8"))
                if name in {"llm_evaluation.json", "hybrid_evaluation.json"} and isinstance(payload, dict):
                    payload.pop("raw_response", None)
                if name in {"process.json", "process_b.json"} and isinstance(payload, dict) and "tool_covered_ms" not in payload:
                    add_timeline_timing(payload)
                detail[key] = payload
                if name == "hybrid_evaluation.json" and "llm_evaluation" not in detail:
                    # 兼容既有详情/导出读取入口；schema_version=v2 由前端识别。
                    detail["llm_evaluation"] = payload
        load_reference_evidence(case_dir, detail)
        with self._connect() as conn:
            note = conn.execute(
                "SELECT * FROM review_notes WHERE run_id=? AND case_id=?",
                (run_id, case_id),
            ).fetchone()
        if note:
            payload = dict(note)
            detail["review"] = payload
            detail["manual_verdict"] = payload.get("verdict")
        return detail

    def save_verdict(self, run_id: str, case_id: str, verdict: Optional[str], note: str = "") -> None:
        with self._connect() as conn:
            conn.execute(
                """INSERT OR REPLACE INTO review_notes (run_id, case_id, reviewed, note, updated_at, verdict)
                VALUES (?, ?, ?, ?, ?, ?)""",
                (run_id, case_id, 1 if verdict else 0, note, _now(), verdict),
            )
            conn.execute(
                "UPDATE case_runs SET reviewed=? WHERE run_id=? AND case_id=?",
                (1 if verdict else 0, run_id, case_id),
            )

    def save_headline_metrics(self, run_id: str, headline: Dict[str, Any]) -> None:
        run = self.get_run(run_id)
        if not run:
            return
        summary = run.get("summary") or {}
        summary["headline_metrics"] = headline
        summary["case_pass_rate"] = headline.get("pass_rate")
        summary["numeric_accuracy"] = headline.get("accuracy")
        summary["assessability_rate"] = headline.get("assessability")
        with self._connect() as conn:
            conn.execute(
                "UPDATE evaluation_runs SET summary_json=? WHERE run_id=?",
                (json.dumps(summary, ensure_ascii=False, default=str), run_id),
            )

    def mark_interrupted(self, run_id: str, pending_ids: List[str]) -> None:
        with self._connect() as conn:
            for case_id in pending_ids:
                conn.execute(
                    """INSERT OR REPLACE INTO case_runs
                    (run_id, case_id, status, not_scored_reason, primary_failure, metrics_json, error_types,
                     agent_latency_ms, sql_latency_ms, retries, reviewed)
                    VALUES (?, ?, 'NOT_SCORED', 'INTERRUPTED', 'INTERRUPTED', '{}', '[]', 0, 0, 0, 0)""",
                    (run_id, case_id),
                )
