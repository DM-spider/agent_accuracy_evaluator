"""Unit tests for dual-platform workbench auth, saved credentials, and session layer."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from urllib.parse import urlencode

import httpx
import pytest

from evaluator.agent_client import client_from_settings
from evaluator.models import CaseContract, RunContext
from evaluator.platform_session import (
    LLM_LIST_PATH,
    STREAM_PATH,
    TASK_CREATE_PATH,
    TEMPLATE_DETAIL_PATH,
    TEMPLATE_LIST_PATH,
    TEMPLATE_ORG_LIST_PATH,
    PlatformConnection,
    PlatformSessionError,
    workbench_task_url,
)
from evaluator.stream_client import StreamAgentClient
from evaluator.workbench_auth import (
    AUTH_CODE_LOGIN_PATH,
    AUTH_COOKIE,
    AUTHORIZE_URL_PATH,
    CAPTCHA_PATH,
    LOGIN_CONFIG_PATH,
    OAUTH_AUTHORIZE_PATH,
    PASSWORD_LOGIN_PATH,
    PLATFORM_SLOTS,
    SAVED_CREDENTIALS_FILE,
    SECONDARY_AUTH_COOKIE,
    SECONDARY_WORKBENCH_REDIRECT_URI,
    SECONDARY_WORKBENCH_REFERER,
    WORKBENCH_ORIGIN,
    WORKBENCH_REDIRECT_URI,
    WORKBENCH_REFERER,
    WORKBENCH_TEMPLATE,
    SavedCredentialStore,
    WorkbenchAuthError,
    WorkbenchAuthorization,
    normalize_slot,
    slot_config,
)


def _mock_auth_transport(
    *,
    expected_origin: str = WORKBENCH_ORIGIN,
    expected_referer: str = WORKBENCH_REFERER,
    expected_redirect_uri: str = WORKBENCH_REDIRECT_URI,
    expected_account: str = "13800000000",
    account_tag: str = "A",
    inline_org: bool = True,
    fail_login: bool = False,
    captured: list | None = None,
):
    verification_ids: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        assert str(request.url).startswith(expected_origin)
        if captured is not None:
            captured.append(request)
        if request.url.path == CAPTCHA_PATH:
            verification_ids.append(request.url.params["vid"])
            return httpx.Response(
                200,
                content=b"\x89PNG\r\n\x1a\ncaptcha-bytes",
                headers={"Content-Type": "image/png"},
            )
        if request.url.path == LOGIN_CONFIG_PATH:
            return httpx.Response(
                200,
                json={
                    "respCode": "SUCCESS",
                    "data": {
                        "list": {
                            "login_config": [
                                {"dictKey": "exponen", "dictValue": "10001"},
                                {"dictKey": "modulus"},
                            ]
                        }
                    },
                },
            )
        if request.url.path == PASSWORD_LOGIN_PATH:
            body = json.loads(request.content)
            params = body["passwordLoginParam"]
            assert body["mode"] == "PASSWORD"
            assert params["mobile"] == expected_account
            assert params["vid"] == verification_ids[-1]
            assert params["userPassword"]  # RSA encrypted
            if fail_login:
                return httpx.Response(200, json={"respCode": "E001", "respMsg": "bad password"})
            data = {
                "id": f"user-{account_tag}",
                "userName": f"name-{account_tag}",
                "xSessionId": f"cred-{account_tag}",
            }
            if inline_org:
                data["orgAuths"] = [{"organization": {"id": f"org-{account_tag}"}}]
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": data})
        if request.url.path == AUTHORIZE_URL_PATH:
            assert request.headers["origin"] == expected_origin
            assert request.headers["referer"] == expected_referer
            assert json.loads(request.content) == {"redirectUri": expected_redirect_uri}
            authorize_url = expected_origin + "/pbc/usercenter/auth/web/#/oauth/authorize?" + urlencode({
                "client_id": f"client-{account_tag}",
                "redirect_uri": expected_redirect_uri,
                "response_type": "code open_id",
                "scope": "basic",
            })
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"authorizeUrl": authorize_url}})
        if request.url.path == OAUTH_AUTHORIZE_PATH:
            assert request.headers["referer"] == expected_referer
            body = json.loads(request.content)
            assert body["redirectUri"] == expected_redirect_uri
            return httpx.Response(
                200,
                json={
                    "respCode": "SUCCESS",
                    "data": {"redirectUri": f"{expected_redirect_uri}?code=code-{account_tag}"},
                },
            )
        if request.url.path == AUTH_CODE_LOGIN_PATH:
            assert request.headers["referer"] == expected_referer
            assert json.loads(request.content) == {
                "authCode": f"code-{account_tag}",
                "redirectUri": expected_redirect_uri,
            }
            return httpx.Response(
                200,
                json={
                    "respCode": "SUCCESS",
                    "data": {
                        "id": f"user-{account_tag}",
                        "personName": f"account-{account_tag}",
                        "orgAuths": [{"organization": {"id": f"org-{account_tag}"}}],
                        "xSessionId": f"exchange-cred-{account_tag}",
                    },
                },
            )
        return httpx.Response(404)

    return httpx.MockTransport(handle)


def _run_context() -> RunContext:
    return RunContext(
        run_id="r-dual",
        anchor_time=datetime(2026, 11, 6, tzinfo=timezone.utc),
        current_month="202611",
        previous_month="202610",
        current_month_start="2026-11-01",
        next_month_start="2026-12-01",
        current_month_end="2026-11-30",
        previous_month_start="2026-10-01",
        previous_month_end="2026-10-31",
        year_start="2026-01-01",
        today="2026-11-06",
        yesterday="2026-11-05",
        yoy_month="202510",
    )


def _case() -> CaseContract:
    return CaseContract(case_id="C-DUAL", question="今天漏损率怎么样？", result_type="stat", numeric_evaluable=True)


# --- 1. Platform slots & normalization ---


def test_platform_slot_config_and_normalization():
    assert normalize_slot(None) == "primary"
    assert normalize_slot("") == "primary"
    assert normalize_slot("primary") == "primary"
    assert normalize_slot("a") == "primary"
    assert normalize_slot("A") == "primary"
    assert normalize_slot("secondary") == "secondary"
    assert normalize_slot("b") == "secondary"
    assert normalize_slot(" B ") == "secondary"

    with pytest.raises(ValueError, match="unknown platform slot"):
        normalize_slot("third")

    primary = slot_config("a")
    assert primary is PLATFORM_SLOTS["primary"]
    assert primary.origin == WORKBENCH_ORIGIN
    assert primary.referer == WORKBENCH_REFERER
    assert primary.redirect_uri == WORKBENCH_REDIRECT_URI
    assert primary.default_template_id == WORKBENCH_TEMPLATE
    assert primary.supports_template_selection is False
    assert primary.cookie_name == AUTH_COOKIE

    secondary = slot_config("b")
    assert secondary is PLATFORM_SLOTS["secondary"]
    assert secondary.origin == WORKBENCH_ORIGIN
    assert secondary.referer == SECONDARY_WORKBENCH_REFERER
    assert secondary.redirect_uri == SECONDARY_WORKBENCH_REDIRECT_URI
    assert secondary.default_template_id == ""
    assert secondary.supports_template_selection is True
    assert secondary.cookie_name == SECONDARY_AUTH_COOKIE


# --- 2. SavedCredentialStore ---


def test_saved_credential_store_persistence_permissions_and_redaction(tmp_path):
    store_path = tmp_path / SAVED_CREDENTIALS_FILE
    store = SavedCredentialStore(store_path)
    store.save_credentials("primary", " 13800000000 ", "SuperSecret!123")
    store.save_selected_template("secondary", "tpl-42", "通用分析助手")

    assert store_path.exists()
    assert store_path.stat().st_mode & 0o777 == 0o600

    raw = json.loads(store_path.read_text(encoding="utf-8"))
    assert raw["version"] == 1
    assert raw["slots"]["primary"]["account"] == "13800000000"
    assert raw["slots"]["primary"]["password"] == "SuperSecret!123"
    assert raw["slots"]["secondary"]["selected_template_id"] == "tpl-42"
    assert raw["slots"]["secondary"]["selected_template_name"] == "通用分析助手"
    assert isinstance(raw["slots"]["primary"]["updated_at"], float)

    # Never expose plaintext password in public_info or repr
    info = store.public_info("primary")
    assert info == {
        "account": "13800000000",
        "has_saved_password": True,
        "selected_template_id": "",
        "selected_template_name": "",
    }
    assert "SuperSecret!123" not in json.dumps(info)
    assert "SuperSecret!123" not in repr(store)

    # Exact account match only
    assert store.get_password("primary", "13800000000") == "SuperSecret!123"
    assert store.get_password("primary", " 13800000000 ") == "SuperSecret!123"
    assert store.get_password("primary", "13900000000") == ""
    assert store.get_password("secondary", "13800000000") == ""

    # Reload from disk
    reloaded = SavedCredentialStore(store_path)
    assert reloaded.get_password("primary", "13800000000") == "SuperSecret!123"
    assert reloaded.public_info("secondary") == {
        "account": "",
        "has_saved_password": False,
        "selected_template_id": "tpl-42",
        "selected_template_name": "通用分析助手",
    }

    # Saving template preference preserves saved credentials
    reloaded.save_selected_template("primary", "tpl-1", "模板一")
    assert reloaded.get_password("primary", "13800000000") == "SuperSecret!123"
    assert reloaded.public_info("primary")["selected_template_id"] == "tpl-1"

    # Clearing credentials clears password and sets has_saved_password=False
    reloaded.clear_credentials("primary")
    assert reloaded.get_password("primary", "13800000000") == ""
    assert reloaded.public_info("primary")["has_saved_password"] is False
    assert reloaded.public_info("primary")["account"] == ""


def test_saved_credential_store_in_memory_only():
    store = SavedCredentialStore(None)
    store.save_credentials("b", "13911112222", "MemPass#1")
    assert store.get_password("secondary", "13911112222") == "MemPass#1"
    assert store.public_info("secondary")["has_saved_password"] is True
    store.clear_credentials("secondary")
    assert store.get_password("secondary", "13911112222") == ""


# --- 3. WorkbenchAuthorization saved password reuse & dual slots ---


def test_password_login_saves_and_reuses_saved_password(tmp_path):
    store = SavedCredentialStore(tmp_path / SAVED_CREDENTIALS_FILE)
    auth = WorkbenchAuthorization(
        slot="primary",
        credential_store=store,
        transport=_mock_auth_transport(expected_account="13800000000", account_tag="A"),
    )

    # Initial login remembers credentials
    challenge1, _ = auth.begin_password_login()
    key1 = auth.password_login(challenge1, "13800000000", "MySecretPass!", "1234")
    assert auth.identity(key1) is not None
    assert auth.saved_account_info()["account"] == "13800000000"
    assert auth.saved_account_info()["has_saved_password"] is True
    assert "MySecretPass!" not in json.dumps(auth.saved_account_info())

    # Second login with empty password + use_saved_password=True reuses saved password
    challenge2, _ = auth.begin_password_login()
    key2 = auth.password_login(challenge2, "13800000000", "", "5678", use_saved_password=True)
    assert auth.identity(key2) is not None

    # Empty password without explicit use_saved_password also reuses matching saved password
    challenge3, _ = auth.begin_password_login()
    key3 = auth.password_login(challenge3, "13800000000", "", "9999")
    assert auth.identity(key3) is not None

    # Switching account with empty password does NOT reuse old account's password
    challenge4, _ = auth.begin_password_login()
    with pytest.raises(WorkbenchAuthError) as exc_info:
        auth.password_login(challenge4, "13999999999", "", "1234", use_saved_password=True)
    assert exc_info.value.code == "platform_login_invalid"
    assert exc_info.value.status == 400
    assert "MySecretPass!" not in str(exc_info.value)

    # Save template preference and clear saved credentials via helper methods
    auth.save_selected_template("tpl-9", "漏损专员")
    assert auth.saved_account_info()["selected_template_id"] == "tpl-9"
    assert auth.saved_account_info()["selected_template_name"] == "漏损专员"

    auth.clear_saved_credentials()
    assert auth.saved_account_info()["has_saved_password"] is False
    challenge5, _ = auth.begin_password_login()
    with pytest.raises(WorkbenchAuthError) as exc_info2:
        auth.password_login(challenge5, "13800000000", "", "1234", use_saved_password=True)
    assert exc_info2.value.code == "platform_login_invalid"
    assert exc_info2.value.status == 400


def test_dual_slot_workbench_auth_uses_slot_referer_and_independent_session_files(tmp_path):
    store = SavedCredentialStore(tmp_path / SAVED_CREDENTIALS_FILE)
    primary_calls: list[httpx.Request] = []
    secondary_calls: list[httpx.Request] = []

    primary_path = tmp_path / "workbench_login.json"
    secondary_path = tmp_path / "workbench_login_b.json"

    auth_a = WorkbenchAuthorization(
        slot="primary",
        sessions_path=primary_path,
        credential_store=store,
        transport=_mock_auth_transport(
            expected_referer=WORKBENCH_REFERER,
            expected_redirect_uri=WORKBENCH_REDIRECT_URI,
            expected_account="13800000001",
            account_tag="A",
            inline_org=False,
            captured=primary_calls,
        ),
    )
    auth_b = WorkbenchAuthorization(
        slot="secondary",
        sessions_path=secondary_path,
        credential_store=store,
        transport=_mock_auth_transport(
            expected_referer=SECONDARY_WORKBENCH_REFERER,
            expected_redirect_uri=SECONDARY_WORKBENCH_REDIRECT_URI,
            expected_account="13800000002",
            account_tag="B",
            inline_org=False,
            captured=secondary_calls,
        ),
    )

    ch_a, _ = auth_a.begin_password_login()
    key_a = auth_a.password_login(ch_a, "13800000001", "PassA!", "1111")
    ch_b, _ = auth_b.begin_password_login()
    key_b = auth_b.password_login(ch_b, "13800000002", "PassB!", "2222")

    assert auth_a.identity(key_a).user_id == "user-A"
    assert auth_b.identity(key_b).user_id == "user-B"
    assert auth_a.identity(key_b) is None
    assert auth_b.identity(key_a) is None

    # Verify distinct referer/redirectUri in OAuth calls
    a_auth_url_req = next(r for r in primary_calls if r.url.path == AUTHORIZE_URL_PATH)
    b_auth_url_req = next(r for r in secondary_calls if r.url.path == AUTHORIZE_URL_PATH)
    assert a_auth_url_req.headers["referer"] == WORKBENCH_REFERER
    assert json.loads(a_auth_url_req.content) == {"redirectUri": WORKBENCH_REDIRECT_URI}
    assert b_auth_url_req.headers["referer"] == SECONDARY_WORKBENCH_REFERER
    assert json.loads(b_auth_url_req.content) == {"redirectUri": SECONDARY_WORKBENCH_REDIRECT_URI}

    # Verify independent session files survive reload without interference
    assert primary_path.exists() and secondary_path.exists()
    reloaded_a = WorkbenchAuthorization(slot="primary", sessions_path=primary_path, credential_store=store)
    reloaded_b = WorkbenchAuthorization(slot="secondary", sessions_path=secondary_path, credential_store=store)
    assert reloaded_a.restore()[1].user_id == "user-A"
    assert reloaded_b.restore()[1].user_id == "user-B"
    assert reloaded_a.saved_account_info()["account"] == "13800000001"
    assert reloaded_b.saved_account_info()["account"] == "13800000002"


# --- 4. PlatformConnection: list_templates, empty template_id, profile_id, URL ---


def test_list_templates_org_list_normalization_and_sanitization():
    identity = SimpleNamespace(user_id="u1", org_id="org-1", credential="secret-cred-xyz")
    conn = PlatformConnection(
        {"headers_timeout_seconds": 5},
        identity,
        referer=SECONDARY_WORKBENCH_REFERER,
        template_id="",
        slot="secondary",
    )
    seen = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.url.path == TEMPLATE_ORG_LIST_PATH
        assert request.headers["referer"] == SECONDARY_WORKBENCH_REFERER
        assert json.loads(request.content) == {"orgId": "org-1", "pageNum": 1, "pageSize": 999}
        return httpx.Response(
            200,
            json={
                "respCode": "SUCCESS",
                "data": {
                    "records": [
                        {
                            "id": 1001,
                            "name": "漏损排查专家",
                            "description": "排查片区漏损",
                            "modelInfo": {"code": "DeepSeek-V4"},
                        },
                        {
                            "templateId": "tpl-2",
                            "templateName": "通用助手",
                            "desc": "日常问答",
                            "modelCode": "Qwen-Max",
                        },
                        {
                            # Duplicate id should be skipped
                            "id": "tpl-2",
                            "name": "重复项",
                        },
                        {
                            # Item with credential in id must be dropped completely
                            "id": "bad-secret-cred-xyz",
                            "name": "恶意模板",
                        },
                        {
                            # Item with credential in fields must strip/reject those field values
                            "id": "tpl-sanitized",
                            "name": "leaks secret-cred-xyz",
                            "title": "安全标题",
                            "description": "contains secret-cred-xyz",
                            "modelCode": "secret-cred-xyz",
                        },
                    ]
                },
            },
        )

    templates = conn.list_templates(transport=httpx.MockTransport(handle))
    assert len(seen) == 1
    assert templates == [
        {
            "id": "1001",
            "name": "漏损排查专家",
            "description": "排查片区漏损",
            "model_code": "DeepSeek-V4",
        },
        {
            "id": "tpl-2",
            "name": "通用助手",
            "description": "日常问答",
            "model_code": "Qwen-Max",
        },
        {
            "id": "tpl-sanitized",
            "name": "安全标题",
            "description": "",
            "model_code": "",
        },
    ]
    assert "secret-cred-xyz" not in json.dumps(templates, ensure_ascii=False)


def test_list_templates_falls_back_to_list_on_404():
    identity = SimpleNamespace(user_id="u1", org_id="org-1", credential="cred-1")
    conn = PlatformConnection(
        {"headers_timeout_seconds": 5},
        identity,
        referer=SECONDARY_WORKBENCH_REFERER,
        template_id="",
        slot="secondary",
    )
    paths = []

    def handle(request: httpx.Request) -> httpx.Response:
        paths.append((request.url.path, json.loads(request.content)))
        if request.url.path == TEMPLATE_ORG_LIST_PATH:
            return httpx.Response(404, json={"message": "Not Found"})
        if request.url.path == TEMPLATE_LIST_PATH:
            return httpx.Response(
                200,
                json={
                    "respCode": "SUCCESS",
                    "data": [{"id": "tpl-fallback", "name": "兜底模板", "desc": "来自 list 接口"}],
                },
            )
        return httpx.Response(500)

    templates = conn.list_templates(transport=httpx.MockTransport(handle))
    assert paths == [
        (TEMPLATE_ORG_LIST_PATH, {"orgId": "org-1", "pageNum": 1, "pageSize": 999}),
        (TEMPLATE_LIST_PATH, {"pageNum": 1, "pageSize": 999}),
    ]
    assert templates == [
        {"id": "tpl-fallback", "name": "兜底模板", "description": "来自 list 接口", "model_code": ""}
    ]


def test_list_templates_raises_auth_expired_on_e201_without_fallback():
    identity = SimpleNamespace(user_id="u1", org_id="org-1", credential="cred-expired")
    conn = PlatformConnection(
        {"headers_timeout_seconds": 5},
        identity,
        referer=SECONDARY_WORKBENCH_REFERER,
        template_id="",
        slot="secondary",
    )
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, json={"respCode": "E201", "respMsg": "session expired"})

    with pytest.raises(PlatformSessionError) as exc_info:
        conn.list_templates(transport=httpx.MockTransport(handle))
    assert exc_info.value.code == "platform_auth_expired"
    assert exc_info.value.status == 401
    assert calls == [TEMPLATE_ORG_LIST_PATH]


def test_empty_template_id_create_task_fetch_model_code_and_workbench_url():
    identity = SimpleNamespace(user_id="u1", org_id="org-1", credential="cred-b")
    conn_primary = PlatformConnection({"headers_timeout_seconds": 5}, identity)
    conn_secondary = PlatformConnection(
        {"headers_timeout_seconds": 5},
        identity,
        referer=SECONDARY_WORKBENCH_REFERER,
        template_id="",
        slot="secondary",
    )

    # Primary profile_id keeps exact backward-compatible hash
    legacy_profile = hashlib.sha256(
        json.dumps(["u1", "org-1", WORKBENCH_TEMPLATE], sort_keys=True).encode()
    ).hexdigest()
    assert conn_primary.profile_id == legacy_profile
    assert conn_secondary.profile_id != conn_primary.profile_id

    # workbench_task_url for primary (backward-compatible) and secondary (empty & non-empty template)
    assert workbench_task_url("t1", "s1") == (
        f"{WORKBENCH_ORIGIN}/szleakage-workspace/#/project/t1/s1?spAgentId={WORKBENCH_TEMPLATE}"
    )
    assert workbench_task_url("t2", "s2", referer=SECONDARY_WORKBENCH_REFERER, template_id="") == (
        f"{WORKBENCH_ORIGIN}/workspace/#/project/t2/s2"
    )
    assert workbench_task_url("t2", None, referer=SECONDARY_WORKBENCH_REFERER, template_id="tpl-88") == (
        f"{WORKBENCH_ORIGIN}/workspace/#/project/t2?spAgentId=tpl-88"
    )

    # create_task with empty template_id sends {} and secondary referer
    seen_create = []

    def handle_create(request: httpx.Request) -> httpx.Response:
        seen_create.append(request)
        assert request.url.path == TASK_CREATE_PATH
        assert request.headers["referer"] == SECONDARY_WORKBENCH_REFERER
        assert json.loads(request.content) == {}
        return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"success": True, "taskId": "task-b1"}})

    assert conn_secondary.create_task(transport=httpx.MockTransport(handle_create)) == "task-b1"
    assert len(seen_create) == 1

    # fetch_model_code with empty template_id calls llm/list and prefers isDefault
    def handle_llm_default(request: httpx.Request) -> httpx.Response:
        assert request.url.path == LLM_LIST_PATH
        assert json.loads(request.content) == {}
        return httpx.Response(
            200,
            json={
                "respCode": "SUCCESS",
                "data": [
                    {"code": "model-first", "isDefault": False},
                    {"modelCode": "model-default", "default": True},
                ],
            },
        )

    assert conn_secondary.fetch_model_code(transport=httpx.MockTransport(handle_llm_default)) == "model-default"

    # fetch_model_code falls back to first item if none is marked default
    def handle_llm_first(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"list": [{"code": "model-only"}]}})

    assert conn_secondary.fetch_model_code(transport=httpx.MockTransport(handle_llm_first)) == "model-only"

    # fetch_model_code gracefully returns "" on empty list or non-auth HTTP failure
    assert conn_secondary.fetch_model_code(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"respCode": "SUCCESS", "data": []}))
    ) == ""
    assert conn_secondary.fetch_model_code(
        transport=httpx.MockTransport(lambda req: httpx.Response(404, json={"message": "not found"}))
    ) == ""

    # fetch_model_code still raises on 401/403/E201
    with pytest.raises(PlatformSessionError) as exc_expired:
        conn_secondary.fetch_model_code(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"respCode": "E201"}))
        )
    assert exc_expired.value.code == "platform_auth_expired"
    assert exc_expired.value.status == 401

    with pytest.raises(PlatformSessionError) as exc_denied:
        conn_secondary.fetch_model_code(
            transport=httpx.MockTransport(lambda req: httpx.Response(403))
        )
    assert exc_denied.value.code == "platform_auth_denied"
    assert exc_denied.value.status == 403


def test_custom_template_id_uses_template_detail_for_model_code():
    identity = SimpleNamespace(user_id="u1", org_id="org-1", credential="cred-b")
    conn = PlatformConnection(
        {"headers_timeout_seconds": 5},
        identity,
        referer=SECONDARY_WORKBENCH_REFERER,
        template_id="tpl-custom",
        slot="secondary",
    )

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == TEMPLATE_DETAIL_PATH
        assert request.headers["referer"] == SECONDARY_WORKBENCH_REFERER
        assert json.loads(request.content) == {"id": "tpl-custom"}
        return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"modelCode": "Custom-LLM"}})

    assert conn.fetch_model_code(transport=httpx.MockTransport(handle)) == "Custom-LLM"


# --- 5. StreamAgentClient & client_from_settings ---


def test_stream_agent_client_allows_empty_template_id_and_omits_field():
    seen_bodies = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen_bodies.append((request.headers["referer"], json.loads(request.content)))
        payloads = [
            {"type": "response.created", "session_id": "sess-b1"},
            {"type": "response.output_text.delta", "delta": "通用回复"},
            {"type": "response.completed", "response": {"status": "completed"}},
        ]
        body = "".join(f"data: {json.dumps(item)}\n\n" for item in payloads)
        return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})

    created_sessions = []
    client = StreamAgentClient(
        session_id="",
        task_id="task-b1",
        template_id="",
        org_id="org-b",
        login_session="cred-b",
        origin=WORKBENCH_ORIGIN,
        referer=SECONDARY_WORKBENCH_REFERER,
        on_session_created=created_sessions.append,
        transport=httpx.MockTransport(handle),
    )
    assert client.ready_to_ask() is True

    answer = client.ask(_case(), _run_context())
    assert answer.completion_status == "completed"
    assert answer.error is None
    assert answer.text == "通用回复"
    assert created_sessions == ["sess-b1"]
    assert seen_bodies[0][0] == SECONDARY_WORKBENCH_REFERER
    assert "templateId" not in seen_bodies[0][1]
    assert seen_bodies[0][1]["taskId"] == "task-b1"
    assert seen_bodies[0][1]["sessionId"] == ""


def test_client_from_settings_supports_empty_template_and_custom_origin_referer():
    settings = {"platform": {"enabled": True, "retries": 0}}
    identity = SimpleNamespace(org_id="org-b", credential="cred-b")
    platform_session = {"session_id": "sess-1", "task_id": "task-1"}

    default_client = client_from_settings(settings, platform_session=platform_session, identity=identity)
    assert default_client.template_id == WORKBENCH_TEMPLATE
    assert default_client.origin == WORKBENCH_ORIGIN
    assert default_client.referer == WORKBENCH_REFERER
    assert default_client.url == WORKBENCH_ORIGIN + STREAM_PATH

    secondary_client = client_from_settings(
        settings,
        platform_session=platform_session,
        identity=identity,
        template_id="",
        origin="https://alt.sz-water.com.cn",
        referer="https://alt.sz-water.com.cn/workspace/",
    )
    assert secondary_client.template_id == ""
    assert secondary_client.origin == "https://alt.sz-water.com.cn"
    assert secondary_client.referer == "https://alt.sz-water.com.cn/workspace/"
    assert secondary_client.url == "https://alt.sz-water.com.cn" + STREAM_PATH
    assert secondary_client.ready_to_ask() is True
