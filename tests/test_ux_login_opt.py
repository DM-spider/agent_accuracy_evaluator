# -*- coding: utf-8 -*-
"""单账号评测、单卡登录与持久化离线扣时的回归测试。"""
from __future__ import annotations

import json
import time
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from evaluator import api
from evaluator.app import app
from evaluator.platform_session import (
    LLM_LIST_PATH,
    STREAM_PATH,
    TASK_CREATE_PATH,
    TEMPLATE_DETAIL_PATH,
    PlatformConnection,
)
from evaluator.workbench_auth import (
    AUTH_COOKIE,
    AUTH_TTL,
    CAPTCHA_PATH,
    LOGIN_CONFIG_PATH,
    PASSWORD_LOGIN_PATH,
    SECONDARY_AUTH_COOKIE,
    SECONDARY_WORKBENCH_REFERER,
    WORKBENCH_REFERER,
    WorkbenchAuthorization,
)
from tests._fakes import StubSqlExecutor


def _client(tmp_path, monkeypatch, *, platform=None):
    settings = {
        "paths": {"runtime_dir": str(tmp_path)},
        "database": {"user": "test", "password": "test"},
        "platform": {"enabled": True, "retries": 0, "persist_login": False, **(platform or {})},
        "watermark": {"enabled": False},
        "evaluator_llm": {"enabled": False},
    }
    monkeypatch.setattr(api, "_STATE", {})
    monkeypatch.setattr(api, "make_pg_connector", lambda *args, **kwargs: lambda: api._STATE["repo"]._connect())
    monkeypatch.setattr(api, "SqlExecutor", lambda **kwargs: StubSqlExecutor())
    api.bootstrap(settings)
    return TestClient(app, base_url="http://127.0.0.1:8765"), settings


def _attach_login(slot, *, label, mobile, org_id="org-1"):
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
                    "id": f"user-{label}",
                    "userName": label,
                    "xSessionId": f"tok-{label}",
                    "orgAuths": [{"organization": {"id": org_id}}],
                },
            },
        )

    api.state()["workbench_auths"][slot].transport = httpx.MockTransport(handle)


def _login(client, slot, *, account):
    challenge = client.get("/api/platform/auth/captcha", params={"slot": slot}).json()["challenge_id"]
    response = client.post(
        "/api/platform/auth/login",
        json={"slot": slot, "challenge_id": challenge, "account": account, "password": "pw", "verification_code": "8888"},
    )
    assert response.status_code == 200, response.text


def _connect(monkeypatch, handle):
    transport = httpx.MockTransport(handle)
    original_create = PlatformConnection.create_task
    original_model = PlatformConnection.fetch_model_code
    original_factory = api.client_from_settings

    monkeypatch.setattr(PlatformConnection, "create_task", lambda self: original_create(self, transport=transport))
    monkeypatch.setattr(PlatformConnection, "fetch_model_code", lambda self: original_model(self, transport=transport))

    def mocked_factory(*args, **kwargs):
        client = original_factory(*args, **kwargs)
        client.transport = transport
        return client

    monkeypatch.setattr(api, "client_from_settings", mocked_factory)


def _sse_ok(session_id: str, text: str) -> httpx.Response:
    events = [
        {"type": "response.created", "session_id": session_id},
        {"type": "response.output_text.delta", "delta": text},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})


def _create_session(client, slot, *, template_id=None):
    payload = {"request_id": uuid4().hex, "slot": slot}
    if template_id is not None:
        payload["template_id"] = template_id
    response = client.post("/api/platform/sessions", json=payload)
    assert response.status_code == 200, response.text
    return response.json()["ref"]


def _wait(client, run_id):
    api.state()["jobs"][run_id].join(timeout=5)
    assert not api.state()["jobs"][run_id].is_alive()


def test_single_secondary_run_uses_secondary_slot_and_template(tmp_path, monkeypatch):
    client, _ = _client(tmp_path, monkeypatch)
    _attach_login("secondary", label="Bob", mobile="13900000002", org_id="org-B")
    _login(client, "secondary", account="13900000002")
    assert client.post(
        "/api/platform/template",
        json={"slot": "secondary", "template_id": "tpl-1", "template_name": "通用分析助手"},
    ).status_code == 200
    seen = []

    def handle(request: httpx.Request):
        seen.append(request.url.path)
        if request.url.path == TASK_CREATE_PATH:
            assert request.headers["referer"] == SECONDARY_WORKBENCH_REFERER
            assert json.loads(request.content) == {"templateId": "tpl-1"}
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"success": True, "taskId": "task-b"}})
        if request.url.path == TEMPLATE_DETAIL_PATH:
            assert request.headers["referer"] == SECONDARY_WORKBENCH_REFERER
            assert json.loads(request.content) == {"id": "tpl-1"}
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"modelInfo": {"code": "M-B"}}})
        assert request.url.path == STREAM_PATH
        body = json.loads(request.content)
        assert request.headers["referer"] == SECONDARY_WORKBENCH_REFERER
        assert body["taskId"] == "task-b"
        assert body["templateId"] == "tpl-1"
        return _sse_ok("session-b", "B 回答")

    _connect(monkeypatch, handle)
    ref_b = _create_session(client, "secondary", template_id="tpl-1")
    response = client.post(
        "/api/runs",
        json={
            "run_mode": "sql_benchmark",
            "platform_slot": "secondary",
            "session_ref": ref_b,
            "template_id": "tpl-1",
            "adhoc_questions": ["测试单 B 评测"],
        },
    )
    assert response.status_code == 200, response.text
    run_id = response.json()["run_id"]
    _wait(client, run_id)
    run = client.get(f"/api/runs/{run_id}").json()

    assert run["status"] == "COMPLETED"
    assert run["run_mode"] == "sql_benchmark"
    assert run["agent_name"] == "通用分析助手"
    assert run["secondary_agent_name"] == ""
    assert run["platform_session"]["ref"] == ref_b
    binding = json.loads((api.state()["repo"].run_dir(run_id) / "platform_session.json").read_text(encoding="utf-8"))
    assert binding["slot"] == "secondary"
    assert binding["template_id"] == "tpl-1"
    assert "secondary_ref" not in binding
    assert seen[:2] == [TASK_CREATE_PATH, TEMPLATE_DETAIL_PATH]


def test_single_secondary_auth_expired_clears_only_secondary_slot(tmp_path, monkeypatch):
    client, _ = _client(tmp_path, monkeypatch)
    _attach_login("primary", label="Alice", mobile="13800000001", org_id="org-A")
    _attach_login("secondary", label="Bob", mobile="13900000002", org_id="org-B")
    _login(client, "primary", account="13800000001")
    _login(client, "secondary", account="13900000002")

    def handle(request: httpx.Request):
        is_secondary = request.headers["referer"] == SECONDARY_WORKBENCH_REFERER
        if request.url.path == TASK_CREATE_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"success": True, "taskId": "task-b"}})
        if request.url.path == LLM_LIST_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": [{"code": "M-B", "isDefault": True}]})
        assert request.url.path == STREAM_PATH
        assert is_secondary
        # 业务流返回 E201：只应清理当前 active_slot（B）。
        return httpx.Response(200, json={"respCode": "E201", "respMsg": "login expired"})

    _connect(monkeypatch, handle)
    ref_b = _create_session(client, "secondary")
    response = client.post(
        "/api/runs",
        json={"run_mode": "sql_benchmark", "platform_slot": "secondary", "session_ref": ref_b, "adhoc_questions": ["测试"]},
    )
    assert response.status_code == 200, response.text
    run_id = response.json()["run_id"]
    _wait(client, run_id)

    state = api.state()["workbench_auths"]
    cookie_a = client.cookies.get(AUTH_COOKIE)
    cookie_b = client.cookies.get(SECONDARY_AUTH_COOKIE)
    assert cookie_a and cookie_b
    assert state["secondary"].identity(cookie_b) is None
    assert state["primary"].identity(cookie_a) is not None


def test_report_and_dual_modes_reject_conflicting_slot_parameters(tmp_path, monkeypatch):
    client, _ = _client(tmp_path, monkeypatch)
    report = client.post(
        "/api/runs",
        json={"run_mode": "report", "report_case_ids": ["RPT-001"], "platform_slot": "secondary"},
    )
    assert report.status_code == 400
    assert report.json()["detail"]["code"] == "report_requires_primary"

    dual = client.post("/api/runs", json={"run_mode": "dual_agent", "platform_slot": "secondary"})
    assert dual.status_code == 400
    assert dual.json()["detail"]["code"] == "dual_slot_conflict"


def test_disabled_platform_rejects_secondary_slot_request(tmp_path, monkeypatch):
    client, _ = _client(tmp_path, monkeypatch, platform={"enabled": False})
    response = client.post("/api/runs", json={"run_mode": "sql_benchmark", "platform_slot": "secondary"})
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "platform_disabled"


def test_slot_status_returns_latest_session_only_as_candidate(tmp_path, monkeypatch):
    client, _ = _client(tmp_path, monkeypatch)
    _attach_login("primary", label="Alice", mobile="13800000001", org_id="org-A")
    _login(client, "primary", account="13800000001")

    def handle(request: httpx.Request):
        assert request.url.path in {TASK_CREATE_PATH, TEMPLATE_DETAIL_PATH}
        if request.url.path == TASK_CREATE_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"success": True, "taskId": "task-a"}})
        return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"modelInfo": {"code": "M-A"}}})

    _connect(monkeypatch, handle)
    ref = _create_session(client, "primary")

    status = client.get("/api/platform/status").json()["slots"]["primary"]
    assert status["selected_session"] is None
    assert status["latest_session"]["ref"] == ref

    selected = client.get("/api/platform/status", params={"session_ref": ref}).json()["slots"]["primary"]
    assert selected["selected_session"]["ref"] == ref


def test_latest_session_excludes_other_template_profile(tmp_path, monkeypatch):
    client, _ = _client(tmp_path, monkeypatch)
    _attach_login("secondary", label="Bob", mobile="13900000002", org_id="org-B")
    _login(client, "secondary", account="13900000002")
    assert client.post(
        "/api/platform/template",
        json={"slot": "secondary", "template_id": "tpl-1", "template_name": "模板一"},
    ).status_code == 200

    def handle(request: httpx.Request):
        assert request.url.path == TASK_CREATE_PATH
        return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"success": True, "taskId": "task-b"}})

    _connect(monkeypatch, handle)
    _create_session(client, "secondary", template_id="tpl-1")
    assert client.post(
        "/api/platform/template",
        json={"slot": "secondary", "template_id": "tpl-2", "template_name": "模板二"},
    ).status_code == 200

    status = client.get("/api/platform/status").json()["slots"]["secondary"]
    assert status["selected_session"] is None
    assert status["latest_session"] is None


def _write_sessions(path, *, saved_at, expires_in, key="a" * 43, include_saved_at=True):
    payload = {
        "version": 1,
        "sessions": [
            {
                "key": key,
                "expires_in": expires_in,
                "identity": {
                    "user_id": "user-A",
                    "org_id": "org-A",
                    "account_name": "Alice",
                    "credential": "cred-A",
                },
            }
        ],
    }
    if include_saved_at:
        payload["saved_at"] = saved_at
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_load_persisted_deducts_offline_elapsed_time(tmp_path):
    path = tmp_path / "workbench_login.json"
    _write_sessions(path, saved_at=time.time() - 120, expires_in=300)
    auth = WorkbenchAuthorization(slot="primary", sessions_path=path, ttl_seconds=3600)
    restored = auth.restore()
    assert restored is not None
    key, identity = restored
    assert identity.user_id == "user-A"
    assert 160 <= auth.remaining_ttl(key) <= 181


def test_load_persisted_drops_fully_elapsed_and_future_timestamps(tmp_path):
    elapsed = tmp_path / "elapsed.json"
    _write_sessions(elapsed, saved_at=time.time() - 400, expires_in=300)
    assert WorkbenchAuthorization(slot="primary", sessions_path=elapsed, ttl_seconds=3600).restore() is None

    future = tmp_path / "future.json"
    _write_sessions(future, saved_at=time.time() + 3600, expires_in=300)
    assert WorkbenchAuthorization(slot="primary", sessions_path=future, ttl_seconds=3600).restore() is None


def test_load_persisted_uses_file_mtime_when_saved_at_missing(tmp_path):
    path = tmp_path / "legacy.json"
    _write_sessions(path, saved_at=0, expires_in=300, include_saved_at=False)
    auth = WorkbenchAuthorization(slot="primary", sessions_path=path, ttl_seconds=3600)
    restored = auth.restore()
    assert restored is not None
    assert 0 < auth.remaining_ttl(restored[0]) <= 300


@pytest.mark.parametrize("remaining", [True, float("nan"), float("inf"), -1, 0])
def test_load_persisted_rejects_invalid_remaining(tmp_path, remaining):
    path = tmp_path / "invalid.json"
    _write_sessions(path, saved_at=time.time(), expires_in=remaining)
    assert WorkbenchAuthorization(slot="primary", sessions_path=path, ttl_seconds=3600).restore() is None


def test_auth_ttl_default_stays_eight_hours():
    assert AUTH_TTL == 8 * 3600
