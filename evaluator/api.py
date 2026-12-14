# -*- coding: utf-8 -*-
"""评测 REST API。"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from evaluator.adhoc import (
    FALLBACK_CASE_ID,
    build_adhoc_contracts,
    fallback_contract,
    is_adhoc_case,
)
from evaluator.agent_client import client_from_settings
from evaluator.contract_loader import load_contracts
from evaluator.exporter import export_html, export_json, export_xlsx
from evaluator.golden_loader import business_verified_ids, merge_golden
from evaluator.llm_client import LlmEvaluator
from evaluator.models import CaseContract, RunStatus, RunSummary
from evaluator.orchestrator import Orchestrator
from evaluator.paths import configure_paths, ensure_runtime, golden_dir, runs_dir, runtime_dir
from evaluator.platform_session import (
    PlatformConnection,
    PlatformSessionError,
    workbench_task_url,
)
from evaluator.repository import Repository
from evaluator.report_evaluation import CHECK_LABELS, EXPORT_CASE_ID, SOURCE_CASE_ID, report_catalog
from evaluator.run_context import build_run_context
from evaluator.settings import db_password, load_settings
from evaluator.sql_executor import SqlExecutor, make_pg_connector
from evaluator.session_guard import SessionGuard
from evaluator.verdict import case_judgment, headline_from_metrics, normalize_manual_verdict, parse_threshold
from evaluator.workbench_auth import (
    AUTH_COOKIE,
    AUTH_TTL,
    PERSISTENCE_FILE,
    WorkbenchAuthError,
    WorkbenchAuthorization,
)

router = APIRouter()
_STATE: Dict[str, Any] = {}
_LOCK = threading.Lock()
_LIVE_LOCK = threading.Lock()


class CreateRunBody(BaseModel):
    case_ids: Optional[List[str]] = None
    report_case_ids: Optional[List[str]] = None
    numeric_only: bool = True
    anchor_time: Optional[str] = None
    agent_name: Optional[str] = None
    consistency_threshold: Optional[float] = None
    session_ref: Optional[UUID] = None
    # 临时题：在弹窗里直接粘贴的题目；命不中黄金题时套用 TMP-000 的 SQL 基准。
    adhoc_questions: Optional[List[str]] = None


def _contracts_by_id(st: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    st = st or state()
    return {c.case_id: c for c in st["contracts"]}


def _run_contracts(st: Dict[str, Any], run_id: str) -> Dict[str, Any]:
    """优先读批次快照：临时题不在全局目录里，只能从快照还原。"""
    snapshot = st["repo"].run_dir(run_id) / "contracts_snapshot.json"
    if snapshot.exists():
        try:
            payload = json.loads(snapshot.read_text(encoding="utf-8"))
            return {item["case_id"]: CaseContract.model_validate(item) for item in payload}
        except (OSError, ValueError, KeyError):
            pass
    return _contracts_by_id(st)


def bootstrap(settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    settings = settings or load_settings()
    configure_paths(settings)
    ensure_runtime()
    repo = Repository()
    contracts = load_contracts()
    # 黄金集末尾的占位题：golden_builder 重新生成后仍保证存在，用来给临时题提供基准。
    if not any(c.case_id == FALLBACK_CASE_ID for c in contracts):
        contracts = [*contracts, fallback_contract()]
    # 缺黄金集时降级启动（健康检查显示 golden: missing）。
    try:
        golden = merge_golden()
    except FileNotFoundError:
        golden = {"meta": {}, "cases": [], "excel_count": 0}
    platform_cfg = settings.get("platform") or {}
    login_sessions_path = runtime_dir() / PERSISTENCE_FILE if platform_cfg.get("persist_login") else None
    _STATE.update(
        {
            "settings": settings,
            "repo": repo,
            "contracts": contracts,
            "golden": golden,
            "orchestrators": {},
            "workbench_auth": WorkbenchAuthorization(
                trust_env=bool(platform_cfg.get("trust_env")),
                sessions_path=login_sessions_path,
                ttl_seconds=int(float(platform_cfg.get("login_ttl_hours") or AUTH_TTL / 3600) * 3600),
            ),
        }
    )
    return _STATE


def state() -> Dict[str, Any]:
    if not _STATE:
        bootstrap()
    return _STATE


def _error(code: str, message: str, status: int = 400):
    raise HTTPException(status_code=status, detail={"code": code, "message": message})


def _platform_error(exc: PlatformSessionError):
    _error(exc.code, str(exc), exc.status)


def _browser_key(request):
    return request.cookies.get(AUTH_COOKIE) if request else None


def _platform_config(st):
    config = st["settings"].get("platform") or {}
    if not config.get("enabled"):
        _error("platform_disabled", "当前未启用业务平台流式接口")
    return config


def _platform_connection(st, request):
    config = _platform_config(st)
    identity = st["workbench_auth"].identity(_browser_key(request))
    if not identity:
        _error("platform_auth_required", "请先在测评首页登录业务平台账号", 401)
    return PlatformConnection(config, identity)


def _test_session(st, connection, ref):
    session = st["repo"].get_platform_session(ref.hex)
    if not session or not session["task_id"] or session["profile_id"] != connection.profile_id:
        _error("platform_session_not_found", "测试会话不存在或尚未就绪，请新建测试会话", 404)
    return session


def _session_guard(st, session):
    return SessionGuard(st["repo"].runs_dir.parent / "session_guards", f"test-session:{session['ref']}")


def _require_json(request):
    if (request.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json"
            or request.headers.get("sec-fetch-site") == "cross-site"):
        _error("platform_json_required", "请从测评页发送同源 JSON 请求", 415)


def _local_origin(request):
    url = request.url
    if (url.scheme not in {"http", "https"} or url.hostname not in {"127.0.0.1", "localhost", "::1"}
            or url.username is not None):
        _error("platform_local_only", "请从本机测评地址打开首页")
    return f"{url.scheme}://{url.netloc}"


@router.get("/api/platform/auth/captcha")
def workbench_login_captcha(request: Request):
    _local_origin(request)
    st = state()
    _platform_config(st)
    try:
        challenge_id, image = st["workbench_auth"].begin_password_login()
    except WorkbenchAuthError as exc:
        _error(exc.code, str(exc), exc.status)
    return JSONResponse({"challenge_id": challenge_id, "image": image}, headers={"Cache-Control": "no-store"})


@router.post("/api/platform/auth/login")
async def login_workbench_account(request: Request):
    _require_json(request)
    origin = _local_origin(request)
    st = state()
    _platform_config(st)
    try:
        raw = await request.body()
        if not 0 < len(raw) <= 8192:
            raise ValueError
        body = json.loads(raw)
        fields = ("challenge_id", "account", "password", "verification_code")
        if not isinstance(body, dict) or set(body) != set(fields) or not all(isinstance(body[key], str) for key in fields):
            raise ValueError
    except (ValueError, UnicodeError, json.JSONDecodeError):
        _error("platform_login_invalid", "请输入有效的账号、密码和验证码", 400)
    try:
        key = st["workbench_auth"].password_login(
            body["challenge_id"], body["account"], body["password"], body["verification_code"]
        )
    except WorkbenchAuthError as exc:
        _error(exc.code, str(exc), exc.status)
    previous_key = _browser_key(request)
    if previous_key and previous_key != key:
        st["workbench_auth"].logout(previous_key)
    response = JSONResponse({"connected": True}, headers={"Cache-Control": "no-store"})
    response.delete_cookie(AUTH_COOKIE, path="/api")
    response.set_cookie(
        AUTH_COOKIE,
        key,
        max_age=st["workbench_auth"].remaining_ttl(key),
        path="/api",
        httponly=True,
        samesite="lax",
        secure=origin.startswith("https:"),
    )
    return response


@router.post("/api/platform/auth/logout")
def logout_workbench_account(request: Request):
    _require_json(request)
    st = state()
    _platform_config(st)
    st["workbench_auth"].logout(_browser_key(request))
    response = JSONResponse({"connected": False}, headers={"Cache-Control": "no-store"})
    response.delete_cookie(AUTH_COOKIE, path="/api")
    return response


@router.get("/api/health")
def health() -> Dict[str, Any]:
    st = state()
    settings = st["settings"]
    repo: Repository = st["repo"]
    golden_ok = (golden_dir() / "golden_dataset.json").exists()
    storage_ok = repo.db_path.parent.exists()
    db_cfg = settings.get("database") or {}
    db_status = "skipped"
    if db_cfg.get("user") and db_password(settings):
        try:
            conn = make_pg_connector(settings, db_password(settings))()
            conn.close()
            db_status = "ok"
        except Exception as exc:
            db_status = f"error: {type(exc).__name__}"
    agent_cfg = settings.get("agent") or {}
    agent_status = "stream_configured" if (settings.get("platform") or {}).get("enabled") else "configured" if agent_cfg.get("url") else "not_configured"
    llm_cfg = settings.get("evaluator_llm") or {}
    if not llm_cfg.get("enabled", False):
        llm_status = "disabled"
    elif all(str(llm_cfg.get(key) or "").strip() for key in ("base_url", "model", "api_key")):
        llm_status = "configured"
    else:
        llm_status = "not_configured"
    return {
        "status": "ok",
        "golden": "ok" if golden_ok else "missing",
        "storage": "ok" if storage_ok else "missing",
        "database": db_status,
        "agent": agent_status,
        "evaluator_llm": llm_status,
        "contracts": len(st["contracts"]),
    }


@router.get("/api/catalog")
def catalog() -> Dict[str, Any]:
    st = state()
    contracts = st["contracts"]
    verified = business_verified_ids(st.get("golden") or {})
    return {
        "total": len(contracts),
        "numeric": sum(1 for c in contracts if c.numeric_evaluable),
        "verified": sum(1 for c in contracts if c.case_id in verified),
        "cases": [
            {
                "case_id": c.case_id,
                "question": c.question,
                "scene_big": c.scene_big,
                "result_type": c.result_type,
                "numeric_evaluable": c.numeric_evaluable,
                "realtime_ready": c.realtime_ready,
                "business_verified": c.case_id in verified,
            }
            for c in contracts
        ],
    }


def _refresh_headline(repo, run_id, contracts) -> Dict[str, Any]:
    from evaluator.evaluation_metrics import run_evaluation_metrics
    metrics = run_evaluation_metrics(repo, run_id, contracts)
    repo.save_headline_metrics(run_id, headline_from_metrics(metrics))
    return metrics


@router.get("/api/runs")
def list_runs() -> Dict[str, Any]:
    runs = state()["repo"].list_runs()
    for run in runs:
        summary = run.get("summary") or {}
        headline = summary.get("headline_metrics") or {}
        if headline:
            summary["case_pass_rate"] = headline.get("pass_rate")
            summary["numeric_accuracy"] = headline.get("accuracy")
            summary["assessability_rate"] = headline.get("assessability")
        run["summary"] = summary
    return {"runs": runs}


@router.post("/api/runs")
def create_run(body: CreateRunBody, request: Request = None) -> Dict[str, Any]:
    st = state()
    settings = st["settings"]
    if body.anchor_time:
        _error("live_anchor_managed", "真实接口不接收历史时钟参数，实时批次必须使用当前时间")
    report_run = body.report_case_ids is not None
    report_contracts = []
    if report_run:
        if body.case_ids is not None or body.adhoc_questions is not None:
            _error("mixed_report_run", "请单独选择报告评测题")
        if not (settings.get("platform") or {}).get("enabled"):
            _error("report_platform_required", "报告评测需要支持多轮对话的业务工作台连接")
        catalog = report_catalog()
        chosen = set(body.report_case_ids)
        if not chosen or chosen - {contract.case_id for contract in catalog}:
            _error("invalid_report_cases", "至少选择一道有效的报告评测题")
        if EXPORT_CASE_ID in chosen:
            chosen.add(SOURCE_CASE_ID)
        report_contracts = [contract for contract in catalog if contract.case_id in chosen]
    agent_name = body.agent_name or "water-loss-agent"
    try:
        threshold = parse_threshold(body.consistency_threshold) if body.consistency_threshold is not None else 1.0
    except (TypeError, ValueError) as exc:
        _error("invalid_threshold", str(exc))
    try:
        adhoc = build_adhoc_contracts(body.adhoc_questions, st["contracts"]) if body.adhoc_questions is not None else None
    except ValueError as exc:
        _error("invalid_adhoc_questions", str(exc))
    run_contracts = report_contracts or adhoc or st["contracts"]
    llm_evaluator = LlmEvaluator(settings.get("evaluator_llm") or {})
    ctx = build_run_context(
        datetime.now(timezone.utc),
        timezone_name=(settings.get("app") or {}).get("timezone") or "Asia/Shanghai",
        agent_name=agent_name,
        latest_periods={},
    )
    ctx = ctx.model_copy(update={"consistency_threshold": threshold})
    case_ids = [c.case_id for c in adhoc] if adhoc else body.case_ids
    if report_run:
        case_ids = [contract.case_id for contract in report_contracts]
    password = db_password(settings)
    if not report_run and (not password or not (settings.get("database") or {}).get("user")):
        _error("database_not_configured", "实时测评需要配置数据库账号与密码，不会使用历史黄金结果代替")
    connection = None
    session = None
    model_code = ""
    if (settings.get("platform") or {}).get("enabled"):
        if request:
            _require_json(request)
        browser_key = _browser_key(request)
        connection = _platform_connection(st, request)
        if not body.session_ref:
            _error("platform_session_required", "请先新建测试会话")
        session = _test_session(st, connection, body.session_ref)
        try:
            model_code = connection.fetch_model_code()
        except PlatformSessionError as exc:
            if exc.code == "platform_auth_expired":
                st["workbench_auth"].discard(_browser_key(request))
            _platform_error(exc)
    elif body.session_ref is not None:
        _error("platform_disabled", "当前未启用业务平台流式接口")

    def bind_session(session_id):
        try:
            st["repo"].bind_platform_session(session["ref"], session_id)
        except sqlite3.IntegrityError:
            raise ValueError("SESSION_MISMATCH") from None

    client = client_from_settings(settings, platform_session=session, identity=connection.identity if connection else None,
                                  on_session_created=bind_session if session else None, model_code=model_code)
    if getattr(client, "sequential", False):
        if not client.ready_to_ask():
            _error("platform_not_configured", "请先准备测评会话")
        if not case_ids:
            case_ids = [
                c.case_id for c in st["contracts"]
                if c.numeric_evaluable and c.realtime_ready and not is_adhoc_case(c.case_id)
            ][:10]
    elif not client.url:
        _error("agent_not_configured", "智能体接口未配置")
    if report_run:
        client.retries = 0
        connector = executor = None
    else:
        connector = make_pg_connector(settings, password)
        executor = SqlExecutor(
            connect=connector,
            timeout_seconds=int((settings.get("database") or {}).get("timeout_seconds") or 30),
            max_rows=int((settings.get("database") or {}).get("max_rows") or 5000),
        )

    known_ids = {c.case_id for c in run_contracts}
    if adhoc is None and case_ids and (len(set(case_ids)) != len(case_ids) or set(case_ids) - known_ids):
        _error("invalid_case_ids", "题号必须存在且不能重复")
    guard = None
    if not _LIVE_LOCK.acquire(blocking=False):
        _error("live_run_active", "已有实时测评正在运行", 409)
    try:
        # Fail before sending the first question when SQL cannot connect.
        if connector:
            try:
                connector().close()
            except Exception as exc:
                _error("database_preflight_failed", f"数据库连接预检失败：{type(exc).__name__}")
        if getattr(client, "sequential", False):
            lease = _session_guard(st, session)
            try:
                lease.acquire(ctx.run_id)
            except FileExistsError:
                _error("session_unconfirmed", "本会话上次执行状态待确认，请在网页确认任务结束后解除暂停", 409)
            guard = lease
            if st["workbench_auth"].identity(browser_key) != connection.identity:
                _error("platform_auth_required", "智能体账号已变更，请在首页重新连接后发问", 401)
            current_session = _test_session(st, connection, body.session_ref)
            if current_session["retired"]:
                _error("platform_session_retired", "原会话的首次发问未取得会话 ID，请新建测试会话", 409)
            client.session_id = current_session["session_id"] or ""
        orch = Orchestrator(
            repo=st["repo"],
            contracts=run_contracts,
            agent_client=client,
            sql_executor=executor,
            llm_evaluator=llm_evaluator,
            concurrency=int((settings.get("agent") or {}).get("concurrency") or 3),
            enable_watermark=bool((settings.get("watermark") or {}).get("enabled", True)),
            timestamp_columns=(settings.get("watermark") or {}).get("timestamp_columns"),
        )
        if session:
            st["repo"].write_json(ctx.run_id, "platform_session.json", {"ref": session["ref"], "task_id": client.task_id})
        st["repo"].create_run(RunSummary(run_id=ctx.run_id, status=RunStatus.PENDING,
                                        anchor_time=ctx.anchor_time.isoformat(), agent_name=agent_name,
                                        consistency_threshold=threshold))

        def _job():
            completed = False
            try:
                orch.start_run(ctx, case_ids, include_non_numeric=not body.numeric_only)
                completed = not getattr(client, "uncertain", orch.session_blocked)
            except Exception:
                pass
            finally:
                try:
                    if guard:
                        if client.authorization_expired:
                            st["workbench_auth"].discard(browser_key)
                        if completed:
                            guard.release()
                finally:
                    _LIVE_LOCK.release()
                    if hasattr(client, "close"):
                        client.close()

        job = threading.Thread(target=_job, daemon=True)
        with _LOCK:
            st["orchestrators"][ctx.run_id] = orch
            st.setdefault("jobs", {})[ctx.run_id] = job
        job.start()
    except Exception:
        try:
            if guard:
                guard.release()
        finally:
            _LIVE_LOCK.release()
            if hasattr(client, "close"):
                client.close()
        raise
    return {"run_id": ctx.run_id, "status": "RUNNING", "anchor_time": ctx.anchor_time.isoformat()}


@router.get("/api/report-cases")
def list_report_cases():
    return {"cases": [
        {"case_id": contract.case_id, "question": contract.question, "source_case_id": contract.report_spec.source_case_id}
        for contract in report_catalog()
    ]}


@router.get("/api/platform/status")
def platform_status(request: Request, session_ref: Optional[UUID] = None):
    st = state()
    cfg = st["settings"].get("platform") or {}
    enabled = bool(cfg.get("enabled"))
    password_login_available = enabled
    auth = st["workbench_auth"]
    browser_key = _browser_key(request)
    identity = auth.identity(browser_key) if password_login_available else None
    restored_key = None
    if identity is None and enabled and request.headers.get("sec-fetch-site") != "cross-site":
        restored = auth.restore()
        if restored:
            restored_key, identity = restored
    selected = None
    pending = []
    if identity:
        connection = PlatformConnection(cfg, identity)
        sessions = st["repo"].list_platform_sessions(connection.profile_id)
        target = session_ref.hex if session_ref is not None else None
        for session in sessions:
            guard = _session_guard(st, session)
            blocked = guard.blocked()
            if session["ref"] == target and not session.get("retired"):
                selected = {
                    "ref": target,
                    "task_id": session["task_id"],
                    "workbench_url": workbench_task_url(session["task_id"], session["session_id"]),
                    "blocked": blocked,
                    "awaiting_first_question": not session["session_id"],
                }
            if blocked:
                pending.append({"ref": session["ref"], "session_id": session["session_id"],
                                "task_id": session["task_id"], "run_id": guard.run_id()})
    response = JSONResponse({"enabled": enabled, "password_login_available": password_login_available,
                             "connected": identity is not None,
                             "account_name": (identity.account_name or identity.user_id) if identity else None,
                             "selected_session": selected, "pending_sessions": pending,
                             "database_credentials_configured": bool(db_password(st["settings"])),
                             "active": _LIVE_LOCK.locked(), "blocked": bool(selected and selected["blocked"])},
                            headers={"Cache-Control": "no-store"})
    if restored_key:
        response.set_cookie(
            AUTH_COOKIE,
            restored_key,
            max_age=auth.remaining_ttl(restored_key),
            path="/api",
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
        )
    return response


class CreatePlatformSessionBody(BaseModel):
    request_id: UUID


@router.post("/api/platform/sessions")
def create_platform_session(body: CreatePlatformSessionBody, request: Request):
    _require_json(request)
    st = state()
    repo = st["repo"]
    connection = _platform_connection(st, request)
    ref = body.request_id.hex
    if not _LIVE_LOCK.acquire(blocking=False):
        _error("live_run_active", "已有测试会话创建或实时测评正在运行", 409)
    try:
        if st["workbench_auth"].identity(_browser_key(request)) != connection.identity:
            _error("platform_auth_required", "智能体账号已变更，请在首页重新连接后再试", 401)
        existing = repo.get_platform_session(ref)
        if existing:
            if existing["profile_id"] != connection.profile_id:
                _error("platform_session_not_found", "测试会话不属于当前账号，请新建测试会话", 404)
            if existing["retired"]:
                _error("platform_session_retired", "原会话的首次发问未取得会话 ID，请新建测试会话", 409)
            if existing["task_id"]:
                return {"ref": ref, "status": "ready"}
            _error("platform_creation_unconfirmed", "上一次任务创建结果待确认，请新建测试会话", 409)
        try:
            if not repo.reserve_platform_session(ref, connection.profile_id):
                _error("platform_creation_duplicate", "测试会话标识已存在，请重试", 409)
            task_id = connection.create_task()
        except PlatformSessionError as exc:
            if exc.code == "platform_auth_expired":
                st["workbench_auth"].discard(_browser_key(request))
            if exc.uncertain:
                _error("platform_creation_uncertain", str(exc), 502)
            repo.discard_platform_reservation(ref)
            _platform_error(exc)
        except Exception:
            repo.discard_platform_reservation(ref)
            raise
        repo.finish_platform_session(ref, task_id)
        return {"ref": ref, "status": "ready"}
    finally:
        _LIVE_LOCK.release()


class ConfirmIdleBody(BaseModel):
    confirmed_idle: bool = False
    session_ref: UUID
    run_id: Optional[str] = None


@router.post("/api/platform/confirm-idle")
def confirm_session_idle(body: ConfirmIdleBody, request: Request):
    _require_json(request)
    if not body.confirmed_idle:
        _error("confirmation_required", "需要人工确认网页会话任务已结束")
    if not _LIVE_LOCK.acquire(blocking=False):
        _error("live_run_active", "测评仍在运行", 409)
    try:
        st = state()
        connection = _platform_connection(st, request)
        session = _test_session(st, connection, body.session_ref)
        guard = _session_guard(st, session)
        if guard.blocked():
            if guard.run_id() != body.run_id:
                _error("platform_session_changed", "该会话的待确认批次已变化，请刷新后重新核对", 409)
            if not session["session_id"]:
                st["repo"].retire_platform_session(session["ref"])
            guard.release()
    finally:
        _LIVE_LOCK.release()
    return {"ok": True}


@router.get("/api/runs/{run_id}")
def get_run(run_id: str) -> Dict[str, Any]:
    st = state()
    run = st["repo"].get_run(run_id)
    if not run:
        _error("not_found", "run not found", 404)
    binding = st["repo"].run_dir(run_id) / "platform_session.json"
    if binding.is_file():
        session_binding = json.loads(binding.read_text(encoding="utf-8"))
        session = st["repo"].get_platform_session(session_binding["ref"])
        run["platform_session"] = {**session_binding, "name": f"测评-{session_binding['ref'][:8]}",
                                   "session_id": session["session_id"] if session else None}
    from evaluator.evaluation_metrics import run_evaluation_metrics
    metrics = run_evaluation_metrics(st["repo"], run_id, list(_contracts_by_id(st).values()))
    run["evaluation_metrics"] = metrics
    if run.get("status") in {"COMPLETED", "INTERRUPTED", "FAILED"}:
        st["repo"].save_headline_metrics(run_id, headline_from_metrics(metrics))
    return run


@router.get("/api/runs/{run_id}/progress")
def get_progress(run_id: str) -> Dict[str, Any]:
    st = state()
    orch = st["orchestrators"].get(run_id)
    if orch:
        return orch.get_progress(run_id)
    run = st["repo"].get_run(run_id)
    if not run:
        _error("not_found", "run not found", 404)
    summary = run.get("summary") or {}
    finished = [item["case_id"] for item in st["repo"].list_cases(run_id)]
    queue = []
    snapshot = st["repo"].run_dir(run_id) / "contracts_snapshot.json"
    if snapshot.exists():
        import json
        queue = [item["case_id"] for item in json.loads(snapshot.read_text(encoding="utf-8"))]
    pending = [case_id for case_id in queue if case_id not in finished]
    current = pending[0] if pending else None
    current_question = None
    if current:
        contract = _run_contracts(st, run_id).get(current)
        current_question = contract.question if contract else None
    return {
        "done": len(finished) if run.get("status") == "RUNNING" else summary.get("progress_done"),
        "total": summary.get("progress_total") or len(queue),
        "status": run.get("status"),
        "current": current,
        "current_index": len(finished) + 1 if pending else None,
        "current_question": current_question,
        "active_cases": [],
        "queue": queue,
        "finished": finished,
        "pending": pending[1:] if pending else [],
    }


@router.get("/api/runs/{run_id}/cases")
def list_cases(
    run_id: str,
    scene: Optional[str] = None,
    status: Optional[str] = None,
    result_type: Optional[str] = None,
    error_type: Optional[str] = None,
    q: Optional[str] = None,
) -> Dict[str, Any]:
    st = state()
    items = st["repo"].list_cases(run_id)
    contracts = _run_contracts(st, run_id)
    from evaluator.evaluation_metrics import run_evaluation_metrics
    judgments = (run_evaluation_metrics(st["repo"], run_id, list(contracts.values())).get("case_judgments") or {})
    out = []
    for item in items:
        contract = contracts.get(item["case_id"])
        row = dict(item)
        row["question"] = contract.question if contract else ""
        row["scene_big"] = contract.scene_big if contract else ""
        row["result_type"] = contract.result_type if contract else ""
        row.update(judgments.get(item["case_id"]) or {})
        if scene and row["scene_big"] != scene:
            continue
        if status and row.get("final_verdict") != status and row.get("status") != status:
            continue
        if result_type and row["result_type"] != result_type:
            continue
        if error_type and error_type not in (row.get("error_types") or []):
            continue
        if q and q.lower() not in (row["case_id"] + row["question"]).lower():
            continue
        out.append(row)
    return {"cases": out}


@router.get("/api/runs/{run_id}/cases/{case_id}")
def get_case(run_id: str, case_id: str) -> Dict[str, Any]:
    detail = state()["repo"].load_case_detail(run_id, case_id)
    if not detail:
        _error("not_found", "case not found", 404)
    ids = [c["case_id"] for c in state()["repo"].list_cases(run_id)]
    idx = ids.index(case_id) if case_id in ids else -1
    detail["prev_case_id"] = ids[idx - 1] if idx > 0 else None
    detail["next_case_id"] = ids[idx + 1] if 0 <= idx < len(ids) - 1 else None
    contract = _run_contracts(state(), run_id).get(case_id)
    if contract:
        detail["contract"] = contract.model_dump(mode="json")
        if contract.report_spec:
            detail["report_check_labels"] = CHECK_LABELS
            binding = state()["repo"].run_dir(run_id) / "platform_session.json"
            if binding.is_file():
                session_ref = json.loads(binding.read_text(encoding="utf-8"))["ref"]
                session = state()["repo"].get_platform_session(session_ref)
                if session and session.get("task_id"):
                    detail["report_workbench_url"] = workbench_task_url(session["task_id"], session.get("session_id"))
    process = detail.get("process")
    if isinstance(process, dict):
        # 过程评测是展示性结论，按当前规则重算，避免旧存档里的过时措辞一直挂着。
        from evaluator.process_review import review_from_process
        detail["process"]["review"] = review_from_process(
            process,
            str((detail.get("agent_answer") or {}).get("text") or ""),
            (detail.get("result") or {}).get("agent_timings") or {},
        )
    from evaluator.verdict import case_judgment
    detail["judgment"] = case_judgment(
        detail.get("report_evaluation") or detail.get("llm_evaluation"),
        manual_verdict=detail.get("manual_verdict") or (detail.get("review") or {}).get("verdict"),
    )
    return detail


class VerdictBody(BaseModel):
    verdict: Optional[str] = None
    note: str = ""
    reason_code: Optional[str] = None
    dimensions: List[str] = []
    evidence: str = ""


class SqlRecheckBody(BaseModel):
    params: Optional[Dict[str, Any]] = None


@router.post("/api/runs/{run_id}/cases/{case_id}/sql-recheck")
def sql_recheck(run_id: str, case_id: str, body: SqlRecheckBody):
    from evaluator.sql_recheck import recheck_sql
    st = state()
    if not st["repo"].load_case_detail(run_id, case_id):
        _error("not_found", "case not found", 404)
    contract = _run_contracts(st, run_id).get(case_id)
    if contract and contract.report_spec:
        _error("report_sql_unavailable", "报告题使用正文与产物核验")
    if not db_password(st["settings"]):
        _error("database_not_configured", "数据库未配置")
    db_cfg = st["settings"].get("database") or {}
    executor = SqlExecutor(
        connect=make_pg_connector(st["settings"], db_password(st["settings"])),
        timeout_seconds=int(db_cfg.get("timeout_seconds") or 30),
        max_rows=int(db_cfg.get("max_rows") or 5000),
    )
    try:
        return recheck_sql(st["repo"], run_id, case_id, executor, body.params)
    except ValueError as exc:
        _error("invalid_recheck", str(exc))


@router.post("/api/runs/{run_id}/cases/{case_id}/verdict")
def set_verdict(run_id: str, case_id: str, body: VerdictBody) -> Dict[str, Any]:
    st = state()
    if not st["repo"].get_run(run_id):
        _error("not_found", "run not found", 404)
    detail = st["repo"].load_case_detail(run_id, case_id)
    if not detail:
        _error("not_found", "case not found", 404)
    try:
        verdict = normalize_manual_verdict(body.verdict)
    except ValueError as exc:
        _error("invalid_verdict", str(exc))
    st["repo"].save_verdict(run_id, case_id, verdict, body.note)
    annotation = None
    if verdict and body.reason_code:
        from evaluator.annotations import append_annotation

        artifact = detail.get("report_evaluation") or detail.get("llm_evaluation") or {}
        auto_verdict = case_judgment(artifact).get("auto_verdict") or ""
        if verdict != auto_verdict:
            try:
                annotation = append_annotation(
                    run_id=run_id,
                    case_id=case_id,
                    auto_verdict=auto_verdict,
                    manual_verdict=verdict,
                    reason_code=body.reason_code,
                    dimensions=body.dimensions,
                    note=body.note,
                    evidence=body.evidence,
                    prompt_version=str(artifact.get("prompt_version") or ""),
                    model=str(artifact.get("model") or ""),
                )
            except ValueError as exc:
                _error("invalid_annotation", str(exc))
    metrics = _refresh_headline(st["repo"], run_id, st["contracts"])
    return {
        "ok": True,
        "verdict": verdict,
        "note": body.note,
        "annotation": annotation,
        "judgment": (metrics.get("case_judgments") or {}).get(case_id),
        "headline": metrics.get("headline"),
    }


@router.get("/api/runs/{run_id}/cases/{case_id}/annotations")
def case_annotations(run_id: str, case_id: str) -> Dict[str, Any]:
    st = state()
    if not any(row.get("case_id") == case_id for row in st["repo"].list_cases(run_id)):
        _error("not_found", "case not found", 404)
    from evaluator.annotations import for_case, load_annotations

    rows = for_case(load_annotations(), run_id, case_id)
    return {"annotations": rows, "latest": rows[0] if rows else None}


@router.get("/api/annotations/summary")
def annotations_summary(run_id: Optional[str] = None) -> Dict[str, Any]:
    from evaluator.annotations import load_annotations, summarize

    return summarize(load_annotations(), run_id)


def _export_stamp(run: Dict[str, Any], timezone_name: str = "Asia/Shanghai") -> str:
    """导出文件名里的日期编号：优先批次开始时间，其次锚点时间，最后当前时刻。

    用批次时间而不是导出时刻，导出同一批次始终得到同一个名字，不会在 export
    目录里堆出一串同内容文件。
    """
    for key in ("started_at", "anchor_time"):
        raw = str(run.get(key) or "").strip()
        if not raw:
            continue
        try:
            moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone(timedelta(hours=8)))
        try:
            tz = ZoneInfo(timezone_name)
        except Exception:
            tz = timezone(timedelta(hours=8))
        return moment.astimezone(tz).strftime("%Y%m%d_%H%M")
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d_%H%M")


@router.get("/api/runs/{run_id}/export")
def export_run(run_id: str, format: str = Query("json")):
    repo: Repository = state()["repo"]
    run = repo.get_run(run_id)
    if not run:
        _error("not_found", "run not found", 404)
    export_dir = runs_dir() / run_id / "export"
    export_dir.mkdir(parents=True, exist_ok=True)
    timezone_name = str((run.get("summary") or {}).get("timezone") or "Asia/Shanghai")
    stamp = _export_stamp(run, timezone_name)
    fmt = format.lower()
    if fmt == "json":
        path = export_json(repo, run_id, export_dir / f"report_{stamp}.json")
        media = "application/json"
    elif fmt in {"xlsx", "csv", "excel"}:
        path = export_xlsx(repo, run_id, export_dir / f"report_{stamp}.xlsx")
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif fmt == "html":
        path = export_html(repo, run_id, export_dir / f"report_{stamp}.html")
        media = "text/html"
    else:
        _error("invalid_format", "format 必须是 json / xlsx / html")
    return FileResponse(path, media_type=media, filename=path.name)
