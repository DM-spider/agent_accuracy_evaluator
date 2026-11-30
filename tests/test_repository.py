# -*- coding: utf-8 -*-
import sqlite3

from evaluator.models import (
    REQUIRED_DIMENSIONS,
    CaseMetrics,
    CaseResult,
    CaseStatus,
    DimensionEvaluation,
    LlmEvaluationArtifact,
    LlmEvaluationResult,
    RunStatus,
    RunSummary,
)
from evaluator.repository import Repository


def test_sqlite_roundtrip(tmp_path):
    repo = Repository(db_path=tmp_path / "e.db", runs_dir=tmp_path / "runs")
    summary = RunSummary(run_id="r1", status=RunStatus.RUNNING, total_cases=2, started_at="t")
    repo.create_run(summary)
    repo.save_case(
        "r1",
        CaseResult(case_id="CX01", status=CaseStatus.PASS, metrics=CaseMetrics(accuracy=1.0)),
        agent_text="ok",
        sql_payload={"rows": [{"a": 1}], "row_count": 1},
    )
    found = repo.get_run("r1")
    assert found["run_id"] == "r1"
    cases = repo.list_cases("r1")
    assert cases[0]["case_id"] == "CX01"
    detail = repo.load_case_detail("r1", "CX01")
    assert detail["agent_answer"]["text"] == "ok"
    repo.save_verdict("r1", "CX01", "QUALIFIED", "人工看过")
    detail2 = repo.load_case_detail("r1", "CX01")
    assert detail2["review"]["note"] == "人工看过"
    assert detail2["manual_verdict"] == "QUALIFIED"
    assert repo.list_runs()


def _llm_artifact(input_hash="h1", verdict="QUALIFIED", created_at="2026-09-18T10:00:00+08:00"):
    result = LlmEvaluationResult(
        overall_verdict=verdict,
        confidence=0.9,
        summary="结论",
        primary_issue_code=None,
        issue_codes=[],
        dimensions={key: DimensionEvaluation(status="MATCH") for key in REQUIRED_DIMENSIONS},
    )
    return LlmEvaluationArtifact(
        evaluation=result,
        provider="openai-compatible",
        model="deepseek-flash",
        prompt_version="v1",
        input_hash=input_hash,
        created_at=created_at,
    )


def _run(repo, run_id="r1"):
    repo.create_run(RunSummary(run_id=run_id, status=RunStatus.RUNNING, total_cases=1, started_at="t"))
    repo.save_case(run_id, CaseResult(case_id="CX01", status=CaseStatus.PASS))


def test_save_load_and_reuse_llm_evaluation(tmp_path):
    repo = Repository(db_path=tmp_path / "e.db", runs_dir=tmp_path / "runs")
    _run(repo)
    path = repo.save_llm_evaluation("r1", "CX01", _llm_artifact())
    assert path.endswith("llm_evaluation.json")
    detail = repo.load_case_detail("r1", "CX01")
    assert detail["llm_evaluation"]["evaluation"]["overall_verdict"] == "QUALIFIED"
    assert detail["llm_evaluation"]["input_hash"] == "h1"
    reusable = repo.find_reusable_llm_evaluation(
        "r1", "CX01", input_hash="h1", model="deepseek-flash", prompt_version="v1"
    )
    assert reusable and reusable["model"] == "deepseek-flash"
    assert repo.find_reusable_llm_evaluation(
        "r1", "CX01", input_hash="h2", model="deepseek-flash", prompt_version="v1"
    ) is None


def test_overwriting_llm_evaluation_archives_previous_version(tmp_path):
    repo = Repository(db_path=tmp_path / "e.db", runs_dir=tmp_path / "runs")
    _run(repo)
    repo.save_llm_evaluation("r1", "CX01", _llm_artifact(input_hash="h1"))
    repo.save_llm_evaluation("r1", "CX01", _llm_artifact(input_hash="h2", verdict="UNQUALIFIED"))
    history = list((tmp_path / "runs" / "r1" / "llm_evaluations").glob("*.json"))
    assert len(history) == 1
    assert repo.load_llm_evaluation("r1", "CX01")["input_hash"] == "h2"


def test_llm_evaluation_files_and_index_have_no_api_key(tmp_path):
    repo = Repository(db_path=tmp_path / "e.db", runs_dir=tmp_path / "runs")
    _run(repo)
    artifact = _llm_artifact()
    artifact.raw_response = "authorization header redacted"
    repo.save_llm_evaluation("r1", "CX01", artifact)
    blob = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "runs" / "r1").rglob("*.json"))
    assert "api_key" not in blob
    with repo._connect() as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(llm_evaluations)")}
        assert "api_key" not in columns
        row = conn.execute("SELECT * FROM llm_evaluations WHERE run_id='r1'").fetchone()
        assert row["verdict"] == "QUALIFIED"


def test_platform_sessions_migrate_to_task_ids(tmp_path):
    db_path = tmp_path / "e.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """CREATE TABLE platform_sessions (
                ref TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                session_id TEXT UNIQUE,
                task_id TEXT UNIQUE,
                space_name TEXT,
                retired INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )"""
        )
        conn.execute(
            """INSERT INTO platform_sessions
               (ref, profile_id, session_id, task_id, space_name, retired, created_at)
               VALUES ('old-ref', 'profile', 'old-session', 'old-space', '历史空间', 0, 'now')"""
        )
        conn.execute(
            """CREATE TABLE platform_default_spaces (
                profile_id TEXT PRIMARY KEY,
                space_id TEXT NOT NULL,
                space_name TEXT,
                updated_at TEXT NOT NULL
            )"""
        )

    repo = Repository(db_path=db_path, runs_dir=tmp_path / "runs")
    assert repo.reserve_platform_session("ref-a", "profile")
    repo.finish_platform_session("ref-a", "task-a")
    repo.bind_platform_session("ref-a", "session-a")

    with repo._connect() as conn:
        schema = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'platform_sessions'"
        ).fetchone()[0]
        columns = {row[1] for row in conn.execute("PRAGMA table_info(platform_sessions)")}
        default_spaces = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'platform_default_spaces'"
        ).fetchone()
    assert "task_id TEXT UNIQUE" not in schema
    assert "task_name" in columns and "space_name" not in columns
    assert default_spaces is None
    old = repo.get_platform_session("old-ref")
    assert old["task_id"] == "old-space"
    assert old["task_name"] == "历史空间"
    assert old["retired"] == 1
    fresh = repo.get_platform_session("ref-a")
    assert fresh["task_id"] == "task-a"
    assert fresh["task_name"] is None
    assert repo.get_platform_session("ref-a")["session_id"] == "session-a"


def test_mistaken_personal_space_records_are_retired(tmp_path):
    db_path = tmp_path / "e.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """CREATE TABLE platform_sessions (
                ref TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                session_id TEXT UNIQUE,
                task_id TEXT,
                task_name TEXT,
                retired INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )"""
        )
        conn.execute(
            """INSERT INTO platform_sessions
               (ref, profile_id, session_id, task_id, task_name, retired, created_at)
               VALUES ('wrong-ref', 'profile', 'wrong-session', 'wrong-task', '个人空间', 0, 'now')"""
        )

    repo = Repository(db_path=db_path, runs_dir=tmp_path / "runs")
    wrong = repo.get_platform_session("wrong-ref")
    assert wrong["retired"] == 1
    assert repo.list_platform_sessions("profile") == []
