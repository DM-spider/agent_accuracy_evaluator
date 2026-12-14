# -*- coding: utf-8 -*-
"""评测 REST API。"""
from __future__ import annotations

import base64
import binascii
import json
import math
import sqlite3
import threading
from contextlib import ExitStack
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
from evaluator.csv_snapshot_importer import (
    CsvImportError,
    MAX_CSV_BYTES as MAX_REFERENCE_CSV_BYTES,
    SAFE_ID_RE,
    import_usage_csv,
    list_reference_sets,
    load_reference_set,
)
from evaluator.dual_evaluation import dual_case_judgment
from evaluator.evaluation_metrics import dual_side_completed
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
from evaluator.reference_providers import ReferenceProviderError, build_reference_provider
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
    SAVED_CREDENTIALS_FILE,
    SavedCredentialStore,
    WorkbenchAuthError,
    WorkbenchAuthorization,
    normalize_slot,
    slot_config,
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
    run_mode: str = "sql_benchmark"
    # 单智能体模式的被测平台槽位；缺省仍为平台 A，保持旧请求兼容。
    platform_slot: Optional[str] = None
    # 单智能体使用平台 B 时可指定目标智能体模板；缺省读取已保存模板偏好。
    template_id: Optional[str] = None
    # 数据基准来源：sql（旧路径）/ snapshot（CSV 冻结参考集）/ cli（只读 CLI 协议）。
    reference_source: str = "sql"
    reference_set_id: Optional[str] = None
    secondary_session_ref: Optional[UUID] = None
    secondary_agent_name: Optional[str] = None
    secondary_template_id: Optional[str] = None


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
    run = st["repo"].get_run(run_id) or {}
    if (run.get("summary") or {}).get("reference_source") in {"snapshot", "cli"}:
        return {}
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
    persist_login = bool(platform_cfg.get("persist_login"))
    trust_env = bool(platform_cfg.get("trust_env"))
    raw_ttl_hours = platform_cfg.get("login_ttl_hours")
    try:
        ttl_hours = float(raw_ttl_hours) if raw_ttl_hours not in (None, "") else AUTH_TTL / 3600
    except (TypeError, ValueError, OverflowError):
        ttl_hours = AUTH_TTL / 3600
    duration = ttl_hours * 3600
    ttl_seconds = int(duration) if math.isfinite(duration) and 1 <= duration <= 2**53 else AUTH_TTL
    credential_store = SavedCredentialStore(
        runtime_dir() / SAVED_CREDENTIALS_FILE if persist_login else None
    )
    auth_a = WorkbenchAuthorization(
        slot="primary",
        trust_env=trust_env,
        sessions_path=runtime_dir() / PERSISTENCE_FILE if persist_login else None,
        ttl_seconds=ttl_seconds,
        credential_store=credential_store,
    )
    auth_b = WorkbenchAuthorization(
        slot="secondary",
        trust_env=trust_env,
        sessions_path=runtime_dir() / "workbench_login_b.json" if persist_login else None,
        ttl_seconds=ttl_seconds,
        credential_store=credential_store,
    )
    _STATE.update(
        {
            "settings": settings,
            "repo": repo,
            "contracts": contracts,
            "golden": golden,
            "orchestrators": {},
            "credential_store": credential_store,
            "workbench_auth": auth_a,
            "workbench_auths": {"primary": auth_a, "secondary": auth_b},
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


def _resolve_slot(slot: Optional[str]) -> str:
    try:
        return normalize_slot(slot)
    except ValueError:
        _error("invalid_platform_slot", f"无效的平台槽位：{slot}", 400)


def _slot_auth(st: Dict[str, Any], slot: str) -> WorkbenchAuthorization:
    auths = st.get("workbench_auths") or {}
    if slot == "primary":
        legacy = st.get("workbench_auth")
        if legacy is not None and auths.get("primary") is not legacy:
            return legacy
        return auths.get("primary") or legacy
    auth = auths.get(slot)
    if auth is None:
        _error("invalid_platform_slot", f"平台槽位未初始化：{slot}", 400)
    return auth


def _browser_key(request, slot: str = "primary"):
    if not request:
        return None
    return request.cookies.get(slot_config(slot).cookie_name)


def _effective_template_id(auth: WorkbenchAuthorization, slot: str, template_id: Optional[str] = None) -> str:
    if template_id is not None:
        return str(template_id).strip()
    if slot == "primary":
        return slot_config(slot).default_template_id
    return str(auth.saved_account_info().get("selected_template_id") or "").strip()


def _platform_config(st):
    config = st["settings"].get("platform") or {}
    if not config.get("enabled"):
        _error("platform_disabled", "当前未启用业务平台流式接口")
    return config


def _platform_connection(st, request, slot: str = "primary", template_id: Optional[str] = None):
    resolved_slot = _resolve_slot(slot)
    config = _platform_config(st)
    cfg = slot_config(resolved_slot)
    auth = _slot_auth(st, resolved_slot)
    identity = auth.identity(_browser_key(request, resolved_slot))
    if not identity:
        msg = "请先在测评首页登录业务平台账号" if resolved_slot == "primary" else "请先在测评首页登录智能体 B 业务平台账号"
        _error("platform_auth_required", msg, 401)
    effective_template = _effective_template_id(auth, resolved_slot, template_id)
    return PlatformConnection(
        config,
        identity,
        origin=cfg.origin,
        referer=cfg.referer,
        template_id=effective_template,
        slot=resolved_slot,
    )


def _test_session(st, connection, ref, *, allow_owner_match: bool = False):
    session = st["repo"].get_platform_session(ref.hex)
    if not session or not session["task_id"]:
        _error("platform_session_not_found", "测试会话不存在或尚未就绪，请新建测试会话", 404)
    same_profile = session["profile_id"] == connection.profile_id
    same_owner = bool(allow_owner_match and session.get("owner_key") and session["owner_key"] == connection.owner_key)
    if not (same_profile or same_owner):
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
def workbench_login_captcha(request: Request, slot: Optional[str] = Query(None)):
    _local_origin(request)
    resolved_slot = _resolve_slot(slot)
    st = state()
    _platform_config(st)
    auth = _slot_auth(st, resolved_slot)
    try:
        challenge_id, image = auth.begin_password_login()
    except WorkbenchAuthError as exc:
        _error(exc.code, str(exc), exc.status)
    return JSONResponse(
        {"challenge_id": challenge_id, "image": image, "slot": resolved_slot},
        headers={"Cache-Control": "no-store"},
    )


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
        required_fields = ("challenge_id", "account", "password", "verification_code")
        allowed_fields = set(required_fields) | {"slot", "use_saved_password", "remember_credentials"}
        if (not isinstance(body, dict)
                or not set(required_fields) <= set(body)
                or not set(body) <= allowed_fields
                or not all(isinstance(body[key], str) for key in required_fields)):
            raise ValueError
        if "slot" in body and body["slot"] is not None and not isinstance(body["slot"], str):
            raise ValueError
        if "use_saved_password" in body and not isinstance(body["use_saved_password"], bool):
            raise ValueError
        if "remember_credentials" in body and not isinstance(body["remember_credentials"], bool):
            raise ValueError
    except (ValueError, UnicodeError, json.JSONDecodeError):
        _error("platform_login_invalid", "请输入有效的账号、密码和验证码", 400)
    resolved_slot = _resolve_slot(body.get("slot"))
    auth = _slot_auth(st, resolved_slot)
    cfg = slot_config(resolved_slot)
    try:
        key = auth.password_login(
            body["challenge_id"],
            body["account"],
            body["password"],
            body["verification_code"],
            use_saved_password=bool(body.get("use_saved_password", False)),
            remember_credentials=bool(body.get("remember_credentials", True)),
        )
    except WorkbenchAuthError as exc:
        _error(exc.code, str(exc), exc.status)
    previous_key = _browser_key(request, resolved_slot)
    if previous_key and previous_key != key:
        auth.logout(previous_key)
    response = JSONResponse({"connected": True, "slot": resolved_slot}, headers={"Cache-Control": "no-store"})
    response.delete_cookie(cfg.cookie_name + "_logged_out", path="/api")
    response.set_cookie(
        cfg.cookie_name,
        key,
        max_age=auth.remaining_ttl(key),
        path="/api",
        httponly=True,
        samesite="lax",
        secure=origin.startswith("https:"),
    )
    return response


@router.post("/api/platform/auth/logout")
async def logout_workbench_account(request: Request):
    _require_json(request)
    st = state()
    _platform_config(st)
    raw = await request.body()
    if not raw:
        body: Dict[str, Any] = {}
    else:
        try:
            if len(raw) > 4096:
                raise ValueError
            body = json.loads(raw)
            if not isinstance(body, dict) or not set(body) <= {"slot", "clear_saved"}:
                raise ValueError
            if "slot" in body and body["slot"] is not None and not isinstance(body["slot"], str):
                raise ValueError
            if "clear_saved" in body and not isinstance(body["clear_saved"], bool):
                raise ValueError
        except (ValueError, UnicodeError, json.JSONDecodeError):
            _error("platform_logout_invalid", "无效的登出请求参数", 400)
    resolved_slot = _resolve_slot(body.get("slot"))
    auth = _slot_auth(st, resolved_slot)
    cfg = slot_config(resolved_slot)
    auth.logout(_browser_key(request, resolved_slot))
    if body.get("clear_saved", False):
        auth.clear_saved_credentials()
    response = JSONResponse({"connected": False, "slot": resolved_slot}, headers={"Cache-Control": "no-store"})
    response.delete_cookie(cfg.cookie_name, path="/api")
    # 显式退出与丢失 Cookie 不同，不能悄悄切换到另一浏览器的剩余账号。
    response.set_cookie(
        cfg.cookie_name + "_logged_out", "1", max_age=auth.ttl_seconds, path="/api",
        httponly=True, samesite="lax", secure=request.url.scheme == "https",
    )
    return response


class ClearSavedBody(BaseModel):
    slot: Optional[str] = "primary"


@router.post("/api/platform/auth/clear-saved")
def clear_saved_credentials(body: ClearSavedBody, request: Request):
    _require_json(request)
    st = state()
    _platform_config(st)
    resolved_slot = _resolve_slot(body.slot)
    auth = _slot_auth(st, resolved_slot)
    auth.clear_saved_credentials()
    return JSONResponse({"ok": True, "slot": resolved_slot}, headers={"Cache-Control": "no-store"})


@router.get("/api/platform/templates")
def list_platform_templates(request: Request, slot: Optional[str] = Query("secondary")):
    resolved_slot = _resolve_slot(slot)
    st = state()
    connection = _platform_connection(st, request, slot=resolved_slot)
    auth = _slot_auth(st, resolved_slot)
    try:
        templates = connection.list_templates()
    except PlatformSessionError as exc:
        if exc.code == "platform_auth_expired":
            auth.discard(_browser_key(request, resolved_slot))
        _platform_error(exc)
    info = auth.saved_account_info()
    return JSONResponse(
        {
            "slot": resolved_slot,
            "templates": templates,
            "selected_template_id": info["selected_template_id"],
            "selected_template_name": info["selected_template_name"],
        },
        headers={"Cache-Control": "no-store"},
    )


class SelectTemplateBody(BaseModel):
    slot: Optional[str] = "secondary"
    template_id: str = ""
    template_name: str = ""


@router.post("/api/platform/template")
def save_platform_template(body: SelectTemplateBody, request: Request):
    _require_json(request)
    st = state()
    _platform_config(st)
    resolved_slot = _resolve_slot(body.slot)
    auth = _slot_auth(st, resolved_slot)
    template_id = str(body.template_id or "").strip()
    template_name = str(body.template_name or "").strip()
    auth.save_selected_template(template_id, template_name)
    return JSONResponse(
        {
            "ok": True,
            "slot": resolved_slot,
            "selected_template_id": template_id,
            "selected_template_name": template_name,
        },
        headers={"Cache-Control": "no-store"},
    )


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
    reference_cli = settings.get("reference_cli") or {}
    return {
        "status": "ok",
        "golden": "ok" if golden_ok else "missing",
        "storage": "ok" if storage_ok else "missing",
        "database": db_status,
        "agent": agent_status,
        "evaluator_llm": llm_status,
        "reference_cli": "enabled" if reference_cli.get("enabled") else "disabled",
        "reference_sets": len(list_reference_sets()),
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


class ImportReferenceCsvBody(BaseModel):
    filename: str = "用例.csv"
    content_base64: str
    set_id: Optional[str] = None
    name: str = ""





@router.get("/api/reference-sets")
def reference_sets() -> Dict[str, Any]:
    return {"reference_sets": list_reference_sets()}


@router.get("/api/reference-sets/{set_id}")
def reference_set_detail(set_id: str) -> Dict[str, Any]:
    try:
        reference_set = load_reference_set(set_id)
    except CsvImportError as exc:
        _error("reference_set_not_found", str(exc), 404)
    return {
        **reference_set.summary(),
        "digest": reference_set.digest(),
        "cases": [
            {
                "case_id": record.contract.get("case_id"),
                "source_no": record.contract.get("reference_spec", {}).get("snapshot_case_id"),
                "question": record.contract.get("question"),
                "result_type": record.contract.get("result_type"),
                "status": record.bundle.status.value,
                "caliber_state": record.bundle.caliber_state.value,
                "expected_summary": record.bundle.expected_summary,
                "table_count": len(record.bundle.tables),
                "calibers": [item.model_dump(mode="json") for item in record.bundle.calibers],
            }
            for record in reference_set.cases
        ],
    }


@router.post("/api/reference-sets/import-csv")
def import_reference_csv(body: ImportReferenceCsvBody) -> Dict[str, Any]:
    payload = (body.content_base64 or "").strip()
    if not payload:
        _error("empty_csv", "CSV 内容为空")
    if len(payload) > MAX_REFERENCE_CSV_BYTES * 2:
        _error("csv_too_large", "CSV 文件超过 2 MB 上限", 413)
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        _error("invalid_csv_encoding", "CSV 内容不是有效的 base64")
    if len(raw) > MAX_REFERENCE_CSV_BYTES:
        _error("csv_too_large", "CSV 文件超过 2 MB 上限", 413)
    try:
        reference_set, path = import_usage_csv(
            raw,
            filename=body.filename or "用例.csv",
            set_id=body.set_id,
            name=body.name,
        )
    except CsvImportError as exc:
        _error("invalid_reference_csv", str(exc))
    return {
        **reference_set.summary(),
        "digest": reference_set.digest(),
        "path": str(path),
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


def _is_dual_run(run: Optional[Dict[str, Any]], detail: Optional[Dict[str, Any]] = None) -> bool:
    summary = (run or {}).get("summary") or {}
    if summary.get("run_mode") == "dual_agent" or (run or {}).get("run_mode") == "dual_agent":
        return True
    if detail and (detail.get("dual_evaluation") is not None or detail.get("agent_b_answer") is not None):
        return True
    return False


def _dual_side_completed(status: Any, answer_payload: Optional[Dict[str, Any]]) -> bool:
    return dual_side_completed(status, answer_payload)


@router.post("/api/runs")
def create_run(body: CreateRunBody, request: Request = None) -> Dict[str, Any]:
    st = state()
    settings = st["settings"]
    if body.anchor_time:
        _error("live_anchor_managed", "真实接口不接收历史时钟参数，实时批次必须使用当前时间")
    raw_mode = str(body.run_mode or "sql_benchmark").strip().lower()
    if raw_mode not in {"sql_benchmark", "report", "dual_agent"}:
        _error("invalid_run_mode", f"不支持的评测模式：{body.run_mode}")
    dual_run = raw_mode == "dual_agent"
    single_slot_given = body.platform_slot is not None and str(body.platform_slot).strip() != ""
    template_given = body.template_id is not None
    active_slot = _resolve_slot(body.platform_slot)
    platform_enabled = bool((settings.get("platform") or {}).get("enabled"))
    if dual_run and (single_slot_given or template_given):
        _error("dual_slot_conflict", "双智能体对比模式不支持单独指定平台槽位或模板")
    report_run = body.report_case_ids is not None or raw_mode == "report"
    if report_run and active_slot == "secondary":
        _error("report_requires_primary", "报告评测仅支持使用智能体 A（漏损工作台）")
    if not platform_enabled and (active_slot == "secondary" or template_given):
        _error("platform_disabled", "当前未启用业务平台流式接口")
    raw_source = body.reference_source.strip().lower()
    if raw_source not in {"sql", "snapshot", "cli"}:
        _error("invalid_reference_source", f"不支持的参考基准来源：{body.reference_source}")
    if (dual_run or report_run) and raw_source != "sql":
        _error(
            "mixed_reference_source",
            "双智能体对比与报告评测不使用数据接口基准，请单独创建基准批次",
        )
    if raw_source != "snapshot" and body.reference_set_id:
        _error("mixed_reference_source", "参考集只能用于 snapshot 数据接口基准批次")
    if dual_run and body.report_case_ids is not None:
        _error("mixed_dual_report_run", "双智能体对比模式不支持与报告评测题混用")
    report_contracts = []
    if report_run:
        if body.case_ids is not None or body.adhoc_questions is not None:
            _error("mixed_report_run", "请单独选择报告评测题")
        if not platform_enabled:
            _error("report_platform_required", "报告评测需要支持多轮对话的业务工作台连接")
        catalog = report_catalog()
        chosen = set(body.report_case_ids or [])
        if not chosen or chosen - {contract.case_id for contract in catalog}:
            _error("invalid_report_cases", "至少选择一道有效的报告评测题")
        if EXPORT_CASE_ID in chosen:
            chosen.add(SOURCE_CASE_ID)
        report_contracts = [contract for contract in catalog if contract.case_id in chosen]

    if raw_source == "sql" and not report_run and body.case_ids is not None and body.adhoc_questions is None:
        ids = body.case_ids
        if not ids or len(set(ids)) != len(ids) or set(ids) - {c.case_id for c in st["contracts"]}:
            _error("invalid_case_ids", "题号必须存在且不能重复")

    def secondary_name(template_id):
        saved = _slot_auth(st, "secondary").saved_account_info()
        if template_id is not None and template_id.strip() != saved.get("selected_template_id"):
            return ""
        return str(saved.get("selected_template_name") or "").strip()

    if dual_run:
        agent_name = (body.agent_name or "").strip() or "漏损智能体（A）"
        saved_b_name = ""
        if "workbench_auths" in st and "secondary" in (st.get("workbench_auths") or {}):
            saved_b_name = secondary_name(body.secondary_template_id)
        secondary_agent_name = (body.secondary_agent_name or "").strip() or saved_b_name or "对比智能体（B）"
        effective_mode = "dual_agent"
    else:
        if active_slot == "secondary":
            saved_b_name = secondary_name(body.template_id)
            agent_name = (body.agent_name or "").strip() or saved_b_name or "通用工作空间（B）"
        else:
            agent_name = body.agent_name or "water-loss-agent"
        secondary_agent_name = ""
        effective_mode = "report" if report_run else "sql_benchmark"

    try:
        threshold = parse_threshold(body.consistency_threshold) if body.consistency_threshold is not None else 1.0
    except (TypeError, ValueError) as exc:
        _error("invalid_threshold", str(exc))
    try:
        adhoc = build_adhoc_contracts(body.adhoc_questions, st["contracts"]) if body.adhoc_questions is not None else None
    except ValueError as exc:
        _error("invalid_adhoc_questions", str(exc))
    reference_set = None
    if raw_source != "sql":
        if body.case_ids == []:
            _error("invalid_case_ids", "指定题号不能为空，省略该字段可选择全部可评题")
        if adhoc is not None:
            _error("mixed_reference_source", "数据接口基准批次不支持临时题，请改用冻结参考集中的题目")
        if body.case_ids is not None and body.report_case_ids is not None:
            _error("mixed_reference_source", "参考基准批次不能混用报告评测题")
    if raw_source == "snapshot":
        set_id = str(body.reference_set_id or "").strip()
        if not set_id:
            _error("reference_set_required", "snapshot 批次必须绑定已导入的冻结参考集")
        try:
            reference_set = load_reference_set(set_id)
        except CsvImportError as exc:
            _error("invalid_reference_set", str(exc))
        reference_contracts = []
        seen_ids = set()
        for record in reference_set.cases:
            try:
                contract = CaseContract.model_validate(record.contract)
            except Exception:
                _error("invalid_reference_set", f"参考集题目损坏：{set_id}")
            spec = contract.reference_spec
            if (not spec or spec.provider != "snapshot" or not spec.reviewed
                    or contract.report_spec or contract.sql_template or contract.sql_source
                    or contract.case_id.casefold() in seen_ids
                    or record.bundle.case_id != contract.case_id
                    or spec.snapshot_case_id != record.bundle.source_case_no
                    or record.bundle.source_type.value != "snapshot"
                    or record.bundle.reference_set_id != set_id):
                _error("invalid_reference_set", "参考集题号、来源或审核状态不一致")
            seen_ids.add(contract.case_id.casefold())
            reference_contracts.append(contract)
        if not reference_contracts:
            _error("invalid_reference_set", f"参考集没有可评测题目：{set_id}")
        run_contracts = reference_contracts
    elif raw_source == "cli":
        cli_cfg = settings.get("reference_cli") or {}
        if cli_cfg.get("enabled") is not True:
            _error("reference_cli_disabled", "CLI 参考基准未启用，请先在设置中启用审核过的只读取数计划")
        run_contracts = st["contracts"]
    else:
        run_contracts = report_contracts or adhoc or st["contracts"]
    if raw_source == "sql" and not (report_run or dual_run):
        run_contracts = [c for c in run_contracts if not c.reference_spec or c.reference_spec.provider in {"auto", "sql"}]
        if not run_contracts or (body.case_ids and not adhoc and set(body.case_ids) - {c.case_id for c in run_contracts}):
            _error("invalid_case_ids", "SQL 批次只能选择 SQL 题目")
    llm_evaluator = LlmEvaluator(settings.get("evaluator_llm") or {})
    ctx = build_run_context(
        datetime.now(timezone.utc),
        timezone_name=(settings.get("app") or {}).get("timezone") or "Asia/Shanghai",
        agent_name=agent_name,
        latest_periods={},
    )
    run_set_digest = reference_set.digest() if reference_set is not None else ""
    reference_bundles = (
        {record.contract["case_id"]: record.bundle for record in reference_set.cases}
        if reference_set is not None
        else {}
    )
    try:
        reference_provider = build_reference_provider(
            raw_source,
            settings=settings,
            snapshot_bundles=reference_bundles,
            set_id=reference_set.set_id if reference_set is not None else "",
            digest=run_set_digest,
        )
    except ReferenceProviderError as exc:
        _error("invalid_reference_cli_config", str(exc))
    ctx = ctx.model_copy(
        update={
            "consistency_threshold": threshold,
            "run_mode": effective_mode,
            "secondary_agent_name": secondary_agent_name,
            "reference_source": raw_source,
            "reference_set_id": reference_set.set_id if reference_set is not None else "",
            "reference_set_digest": run_set_digest,
            "reference_set_name": reference_set.name if reference_set is not None else "",
            "judge_mode": "v2" if raw_source != "sql" else "v1",
        }
    )
    case_ids = [c.case_id for c in adhoc] if adhoc else body.case_ids
    if report_run:
        case_ids = [contract.case_id for contract in report_contracts]
    elif raw_source == "snapshot":
        if not case_ids:
            case_ids = [contract.case_id for contract in run_contracts]
    elif raw_source == "cli":
        reviewed = {
            c.case_id for c in run_contracts
            if c.reference_spec is not None
            and c.reference_spec.provider == "cli"
            and c.reference_spec.reviewed
            and c.reference_spec.cli_plan
        }
        if not case_ids:
            case_ids = [c.case_id for c in run_contracts if c.case_id in reviewed]
        if not case_ids:
            _error("reference_cli_plan_missing", "没有已审核且包含只读取数计划的 CLI 题目")
        if any(not SAFE_ID_RE.fullmatch(case_id) for case_id in case_ids):
            _error("invalid_case_ids", "CLI 题号不符合安全标识规范")
        invalid = [cid for cid in case_ids if cid not in reviewed]
        if invalid:
            _error(
                "reference_cli_plan_missing",
                f"以下题目缺少已审核的 CLI 只读取数计划：{', '.join(invalid[:5])}",
            )
    elif dual_run and not case_ids:
        case_ids = [c.case_id for c in st["contracts"] if not is_adhoc_case(c.case_id)][:10]

    if raw_source == "cli":
        try:
            for contract in run_contracts:
                if contract.case_id in case_ids:
                    reference_provider.validate_plan(contract.reference_spec, contract)
        except ReferenceProviderError as exc:
            _error("invalid_reference_cli_plan", str(exc))
    needs_sql_reference = raw_source == "sql" and not report_run and not dual_run
    password = db_password(settings) if needs_sql_reference else None
    if needs_sql_reference and (not password or not (settings.get("database") or {}).get("user")):
        _error("database_not_configured", "实时测评需要配置数据库账号与密码，不会使用历史黄金结果代替")

    connection = None
    session = None
    model_code = ""
    browser_key = None
    connection_b = None
    session_b = None
    model_code_b = ""
    browser_key_b = None
    if platform_enabled:
        if request:
            _require_json(request)
        browser_key = _browser_key(request, active_slot)
        connection = _platform_connection(
            st,
            request,
            slot=active_slot,
            template_id=body.template_id if active_slot == "secondary" else None,
        )
        if not body.session_ref:
            if active_slot == "secondary":
                msg = "请先新建智能体 B 测试会话"
            else:
                msg = "请先新建智能体 A 测试会话" if dual_run else "请先新建测试会话"
            _error("platform_session_required", msg)
        session = _test_session(st, connection, body.session_ref)
        try:
            model_code = connection.fetch_model_code()
        except PlatformSessionError as exc:
            if exc.code == "platform_auth_expired":
                _slot_auth(st, active_slot).discard(browser_key)
            _platform_error(exc)
        if dual_run:
            browser_key_b = _browser_key(request, "secondary")
            connection_b = _platform_connection(st, request, slot="secondary", template_id=body.secondary_template_id)
            if not body.secondary_session_ref:
                _error("secondary_platform_session_required", "请先新建智能体 B 测试会话")
            session_b = _test_session(st, connection_b, body.secondary_session_ref)
            if session_b["task_id"] == session["task_id"]:
                _error("platform_task_conflict", "双智能体不能使用同一个工作台任务，请核对后新建会话", 409)
            try:
                model_code_b = connection_b.fetch_model_code()
            except PlatformSessionError as exc:
                if exc.code == "platform_auth_expired":
                    _slot_auth(st, "secondary").discard(browser_key_b)
                _platform_error(exc)
    elif body.session_ref is not None or body.secondary_session_ref is not None:
        _error("platform_disabled", "当前未启用业务平台流式接口")

    def bind_session(session_id):
        try:
            st["repo"].bind_platform_session(session["ref"], session_id)
        except sqlite3.IntegrityError:
            raise ValueError("SESSION_MISMATCH") from None

    def bind_session_b(session_id):
        try:
            st["repo"].bind_platform_session(session_b["ref"], session_id)
        except sqlite3.IntegrityError:
            raise ValueError("SESSION_MISMATCH") from None

    if platform_enabled:
        client = client_from_settings(
            settings,
            platform_session=session,
            identity=connection.identity if connection else None,
            on_session_created=bind_session if session else None,
            model_code=model_code,
            template_id=connection.template_id if connection else None,
            origin=connection.origin if connection else None,
            referer=connection.referer if connection else None,
        )
    else:
        client = client_from_settings(
            settings,
            platform_session=session,
            identity=connection.identity if connection else None,
            on_session_created=bind_session if session else None,
            model_code=model_code,
        )
    client_b = None
    if dual_run:
        if platform_enabled:
            client_b = client_from_settings(
                settings,
                platform_session=session_b,
                identity=connection_b.identity if connection_b else None,
                on_session_created=bind_session_b if session_b else None,
                model_code=model_code_b,
                template_id=connection_b.template_id if connection_b else None,
                origin=connection_b.origin if connection_b else None,
                referer=connection_b.referer if connection_b else None,
            )
        else:
            client_b = client_from_settings(settings)

    if getattr(client, "sequential", False):
        if not client.ready_to_ask():
            _error("platform_not_configured", "请先准备测评会话")
        if not case_ids:
            case_ids = [
                c.case_id for c in run_contracts
                if c.numeric_evaluable and c.realtime_ready and not is_adhoc_case(c.case_id)
            ][:10]
    elif not getattr(client, "url", None):
        _error("agent_not_configured", "智能体接口未配置")

    if dual_run:
        if getattr(client_b, "sequential", False):
            if not client_b.ready_to_ask():
                _error("platform_not_configured", "请先准备智能体 B 测评会话")
        elif not getattr(client_b, "url", None):
            _error("agent_not_configured", "对比智能体接口未配置")

    if report_run:
        client.retries = 0
        connector = executor = None
    elif dual_run or raw_source != "sql":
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
    guard_b = None

    def _cleanup(release_a, release_b, *, discard_expired):
        # 即使某一侧撤销身份或释放租约失败，另一侧仍须清理。
        with ExitStack() as stack:
            stack.callback(_LIVE_LOCK.release)
            for lease, stream, slot, key, release in (
                (guard, client, active_slot, browser_key, release_a),
                (guard_b, client_b, "secondary", browser_key_b, release_b),
            ):
                if hasattr(stream, "close"):
                    stack.callback(stream.close)
                if lease and release:
                    stack.callback(lease.release)
                if lease and discard_expired and getattr(stream, "authorization_expired", False):
                    stack.callback(_slot_auth(st, slot).discard, key)

    if not _LIVE_LOCK.acquire(blocking=False):
        _error("live_run_active", "已有实时测评正在运行", 409)
    try:
        # Fail before sending the first question when SQL cannot connect.
        if connector:
            try:
                connector().close()
            except Exception as exc:
                _error("database_preflight_failed", f"数据库连接预检失败：{type(exc).__name__}")
        if getattr(client, "sequential", False) and session is not None:
            lease = _session_guard(st, session)
            try:
                lease.acquire(ctx.run_id)
            except FileExistsError:
                msg = (
                    "智能体 A 会话上次执行状态待确认，请在网页确认任务结束后解除暂停"
                    if dual_run
                    else "本会话上次执行状态待确认，请在网页确认任务结束后解除暂停"
                )
                _error("session_unconfirmed", msg, 409)
            guard = lease
            if _slot_auth(st, active_slot).identity(browser_key) != connection.identity:
                msg = (
                    "智能体 B 账号已变更，请在首页重新连接后发问"
                    if active_slot == "secondary"
                    else "智能体账号已变更，请在首页重新连接后发问"
                )
                _error("platform_auth_required", msg, 401)
            current_session = _test_session(st, connection, body.session_ref)
            if current_session["retired"]:
                _error("platform_session_retired", "原会话的首次发问未取得会话 ID，请新建测试会话", 409)
            client.session_id = current_session["session_id"] or ""
        if dual_run and getattr(client_b, "sequential", False) and session_b is not None:
            lease_b = _session_guard(st, session_b)
            try:
                lease_b.acquire(ctx.run_id)
            except FileExistsError:
                _error(
                    "session_unconfirmed",
                    "智能体 B 会话上次执行状态待确认，请在网页确认任务结束后解除暂停",
                    409,
                )
            guard_b = lease_b
            if _slot_auth(st, "secondary").identity(browser_key_b) != connection_b.identity:
                _error("platform_auth_required", "智能体 B 账号已变更，请在首页重新连接后发问", 401)
            current_session_b = _test_session(st, connection_b, body.secondary_session_ref)
            if current_session_b["retired"]:
                _error("platform_session_retired", "智能体 B 原会话的首次发问未取得会话 ID，请新建测试会话", 409)
            client_b.session_id = current_session_b["session_id"] or ""
        orch = Orchestrator(
            repo=st["repo"],
            contracts=run_contracts,
            agent_client=client,
            secondary_agent_client=client_b,
            sql_executor=executor,
            llm_evaluator=llm_evaluator,
            run_mode=effective_mode,
            concurrency=int((settings.get("agent") or {}).get("concurrency") or 3),
            enable_watermark=raw_source == "sql" and bool((settings.get("watermark") or {}).get("enabled", True)),
            timestamp_columns=(settings.get("watermark") or {}).get("timestamp_columns"),
            reference_provider=reference_provider,
        )
        if session or session_b:
            binding_payload: Dict[str, Any] = {}
            if session:
                binding_payload["ref"] = session["ref"]
                binding_payload["task_id"] = client.task_id
                binding_payload["slot"] = active_slot
                if dual_run or active_slot == "secondary":
                    binding_payload["template_id"] = getattr(client, "template_id", "")
            if dual_run and session_b:
                binding_payload["secondary_ref"] = session_b["ref"]
                binding_payload["secondary_task_id"] = client_b.task_id
                binding_payload["secondary_template_id"] = getattr(client_b, "template_id", "")
            st["repo"].write_json(ctx.run_id, "platform_session.json", binding_payload)
        st["repo"].create_run(
            RunSummary(
                run_id=ctx.run_id,
                status=RunStatus.PENDING,
                anchor_time=ctx.anchor_time.isoformat(),
                agent_name=agent_name,
                secondary_agent_name=secondary_agent_name,
                run_mode=effective_mode,
                consistency_threshold=threshold,
                reference_source=raw_source,
                reference_set_id=ctx.reference_set_id,
                reference_set_digest=ctx.reference_set_digest,
                reference_set_name=ctx.reference_set_name,
                judge_mode=ctx.judge_mode,
            )
        )

        def _job():
            completed_a = False
            completed_b = False
            try:
                orch.start_run(ctx, case_ids, include_non_numeric=True if dual_run else not body.numeric_only)
                if dual_run:
                    completed_a = not getattr(client, "uncertain", orch.session_blocked_a)
                    completed_b = not getattr(client_b, "uncertain", orch.session_blocked_b)
                else:
                    completed_a = not getattr(client, "uncertain", orch.session_blocked)
            except Exception:
                pass
            finally:
                _cleanup(completed_a, completed_b, discard_expired=True)

        job = threading.Thread(target=_job, daemon=True)
        with _LOCK:
            st["orchestrators"][ctx.run_id] = orch
            st.setdefault("jobs", {})[ctx.run_id] = job
        job.start()
    except Exception:
        _cleanup(True, True, discard_expired=False)
        raise
    return {
        "run_id": ctx.run_id,
        "status": "RUNNING",
        "anchor_time": ctx.anchor_time.isoformat(),
        "run_mode": effective_mode,
    }


@router.get("/api/report-cases")
def list_report_cases():
    return {"cases": [
        {"case_id": contract.case_id, "question": contract.question, "source_case_id": contract.report_spec.source_case_id}
        for contract in report_catalog()
    ]}


def _slot_status(
    st: Dict[str, Any],
    request: Request,
    cfg: Dict[str, Any],
    enabled: bool,
    slot: str,
    target_ref: Optional[UUID],
):
    s_cfg = slot_config(slot)
    auth = _slot_auth(st, slot)
    browser_key = _browser_key(request, slot)
    identity = auth.identity(browser_key) if enabled else None
    restored_key = None
    if (enabled and not browser_key and not request.cookies.get(s_cfg.cookie_name + "_logged_out")
            and request.headers.get("sec-fetch-site") != "cross-site"):
        restored = auth.restore()
        if restored:
            restored_key, identity = restored
    saved_account = auth.saved_account_info()
    effective_template = _effective_template_id(auth, slot)
    selected = None
    latest = None
    pending = []
    if identity:
        connection = PlatformConnection(
            cfg,
            identity,
            origin=s_cfg.origin,
            referer=s_cfg.referer,
            template_id=effective_template,
            slot=slot,
        )
        sessions = st["repo"].list_platform_sessions_for_owner(connection.profile_id, connection.owner_key)
        target = target_ref.hex if target_ref is not None else None
        for session in sessions:
            if not session.get("task_id"):
                continue
            guard = _session_guard(st, session)
            blocked = guard.blocked()
            if (
                session["ref"] == target
                and session["profile_id"] == connection.profile_id
                and not session.get("retired")
            ):
                selected = {
                    "ref": target,
                    "task_id": session["task_id"],
                    "workbench_url": workbench_task_url(
                        session["task_id"],
                        session["session_id"],
                        referer=s_cfg.referer,
                        template_id=effective_template,
                    ),
                    "blocked": blocked,
                    "awaiting_first_question": not session["session_id"],
                }
            if (
                latest is None
                and session["profile_id"] == connection.profile_id
                and not session.get("retired")
                and not blocked
            ):
                # 仅作为「继续上次会话」候选，前端不得自动替换显式选择。
                latest = {
                    "ref": session["ref"],
                    "task_id": session["task_id"],
                    "workbench_url": workbench_task_url(
                        session["task_id"],
                        session["session_id"],
                        referer=s_cfg.referer,
                        template_id=effective_template,
                    ),
                    "blocked": False,
                    "awaiting_first_question": not session["session_id"],
                }
            if blocked:
                pending.append(
                    {
                        "ref": session["ref"],
                        "session_id": session["session_id"],
                        "task_id": session["task_id"],
                        "run_id": guard.run_id(),
                    }
                )
    slot_payload = {
        "slot": slot,
        "label": s_cfg.label,
        "referer": s_cfg.referer,
        "supports_template_selection": s_cfg.supports_template_selection,
        "connected": identity is not None,
        "account_name": (identity.account_name or identity.user_id) if identity else None,
        "saved_account": saved_account,
        "selected_session": selected,
        "latest_session": latest,
        "pending_sessions": pending,
        "blocked": bool(selected and selected["blocked"]),
    }
    return slot_payload, restored_key, s_cfg.cookie_name, auth


@router.get("/api/platform/status")
def platform_status(
    request: Request,
    session_ref: Optional[UUID] = None,
    secondary_session_ref: Optional[UUID] = None,
):
    st = state()
    cfg = st["settings"].get("platform") or {}
    enabled = bool(cfg.get("enabled"))
    password_login_available = enabled
    primary_status, primary_restored, primary_cookie, primary_auth = _slot_status(
        st, request, cfg, enabled, "primary", session_ref
    )
    secondary_status, secondary_restored, secondary_cookie, secondary_auth = _slot_status(
        st, request, cfg, enabled, "secondary", secondary_session_ref
    )
    payload = {
        "enabled": enabled,
        "password_login_available": password_login_available,
        "connected": primary_status["connected"],
        "account_name": primary_status["account_name"],
        "saved_account": primary_status["saved_account"],
        "selected_session": primary_status["selected_session"],
        "pending_sessions": primary_status["pending_sessions"],
        "database_credentials_configured": bool(db_password(st["settings"])),
        "active": _LIVE_LOCK.locked(),
        "blocked": primary_status["blocked"],
        "slots": {
            "primary": primary_status,
            "secondary": secondary_status,
        },
    }
    response = JSONResponse(payload, headers={"Cache-Control": "no-store"})
    for restored_key, cookie_name, auth in (
        (primary_restored, primary_cookie, primary_auth),
        (secondary_restored, secondary_cookie, secondary_auth),
    ):
        if restored_key:
            response.set_cookie(
                cookie_name,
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
    slot: Optional[str] = "primary"
    template_id: Optional[str] = None


@router.post("/api/platform/sessions")
def create_platform_session(body: CreatePlatformSessionBody, request: Request):
    _require_json(request)
    st = state()
    repo = st["repo"]
    resolved_slot = _resolve_slot(body.slot)
    auth = _slot_auth(st, resolved_slot)
    connection = _platform_connection(st, request, slot=resolved_slot, template_id=body.template_id)
    ref = body.request_id.hex
    if not _LIVE_LOCK.acquire(blocking=False):
        _error("live_run_active", "已有测试会话创建或实时测评正在运行", 409)
    try:
        if auth.identity(_browser_key(request, resolved_slot)) != connection.identity:
            _error("platform_auth_required", "智能体账号已变更，请在首页重新连接后再试", 401)
        existing = repo.get_platform_session(ref)
        if existing:
            if existing["profile_id"] != connection.profile_id:
                _error("platform_session_not_found", "测试会话不属于当前账号，请新建测试会话", 404)
            if existing["retired"]:
                _error("platform_session_retired", "原会话的首次发问未取得会话 ID，请新建测试会话", 409)
            if existing["task_id"]:
                return {
                    "ref": ref,
                    "status": "ready",
                    "slot": resolved_slot,
                    "template_id": connection.template_id,
                }
            _error("platform_creation_unconfirmed", "上一次任务创建结果待确认，请新建测试会话", 409)
        try:
            if not repo.reserve_platform_session(ref, connection.profile_id, owner_key=connection.owner_key):
                _error("platform_creation_duplicate", "测试会话标识已存在，请重试", 409)
            task_id = connection.create_task()
        except PlatformSessionError as exc:
            if exc.code == "platform_auth_expired":
                auth.discard(_browser_key(request, resolved_slot))
            if exc.uncertain:
                _error("platform_creation_uncertain", str(exc), 502)
            repo.discard_platform_reservation(ref)
            _platform_error(exc)
        except Exception:
            repo.discard_platform_reservation(ref)
            raise
        repo.finish_platform_session(ref, task_id)
        return {
            "ref": ref,
            "status": "ready",
            "slot": resolved_slot,
            "template_id": connection.template_id,
        }
    finally:
        _LIVE_LOCK.release()


class ConfirmIdleBody(BaseModel):
    confirmed_idle: bool = False
    session_ref: UUID
    run_id: Optional[str] = None
    slot: Optional[str] = "primary"
    template_id: Optional[str] = None


@router.post("/api/platform/confirm-idle")
def confirm_session_idle(body: ConfirmIdleBody, request: Request):
    _require_json(request)
    if not body.confirmed_idle:
        _error("confirmation_required", "需要人工确认网页会话任务已结束")
    resolved_slot = _resolve_slot(body.slot)
    if not _LIVE_LOCK.acquire(blocking=False):
        _error("live_run_active", "测评仍在运行", 409)
    try:
        st = state()
        connection = _platform_connection(st, request, slot=resolved_slot, template_id=body.template_id)
        session = _test_session(st, connection, body.session_ref, allow_owner_match=True)
        guard = _session_guard(st, session)
        if guard.blocked():
            if guard.run_id() != body.run_id:
                _error("platform_session_changed", "该会话的待确认批次已变化，请刷新后重新核对", 409)
            if not session["session_id"]:
                st["repo"].retire_platform_session(session["ref"])
            guard.release()
    finally:
        _LIVE_LOCK.release()
    return {"ok": True, "slot": resolved_slot}


@router.get("/api/runs/{run_id}")
def get_run(run_id: str) -> Dict[str, Any]:
    st = state()
    run = st["repo"].get_run(run_id)
    if not run:
        _error("not_found", "run not found", 404)
    summary = run.get("summary") or {}
    run.setdefault("run_mode", summary.get("run_mode", "sql_benchmark"))
    run.setdefault("secondary_agent_name", summary.get("secondary_agent_name", ""))
    binding = st["repo"].run_dir(run_id) / "platform_session.json"
    if binding.is_file():
        session_binding = json.loads(binding.read_text(encoding="utf-8"))
        ps_info = dict(session_binding)
        if session_binding.get("ref"):
            session = st["repo"].get_platform_session(session_binding["ref"])
            ps_info["name"] = f"测评-{session_binding['ref'][:8]}"
            ps_info["session_id"] = session["session_id"] if session else None
        if session_binding.get("secondary_ref"):
            session_b = st["repo"].get_platform_session(session_binding["secondary_ref"])
            ps_info["secondary_session_id"] = session_b["session_id"] if session_b else None
            run["secondary_platform_session"] = {
                "ref": session_binding["secondary_ref"],
                "name": f"测评-{session_binding['secondary_ref'][:8]}",
                "task_id": session_binding.get("secondary_task_id") or (session_b["task_id"] if session_b else None),
                "session_id": session_b["session_id"] if session_b else None,
                "template_id": session_binding.get("secondary_template_id", ""),
            }
        run["platform_session"] = ps_info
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
    st = state()
    detail = st["repo"].load_case_detail(run_id, case_id)
    if not detail:
        _error("not_found", "case not found", 404)
    ids = [c["case_id"] for c in st["repo"].list_cases(run_id)]
    idx = ids.index(case_id) if case_id in ids else -1
    detail["prev_case_id"] = ids[idx - 1] if idx > 0 else None
    detail["next_case_id"] = ids[idx + 1] if 0 <= idx < len(ids) - 1 else None
    contract = _run_contracts(st, run_id).get(case_id)
    if contract:
        detail["contract"] = contract.model_dump(mode="json")
        if contract.report_spec:
            detail["report_check_labels"] = CHECK_LABELS
            binding = st["repo"].run_dir(run_id) / "platform_session.json"
            if binding.is_file():
                session_ref = json.loads(binding.read_text(encoding="utf-8"))["ref"]
                session = st["repo"].get_platform_session(session_ref)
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
    process_b = detail.get("process_b")
    if isinstance(process_b, dict):
        from evaluator.process_review import review_from_process
        detail["process_b"]["review"] = review_from_process(
            process_b,
            str((detail.get("agent_b_answer") or {}).get("text") or ""),
            (detail.get("result") or {}).get("agent_b_timings") or {},
        )
    run = st["repo"].get_run(run_id) or {}
    summary = run.get("summary") or {}
    if _is_dual_run(run, detail):
        detail["run_mode"] = "dual_agent"
        detail["agent_a_name"] = summary.get("agent_name") or run.get("agent_name") or "智能体 A"
        detail["agent_b_name"] = summary.get("secondary_agent_name") or run.get("secondary_agent_name") or "智能体 B"
        res_payload = detail.get("result") or {}
        status_a = detail.get("completion_status") or res_payload.get("completion_status")
        status_b = detail.get("agent_b_completion_status") or res_payload.get("agent_b_completion_status")
        detail["judgment"] = dual_case_judgment(
            detail.get("dual_evaluation"),
            manual_verdict=detail.get("manual_verdict") or (detail.get("review") or {}).get("verdict"),
            agent_a_completed=_dual_side_completed(status_a, detail.get("agent_answer")),
            agent_b_completed=_dual_side_completed(status_b, detail.get("agent_b_answer")),
        )
    else:
        res_payload = detail.get("result") or {}
        not_scored_reason = (
            res_payload.get("not_scored_reason")
            if res_payload.get("reference_source") in {"snapshot", "cli"}
            else None
        )
        detail["judgment"] = case_judgment(
            detail.get("report_evaluation") or detail.get("llm_evaluation"),
            manual_verdict=detail.get("manual_verdict") or (detail.get("review") or {}).get("verdict"),
            not_scored_reason=not_scored_reason,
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
    detail = st["repo"].load_case_detail(run_id, case_id)
    if not detail:
        _error("not_found", "case not found", 404)
    run = st["repo"].get_run(run_id) or {}
    reference_source = str((run.get("summary") or {}).get("reference_source") or "sql")
    if reference_source != "sql":
        _error("reference_source_sql_unavailable", "数据接口基准批次不使用 SQL 补查")
    if _is_dual_run(run, detail):
        _error("dual_sql_unavailable", "双智能体对比批次不包含 SQL 补查")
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
    run = st["repo"].get_run(run_id)
    if not run:
        _error("not_found", "run not found", 404)
    detail = st["repo"].load_case_detail(run_id, case_id)
    if not detail:
        _error("not_found", "case not found", 404)
    is_dual = _is_dual_run(run, detail)
    run_mode = "dual_agent" if is_dual else ((run.get("summary") or {}).get("run_mode") or run.get("run_mode") or "sql_benchmark")
    try:
        verdict = normalize_manual_verdict(body.verdict, run_mode=run_mode)
    except ValueError as exc:
        _error("invalid_verdict", str(exc))
    st["repo"].save_verdict(run_id, case_id, verdict, body.note)
    annotation = None
    if verdict and body.reason_code:
        from evaluator.annotations import append_annotation

        if is_dual:
            artifact = detail.get("dual_evaluation") or {}
            auto_verdict = dual_case_judgment(artifact).get("auto_verdict") or ""
        else:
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
    metrics = _refresh_headline(st["repo"], run_id, list(_run_contracts(st, run_id).values()))
    judgment = (metrics.get("case_judgments") or {}).get(case_id)
    if is_dual and judgment is None:
        res_payload = detail.get("result") or {}
        status_a = detail.get("completion_status") or res_payload.get("completion_status")
        status_b = detail.get("agent_b_completion_status") or res_payload.get("agent_b_completion_status")
        judgment = dual_case_judgment(
            detail.get("dual_evaluation"),
            manual_verdict=verdict,
            agent_a_completed=_dual_side_completed(status_a, detail.get("agent_answer")),
            agent_b_completed=_dual_side_completed(status_b, detail.get("agent_b_answer")),
        )
    return {
        "ok": True,
        "verdict": verdict,
        "note": body.note,
        "annotation": annotation,
        "judgment": judgment,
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
