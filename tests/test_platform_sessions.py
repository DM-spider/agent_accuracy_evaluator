import json
from types import SimpleNamespace
from urllib.parse import urlencode
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from evaluator import api
from evaluator.app import app
from evaluator.platform_session import (
    STREAM_PATH,
    TASK_CREATE_PATH,
    TEMPLATE_DETAIL_PATH,
    PlatformConnection,
    created_task_id,
    template_model_code,
    workbench_task_url,
)
from evaluator.workbench_auth import (
    AUTH_COOKIE,
    AUTH_CODE_LOGIN_PATH,
    AUTHORIZE_URL_PATH,
    CAPTCHA_PATH,
    LOGIN_CONFIG_PATH,
    OAUTH_AUTHORIZE_PATH,
    PASSWORD_LOGIN_PATH,
    WORKBENCH_ORIGIN,
    WORKBENCH_REDIRECT_URI,
    WORKBENCH_TEMPLATE,
)
from tests._fakes import StubSqlExecutor


def test_template_model_code_is_read_from_native_template_detail():
    assert template_model_code({
        "respCode": "SUCCESS",
        "data": {"modelConfig": "fallback", "modelInfo": {"code": "DeepSeek-V4-Flash-INT8"}},
    }) == "DeepSeek-V4-Flash-INT8"
    assert template_model_code({"data": {"modelCode": "model-from-code"}}) == "model-from-code"
    assert template_model_code({"data": {"modelConfig": "model-from-config"}}) == "model-from-config"
    assert template_model_code({"data": {}}) == ""


def test_template_model_code_fetch_uses_current_account_headers():
    connection = PlatformConnection(
        {"headers_timeout_seconds": 5},
        SimpleNamespace(user_id="user-A", org_id="org-A", credential="test-credential"),
    )
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(200, json={
            "respCode": "SUCCESS",
            "data": {"modelInfo": {"code": "DeepSeek-V4-Flash-INT8"}},
        })

    code = connection.fetch_model_code(transport=httpx.MockTransport(handle))
    assert code == "DeepSeek-V4-Flash-INT8"
    assert seen[0].url.path == TEMPLATE_DETAIL_PATH
    assert json.loads(seen[0].content) == {"id": WORKBENCH_TEMPLATE}
    assert seen[0].headers["x-session-id"] == "test-credential"
    assert seen[0].headers["x-org-id"] == "org-A"


def test_task_creation_uses_template_only_and_current_account_headers():
    connection = PlatformConnection(
        {"headers_timeout_seconds": 5},
        SimpleNamespace(user_id="user-A", org_id="org-A", credential="test-credential"),
    )
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(200, json={
            "respCode": "SUCCESS",
            "data": {"success": True, "taskId": "personal-task"},
        })

    task_id = connection.create_task(transport=httpx.MockTransport(handle))
    assert task_id == "personal-task"
    assert seen[0].url.path == TASK_CREATE_PATH
    assert json.loads(seen[0].content) == {"templateId": WORKBENCH_TEMPLATE}
    assert seen[0].headers["x-session-id"] == "test-credential"
    assert seen[0].headers["x-org-id"] == "org-A"


def test_created_task_id_parses_native_and_legacy_responses_without_credentials():
    assert created_task_id({
        "respCode": "SUCCESS",
        "data": {"success": True, "taskId": "personal-task-a"},
    }, "private-credential") == "personal-task-a"
    assert created_task_id({
        "respCode": "SUCCESS",
        "taskId": "personal-task-b",
    }, "private-credential") == "personal-task-b"
    assert created_task_id({"taskId": "private-credential"}, "private-credential") == ""


def test_workbench_url_contains_task_and_session_ids():
    assert workbench_task_url("personal-task", "session-1") == (
        f"{WORKBENCH_ORIGIN}/szleakage-workspace/#/project/personal-task/session-1"
        f"?spAgentId={WORKBENCH_TEMPLATE}"
    )


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    settings = {
        "paths": {"runtime_dir": str(tmp_path)},
        "database": {"user": "test", "password": "test"},
        "platform": {"enabled": True, "retries": 2},
        "watermark": {"enabled": False},
    }
    monkeypatch.setattr(api, "_STATE", {})
    monkeypatch.setattr(api, "make_pg_connector", lambda *args: lambda: api._STATE["repo"]._connect())
    monkeypatch.setattr(api, "SqlExecutor", lambda **kwargs: StubSqlExecutor())
    api.bootstrap(settings)
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    authorize(client)
    return client, settings


def authorize(client, account="A"):
    attach_password_login(client, account=account)
    _, result = _password_login(client)
    assert result.status_code == 200, result.text
    assert f"secret-cookie-{account}" not in result.text


def connect_platform(monkeypatch, handle):
    transport = httpx.MockTransport(handle)
    create_task = PlatformConnection.create_task
    fetch_model_code = PlatformConnection.fetch_model_code
    factory = api.client_from_settings

    def mocked_create_task(self):
        return create_task(self, transport=transport)

    def mocked_fetch_model_code(self):
        return fetch_model_code(self, transport=transport)

    def mocked_client_factory(*args, **kwargs):
        client = factory(*args, **kwargs)
        client.transport = transport
        return client

    monkeypatch.setattr(PlatformConnection, "create_task", mocked_create_task)
    monkeypatch.setattr(PlatformConnection, "fetch_model_code", mocked_fetch_model_code)
    monkeypatch.setattr(api, "client_from_settings", mocked_client_factory)


def password_client(tmp_path, monkeypatch, **platform_overrides):
    settings = {
        "paths": {"runtime_dir": str(tmp_path)},
        "database": {"user": "test", "password": "test"},
        "platform": {"enabled": True, "retries": 2, **platform_overrides},
        "watermark": {"enabled": False},
    }
    monkeypatch.setattr(api, "_STATE", {})
    monkeypatch.setattr(api, "make_pg_connector", lambda *args: lambda: api._STATE["repo"]._connect())
    monkeypatch.setattr(api, "SqlExecutor", lambda **kwargs: StubSqlExecutor())
    api.bootstrap(settings)
    return TestClient(app, base_url="http://127.0.0.1:8765"), settings


def test_login_survives_service_restart_when_persistence_enabled(tmp_path, monkeypatch):
    client, settings = password_client(tmp_path, monkeypatch, persist_login=True)
    attach_password_login(client)
    _, login = _password_login(client)
    assert login.status_code == 200, login.text

    saved = tmp_path / "workbench_login.json"
    assert saved.exists()
    assert saved.stat().st_mode & 0o777 == 0o600
    assert "sensitive-password" not in saved.read_text(encoding="utf-8")

    monkeypatch.setattr(api, "_STATE", {})
    api.bootstrap(settings)
    status = client.get("/api/platform/status").json()
    assert status["connected"] and status["account_name"] == "C"


def test_lost_browser_cookie_can_resume_from_saved_login(tmp_path, monkeypatch):
    client, settings = password_client(tmp_path, monkeypatch, persist_login=True)
    attach_password_login(client)
    _, login = _password_login(client)
    assert login.status_code == 200, login.text

    monkeypatch.setattr(api, "_STATE", {})
    api.bootstrap(settings)
    fresh = TestClient(app, base_url="http://127.0.0.1:8765")
    status = fresh.get("/api/platform/status")
    assert status.json()["connected"]
    assert AUTH_COOKIE + "=" in status.headers["set-cookie"]


def test_persistence_disabled_keeps_login_in_memory_only(tmp_path, monkeypatch):
    client, settings = password_client(tmp_path, monkeypatch)
    attach_password_login(client)
    _, login = _password_login(client)
    assert login.status_code == 200, login.text
    assert not (tmp_path / "workbench_login.json").exists()

    monkeypatch.setattr(api, "_STATE", {})
    api.bootstrap(settings)
    assert client.get("/api/platform/status").json()["connected"] is False


def attach_password_login(
    client,
    *,
    account="C",
    login_error=None,
    oauth_error=None,
    inline_org=True,
    calls=None,
):
    verification_ids = []

    def handle(request):
        assert str(request.url).startswith(WORKBENCH_ORIGIN)
        if request.url.path == CAPTCHA_PATH:
            verification_ids.append(request.url.params["vid"])
            return httpx.Response(
                200,
                content=b"\x89PNG\r\n\x1a\ncaptcha-image",
                headers={"Content-Type": "image/gif"},
            )
        if request.url.path == LOGIN_CONFIG_PATH:
            assert request.url.params["group"] == "login_config"
            return httpx.Response(200, json={
                "respCode": "SUCCESS",
                "data": {"list": {"login_config": [
                    {"dictKey": "login_support_way", "dictValue": "0"},
                    {"dictKey": "exponen", "dictValue": "10001"},
                    {"dictKey": "modulus"},
                ]}},
            })
        if request.url.path == AUTHORIZE_URL_PATH:
            if calls is not None:
                calls.append(request.url.path)
            assert request.headers["x-session-id"] == f"secret-cookie-{account}"
            assert json.loads(request.content) == {"redirectUri": WORKBENCH_REDIRECT_URI}
            authorize_url = WORKBENCH_ORIGIN + "/pbc/usercenter/auth/web/#/oauth/authorize?" + urlencode({
                "client_id": "client-C",
                "redirect_uri": WORKBENCH_REDIRECT_URI,
                "response_type": "code open_id",
                "scope": "basic name mobile",
            })
            return httpx.Response(200, json={
                "respCode": "SUCCESS",
                "data": {"authorizeUrl": authorize_url},
            })
        if request.url.path == OAUTH_AUTHORIZE_PATH:
            if calls is not None:
                calls.append(request.url.path)
            assert request.headers["x-session-id"] == f"secret-cookie-{account}"
            body = json.loads(request.content)
            assert body == {
                "userOauthApproval": True,
                "clientId": "client-C",
                "responseType": "code open_id",
                "scope": "basic name mobile",
                "redirectUri": WORKBENCH_REDIRECT_URI,
            }
            if oauth_error:
                return httpx.Response(200, json={"respCode": "E099", "respMsg": oauth_error})
            return httpx.Response(200, json={
                "respCode": "SUCCESS",
                "data": {"code": f"code-{account}", "redirectUri": WORKBENCH_REDIRECT_URI + "?code=" + f"code-{account}"},
            })
        if request.url.path == AUTH_CODE_LOGIN_PATH:
            if calls is not None:
                calls.append(request.url.path)
            assert request.headers["x-session-id"] == f"secret-cookie-{account}"
            assert json.loads(request.content) == {
                "authCode": f"code-{account}",
                "redirectUri": WORKBENCH_REDIRECT_URI,
            }
            return httpx.Response(200, json={
                "respCode": "SUCCESS",
                "data": {
                    "id": f"user-{account}",
                    "personName": f"account-{account}",
                    "orgAuths": [{"organization": {"id": "org-C"}}],
                    "xSessionId": f"secret-exchange-cookie-{account}",
                },
            })
        assert request.url.path == PASSWORD_LOGIN_PATH
        if calls is not None:
            calls.append(request.url.path)
        body = json.loads(request.content)
        if login_error:
            return httpx.Response(200, json={"respCode": "E001", "respMsg": login_error})
        parameters = body["passwordLoginParam"]
        assert body["mode"] == "PASSWORD"
        assert parameters["mobile"] == "13800000000"
        assert parameters["userPassword"] != "sensitive-password"
        assert parameters["vcode"] == "1234"
        assert parameters["vid"] == verification_ids[-1]
        login_data = {
            "id": f"user-{account}",
            "userName": account,
            "xSessionId": f"secret-cookie-{account}",
        }
        if inline_org:
            login_data["orgAuths"] = [{"organization": {"id": "org-C"}}]
        return httpx.Response(200, json={
            "respCode": "SUCCESS",
            "data": login_data,
        })

    api.state()["workbench_auth"].transport = httpx.MockTransport(handle)


def create(client, ref=None):
    return client.post("/api/platform/sessions", json={"request_id": ref or uuid4().hex})


def run(client, ref, case_ids=("CX-001",)):
    result = client.post("/api/runs", json={"session_ref": ref, "case_ids": case_ids})
    assert result.status_code == 200, result.text
    run_id = result.json()["run_id"]
    api.state()["jobs"][run_id].join(timeout=2)
    assert not api.state()["jobs"][run_id].is_alive()
    return client.get(f"/api/runs/{run_id}").json()


def complete(session_id):
    payloads = [
        {"type": "response.created", "session_id": session_id},
        {"type": "response.output_item.done", "item": {"type": "function_call", "name": "exec",
            "call_id": "test-call", "arguments": '{"command":"leakage-agent-cli invoke year_missed_rate"}'}},
        {"type": "response.output_text.delta", "delta": "产销差率为 5%"},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    body = "".join(f"data: {json.dumps(payload)}\n\n" for payload in payloads)
    return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})


def _password_login(client):
    captcha = client.get("/api/platform/auth/captcha")
    assert captcha.status_code == 200, captcha.text
    challenge = captcha.json()["challenge_id"]
    result = client.post("/api/platform/auth/login", json={
        "challenge_id": challenge,
        "account": "13800000000",
        "password": "sensitive-password",
        "verification_code": "1234",
    })
    return challenge, result


def test_password_login_with_inline_org_creates_a_session(tmp_path, monkeypatch):
    client, _ = password_client(tmp_path, monkeypatch)
    attach_password_login(client)
    challenge, login = _password_login(client)
    assert login.status_code == 200, login.text
    assert "HttpOnly" in login.headers["set-cookie"] and "Max-Age=28800" in login.headers["set-cookie"]
    assert "secret-cookie-C" not in login.text and "sensitive-password" not in login.text

    status = client.get("/api/platform/status").json()
    assert status["password_login_available"]
    assert status["connected"] and status["account_name"] == "C"

    messages = []

    def platform_handle(request):
        body = json.loads(request.content)
        assert request.headers["x-session-id"] == "secret-cookie-C"
        assert request.headers["x-org-id"] == "org-C"
        if request.url.path == TASK_CREATE_PATH:
            assert body == {"templateId": WORKBENCH_TEMPLATE}
            return httpx.Response(200, json={
                "respCode": "SUCCESS",
                "data": {"success": True, "taskId": "personal-password"},
            })
        if request.url.path == TEMPLATE_DETAIL_PATH:
            assert body == {"id": WORKBENCH_TEMPLATE}
            return httpx.Response(200, json={
                "respCode": "SUCCESS",
                "data": {"modelInfo": {"code": "DeepSeek-V4-Flash-INT8"}},
            })
        messages.append(body)
        return complete("session-password")

    connect_platform(monkeypatch, platform_handle)
    created = create(client)
    ref = created.json()["ref"]
    batch = run(client, ref)
    assert batch["status"] == "COMPLETED"
    assert batch["platform_session"]["session_id"] == "session-password"
    assert messages[0]["sessionId"] == ""
    assert challenge and messages[0]["taskId"] == "personal-password"
    assert "taskName" not in messages[0]
    assert messages[0]["modelCode"] == "DeepSeek-V4-Flash-INT8"


def test_password_login_resolves_current_org_when_login_response_omits_it(tmp_path, monkeypatch):
    client, _ = password_client(tmp_path, monkeypatch)
    calls = []
    attach_password_login(client, inline_org=False, calls=calls)
    _, login = _password_login(client)
    assert login.status_code == 200, login.text
    assert calls == [PASSWORD_LOGIN_PATH, AUTHORIZE_URL_PATH, OAUTH_AUTHORIZE_PATH, AUTH_CODE_LOGIN_PATH]

    status = client.get("/api/platform/status").json()
    assert status["connected"]
    assert status["account_name"] == "account-C"
    assert "secret-" not in json.dumps(status)

    def platform_handle(request):
        assert request.headers["x-session-id"] == "secret-exchange-cookie-C"
        assert request.headers["x-org-id"] == "org-C"
        assert request.url.path == TASK_CREATE_PATH
        assert json.loads(request.content) == {"templateId": WORKBENCH_TEMPLATE}
        return httpx.Response(200, json={
            "respCode": "SUCCESS",
            "data": {"success": True, "taskId": "personal-oauth"},
        })

    connect_platform(monkeypatch, platform_handle)
    assert create(client).status_code == 200


def test_organization_resolution_failure_is_not_reported_as_bad_password(tmp_path, monkeypatch):
    client, _ = password_client(tmp_path, monkeypatch)
    attach_password_login(client, inline_org=False, oauth_error="sensitive authorization failure")
    _, failed = _password_login(client)
    assert failed.status_code == 502
    assert failed.json()["detail"]["code"] == "platform_org_unavailable"
    assert "账号、密码或验证码不正确" not in failed.text
    assert "sensitive authorization failure" not in failed.text
    assert "secret-cookie-C" not in failed.text


def test_password_login_errors_never_echo_credentials(tmp_path, monkeypatch):
    client, _ = password_client(tmp_path, monkeypatch)
    attach_password_login(client, login_error="bad sensitive-password")
    challenge, failed = _password_login(client)
    assert failed.status_code == 401
    assert failed.json()["detail"]["code"] == "platform_login_failed"
    assert "sensitive-password" not in failed.text and challenge not in failed.text

    replay = client.post("/api/platform/auth/login", json={
        "challenge_id": challenge,
        "account": "13800000000",
        "password": "sensitive-password",
        "verification_code": "1234",
    })
    assert replay.status_code == 401
    assert replay.json()["detail"]["code"] == "platform_login_expired"
    assert "sensitive-password" not in replay.text

    malformed = client.post("/api/platform/auth/login", json={"password": "sensitive-password"})
    assert malformed.status_code == 400
    assert "sensitive-password" not in malformed.text
    assert "xSessionId" not in malformed.text


def test_create_two_sessions_and_persist_first_stream_binding(workbench, monkeypatch):
    client, _ = workbench
    task_requests, messages, unexpected_paths = [], [], []

    def handle(request):
        body = json.loads(request.content)
        assert request.headers["x-session-id"] == "secret-cookie-A"
        assert request.headers["cookie"] == "SESSION_ID=secret-cookie-A"
        if request.url.path == TASK_CREATE_PATH:
            assert body == {"templateId": WORKBENCH_TEMPLATE}
            task_requests.append(body)
            return httpx.Response(200, json={
                "respCode": "SUCCESS",
                "data": {"success": True, "taskId": f"personal-{len(task_requests)}"},
            })
        if request.url.path == TEMPLATE_DETAIL_PATH:
            assert body == {"id": WORKBENCH_TEMPLATE}
            return httpx.Response(200, json={
                "respCode": "SUCCESS",
                "data": {"modelInfo": {"code": "DeepSeek-V4-Flash-INT8"}},
            })
        if request.url.path != STREAM_PATH:
            unexpected_paths.append(request.url.path)
            return httpx.Response(404)
        assert body["templateId"] == WORKBENCH_TEMPLATE
        messages.append(body)
        if body["sessionId"]:
            return complete(body["sessionId"])
        new_session_number = sum(not payload["sessionId"] for payload in messages)
        return complete(f"session-{new_session_number}")

    connect_platform(monkeypatch, handle)
    raw_request = json.dumps({"request_id": uuid4().hex}).encode()
    assert client.post("/api/platform/sessions", content=raw_request).status_code in {415, 422}
    assert not task_requests
    ref_a = create(client).json()["ref"]
    assert create(client, ref_a).json()["ref"] == ref_a and len(task_requests) == 1
    selected = client.get("/api/platform/status", params={"session_ref": ref_a}).json()["selected_session"]
    assert selected["awaiting_first_question"]
    assert selected["task_id"] == "personal-1"
    assert "task_name" not in selected
    assert selected["workbench_url"] == workbench_task_url("personal-1")
    run_a = run(client, ref_a, ("CX-001", "CX-002"))
    ready_a = client.get("/api/platform/status", params={"session_ref": ref_a}).json()["selected_session"]
    assert ready_a["workbench_url"] == workbench_task_url("personal-1", "session-1")
    ref_b = create(client).json()["ref"]
    run_b = run(client, ref_b)
    assert [payload["sessionId"] for payload in messages] == ["", "session-1", ""]
    assert [payload["taskId"] for payload in messages] == ["personal-1", "personal-1", "personal-2"]
    assert all("taskName" not in payload for payload in messages)
    assert {payload["modelCode"] for payload in messages} == {"DeepSeek-V4-Flash-INT8"}
    assert task_requests == [{"templateId": WORKBENCH_TEMPLATE}] * 2
    assert unexpected_paths == []
    identity = api.state()["workbench_auth"].identity(client.cookies.get(AUTH_COOKIE))
    sessions = api.state()["repo"].list_platform_sessions(PlatformConnection({}, identity).profile_id)
    assert {session["task_id"] for session in sessions[:2]} == {"personal-1", "personal-2"}
    for expected, ref, batch in [("session-1", ref_a, run_a), ("session-2", ref_b, run_b)]:
        assert batch["status"] == "COMPLETED"
        assert batch["platform_session"]["ref"] == ref
        assert batch["platform_session"]["session_id"] == expected
        detail = api.state()["repo"].load_case_detail(batch["run_id"], "CX-001")
        assert detail["agent_answer"]["text"] == "产销差率为 5%"
        assert detail["agent_answer"]["raw"]["response"]["timings"]["completed_ms"] is not None
        assert detail["process"]["timeline"]


def test_first_stream_without_id_keeps_original_session_blocked(workbench, monkeypatch):
    client, settings = workbench
    messages, task_requests = [], []

    def handle(request):
        body = json.loads(request.content)
        if request.url.path == TASK_CREATE_PATH:
            assert body == {"templateId": WORKBENCH_TEMPLATE}
            task_requests.append(body)
            return httpx.Response(200, json={
                "respCode": "SUCCESS",
                "data": {"success": True, "taskId": f"personal-{len(task_requests)}"},
            })
        if request.url.path == TEMPLATE_DETAIL_PATH:
            return httpx.Response(200, json={
                "respCode": "SUCCESS",
                "data": {"modelInfo": {"code": "DeepSeek-V4-Flash-INT8"}},
            })
        assert request.url.path == STREAM_PATH
        assert body["taskId"] == ("personal-1" if not messages else "personal-2")
        messages.append(body)
        if len(messages) == 1:
            return httpx.Response(200, text='data: {"type":"heartbeat"}\n\n',
                                  headers={"Content-Type": "text/event-stream"})
        return complete("session-b")

    connect_platform(monkeypatch, handle)
    ref_a = create(client).json()["ref"]
    run_a = run(client, ref_a, ("CX-001", "CX-002"))
    assert run_a["status"] == "INTERRUPTED" and len(messages) == 1
    assert run_a["platform_session"]["session_id"] is None
    api.bootstrap(settings)
    authorize(client)
    ref_b = create(client).json()["ref"]
    assert run(client, ref_b)["status"] == "COMPLETED"
    platform = client.get("/api/platform/status", params={"session_ref": ref_b}).json()
    assert not platform["blocked"] and platform["pending_sessions"] == [
        {"ref": ref_a, "session_id": None, "task_id": "personal-1", "run_id": run_a["run_id"]},
    ]
    assert client.post("/api/runs", json={"session_ref": ref_a, "case_ids": ["CX-001"]}).status_code == 409
    confirmation = {"confirmed_idle": True, "session_ref": ref_a, "run_id": "stale"}
    assert client.post("/api/platform/confirm-idle", json=confirmation).status_code == 409
    confirmation["run_id"] = run_a["run_id"]
    assert client.post("/api/platform/confirm-idle", json=confirmation).status_code == 200
    assert not client.get("/api/platform/status", params={"session_ref": ref_b}).json()["pending_sessions"]
    retried = client.post("/api/runs", json={"session_ref": ref_a, "case_ids": ["CX-001"]})
    assert retried.json()["detail"]["code"] == "platform_session_retired"
    assert len(messages) == 2


def test_task_creation_timeout_is_not_retried(workbench, monkeypatch):
    client, _ = workbench
    calls = []

    def handle(request):
        calls.append(request.url.path)
        raise httpx.ReadTimeout("unknown result", request=request)

    connect_platform(monkeypatch, handle)
    ref = uuid4().hex
    first = create(client, ref)
    assert first.status_code == 502
    assert first.json()["detail"]["code"] == "platform_creation_uncertain"
    second = create(client, ref)
    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "platform_creation_unconfirmed"
    assert calls == [TASK_CREATE_PATH]
    reserved = api.state()["repo"].get_platform_session(ref)
    assert reserved and reserved["task_id"] is None and reserved["task_name"] is None


def test_expired_authorization_requires_workbench_authorization(workbench, monkeypatch):
    client, _ = workbench
    calls = []

    def handle(request):
        credential = request.headers["x-session-id"]
        calls.append(credential)
        if credential == "secret-cookie-A":
            return httpx.Response(200, json={"respCode": "E201"})
        assert request.url.path == TASK_CREATE_PATH
        return httpx.Response(200, json={
            "respCode": "SUCCESS",
            "data": {"success": True, "taskId": "personal-b"},
        })

    connect_platform(monkeypatch, handle)
    ref = uuid4().hex
    assert create(client, ref).status_code == 401
    status = client.get("/api/platform/status").json()
    assert not status["connected"] and "secret-cookie" not in json.dumps(status)
    assert create(client, ref).status_code == 401 and calls == ["secret-cookie-A"]
    authorize(client, "B")
    assert create(client, ref).status_code == 200
    assert client.get("/api/platform/status").json()["account_name"] == "B"


def test_switch_account_uses_current_identity_and_rejects_former_session(workbench, monkeypatch):
    client, _ = workbench
    remote_calls = []

    def handle(request):
        body = json.loads(request.content)
        identity = request.headers["x-session-id"].rsplit("-", 1)[-1]
        remote_calls.append((identity, request.url.path, request.headers["x-org-id"]))
        if request.url.path == TASK_CREATE_PATH:
            assert body == {"templateId": WORKBENCH_TEMPLATE}
            return httpx.Response(200, json={
                "respCode": "SUCCESS",
                "data": {"success": True, "taskId": f"personal-{identity}"},
            })
        if request.url.path == TEMPLATE_DETAIL_PATH:
            return httpx.Response(200, json={
                "respCode": "SUCCESS",
                "data": {"modelInfo": {"code": "DeepSeek-V4-Flash-INT8"}},
            })
        assert request.url.path == STREAM_PATH
        assert body["taskId"] == f"personal-{identity}"
        return complete(f"session-{identity}")

    connect_platform(monkeypatch, handle)
    first_cookie = client.cookies.get(AUTH_COOKIE)
    ref_a = create(client).json()["ref"]
    assert run(client, ref_a)["platform_session"]["session_id"] == "session-A"
    authorize(client, "B")
    status = client.get("/api/platform/status", params={"session_ref": ref_a}).json()
    assert status["account_name"] == "B" and status["selected_session"] is None
    assert client.post("/api/runs", json={"session_ref": ref_a, "case_ids": ["CX-001"]}).status_code == 404
    assert create(client, ref_a).status_code == 404
    ref_b = create(client).json()["ref"]
    assert run(client, ref_b)["platform_session"]["session_id"] == "session-B"
    assert remote_calls == [
        ("A", TASK_CREATE_PATH, "org-C"), ("A", TEMPLATE_DETAIL_PATH, "org-C"), ("A", STREAM_PATH, "org-C"),
        ("B", TASK_CREATE_PATH, "org-C"), ("B", TEMPLATE_DETAIL_PATH, "org-C"), ("B", STREAM_PATH, "org-C"),
    ]
    another_browser = TestClient(app, base_url="http://127.0.0.1:8765")
    another_browser.cookies.set(AUTH_COOKIE, first_cookie)
    assert not another_browser.get("/api/platform/status").json()["connected"]
    assert create(another_browser).status_code == 401


def test_project_space_endpoints_are_removed(workbench):
    client, _ = workbench
    assert client.get("/api/platform/spaces").status_code == 404
    assert client.post("/api/platform/default-space", json={"space_id": "space-a"}).status_code == 404


def test_password_login_requires_local_same_origin(workbench):
    client, _ = workbench
    assert client.post(
        "/api/platform/auth/login",
        json={},
        headers={"Sec-Fetch-Site": "cross-site"},
    ).status_code == 415
    other_host = TestClient(app, base_url="http://not-the-local-app.example")
    assert other_host.get("/api/platform/auth/captcha").status_code == 400
    assert other_host.post("/api/platform/auth/login", json={}).status_code == 400


def test_logout_discards_only_process_memory_session(workbench):
    client, _ = workbench
    assert client.get("/api/platform/status").json()["connected"]
    response = client.post("/api/platform/auth/logout", json={})
    assert response.status_code == 200
    status = client.get("/api/platform/status")
    assert not status.json()["connected"]
    assert status.headers["cache-control"] == "no-store"
