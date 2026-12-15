# -*- coding: utf-8 -*-
"""双智能体对比评测 REST API 与 JSON / Excel / 离线 HTML 导出集成测试。"""
from __future__ import annotations

import json
import re
from uuid import uuid4

import httpx
import openpyxl
import pytest
from fastapi.testclient import TestClient

from evaluator import api
from evaluator.app import app
from evaluator.exporter import export_html, export_json, export_xlsx
from evaluator.platform_session import (
    LLM_LIST_PATH,
    STREAM_PATH,
    TASK_CREATE_PATH,
    TEMPLATE_DETAIL_PATH,
    TEMPLATE_ORG_LIST_PATH,
    PlatformConnection,
    workbench_task_url,
)
from evaluator.workbench_auth import (
    AUTH_COOKIE,
    CAPTCHA_PATH,
    LOGIN_CONFIG_PATH,
    PASSWORD_LOGIN_PATH,
    SECONDARY_AUTH_COOKIE,
    SECONDARY_WORKBENCH_REFERER,
    WORKBENCH_ORIGIN,
    WORKBENCH_REFERER,
    WORKBENCH_TEMPLATE,
)


def _dual_client(tmp_path, monkeypatch, *, persist_login=True, evaluator_llm=None):
    settings = {
        "paths": {"runtime_dir": str(tmp_path)},
        # 双智能体模式故意不配置数据库凭据，验证无 DB 也可完整运行
        "database": {},
        "platform": {"enabled": True, "retries": 0, "persist_login": persist_login},
        "watermark": {"enabled": False},
        "evaluator_llm": evaluator_llm or {"enabled": False},
    }
    monkeypatch.setattr(api, "_STATE", {})
    api.bootstrap(settings)
    return TestClient(app, base_url="http://127.0.0.1:8765"), settings


def _attach_slot_login(slot, *, account_label, mobile, expected_password=None, org_id="org-1", calls=None):
    verification_ids = []

    def handle(request):
        if calls is not None:
            calls.append((slot, request.url.path))
        if request.url.path == CAPTCHA_PATH:
            verification_ids.append(request.url.params["vid"])
            return httpx.Response(
                200,
                content=b"\x89PNG\r\n\x1a\ncaptcha-image",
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
        assert request.url.path == PASSWORD_LOGIN_PATH
        body = json.loads(request.content)
        params = body["passwordLoginParam"]
        assert params["mobile"] == mobile
        assert params["vid"] == verification_ids[-1]
        assert params["vcode"] == "8888"
        if expected_password:
            assert params["userPassword"] != expected_password
        return httpx.Response(
            200,
            json={
                "respCode": "SUCCESS",
                "data": {
                    "id": f"user-{account_label}",
                    "userName": account_label,
                    "xSessionId": f"secret-token-{account_label}",
                    "orgAuths": [{"organization": {"id": org_id}}],
                },
            },
        )

    api.state()["workbench_auths"][slot].transport = httpx.MockTransport(handle)


def _login_slot(client, slot, *, account, password, use_saved_password=False, remember_credentials=True):
    captcha = client.get("/api/platform/auth/captcha", params={"slot": slot})
    assert captcha.status_code == 200, captcha.text
    payload = captcha.json()
    assert payload["slot"] == slot
    login_body = {
        "slot": slot,
        "challenge_id": payload["challenge_id"],
        "account": account,
        "password": password,
        "verification_code": "8888",
        "use_saved_password": use_saved_password,
        "remember_credentials": remember_credentials,
    }
    return client.post("/api/platform/auth/login", json=login_body)


def _connect_dual_platform(monkeypatch, handle):
    transport = httpx.MockTransport(handle)
    orig_create = PlatformConnection.create_task
    orig_model = PlatformConnection.fetch_model_code
    orig_templates = PlatformConnection.list_templates
    orig_factory = api.client_from_settings

    def mocked_create(self):
        return orig_create(self, transport=transport)

    def mocked_model(self):
        return orig_model(self, transport=transport)

    def mocked_templates(self):
        return orig_templates(self, transport=transport)

    def mocked_factory(*args, **kwargs):
        c = orig_factory(*args, **kwargs)
        c.transport = transport
        return c

    monkeypatch.setattr(PlatformConnection, "create_task", mocked_create)
    monkeypatch.setattr(PlatformConnection, "fetch_model_code", mocked_model)
    monkeypatch.setattr(PlatformConnection, "list_templates", mocked_templates)
    monkeypatch.setattr(api, "client_from_settings", mocked_factory)


def _sse_answer(session_id, text, *, tool_cmd="leakage-agent-cli invoke q1"):
    payloads = [
        {"type": "response.created", "session_id": session_id},
        {
            "type": "response.output_item.done",
            "item": {
                "type": "function_call",
                "name": "exec",
                "call_id": f"call-{session_id}",
                "arguments": json.dumps({"command": tool_cmd}),
            },
        },
        {"type": "response.output_text.delta", "delta": text},
        {"type": "response.completed", "response": {"status": "completed"}},
    ]
    body = "".join(f"data: {json.dumps(p, ensure_ascii=False)}\n\n" for p in payloads)
    return httpx.Response(200, text=body, headers={"Content-Type": "text/event-stream"})


def _sample_dual_llm_response(winner="A_WIN", consistency="INCONSISTENT", diff_val_a="12.5%", diff_val_b="14.2%"):
    return {
        "schema_version": "dual_v1",
        "winner": winner,
        "consistency": consistency,
        "confidence": 0.91,
        "summary": "智能体 A 给出的口径与数值更清晰完整。",
        "agent_a_summary": "A 完整列出了分项数值与单位。",
        "agent_b_summary": "B 数值偏高且缺少口径说明。",
        "dimensions": {
            "period": {"status": "MATCH", "winner": "TIE", "reason": "双方均覆盖 2026-08"},
            "scope": {"status": "MATCH", "winner": "TIE", "reason": "均为全司范围"},
            "caliber_unit": {"status": "PARTIAL", "winner": "A", "reason": "A 明确了产销差口径"},
            "numeric_consistency": {"status": "MISMATCH", "winner": "A", "reason": "产销差率相差 1.7 个百分点"},
            "completeness": {"status": "MATCH", "winner": "A", "reason": "A 补充了供售水明细"},
            "clarity_actionability": {"status": "MATCH", "winner": "A", "reason": "A 结构更清晰"},
        },
        "differences": [
            {
                "type": "VALUE_DIFF",
                "severity": "MAJOR",
                "field": "产销差率",
                "agent_a_value": diff_val_a,
                "agent_b_value": diff_val_b,
                "explanation": "A 与 B 产销差率结果不一致",
            }
        ],
        "needs_human_review": False,
    }


def test_dual_slot_login_cookies_saved_password_and_status(tmp_path, monkeypatch):
    client, settings = _dual_client(tmp_path, monkeypatch, persist_login=True)

    # 非法槽位返回 400
    bad_slot = client.get("/api/platform/auth/captcha", params={"slot": "third"})
    assert bad_slot.status_code == 400
    assert bad_slot.json()["detail"]["code"] == "invalid_platform_slot"

    # 未知字段拒绝
    bad_login = client.post(
        "/api/platform/auth/login",
        json={
            "challenge_id": "x" * 20,
            "account": "13800000001",
            "password": "pw",
            "verification_code": "8888",
            "unknown_extra": 1,
        },
    )
    assert bad_login.status_code == 400
    assert bad_login.json()["detail"]["code"] == "platform_login_invalid"

    _attach_slot_login("primary", account_label="Alice", mobile="13800000001", expected_password="secret-pw-A", org_id="org-A")
    _attach_slot_login("secondary", account_label="Bob", mobile="13900000002", expected_password="secret-pw-B", org_id="org-B")

    res_a = _login_slot(client, "primary", account="13800000001", password="secret-pw-A")
    assert res_a.status_code == 200, res_a.text
    assert res_a.json() == {"connected": True, "slot": "primary"}
    assert AUTH_COOKIE + "=" in res_a.headers["set-cookie"]

    res_b = _login_slot(client, "secondary", account="13900000002", password="secret-pw-B")
    assert res_b.status_code == 200, res_b.text
    assert res_b.json() == {"connected": True, "slot": "secondary"}
    assert SECONDARY_AUTH_COOKIE + "=" in res_b.headers["set-cookie"]

    # 状态返回双槽详情，且绝不泄露明文密码或 token
    status = client.get("/api/platform/status").json()
    raw_status = json.dumps(status, ensure_ascii=False)
    assert "secret-pw-A" not in raw_status
    assert "secret-pw-B" not in raw_status
    assert "secret-token-" not in raw_status

    assert status["connected"] is True
    assert status["account_name"] == "Alice"
    assert status["saved_account"]["account"] == "13800000001"
    assert status["saved_account"]["has_saved_password"] is True
    assert status["slots"]["primary"]["connected"] is True
    assert status["slots"]["primary"]["referer"] == WORKBENCH_REFERER
    assert status["slots"]["primary"]["supports_template_selection"] is False
    assert status["slots"]["secondary"]["connected"] is True
    assert status["slots"]["secondary"]["account_name"] == "Bob"
    assert status["slots"]["secondary"]["referer"] == SECONDARY_WORKBENCH_REFERER
    assert status["slots"]["secondary"]["supports_template_selection"] is True
    assert status["slots"]["secondary"]["saved_account"]["account"] == "13900000002"
    assert status["slots"]["secondary"]["saved_account"]["has_saved_password"] is True

    # 登出 secondary（不清已存密码），primary 不受影响
    out_b = client.post("/api/platform/auth/logout", json={"slot": "secondary", "clear_saved": False})
    assert out_b.status_code == 200
    assert out_b.json() == {"connected": False, "slot": "secondary"}
    st_after = client.get("/api/platform/status").json()
    assert st_after["connected"] is True
    assert st_after["slots"]["primary"]["connected"] is True
    assert st_after["slots"]["secondary"]["connected"] is False
    assert st_after["slots"]["secondary"]["saved_account"]["has_saved_password"] is True

    # 使用已存密码（password="" + use_saved_password=True）重新登录 secondary
    relogin_b = _login_slot(
        client,
        "secondary",
        account="13900000002",
        password="",
        use_saved_password=True,
    )
    assert relogin_b.status_code == 200, relogin_b.text
    assert client.get("/api/platform/status").json()["slots"]["secondary"]["connected"] is True

    # 模拟重启并丢失 Cookie，双槽均可自动恢复登录态并下发各自 Cookie
    monkeypatch.setattr(api, "_STATE", {})
    api.bootstrap(settings)
    fresh = TestClient(app, base_url="http://127.0.0.1:8765")
    restored = fresh.get("/api/platform/status")
    assert restored.status_code == 200
    restored_json = restored.json()
    assert restored_json["slots"]["primary"]["connected"] is True
    assert restored_json["slots"]["secondary"]["connected"] is True
    set_cookies = restored.headers.get_list("set-cookie")
    assert any(c.startswith(AUTH_COOKIE + "=") for c in set_cookies)
    assert any(c.startswith(SECONDARY_AUTH_COOKIE + "=") for c in set_cookies)

    # clear-saved 仅清理指定槽位已存凭据
    cleared = fresh.post("/api/platform/auth/clear-saved", json={"slot": "secondary"})
    assert cleared.status_code == 200
    assert cleared.json() == {"ok": True, "slot": "secondary"}
    st_cleared = fresh.get("/api/platform/status").json()
    assert st_cleared["slots"]["secondary"]["saved_account"]["has_saved_password"] is False
    assert st_cleared["slots"]["secondary"]["saved_account"]["account"] == ""
    assert st_cleared["slots"]["primary"]["saved_account"]["has_saved_password"] is True

    # logout with clear_saved=True 清理 primary
    out_a = fresh.post("/api/platform/auth/logout", json={"slot": "primary", "clear_saved": True})
    assert out_a.status_code == 200
    st_final = fresh.get("/api/platform/status").json()
    assert st_final["slots"]["primary"]["connected"] is False
    assert st_final["slots"]["primary"]["saved_account"]["has_saved_password"] is False


def test_templates_and_secondary_sessions_with_and_without_template(tmp_path, monkeypatch):
    client, _ = _dual_client(tmp_path, monkeypatch, persist_login=True)
    _attach_slot_login("primary", account_label="Alice", mobile="13800000001", org_id="org-A")
    _attach_slot_login("secondary", account_label="Bob", mobile="13900000002", org_id="org-B")

    # 未登录调用 templates 返回 401
    assert client.get("/api/platform/templates", params={"slot": "secondary"}).status_code == 401

    assert _login_slot(client, "primary", account="13800000001", password="pwA").status_code == 200
    assert _login_slot(client, "secondary", account="13900000002", password="pwB").status_code == 200

    seen_tasks = []
    expire_secondary = {"flag": False}

    def handle(request):
        if request.url.path == TEMPLATE_ORG_LIST_PATH:
            if expire_secondary["flag"]:
                return httpx.Response(200, json={"respCode": "E201", "respMsg": "expired"})
            assert request.headers["referer"] == SECONDARY_WORKBENCH_REFERER
            return httpx.Response(
                200,
                json={
                    "respCode": "SUCCESS",
                    "data": {
                        "list": [
                            {"id": "tpl-900", "name": "通用分析助手", "description": "通用模板", "modelCode": "DeepSeek-R1"},
                            {"id": "tpl-901", "name": "水务专家", "description": "专精模板"},
                        ]
                    },
                },
            )
        if request.url.path == TASK_CREATE_PATH:
            body = json.loads(request.content)
            seen_tasks.append((request.headers["referer"], body))
            return httpx.Response(
                200,
                json={"respCode": "SUCCESS", "data": {"success": True, "taskId": f"task-{len(seen_tasks)}"}},
            )
        return httpx.Response(404)

    _connect_dual_platform(monkeypatch, handle)

    # 拉取副槽模板列表
    tpl_res = client.get("/api/platform/templates", params={"slot": "secondary"})
    assert tpl_res.status_code == 200, tpl_res.text
    tpl_json = tpl_res.json()
    assert tpl_json["slot"] == "secondary"
    assert [t["id"] for t in tpl_json["templates"]] == ["tpl-900", "tpl-901"]
    assert tpl_json["selected_template_id"] == ""

    # 未选模板直接新建副槽会话：请求体不含 templateId
    ref_empty = uuid4().hex
    sess_empty = client.post("/api/platform/sessions", json={"request_id": ref_empty, "slot": "secondary"})
    assert sess_empty.status_code == 200, sess_empty.text
    assert sess_empty.json() == {"ref": ref_empty, "status": "ready", "slot": "secondary", "template_id": ""}
    assert seen_tasks[-1] == (SECONDARY_WORKBENCH_REFERER, {})

    # 保存选定模板
    save_res = client.post(
        "/api/platform/template",
        json={"slot": "secondary", "template_id": "tpl-900", "template_name": "通用分析助手"},
    )
    assert save_res.status_code == 200
    assert save_res.json() == {
        "ok": True,
        "slot": "secondary",
        "selected_template_id": "tpl-900",
        "selected_template_name": "通用分析助手",
    }

    # 新建副槽会话自动带上已选模板
    ref_tpl = uuid4().hex
    sess_tpl = client.post("/api/platform/sessions", json={"request_id": ref_tpl, "slot": "secondary"})
    assert sess_tpl.status_code == 200, sess_tpl.text
    assert sess_tpl.json() == {"ref": ref_tpl, "status": "ready", "slot": "secondary", "template_id": "tpl-900"}
    assert seen_tasks[-1] == (SECONDARY_WORKBENCH_REFERER, {"templateId": "tpl-900"})

    # 检查 status 中 secondary selected_session 的 workbench_url 使用 /workspace/ 与 tpl-900
    st_json = client.get("/api/platform/status", params={"secondary_session_ref": ref_tpl}).json()
    sec_sel = st_json["slots"]["secondary"]["selected_session"]
    assert sec_sel is not None
    assert sec_sel["workbench_url"] == workbench_task_url(
        "task-2", None, referer=SECONDARY_WORKBENCH_REFERER, template_id="tpl-900"
    )

    # 副槽遇 E201 过期仅清理副槽登录态，主槽仍保持已连接
    expire_secondary["flag"] = True
    expired = client.get("/api/platform/templates", params={"slot": "secondary"})
    assert expired.status_code == 401
    st_after = client.get("/api/platform/status").json()
    assert st_after["slots"]["secondary"]["connected"] is False
    assert st_after["slots"]["primary"]["connected"] is True


def test_dual_agent_run_verdict_sql_recheck_and_exports(tmp_path, monkeypatch):
    client, _ = _dual_client(
        tmp_path,
        monkeypatch,
        persist_login=False,
        evaluator_llm={"enabled": True, "base_url": "http://mock-llm", "model": "judge-v1", "api_key": "k"},
    )
    _attach_slot_login("primary", account_label="Alice", mobile="13800000001", org_id="org-A")
    _attach_slot_login("secondary", account_label="Bob", mobile="13900000002", org_id="org-B")
    assert _login_slot(client, "primary", account="13800000001", password="pwA").status_code == 200
    assert _login_slot(client, "secondary", account="13900000002", password="pwB").status_code == 200

    # 保存副槽模板名，验证默认 secondary_agent_name 复用
    assert client.post(
        "/api/platform/template",
        json={"slot": "secondary", "template_id": "tpl-b1", "template_name": "水务通用助手B"},
    ).status_code == 200

    stream_calls = []

    def handle(request):
        body = json.loads(request.content)
        is_primary = request.headers["referer"] == WORKBENCH_REFERER
        if request.url.path == TASK_CREATE_PATH:
            task_id = "task-a-1" if is_primary else "task-b-1"
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"success": True, "taskId": task_id}})
        if request.url.path == TEMPLATE_DETAIL_PATH:
            code = "Model-A" if is_primary else "Model-B"
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"modelInfo": {"code": code}}})
        if request.url.path == LLM_LIST_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": [{"code": "Model-Default", "isDefault": True}]})
        if request.url.path == STREAM_PATH:
            stream_calls.append(("A" if is_primary else "B", body))
            if is_primary:
                return _sse_answer(
                    "sess-a-1",
                    "| 指标 | 数值 |\n|---|---|\n| 产销差率 | 12.5% |\n<script>alert('a')</script>",
                    tool_cmd="leakage-agent-cli invoke a_cmd",
                )
            return _sse_answer(
                "sess-b-1",
                "| 指标 | 数值 |\n|---|---|\n| 产销差率 | 14.2% |\n<script>alert('b')</script>",
                tool_cmd="general-cli query b_cmd",
            )
        return httpx.Response(404)

    _connect_dual_platform(monkeypatch, handle)

    # Mock LLM complete_json for dual evaluation
    from evaluator.llm_client import LlmEvaluator

    monkeypatch.setattr(LlmEvaluator, "complete_json", lambda self, messages: _sample_dual_llm_response())

    ref_a = client.post("/api/platform/sessions", json={"request_id": uuid4().hex, "slot": "primary"}).json()["ref"]
    ref_b = client.post("/api/platform/sessions", json={"request_id": uuid4().hex, "slot": "secondary"}).json()["ref"]

    # 校验：不允许与 report_case_ids 混用
    mixed = client.post(
        "/api/runs",
        json={"run_mode": "dual_agent", "report_case_ids": ["RPT-001"], "session_ref": ref_a, "secondary_session_ref": ref_b},
    )
    assert mixed.status_code == 400
    assert mixed.json()["detail"]["code"] == "mixed_dual_report_run"

    # 校验：缺少副槽会话返回 400 secondary_platform_session_required
    missing_b = client.post(
        "/api/runs",
        json={"run_mode": "dual_agent", "session_ref": ref_a, "adhoc_questions": ["8月产销差率是多少？"]},
    )
    assert missing_b.status_code == 400
    assert missing_b.json()["detail"]["code"] == "secondary_platform_session_required"

    # 发起双智能体批次（无 DB 配置，使用临时题）
    create_res = client.post(
        "/api/runs",
        json={
            "run_mode": "dual_agent",
            "session_ref": ref_a,
            "secondary_session_ref": ref_b,
            "agent_name": "漏损专项 A",
            "adhoc_questions": ["2026年8月全司产销差率是多少？", "2026年8月供水量是多少？"],
        },
    )
    assert create_res.status_code == 200, create_res.text
    run_id = create_res.json()["run_id"]
    assert create_res.json()["run_mode"] == "dual_agent"

    api.state()["jobs"][run_id].join(timeout=5)
    assert not api.state()["jobs"][run_id].is_alive()

    # 检查双边流式调用均带上各自的 templateId 与 modelCode
    sides = {side for side, _ in stream_calls}
    assert sides == {"A", "B"}
    a_payloads = [body for side, body in stream_calls if side == "A"]
    b_payloads = [body for side, body in stream_calls if side == "B"]
    assert a_payloads[0]["templateId"] == WORKBENCH_TEMPLATE
    assert a_payloads[0]["modelCode"] == "Model-A"
    assert b_payloads[0]["templateId"] == "tpl-b1"
    assert b_payloads[0]["modelCode"] == "Model-B"

    # GET /api/runs/{run_id} 返回双边信息与评估指标
    run_data = client.get(f"/api/runs/{run_id}").json()
    assert run_data["status"] == "COMPLETED"
    assert run_data["run_mode"] == "dual_agent"
    assert run_data["agent_name"] == "漏损专项 A"
    assert run_data["secondary_agent_name"] == "水务通用助手B"
    assert run_data["platform_session"]["ref"] == ref_a
    assert run_data["platform_session"]["session_id"] == "sess-a-1"
    assert run_data["platform_session"]["secondary_ref"] == ref_b
    assert run_data["platform_session"]["secondary_session_id"] == "sess-b-1"
    assert run_data["evaluation_metrics"]["run_mode"] == "dual_agent"
    assert run_data["evaluation_metrics"]["dual"]["winner_counts"]["A_WIN"] == 2
    assert run_data["evaluation_metrics"]["dual"]["both_completed"] == 2

    # GET /api/runs/{run_id}/cases 与 /cases/{case_id}
    cases_list = client.get(f"/api/runs/{run_id}/cases").json()["cases"]
    assert len(cases_list) == 2
    cid1, cid2 = cases_list[0]["case_id"], cases_list[1]["case_id"]

    detail1 = client.get(f"/api/runs/{run_id}/cases/{cid1}").json()
    assert detail1["run_mode"] == "dual_agent"
    assert detail1["agent_a_name"] == "漏损专项 A"
    assert detail1["agent_b_name"] == "水务通用助手B"
    assert "12.5%" in detail1["agent_answer"]["text"]
    assert "14.2%" in detail1["agent_b_answer"]["text"]
    assert detail1["process"]["review"]["verdict"]
    assert detail1["process_b"]["review"]["verdict"]
    assert detail1["judgment"]["final_verdict"] == "A_WIN"
    assert detail1["judgment"]["both_completed"] is True

    # sql-recheck 对双智能体批次返回 400
    recheck_res = client.post(f"/api/runs/{run_id}/cases/{cid1}/sql-recheck", json={})
    assert recheck_res.status_code == 400
    assert recheck_res.json()["detail"]["code"] == "dual_sql_unavailable"

    # 人工改判 B_WIN / TIE_CONSISTENT / BOTH_POOR 均生效并刷新指标
    bad_verdict = client.post(f"/api/runs/{run_id}/cases/{cid1}/verdict", json={"verdict": "QUALIFIED"})
    assert bad_verdict.status_code == 400

    v1 = client.post(
        f"/api/runs/{run_id}/cases/{cid1}/verdict",
        json={"verdict": "B_WIN", "note": "经业务核实 B 正确"},
    )
    assert v1.status_code == 200, v1.text
    assert v1.json()["verdict"] == "B_WIN"
    assert v1.json()["judgment"]["final_verdict"] == "B_WIN"
    assert v1.json()["headline"]["b_win"] == 1
    assert v1.json()["headline"]["a_win"] == 1

    v2 = client.post(
        f"/api/runs/{run_id}/cases/{cid2}/verdict",
        json={"verdict": "TIE_CONSISTENT", "note": "误差可接受"},
    )
    assert v2.status_code == 200
    assert v2.json()["headline"]["tie_consistent"] == 1
    assert v2.json()["headline"]["b_win"] == 1

    # 再测 BOTH_POOR 与 A_WIN
    assert client.post(f"/api/runs/{run_id}/cases/{cid2}/verdict", json={"verdict": "BOTH_POOR"}).json()["headline"]["both_poor"] == 1
    assert client.post(f"/api/runs/{run_id}/cases/{cid2}/verdict", json={"verdict": "A_WIN"}).json()["headline"]["a_win"] == 1

    # 导出 JSON（通过接口与函数）
    json_http = client.get(f"/api/runs/{run_id}/export", params={"format": "json"})
    assert json_http.status_code == 200
    json_payload = json_http.json()
    assert json_payload["run"]["run_mode"] == "dual_agent"
    assert len(json_payload["cases"]) == 2
    assert json_payload["cases"][0]["agent_b_answer"]["text"]
    assert json_payload["cases"][0]["dual_evaluation"]["evaluation"]["winner"] == "A_WIN"

    json_file = export_json(api.state()["repo"], run_id, tmp_path / "dual.json")
    assert json_file.exists()

    # 导出 Excel（验证 5 个 sheet 均存在且内容正确）
    xlsx_path = export_xlsx(api.state()["repo"], run_id, tmp_path / "dual.xlsx")
    wb = openpyxl.load_workbook(xlsx_path)
    assert wb.sheetnames == ["概览", "双智能体对比", "维度对比", "差异明细", "双边回复原文"]

    overview_rows = dict(wb["概览"].iter_rows(values_only=True))
    assert overview_rows["批次"] == run_id
    assert overview_rows["智能体 A"] == "漏损专项 A"
    assert overview_rows["智能体 B"] == "水务通用助手B"
    assert overview_rows["计划题数"] == 2
    assert overview_rows["A 胜数"] == 1
    assert overview_rows["B 胜数"] == 1

    compare_rows = list(wb["双智能体对比"].iter_rows(values_only=True))
    assert compare_rows[0] == (
        "题号", "提问", "最终结论", "人工改判", "一致性",
        "A 完成状态", "B 完成状态", "A 耗时ms", "B 耗时ms",
        "总结", "A 摘要", "B 摘要", "人工备注",
    )
    assert len(compare_rows) == 3
    assert compare_rows[1][2] == "B_WIN"
    assert compare_rows[1][3] == "B_WIN"
    assert compare_rows[1][12] == "经业务核实 B 正确"

    dim_rows = list(wb["维度对比"].iter_rows(values_only=True))
    assert dim_rows[0] == ("题号", "维度", "一致状态", "占优方", "说明")
    assert len(dim_rows) == 1 + 2 * 6  # 2 cases * 6 dimensions

    diff_rows = list(wb["差异明细"].iter_rows(values_only=True))
    assert diff_rows[0] == ("题号", "差异类型", "严重级别", "字段/方面", "智能体 A 值", "智能体 B 值", "说明")
    assert len(diff_rows) == 3
    assert diff_rows[1][4] == "12.5%"
    assert diff_rows[1][5] == "14.2%"

    raw_rows = list(wb["双边回复原文"].iter_rows(values_only=True))
    assert raw_rows[0] == ("题号", "提问", "智能体 A 原文", "智能体 B 原文")
    assert "12.5%" in raw_rows[1][2]
    assert "14.2%" in raw_rows[1][3]

    # HTTP xlsx endpoint 也正常返回
    xlsx_http = client.get(f"/api/runs/{run_id}/export", params={"format": "xlsx"})
    assert xlsx_http.status_code == 200
    assert re.search(r'filename="report_\d{8}_\d{4}\.xlsx"', xlsx_http.headers["content-disposition"])

    # 导出离线 HTML（验证双边回复、6维、差异、过程、筛选与 XSS 安全转义）
    html_path = export_html(api.state()["repo"], run_id, tmp_path / "dual.html")
    html = html_path.read_text(encoding="utf-8")
    assert "双智能体对比评测" in html
    assert "漏损专项 A" in html
    assert "水务通用助手B" in html
    assert "双边完成率" in html
    assert "一致率" in html
    assert "平均耗时（A vs B）" in html
    assert "期间对齐" in html and "数值一致性" in html and "表达清晰度" in html
    assert "12.5%" in html and "14.2%" in html
    assert "产销差率" in html
    assert "智能体 A 执行过程（漏损专项 A）" in html
    assert "智能体 B 执行过程（水务通用助手B）" in html
    assert "人工复核改判：智能体 A 胜 → 智能体 B 胜" in html
    assert "经业务核实 B 正确" in html
    assert 'value="A_WIN"' in html and 'value="B_WIN"' in html and 'value="TIE_CONSISTENT"' in html
    assert 'value="BOTH_POOR"' in html and 'value="UNEVALUABLE"' in html
    # XSS 安全转义与凭据隔离
    assert "<script>alert('a')</script>" not in html
    assert "<script>alert('b')</script>" not in html
    assert "&lt;script&gt;alert(&#x27;a&#x27;)&lt;/script&gt;" in html
    assert "&lt;script&gt;alert(&#x27;b&#x27;)&lt;/script&gt;" in html
    assert "secret-token-" not in html
    assert '<link ' not in html and '<script src=' not in html

    html_http = client.get(f"/api/runs/{run_id}/export", params={"format": "html"})
    assert html_http.status_code == 200
    assert "双智能体对比评测" in html_http.text


def test_dual_run_independent_session_guard_and_confirm_idle(tmp_path, monkeypatch):
    client, _ = _dual_client(tmp_path, monkeypatch, persist_login=False)
    _attach_slot_login("primary", account_label="Alice", mobile="13800000001", org_id="org-A")
    _attach_slot_login("secondary", account_label="Bob", mobile="13900000002", org_id="org-B")
    assert _login_slot(client, "primary", account="13800000001", password="pwA").status_code == 200
    assert _login_slot(client, "secondary", account="13900000002", password="pwB").status_code == 200

    def handle(request):
        is_primary = request.headers["referer"] == WORKBENCH_REFERER
        if request.url.path == TASK_CREATE_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"success": True, "taskId": "task-a" if is_primary else "task-b"}})
        if request.url.path == TEMPLATE_DETAIL_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"modelInfo": {"code": "M-A"}}})
        if request.url.path == LLM_LIST_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": [{"code": "M-B", "isDefault": True}]})
        if request.url.path == STREAM_PATH:
            if is_primary:
                return _sse_answer("sess-a-ok", "智能体 A 正常回答")
            # 智能体 B 断流（不给 completed，触发 uncertain & guard 保留）
            return httpx.Response(200, text='data: {"type":"heartbeat"}\n\n', headers={"Content-Type": "text/event-stream"})
        return httpx.Response(404)

    _connect_dual_platform(monkeypatch, handle)

    ref_a = client.post("/api/platform/sessions", json={"request_id": uuid4().hex, "slot": "primary"}).json()["ref"]
    ref_b = client.post("/api/platform/sessions", json={"request_id": uuid4().hex, "slot": "secondary"}).json()["ref"]

    res = client.post(
        "/api/runs",
        json={
            "run_mode": "dual_agent",
            "session_ref": ref_a,
            "secondary_session_ref": ref_b,
            "adhoc_questions": ["测试问题"],
        },
    )
    assert res.status_code == 200, res.text
    run_id = res.json()["run_id"]
    api.state()["jobs"][run_id].join(timeout=5)

    # A 成功应已释放锁，B 断流应保持 blocked
    st_json = client.get("/api/platform/status", params={"session_ref": ref_a, "secondary_session_ref": ref_b}).json()
    assert st_json["slots"]["primary"]["blocked"] is False
    assert st_json["slots"]["secondary"]["blocked"] is True
    assert len(st_json["slots"]["secondary"]["pending_sessions"]) == 1

    # 再次使用被锁住的 B 会话发问返回 409 session_unconfirmed，且不会导致 A 锁泄漏
    conflict = client.post(
        "/api/runs",
        json={
            "run_mode": "dual_agent",
            "session_ref": ref_a,
            "secondary_session_ref": ref_b,
            "adhoc_questions": ["再次发问"],
        },
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "session_unconfirmed"
    assert "智能体 B" in conflict.json()["detail"]["message"]

    # 确认 A 锁已正常释放
    st_after_conflict = client.get("/api/platform/status", params={"session_ref": ref_a, "secondary_session_ref": ref_b}).json()
    assert st_after_conflict["slots"]["primary"]["blocked"] is False

    # 按 slot="secondary" 调用 confirm-idle 解除 B 会话暂停锁
    confirm = client.post(
        "/api/platform/confirm-idle",
        json={"slot": "secondary", "confirmed_idle": True, "session_ref": ref_b, "run_id": run_id},
    )
    assert confirm.status_code == 200
    assert confirm.json() == {"ok": True, "slot": "secondary"}
    st_unblocked = client.get("/api/platform/status", params={"secondary_session_ref": ref_b}).json()
    assert st_unblocked["slots"]["secondary"]["pending_sessions"] == []


def test_dual_run_default_golden_cases_and_isolated_auth_expiry(tmp_path, monkeypatch):
    client, _ = _dual_client(tmp_path, monkeypatch, persist_login=False)
    _attach_slot_login("primary", account_label="Alice", mobile="13800000001", org_id="org-A")
    _attach_slot_login("secondary", account_label="Bob", mobile="13900000002", org_id="org-B")
    assert _login_slot(client, "primary", account="13800000001", password="pwA").status_code == 200
    assert _login_slot(client, "secondary", account="13900000002", password="pwB").status_code == 200

    expire_b_model = {"flag": False}

    def handle(request):
        is_primary = request.headers["referer"] == WORKBENCH_REFERER
        if request.url.path == TASK_CREATE_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"success": True, "taskId": "ta" if is_primary else "tb"}})
        if request.url.path == TEMPLATE_DETAIL_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"modelInfo": {"code": "M-A"}}})
        if request.url.path == LLM_LIST_PATH:
            if expire_b_model["flag"]:
                return httpx.Response(200, json={"respCode": "E201"})
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": [{"code": "M-B", "isDefault": True}]})
        if request.url.path == STREAM_PATH:
            return _sse_answer("sa" if is_primary else "sb", "回答文本")
        return httpx.Response(404)

    _connect_dual_platform(monkeypatch, handle)
    ref_a = client.post("/api/platform/sessions", json={"request_id": uuid4().hex, "slot": "primary"}).json()["ref"]
    ref_b = client.post("/api/platform/sessions", json={"request_id": uuid4().hex, "slot": "secondary"}).json()["ref"]

    # 未传 case_ids 且未传 adhoc_questions：默认取前 10 道非占位黄金题
    res = client.post(
        "/api/runs",
        json={"run_mode": "dual_agent", "session_ref": ref_a, "secondary_session_ref": ref_b},
    )
    assert res.status_code == 200, res.text
    run_id = res.json()["run_id"]
    api.state()["jobs"][run_id].join(timeout=5)
    run_data = client.get(f"/api/runs/{run_id}").json()
    assert run_data["evaluation_metrics"]["total_questions"] == 10
    assert run_data["agent_name"] == "漏损智能体（A）"
    assert run_data["secondary_agent_name"] == "对比智能体（B）"

    # 副槽 fetch_model_code 返回 E201 时，仅清理副槽登录态，主槽不受影响
    expire_b_model["flag"] = True
    failed = client.post(
        "/api/runs",
        json={"run_mode": "dual_agent", "session_ref": ref_a, "secondary_session_ref": ref_b, "adhoc_questions": ["测试"]},
    )
    assert failed.status_code == 401
    st_json = client.get("/api/platform/status").json()
    assert st_json["slots"]["secondary"]["connected"] is False
    assert st_json["slots"]["primary"]["connected"] is True

