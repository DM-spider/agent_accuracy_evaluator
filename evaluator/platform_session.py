"""Create evaluation sessions in the workbench's personal task area."""
from __future__ import annotations

import hashlib
import json
from urllib.parse import quote

import httpx

from evaluator.workbench_auth import WORKBENCH_ORIGIN, WORKBENCH_REFERER, WORKBENCH_TEMPLATE

TASK_CREATE_PATH = "/cc-control/api/user/mid-platform/task/create"
TEMPLATE_DETAIL_PATH = "/cc-control/api/user/task-template/detail"
STREAM_PATH = "/cc-control/api/user/mid-platform/session/message/stream"
STREAM_URL = WORKBENCH_ORIGIN + STREAM_PATH
PERSONAL_TASK_PREFIX = "[个人空间]"


def platform_headers(credential, org_id, origin, referer):
    return {"Cookie": f"SESSION_ID={credential}", "x-session-id": credential,
            "x-org-id": org_id, "origin": origin, "referer": referer}


def authorization_status(status_code, payload=None):
    if isinstance(payload, dict) and payload.get("respCode") == "E201":
        return "expired"
    return {401: "expired", 403: "denied"}.get(status_code)


def session_task_name(ref):
    return f"{PERSONAL_TASK_PREFIX}测评-{ref[:8]}"


def workbench_task_url(task_id, session_id=None):
    path = quote(task_id, safe="")
    if valid_platform_id(session_id, ""):
        path += "/" + quote(session_id, safe="")
    return f"{WORKBENCH_ORIGIN}/szleakage-workspace/#/project/{path}?spAgentId={WORKBENCH_TEMPLATE}"


def valid_platform_id(value, credential):
    return (isinstance(value, str) and 0 < len(value) <= 256 and value.isascii()
            and all(c.isalnum() or c in "_-" for c in value)
            and (not credential or credential not in value))


def template_model_code(payload):
    """Read the model selected by the business template for native first messages."""
    if not isinstance(payload, dict):
        return ""
    data = payload.get("data", payload)
    if not isinstance(data, dict):
        return ""
    model_info = data.get("modelInfo")
    candidates = [
        model_info.get("code") if isinstance(model_info, dict) else None,
        data.get("modelCode"),
        data.get("modelConfig"),
    ]
    for value in candidates:
        if (isinstance(value, str) and 0 < len(value.strip()) <= 200
                and all(33 <= ord(char) <= 126 for char in value.strip())):
            return value.strip()
    return ""


def created_task_id(payload, credential=""):
    """Extract the task ID from either the native nested or legacy flat response."""
    if not isinstance(payload, dict):
        return ""
    data = payload.get("data", payload)
    if not isinstance(data, dict):
        data = {}
    for candidate in (data.get("taskId"), payload.get("taskId")):
        if valid_platform_id(candidate, credential):
            return candidate
    return ""


class PlatformSessionError(Exception):
    def __init__(self, code, message, status=502, *, uncertain=False):
        super().__init__(message)
        self.code = code
        self.status = status
        self.uncertain = uncertain


class PlatformConnection:
    def __init__(self, config, identity):
        self.config = config
        self.identity = identity
        profile = [identity.user_id, identity.org_id, WORKBENCH_TEMPLATE]
        self.profile_id = hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()

    def create_personal_task(self, ref, *, transport=None):
        """Create a native personal task for one evaluator session."""
        credential = self.identity.credential
        headers = platform_headers(credential, self.identity.org_id, WORKBENCH_ORIGIN, WORKBENCH_REFERER)
        headers["accept"] = "application/json"
        try:
            with httpx.Client(transport=transport, timeout=float(self.config.get("headers_timeout_seconds", 60)),
                              follow_redirects=False, trust_env=bool(self.config.get("trust_env", False))) as client:
                response = client.post(
                    WORKBENCH_ORIGIN + TASK_CREATE_PATH,
                    headers=headers,
                    json={"taskName": session_task_name(ref), "templateId": WORKBENCH_TEMPLATE},
                )
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise PlatformSessionError("platform_task_unreachable", "无法连接业务平台，未创建个人空间任务") from None
        except httpx.RequestError:
            raise PlatformSessionError("platform_task_uncertain", "创建个人空间任务时连接中断，远端状态待确认",
                                       uncertain=True) from None
        try:
            payload = response.json()
        except ValueError:
            payload = None
        auth_state = authorization_status(response.status_code, payload)
        if auth_state == "expired":
            raise PlatformSessionError("platform_auth_expired", "请回智能体工作台登录后再试", 401)
        if auth_state == "denied":
            raise PlatformSessionError("platform_auth_denied", "智能体工作台拒绝当前账号的请求", 403)
        if not response.is_success:
            raise PlatformSessionError("platform_task_failed", f"业务平台创建个人空间任务返回 HTTP {response.status_code}")
        if not isinstance(payload, dict):
            raise PlatformSessionError("platform_task_response_invalid", "业务平台未返回有效的个人空间任务 ID")
        response_data = payload.get("data")
        if not isinstance(response_data, dict):
            response_data = {}
        success_code = payload.get("respCode") in (None, "SUCCESS")
        if not success_code or response_data.get("success") is False:
            raise PlatformSessionError("platform_task_failed", "业务平台拒绝创建个人空间任务")
        task_id = created_task_id(payload, credential)
        if not task_id:
            raise PlatformSessionError("platform_task_response_invalid", "业务平台未返回有效的个人空间任务 ID")
        return task_id

    def fetch_model_code(self, *, transport=None):
        """Resolve the template model instead of pinning a model name in local config."""
        credential = self.identity.credential
        headers = platform_headers(credential, self.identity.org_id, WORKBENCH_ORIGIN, WORKBENCH_REFERER)
        headers["accept"] = "application/json"
        try:
            with httpx.Client(transport=transport, timeout=float(self.config.get("headers_timeout_seconds", 60)),
                              follow_redirects=False, trust_env=bool(self.config.get("trust_env", False))) as client:
                response = client.post(
                    WORKBENCH_ORIGIN + TEMPLATE_DETAIL_PATH,
                    headers=headers,
                    json={"id": WORKBENCH_TEMPLATE},
                )
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise PlatformSessionError("platform_model_unreachable", "无法读取智能体模板配置，请稍后重试") from None
        except httpx.RequestError:
            raise PlatformSessionError("platform_model_uncertain", "读取智能体模板配置时连接中断，请稍后重试",
                                       uncertain=True) from None
        try:
            payload = response.json()
        except ValueError:
            payload = None
        auth_state = authorization_status(response.status_code, payload)
        if auth_state == "expired":
            raise PlatformSessionError("platform_auth_expired", "请回智能体工作台登录后再试", 401)
        if auth_state == "denied":
            raise PlatformSessionError("platform_auth_denied", "智能体工作台拒绝当前账号的请求", 403)
        if not response.is_success:
            raise PlatformSessionError(
                "platform_model_failed",
                f"业务平台模板配置请求返回 HTTP {response.status_code}",
                502,
            )
        code = template_model_code(payload)
        if not code:
            raise PlatformSessionError(
                "platform_model_response_invalid",
                "业务平台模板配置缺少当前模型，无法按原生工作台协议发问",
                502,
            )
        return code
