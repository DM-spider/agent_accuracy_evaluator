"""Create native workbench tasks for evaluation sessions."""
from __future__ import annotations

import hashlib
import json
from urllib.parse import quote

import httpx

from evaluator.workbench_auth import (
    WORKBENCH_ORIGIN,
    WORKBENCH_REFERER,
    WORKBENCH_TEMPLATE,
    normalize_slot,
)

TASK_CREATE_PATH = "/cc-control/api/user/mid-platform/task/create"
TEMPLATE_DETAIL_PATH = "/cc-control/api/user/task-template/detail"
TEMPLATE_ORG_LIST_PATH = "/cc-control/api/user/task-template/org-list"
TEMPLATE_LIST_PATH = "/cc-control/api/user/task-template/list"
LLM_LIST_PATH = "/cc-control/api/user/llm/list"
STREAM_PATH = "/cc-control/api/user/mid-platform/session/message/stream"
STREAM_URL = WORKBENCH_ORIGIN + STREAM_PATH


def platform_headers(credential, org_id, origin, referer):
    return {"Cookie": f"SESSION_ID={credential}", "x-session-id": credential,
            "x-org-id": org_id, "origin": origin, "referer": referer}


def authorization_status(status_code, payload=None):
    if isinstance(payload, dict) and payload.get("respCode") == "E201":
        return "expired"
    return {401: "expired", 403: "denied"}.get(status_code)


def workbench_task_url(task_id, session_id=None, *, referer=WORKBENCH_REFERER, template_id=WORKBENCH_TEMPLATE):
    path = quote(task_id, safe="")
    if valid_platform_id(session_id, ""):
        path += "/" + quote(session_id, safe="")
    base = (referer or WORKBENCH_REFERER).split("#", 1)[0].split("?", 1)[0].rstrip("/") + "/"
    url = f"{base}#/project/{path}"
    tid = str(template_id or "").strip()
    if tid:
        url += f"?spAgentId={quote(tid, safe='')}"
    return url


def valid_platform_id(value, credential):
    return (isinstance(value, str) and 0 < len(value) <= 256 and value.isascii()
            and all(c.isalnum() or c in "_-" for c in value)
            and (not credential or credential not in value))


def _valid_model_code(value, credential=""):
    if not isinstance(value, str):
        return ""
    cleaned = value.strip()
    if (0 < len(cleaned) <= 200
            and all(33 <= ord(char) <= 126 for char in cleaned)
            and (not credential or credential not in cleaned)):
        return cleaned
    return ""


def template_model_code(payload, credential=""):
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
        code = _valid_model_code(value, credential)
        if code:
            return code
    return ""


def _extract_data_items(payload):
    if not isinstance(payload, dict):
        return []
    data = payload.get("data")
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("list", "records", "items"):
            items = data.get(key)
            if isinstance(items, list):
                return items
    return []


def _safe_text(item, keys, credential="", max_len=200):
    for key in keys:
        value = item.get(key)
        if isinstance(value, str):
            cleaned = value.strip()
            if cleaned and (not credential or credential not in cleaned):
                return cleaned[:max_len]
    return ""


def _normalize_template_item(item, credential=""):
    if not isinstance(item, dict):
        return None
    raw_id = item.get("id")
    if raw_id is None or raw_id == "":
        raw_id = item.get("templateId")
    if isinstance(raw_id, int) and not isinstance(raw_id, bool):
        raw_id = str(raw_id)
    if isinstance(raw_id, str):
        raw_id = raw_id.strip()
    if not valid_platform_id(raw_id, credential):
        return None
    name = _safe_text(item, ("name", "templateName", "title"), credential, max_len=200)
    description = _safe_text(item, ("description", "desc"), credential, max_len=500)
    model_code = template_model_code(item, credential)
    return {
        "id": raw_id,
        "name": name,
        "description": description,
        "model_code": model_code,
    }


def _llm_list_model_code(payload, credential=""):
    items = _extract_data_items(payload)
    first_valid = ""
    for item in items:
        if not isinstance(item, dict):
            continue
        model_info = item.get("modelInfo")
        code = (
            _valid_model_code(item.get("code"), credential)
            or _valid_model_code(item.get("modelCode"), credential)
            or (_valid_model_code(model_info.get("code"), credential) if isinstance(model_info, dict) else "")
        )
        if not code:
            continue
        if item.get("isDefault") or item.get("default"):
            return code
        if not first_valid:
            first_valid = code
    return first_valid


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
    def __init__(
        self,
        config,
        identity,
        *,
        origin=WORKBENCH_ORIGIN,
        referer=WORKBENCH_REFERER,
        template_id=WORKBENCH_TEMPLATE,
        slot="primary",
    ):
        self.config = config
        self.identity = identity
        self.slot = normalize_slot(slot)
        self.origin = origin or WORKBENCH_ORIGIN
        self.referer = referer or WORKBENCH_REFERER
        self.template_id = "" if template_id is None else str(template_id).strip()
        if self.slot == "primary" and self.template_id == WORKBENCH_TEMPLATE and self.origin == WORKBENCH_ORIGIN:
            profile = [identity.user_id, identity.org_id, WORKBENCH_TEMPLATE]
        else:
            profile = [self.slot, self.origin, identity.user_id, identity.org_id, self.template_id]
        self.profile_id = hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()
        owner_profile = [self.slot, self.origin, identity.user_id, identity.org_id]
        self.owner_key = hashlib.sha256(json.dumps(owner_profile, sort_keys=True).encode()).hexdigest()

    def create_task(self, *, transport=None):
        """Create one task through the workbench's native task-area flow."""
        credential = self.identity.credential
        headers = platform_headers(credential, self.identity.org_id, self.origin, self.referer)
        headers["accept"] = "application/json"
        body = {"templateId": self.template_id} if self.template_id else {}
        try:
            with httpx.Client(transport=transport, timeout=float(self.config.get("headers_timeout_seconds", 60)),
                              follow_redirects=False, trust_env=bool(self.config.get("trust_env", False))) as client:
                response = client.post(
                    self.origin + TASK_CREATE_PATH,
                    headers=headers,
                    json=body,
                )
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise PlatformSessionError("platform_task_unreachable", "无法连接业务平台，未创建任务") from None
        except httpx.RequestError:
            raise PlatformSessionError("platform_task_uncertain", "创建任务时连接中断，远端状态待确认",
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
            raise PlatformSessionError("platform_task_failed", f"业务平台创建任务返回 HTTP {response.status_code}")
        if not isinstance(payload, dict):
            raise PlatformSessionError("platform_task_response_invalid", "业务平台未返回有效的任务 ID")
        response_data = payload.get("data")
        if not isinstance(response_data, dict):
            response_data = {}
        success_code = payload.get("respCode") in (None, "SUCCESS")
        if not success_code or payload.get("success") is False or response_data.get("success") is False:
            raise PlatformSessionError("platform_task_failed", "业务平台拒绝创建任务")
        task_id = created_task_id(payload, credential)
        if not task_id:
            raise PlatformSessionError("platform_task_response_invalid", "业务平台未返回有效的任务 ID")
        return task_id

    def fetch_model_code(self, *, transport=None):
        """Resolve the template model instead of pinning a model name in local config."""
        credential = self.identity.credential
        headers = platform_headers(credential, self.identity.org_id, self.origin, self.referer)
        headers["accept"] = "application/json"
        if not self.template_id:
            try:
                with httpx.Client(transport=transport, timeout=float(self.config.get("headers_timeout_seconds", 60)),
                                  follow_redirects=False, trust_env=bool(self.config.get("trust_env", False))) as client:
                    response = client.post(
                        self.origin + LLM_LIST_PATH,
                        headers=headers,
                        json={},
                    )
            except httpx.RequestError:
                return ""
            try:
                payload = response.json()
            except ValueError:
                payload = None
            auth_state = authorization_status(response.status_code, payload)
            if auth_state == "expired":
                raise PlatformSessionError("platform_auth_expired", "请回智能体工作台登录后再试", 401)
            if auth_state == "denied":
                raise PlatformSessionError("platform_auth_denied", "智能体工作台拒绝当前账号的请求", 403)
            if (not response.is_success or not isinstance(payload, dict)
                    or payload.get("respCode") not in (None, "SUCCESS")
                    or payload.get("success") is False):
                return ""
            return _llm_list_model_code(payload, credential)
        try:
            with httpx.Client(transport=transport, timeout=float(self.config.get("headers_timeout_seconds", 60)),
                              follow_redirects=False, trust_env=bool(self.config.get("trust_env", False))) as client:
                response = client.post(
                    self.origin + TEMPLATE_DETAIL_PATH,
                    headers=headers,
                    json={"id": self.template_id},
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
        code = template_model_code(payload, credential)
        if not code:
            raise PlatformSessionError(
                "platform_model_response_invalid",
                "业务平台模板配置缺少当前模型，无法按原生工作台协议发问",
                502,
            )
        return code

    def list_templates(self, *, transport=None) -> list[dict]:
        """Fetch available agent templates for the current workspace slot."""
        credential = self.identity.credential
        headers = platform_headers(credential, self.identity.org_id, self.origin, self.referer)
        headers["accept"] = "application/json"
        endpoints = [
            (TEMPLATE_ORG_LIST_PATH, {"orgId": self.identity.org_id, "pageNum": 1, "pageSize": 999}),
            (TEMPLATE_LIST_PATH, {"pageNum": 1, "pageSize": 999}),
        ]
        for index, (path, body) in enumerate(endpoints):
            try:
                with httpx.Client(transport=transport, timeout=float(self.config.get("headers_timeout_seconds", 60)),
                                  follow_redirects=False, trust_env=bool(self.config.get("trust_env", False))) as client:
                    response = client.post(self.origin + path, headers=headers, json=body)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                raise PlatformSessionError(
                    "platform_templates_unreachable",
                    "无法连接业务平台，无法读取智能体模板列表",
                ) from None
            except httpx.RequestError:
                raise PlatformSessionError(
                    "platform_templates_uncertain",
                    "读取智能体模板列表时连接中断，请稍后重试",
                    uncertain=True,
                ) from None
            try:
                payload = response.json()
            except ValueError:
                payload = None
            auth_state = authorization_status(response.status_code, payload)
            if auth_state == "expired":
                raise PlatformSessionError("platform_auth_expired", "请回智能体工作台登录后再试", 401)
            if auth_state == "denied":
                raise PlatformSessionError("platform_auth_denied", "智能体工作台拒绝当前账号的请求", 403)
            is_ok = (
                response.is_success
                and isinstance(payload, dict)
                and payload.get("respCode") in (None, "SUCCESS")
                and payload.get("success") is not False
            )
            if not is_ok:
                if index + 1 < len(endpoints):
                    continue
                raise PlatformSessionError(
                    "platform_templates_failed",
                    f"业务平台模板列表请求返回 HTTP {response.status_code}",
                    502,
                )
            seen_ids = set()
            templates = []
            for item in _extract_data_items(payload):
                normalized = _normalize_template_item(item, credential)
                if normalized and normalized["id"] not in seen_ids:
                    seen_ids.add(normalized["id"])
                    templates.append(normalized)
            return templates
        return []
