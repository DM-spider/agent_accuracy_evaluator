# -*- coding: utf-8 -*-
"""双智能体对比评测后端审查回归测试。"""
from __future__ import annotations

import json
import sqlite3
from uuid import uuid4

import httpx
import openpyxl
import pytest
from fastapi.testclient import TestClient

from evaluator import api
from evaluator.annotations import append_annotation, normalize_dimensions
from evaluator.app import app
from evaluator.contract_loader import load_contracts
from evaluator.dual_evaluation import (
    DUAL_A_WIN,
    DUAL_B_WIN,
    DUAL_DIMENSIONS,
    DUAL_TIE_CONSISTENT,
    DUAL_UNEVALUABLE,
    coerce_dual_payload,
    evaluate_dual_answers,
)
from evaluator.evaluation_metrics import dual_side_completed, run_evaluation_metrics
from evaluator.exporter import EXCEL_MAX_CELL_CHARS, export_html, export_json, export_xlsx
from evaluator.llm_client import LlmEvaluator
from evaluator.models import AgentAnswer, CaseContract, CaseResult, CaseStatus, RunStatus, RunSummary
from evaluator.orchestrator import Orchestrator
from evaluator.platform_session import (
    LLM_LIST_PATH,
    STREAM_PATH,
    TASK_CREATE_PATH,
    TEMPLATE_DETAIL_PATH,
    PlatformConnection,
)
from evaluator.repository import Repository
from evaluator.run_context import build_run_context
from evaluator.workbench_auth import (
    CAPTCHA_PATH,
    LOGIN_CONFIG_PATH,
    PASSWORD_LOGIN_PATH,
    WORKBENCH_REFERER,
)


def _dual_client(tmp_path, monkeypatch, *, persist_login=False, evaluator_llm=None):
    settings = {
        "paths": {"runtime_dir": str(tmp_path)},
        "database": {},
        "platform": {"enabled": True, "retries": 0, "persist_login": persist_login},
        "watermark": {"enabled": False},
        "evaluator_llm": evaluator_llm or {"enabled": False},
    }
    monkeypatch.setattr(api, "_STATE", {})
    api.bootstrap(settings)
    return TestClient(app, base_url="http://127.0.0.1:8765"), settings


def _attach_login(slot, *, account_label, mobile, org_id="org-1"):
    vids = []

    def handle(request):
        if request.url.path == CAPTCHA_PATH:
            vids.append(request.url.params["vid"])
            return httpx.Response(200, content=b"\x89PNG\r\n\x1a\ncaptcha", headers={"Content-Type": "image/png"})
        if request.url.path == LOGIN_CONFIG_PATH:
            return httpx.Response(
                200,
                json={
                    "respCode": "SUCCESS",
                    "data": {"list": {"login_config": [{"dictKey": "exponen", "dictValue": "10001"}, {"dictKey": "modulus"}]}},
                },
            )
        assert request.url.path == PASSWORD_LOGIN_PATH
        body = json.loads(request.content)
        assert body["passwordLoginParam"]["mobile"] == mobile
        assert body["passwordLoginParam"]["vid"] == vids[-1]
        return httpx.Response(
            200,
            json={
                "respCode": "SUCCESS",
                "data": {
                    "id": f"user-{account_label}",
                    "userName": account_label,
                    "xSessionId": f"tok-{account_label}",
                    "orgAuths": [{"organization": {"id": org_id}}],
                },
            },
        )

    api.state()["workbench_auths"][slot].transport = httpx.MockTransport(handle)


def _login(client, slot, *, account, password="pw"):
    ch = client.get("/api/platform/auth/captcha", params={"slot": slot}).json()["challenge_id"]
    res = client.post(
        "/api/platform/auth/login",
        json={"slot": slot, "challenge_id": ch, "account": account, "password": password, "verification_code": "8888"},
    )
    assert res.status_code == 200, res.text
    return res


def _connect(monkeypatch, handle):
    transport = httpx.MockTransport(handle)
    orig_create = PlatformConnection.create_task
    orig_model = PlatformConnection.fetch_model_code
    orig_factory = api.client_from_settings

    monkeypatch.setattr(PlatformConnection, "create_task", lambda self: orig_create(self, transport=transport))
    monkeypatch.setattr(PlatformConnection, "fetch_model_code", lambda self: orig_model(self, transport=transport))

    def mocked_factory(*args, **kwargs):
        c = orig_factory(*args, **kwargs)
        c.transport = transport
        return c

    monkeypatch.setattr(api, "client_from_settings", mocked_factory)


def _sse_ok(session_id: str, text: str) -> httpx.Response:
    events = [
        {"type": "response.created", "session_id": session_id},
        {"type": "response.output_text.delta", "delta": text},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    return httpx.Response(
        200,
        text="".join(f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events),
        headers={"Content-Type": "text/event-stream"},
    )


def test_complete_json_expands_budget_on_truncation_and_retries_transient_errors():
    seen_tokens = []
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen_tokens.append(body["max_tokens"])
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("transient timeout")
        if calls["n"] == 2:
            return httpx.Response(502, json={"error": "bad gateway"})
        if calls["n"] == 3:
            return httpx.Response(
                200,
                json={"choices": [{"finish_reason": "length", "message": {"content": '{"partial":'}}]},
            )
        return httpx.Response(
            200,
            json={"choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}]},
        )

    llm = LlmEvaluator(
        {
            "enabled": True,
            "base_url": "https://api.example.com/v1",
            "model": "judge-model",
            "api_key": "sk-test",
            "retries": 2,
            "max_output_tokens": 8000,
        },
        transport=httpx.MockTransport(handler),
        sleep=lambda _s: None,
    )
    result = llm.complete_json([{"role": "user", "content": "hi"}])
    assert result == {"ok": True}
    # 前 3 次都是初始 8000；第 3 次触发 length 截断后，第 4 次应扩容到 16000（绝不是缩水到 4000）
    assert seen_tokens == [8000, 8000, 8000, 16000]


def test_dual_annotations_preserve_dual_dimensions(tmp_path):
    dims = normalize_dimensions([
        "clarity_actionability",
        "numeric_consistency",
        "caliber_unit",
        "completeness",
        "period",
        "bogus_dim",
    ])
    assert dims == ["period", "caliber_unit", "numeric_consistency", "completeness", "clarity_actionability"]

    csv_path = tmp_path / "annotations.csv"
    row = append_annotation(
        run_id="dual-r1",
        case_id="CX-001",
        auto_verdict=DUAL_A_WIN,
        manual_verdict=DUAL_B_WIN,
        reason_code="LLM_MISJUDGE",
        dimensions=["caliber_unit", "numeric_consistency", "completeness", "clarity_actionability"],
        note="B 口径更准确",
        path=csv_path,
    )
    assert row["dimensions"] == ["caliber_unit", "numeric_consistency", "completeness", "clarity_actionability"]


def test_low_confidence_and_single_side_failure_and_nan_confidence(tmp_path):
    class LowConfJudge:
        provider = "fake"
        model = "fake-v1"
        enabled = True
        configured = True
        max_input_chars = 500_000
        min_confidence = 0.7

        def complete_json(self, messages, *, max_tokens=None):
            return {
                "winner": DUAL_TIE_CONSISTENT,
                "consistency": "CONSISTENT",
                "confidence": 0.4,
                "summary": "把握不高",
                "dimensions": {k: {"status": "MATCH", "winner": "TIE", "reason": ""} for k in DUAL_DIMENSIONS},
            }

    contract = CaseContract(case_id="CX-001", question="q", result_type="stat", numeric_evaluable=True)
    art = evaluate_dual_answers(
        LowConfJudge(),
        contract,
        AgentAnswer(case_id="CX-001", question="q", text="A"),
        AgentAnswer(case_id="CX-001", question="q", text="B"),
    )
    assert art.evaluation.winner == DUAL_UNEVALUABLE
    assert art.evaluation.consistency == "UNKNOWN"
    assert art.evaluation.needs_human_review is True

    # 单边失败时：仅 completeness 判胜，其余 5 个 NA 维度的 winner 应为 UNKNOWN（不虚增 A/B 维胜数）
    single_art = evaluate_dual_answers(
        LowConfJudge(),
        contract,
        AgentAnswer(case_id="CX-001", question="q", text="A 正常回答"),
        AgentAnswer(case_id="CX-001", question="q", text="", error="timeout", completion_status="failed"),
    )
    assert single_art.evaluation.winner == DUAL_A_WIN
    assert single_art.evaluation.dimensions["completeness"].status == "MISMATCH"
    assert single_art.evaluation.dimensions["completeness"].winner == "A"
    for key in DUAL_DIMENSIONS:
        if key != "completeness":
            assert single_art.evaluation.dimensions[key].status == "NA"
            assert single_art.evaluation.dimensions[key].winner == "UNKNOWN"

    # NaN / Inf / bool 置信度安全归一化
    assert coerce_dual_payload({"winner": "A_WIN", "confidence": float("nan")})["confidence"] == 0.5
    assert coerce_dual_payload({"winner": "A_WIN", "confidence": float("inf")})["confidence"] == 0.5
    assert coerce_dual_payload({"winner": "A_WIN", "confidence": True})["confidence"] == 0.8


def test_dual_side_completed_rejects_errored_payload_with_partial_text():
    errored = {"text": "半截回答", "raw": {"response": {"error": "STREAM_ERROR:ReadTimeout", "completion_status": "unknown"}}}
    assert dual_side_completed("completed", errored) is False
    assert dual_side_completed("", errored) is False
    clean = {"text": "完整回答", "raw": {"response": {"completion_status": "completed", "error": None}}}
    assert dual_side_completed("completed", clean) is True


def test_dual_run_e201_releases_guard_and_discards_only_expired_slot(tmp_path, monkeypatch):
    client, _ = _dual_client(tmp_path, monkeypatch)
    _attach_login("primary", account_label="Alice", mobile="13800000001", org_id="org-A")
    _attach_login("secondary", account_label="Bob", mobile="13900000002", org_id="org-B")
    _login(client, "primary", account="13800000001")
    _login(client, "secondary", account="13900000002")

    def handle(request: httpx.Request):
        is_primary = request.headers["referer"] == WORKBENCH_REFERER
        if request.url.path == TASK_CREATE_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"success": True, "taskId": "ta" if is_primary else "tb"}})
        if request.url.path == TEMPLATE_DETAIL_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"modelInfo": {"code": "M-A"}}})
        if request.url.path == LLM_LIST_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": [{"code": "M-B", "isDefault": True}]})
        if request.url.path == STREAM_PATH:
            if is_primary:
                return _sse_ok("sa-1", "A 正常回复")
            # B 侧流式调用遇到 E201（未发送成功，uncertain=False，不应锁死会话锁）
            return httpx.Response(200, json={"respCode": "E201", "respMsg": "login expired"})
        return httpx.Response(404)

    _connect(monkeypatch, handle)
    ref_a = client.post("/api/platform/sessions", json={"request_id": uuid4().hex, "slot": "primary"}).json()["ref"]
    ref_b = client.post("/api/platform/sessions", json={"request_id": uuid4().hex, "slot": "secondary"}).json()["ref"]

    res = client.post(
        "/api/runs",
        json={"run_mode": "dual_agent", "session_ref": ref_a, "secondary_session_ref": ref_b, "adhoc_questions": ["测试题"]},
    )
    assert res.status_code == 200, res.text
    run_id = res.json()["run_id"]
    api.state()["jobs"][run_id].join(timeout=5)

    # B 侧鉴权已清理，主槽不受影响；重新登录后 B 的会话锁未被错误卡死
    st_after = client.get("/api/platform/status", params={"session_ref": ref_a, "secondary_session_ref": ref_b}).json()
    assert st_after["slots"]["primary"]["connected"] is True
    assert st_after["slots"]["primary"]["blocked"] is False
    assert st_after["slots"]["secondary"]["connected"] is False

    _login(client, "secondary", account="13900000002")
    st_relogin = client.get("/api/platform/status", params={"secondary_session_ref": ref_b}).json()
    assert st_relogin["slots"]["secondary"]["blocked"] is False
    assert st_relogin["slots"]["secondary"]["pending_sessions"] == []

    # get_run 同时暴露 secondary_platform_session 与 headline.winner_counts
    run_data = client.get(f"/api/runs/{run_id}").json()
    assert run_data["secondary_platform_session"]["ref"] == ref_b
    assert run_data["secondary_platform_session"]["name"] == f"测评-{ref_b[:8]}"
    assert run_data["evaluation_metrics"]["headline"]["winner_counts"][DUAL_A_WIN] == 1
    assert run_data["evaluation_metrics"]["headline"]["both_completed_rate"] == 0.0


def test_secondary_template_switch_keeps_blocked_session_visible_and_unblockable(tmp_path, monkeypatch):
    client, _ = _dual_client(tmp_path, monkeypatch)
    _attach_login("primary", account_label="Alice", mobile="13800000001", org_id="org-A")
    _attach_login("secondary", account_label="Bob", mobile="13900000002", org_id="org-B")
    _login(client, "primary", account="13800000001")
    _login(client, "secondary", account="13900000002")

    def handle(request: httpx.Request):
        is_primary = request.headers["referer"] == WORKBENCH_REFERER
        if request.url.path == TASK_CREATE_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"success": True, "taskId": "ta" if is_primary else "tb-tpl1"}})
        if request.url.path == TEMPLATE_DETAIL_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"modelInfo": {"code": "M-1"}}})
        if request.url.path == STREAM_PATH:
            if is_primary:
                return _sse_ok("sa-1", "A 回复")
            return httpx.Response(200, text='data: {"type":"heartbeat"}\n\n', headers={"Content-Type": "text/event-stream"})
        return httpx.Response(404)

    _connect(monkeypatch, handle)
    assert client.post("/api/platform/template", json={"slot": "secondary", "template_id": "tpl-1", "template_name": "模板1"}).status_code == 200
    ref_a = client.post("/api/platform/sessions", json={"request_id": uuid4().hex, "slot": "primary"}).json()["ref"]
    ref_b = client.post("/api/platform/sessions", json={"request_id": uuid4().hex, "slot": "secondary", "template_id": "tpl-1"}).json()["ref"]

    res = client.post(
        "/api/runs",
        json={"run_mode": "dual_agent", "session_ref": ref_a, "secondary_session_ref": ref_b, "adhoc_questions": ["测试"]},
    )
    run_id = res.json()["run_id"]
    api.state()["jobs"][run_id].join(timeout=5)

    # 切换副槽模板为 tpl-2：旧会话不再作为 selected_session，但仍应在 pending_sessions 中可见且可 confirm-idle 解锁
    assert client.post("/api/platform/template", json={"slot": "secondary", "template_id": "tpl-2", "template_name": "模板2"}).status_code == 200
    st = client.get("/api/platform/status", params={"secondary_session_ref": ref_b}).json()
    assert st["slots"]["secondary"]["selected_session"] is None
    assert len(st["slots"]["secondary"]["pending_sessions"]) == 1
    assert st["slots"]["secondary"]["pending_sessions"][0]["ref"] == ref_b

    # 换用不带 template_id 的 confirm-idle 请求，仍能正确解锁自己名下的会话
    confirm = client.post(
        "/api/platform/confirm-idle",
        json={"slot": "secondary", "confirmed_idle": True, "session_ref": ref_b, "run_id": run_id},
    )
    assert confirm.status_code == 200, confirm.text
    st_after = client.get("/api/platform/status").json()
    assert st_after["slots"]["secondary"]["pending_sessions"] == []

    # 切换为另一个账号登录副槽，不能操作 Bob 的会话（账号隔离）
    _attach_login("secondary", account_label="Charlie", mobile="13900000003", org_id="org-C")
    _login(client, "secondary", account="13900000003")
    other = client.post(
        "/api/platform/confirm-idle",
        json={"slot": "secondary", "confirmed_idle": True, "session_ref": ref_b, "run_id": run_id},
    )
    assert other.status_code == 404


def test_legacy_db_migration_and_backward_compatibility(tmp_path):
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE evaluation_runs (
                run_id TEXT PRIMARY KEY,
                status TEXT,
                started_at TEXT,
                finished_at TEXT,
                anchor_time TEXT,
                timezone TEXT,
                agent_name TEXT,
                summary_json TEXT,
                created_at TEXT
            );
            CREATE TABLE platform_sessions (
                ref TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                session_id TEXT UNIQUE,
                task_id TEXT,
                task_name TEXT,
                retired INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            """INSERT INTO evaluation_runs
               (run_id, status, started_at, finished_at, anchor_time, timezone, agent_name, summary_json, created_at)
               VALUES ('legacy_run_1', 'COMPLETED', '2026-10-01T10:00:00+08:00', '2026-10-01T10:01:00+08:00',
                       '2026-10-01T10:00:00+08:00', 'Asia/Shanghai', 'old-agent',
                       '{"run_id":"legacy_run_1","status":"COMPLETED","agent_name":"old-agent","total_cases":1}',
                       '2026-10-01T10:00:00+08:00')"""
        )
        conn.execute(
            """INSERT INTO platform_sessions (ref, profile_id, session_id, task_id, task_name, retired, created_at)
               VALUES ('ref1', 'prof1', 'sess1', 'task1', NULL, 0, '2026-10-01T10:00:00+08:00')"""
        )

    repo = Repository(db_path=db_path, runs_dir=tmp_path / "runs")
    # 旧库自动补齐 owner_key 列且保留原有数据
    with repo._connect() as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(platform_sessions)")}
        assert "owner_key" in cols
    assert len(repo.list_platform_sessions_for_owner("prof1", "owner-new")) == 1

    # 旧单智能体批次可读，默认回退 sql_benchmark
    run = repo.get_run("legacy_run_1")
    assert run is not None
    assert run["run_mode"] == "sql_benchmark"
    assert run["secondary_agent_name"] == ""
    assert repo.list_runs()[0]["run_mode"] == "sql_benchmark"


def test_orchestrator_redacts_secret_on_side_exception_and_logs_session_blocked(tmp_path):
    class SecretCrashingClient:
        login_session = "super-secret-cookie-999"

        def ask(self, case, ctx):
            raise RuntimeError("boom with super-secret-cookie-999 inside")

    class GoodClient:
        def ask(self, case, ctx):
            return AgentAnswer(case_id=case.case_id, question=case.question, text="正常回答", latency_ms=50, retries=1)

    repo = Repository(db_path=tmp_path / "e.db", runs_dir=tmp_path / "runs")
    contracts = [
        CaseContract(case_id="Q1", question="问题1", result_type="stat", numeric_evaluable=False),
        CaseContract(case_id="Q2", question="问题2", result_type="stat", numeric_evaluable=False),
    ]
    orch = Orchestrator(
        repo,
        contracts,
        agent_client=SecretCrashingClient(),
        secondary_agent_client=GoodClient(),
        llm_evaluator=None,
        run_mode="dual_agent",
    )
    ctx = build_run_context("2026-08-17", agent_name="A").model_copy(
        update={"run_id": "redact_run", "run_mode": "dual_agent", "secondary_agent_name": "B"}
    )
    orch.start_run(ctx, ["Q1", "Q2"])

    d1 = repo.load_case_detail("redact_run", "Q1")
    assert "super-secret-cookie-999" not in json.dumps(d1, ensure_ascii=False)
    assert "[REDACTED]" in d1["logs"]["agent_a_error"]

    d2 = repo.load_case_detail("redact_run", "Q2")
    assert "SESSION_BLOCKED" in d2["logs"]["agent_a_error"]
    listed = {c["case_id"]: c for c in repo.list_cases("redact_run")}
    assert listed["Q2"]["agent_b_retries"] == 1


def test_dual_export_handles_control_chars_formulas_long_text_and_xss(tmp_path):
    repo = Repository(db_path=tmp_path / "e.db", runs_dir=tmp_path / "runs")
    contracts = load_contracts()[:2]
    assert len(contracts) == 2

    class DirtyAnswerClient:
        def __init__(self, side):
            self.side = side

        def ask(self, case, ctx):
            if self.side == "A":
                text = "=SUM(A1:A2)\x1b[32m 绿字\x00空字符\x0b纵向制表 <script>alert('xssA')</script>\n" + ("长" * 35000)
            else:
                text = "@CMD('calc')\x0c换页 <img src=x onerror=alert('xssB')> 正常结论 5.5%"
            return AgentAnswer(case_id=case.case_id, question=case.question, text=text, latency_ms=120)

    class StubJudge:
        provider = "fake"
        model = "fake-judge"
        enabled = True
        configured = True
        max_input_chars = 500_000
        min_confidence = 0.0

        def complete_json(self, messages, *, max_tokens=None):
            return {
                "winner": DUAL_A_WIN,
                "consistency": "INCONSISTENT",
                "confidence": 0.9,
                "summary": "总结包含\x1b[31m控制字符与<b>标签</b>",
                "agent_a_summary": "A 摘要",
                "agent_b_summary": "B 摘要",
                "dimensions": {k: {"status": "MATCH", "winner": "TIE", "reason": "ok\x00"} for k in DUAL_DIMENSIONS},
                "differences": [
                    {
                        "type": "VALUE_DIFF",
                        "severity": "MAJOR",
                        "field": "产销差率",
                        "agent_a_value": "=1+1\x1b",
                        "agent_b_value": "5.5%",
                        "explanation": "差异说明\x00<script>bad()</script>",
                    }
                ],
            }

    orch = Orchestrator(
        repo,
        contracts,
        agent_client=DirtyAnswerClient("A"),
        secondary_agent_client=DirtyAnswerClient("B"),
        llm_evaluator=StubJudge(),
        run_mode="dual_agent",
    )
    ctx = build_run_context("2026-08-17", agent_name="智能体A<script>1</script>").model_copy(
        update={"run_id": "dual_export_dirty", "run_mode": "dual_agent", "secondary_agent_name": "智能体B<img>"}
    )
    orch.start_run(ctx, [c.case_id for c in contracts])

    # JSON 导出
    json_path = export_json(repo, ctx.run_id, tmp_path / "dirty.json")
    exported = json.loads(json_path.read_text(encoding="utf-8"))
    assert len(exported["cases"]) == 2

    # Excel 导出不抛 IllegalCharacterError，超长文本正确截断且公式前缀保持字符串类型
    xlsx_path = export_xlsx(repo, ctx.run_id, tmp_path / "dirty.xlsx")
    wb = openpyxl.load_workbook(xlsx_path)
    assert wb.sheetnames == ["概览", "双智能体对比", "维度对比", "差异明细", "双边回复原文"]
    raw_ws = wb["双边回复原文"]
    cell_a = raw_ws["C2"]
    assert cell_a.data_type == "s"
    assert len(cell_a.value) <= EXCEL_MAX_CELL_CHARS
    assert cell_a.value.endswith("...(截断)")
    assert "\x1b" not in cell_a.value and "\x00" not in cell_a.value

    # HTML 导出正确转义所有用户输入与智能体名
    html_path = export_html(repo, ctx.run_id, tmp_path / "dirty.html")
    html = html_path.read_text(encoding="utf-8")
    assert "<script>alert('xssA')</script>" not in html
    assert "<script>1</script>" not in html
    assert "<script>bad()</script>" not in html
    assert "<img src=x onerror=alert('xssB')>" not in html
    assert "&lt;script&gt;1&lt;/script&gt;" in html


def test_load_settings_preserves_persist_login_and_ttl_and_bootstraps_dual_persistence(tmp_path, monkeypatch):
    from evaluator.paths import CONFIG_DIR
    from evaluator.settings import load_settings
    from evaluator.workbench_auth import AUTH_TTL, PERSISTENCE_FILE, SAVED_CREDENTIALS_FILE
    import tomllib

    # 1. settings.example.toml 中 [platform] 全部配置键都应被 load_settings() 完整保留
    example_raw = tomllib.loads((CONFIG_DIR / "settings.example.toml").read_text(encoding="utf-8"))
    example_platform_keys = set((example_raw.get("platform") or {}).keys())
    runtime_a = tmp_path / "runtime_a"
    toml_path = tmp_path / "settings.toml"
    toml_path.write_text(
        f"""
[paths]
runtime_dir = "{runtime_a.as_posix()}"

[platform]
enabled = true
persist_login = true
login_ttl_hours = 12
headers_timeout_seconds = 45
read_timeout_seconds = 900
total_timeout_seconds = 1200
max_stream_bytes = 32000000
retries = 1
retry_backoff_seconds = 3
trust_env = true
org_id = "should-be-stripped"
curl = "should-be-stripped"
""",
        encoding="utf-8",
    )
    loaded = load_settings(toml_path)
    platform = loaded["platform"]
    assert example_platform_keys <= set(platform.keys())
    assert platform["enabled"] is True
    assert platform["persist_login"] is True
    assert platform["login_ttl_hours"] == 12
    assert platform["headers_timeout_seconds"] == 45
    assert platform["read_timeout_seconds"] == 900
    assert platform["total_timeout_seconds"] == 1200
    assert platform["max_stream_bytes"] == 32_000_000
    assert platform["retries"] == 1
    assert platform["retry_backoff_seconds"] == 3
    assert platform["trust_env"] is True
    assert "org_id" not in platform and "curl" not in platform

    # 2. 通过 load_settings() -> bootstrap() 验证双槽位持久化路径、TTL、落盘与重启恢复
    monkeypatch.setattr(api, "_STATE", {})
    st = api.bootstrap(loaded)
    assert st["credential_store"].path == runtime_a / SAVED_CREDENTIALS_FILE
    assert st["workbench_auths"]["primary"].sessions_path == runtime_a / PERSISTENCE_FILE
    assert st["workbench_auths"]["secondary"].sessions_path == runtime_a / "workbench_login_b.json"
    assert st["workbench_auths"]["primary"].ttl_seconds == 12 * 3600
    assert st["workbench_auths"]["secondary"].ttl_seconds == 12 * 3600

    client = TestClient(app, base_url="http://127.0.0.1:8765")
    _attach_login("primary", account_label="Alice", mobile="13800000001", org_id="org-A")
    _attach_login("secondary", account_label="Bob", mobile="13900000002", org_id="org-B")
    _login(client, "primary", account="13800000001", password="secret-A")
    _login(client, "secondary", account="13900000002", password="secret-B")

    for fname in (SAVED_CREDENTIALS_FILE, PERSISTENCE_FILE, "workbench_login_b.json"):
        fpath = runtime_a / fname
        assert fpath.exists(), f"{fname} 未落盘"
        assert (fpath.stat().st_mode & 0o777) == 0o600

    # 模拟服务重启 + 新浏览器 Cookie 丢失：双槽均应自动恢复登录态，并保留本地已存密码状态
    monkeypatch.setattr(api, "_STATE", {})
    api.bootstrap(load_settings(toml_path))
    fresh = TestClient(app, base_url="http://127.0.0.1:8765")
    restored = fresh.get("/api/platform/status").json()
    assert restored["slots"]["primary"]["connected"] is True
    assert restored["slots"]["primary"]["account_name"] == "Alice"
    assert restored["slots"]["primary"]["saved_account"]["account"] == "13800000001"
    assert restored["slots"]["primary"]["saved_account"]["has_saved_password"] is True
    assert restored["slots"]["secondary"]["connected"] is True
    assert restored["slots"]["secondary"]["account_name"] == "Bob"
    assert restored["slots"]["secondary"]["saved_account"]["account"] == "13900000002"
    assert restored["slots"]["secondary"]["saved_account"]["has_saved_password"] is True

    # 3. persist_login = false 与非法 login_ttl_hours 均按预期处理
    runtime_b = tmp_path / "runtime_b"
    toml_off = tmp_path / "settings_off.toml"
    toml_off.write_text(
        f"""
[paths]
runtime_dir = "{runtime_b.as_posix()}"

[platform]
enabled = true
persist_login = false
login_ttl_hours = -5
""",
        encoding="utf-8",
    )
    loaded_off = load_settings(toml_off)
    assert loaded_off["platform"]["persist_login"] is False
    monkeypatch.setattr(api, "_STATE", {})
    st_off = api.bootstrap(loaded_off)
    assert st_off["credential_store"].path is None
    assert st_off["workbench_auths"]["primary"].sessions_path is None
    assert st_off["workbench_auths"]["secondary"].sessions_path is None
    assert st_off["workbench_auths"]["primary"].ttl_seconds == AUTH_TTL
    assert st_off["workbench_auths"]["secondary"].ttl_seconds == AUTH_TTL

