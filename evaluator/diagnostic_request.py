"""Read explicit request captures and run standalone workbench diagnostics."""
import json
import re
import shlex
import time
from http.cookies import SimpleCookie
from urllib.parse import urlsplit

import httpx

from evaluator.platform_session import STREAM_PATH, platform_headers
from evaluator.workbench_auth import WORKBENCH_ORIGIN


def parse_diagnostic_request(command):
    try:
        tokens = shlex.split(command.replace("\\\r\n", "").replace("\\\n", ""), posix=True)
    except ValueError:
        raise ValueError("诊断请求引号不完整，请粘贴完整的 Copy as cURL (bash) 内容") from None
    if not tokens or tokens.pop(0) not in {"curl", "curl.exe"}:
        raise ValueError("诊断请求必须以 curl 开头")
    headers, cookies, url, body = {}, [], None, None
    values = {"-H", "--header", "-b", "--cookie", "-d", "--data", "--data-raw", "--data-binary", "--url", "-X", "--request", "-A", "--user-agent", "-e", "--referer"}
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token in {"--compressed", "--location", "-L", "--silent", "-s"}:
            continue
        if token in values:
            if index >= len(tokens):
                raise ValueError("诊断请求请求参数不完整")
            value = tokens[index]
            index += 1
            if token in {"-H", "--header"}:
                key, sep, header_value = value.partition(":")
                if not sep:
                    raise ValueError("诊断请求请求头格式不正确")
                key, header_value = key.strip().lower(), header_value.strip()
                if key in headers and headers[key] != header_value:
                    raise ValueError("诊断请求包含冲突的请求头")
                headers[key] = header_value
            elif token in {"-b", "--cookie"}:
                cookies.append(value)
            elif token in {"-d", "--data", "--data-raw", "--data-binary"}:
                if body is not None:
                    raise ValueError("诊断请求只能包含一个 JSON 请求体")
                body = value
            elif token == "--url":
                if url is not None:
                    raise ValueError("诊断请求只能包含一个网址")
                url = value
            elif token in {"-A", "--user-agent"}:
                headers.setdefault("user-agent", value)
            elif token in {"-e", "--referer"}:
                headers.setdefault("referer", value)
            elif token in {"-X", "--request"} and value.upper() != "POST":
                raise ValueError("诊断请求必须是发送消息的 POST 请求")
        elif token.startswith(("https://", "[https://")) and url is None:
            url = token
        else:
            raise ValueError("诊断请求含不支持的参数，请使用浏览器 Copy as cURL (bash)，不要粘贴脚本")
    link = re.fullmatch(r"\[(https://[^\]]+)\]\(\1\)", url or "")
    if link:
        url = link.group(1)
    parts = urlsplit(url or "")
    if f"{parts.scheme}://{parts.netloc}" != WORKBENCH_ORIGIN or parts.path != STREAM_PATH:
        raise ValueError("诊断请求必须使用已知业务平台的 message/stream 消息接口")
    try:
        payload = json.loads(body or "")
    except (TypeError, ValueError):
        raise ValueError("诊断请求请求体必须是有效 JSON，不能引用文件") from None
    if not isinstance(payload, dict):
        raise ValueError("诊断请求请求体必须是 JSON 对象")
    result = {}
    for key, source in {"session_id": "sessionId", "task_id": "taskId", "template_id": "templateId", "task_name": "taskName"}.items():
        value = payload.get(source)
        if not isinstance(value, str) or not value.strip():
            raise ValueError("诊断请求请求体缺少 " + source)
        result[key] = value.strip()
    # 复现诊断请求时保留模型等参数，由诊断工具提供本轮问题。
    result["payload"] = {key: value for key, value in payload.items() if key != "message"}
    result["org_id"] = headers.get("x-org-id", "")
    if not result["org_id"]:
        raise ValueError("诊断请求缺少 x-org-id 请求头")
    cookie_values = []
    for raw in cookies + ([headers["cookie"]] if "cookie" in headers else []):
        try:
            jar = SimpleCookie()
            jar.load(raw)
            if "SESSION_ID" in jar:
                cookie_values.append(jar["SESSION_ID"].value)
        except Exception:
            raise ValueError("诊断请求Cookie 格式不正确") from None
    if headers.get("x-session-id"):
        cookie_values.append(headers["x-session-id"])
    if not cookie_values or len(set(cookie_values)) != 1:
        raise ValueError("诊断请求登录凭证缺失，或 Cookie 与 x-session-id 不一致")
    if not cookie_values[0] or any(c in cookie_values[0] for c in "\r\n;"):
        raise ValueError("诊断请求登录凭证格式不正确")
    result["credential"] = cookie_values[0]
    site = f"{parts.scheme}://{parts.netloc}"
    result["url"] = url
    result["origin"] = headers.get("origin") or site
    result["referer"] = headers.get("referer") or site + "/"
    return result


def read_diagnostic_request(path):
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise ValueError("无法读取协议诊断请求文件") from None
    return parse_diagnostic_request(source)


def diagnostic_headers(request, *, accept="application/json"):
    headers = platform_headers(request["credential"], request["org_id"], request["origin"], request["referer"])
    return {**headers, "accept": accept, "content-type": "application/json"}


def diagnostic_client(request):
    return httpx.Client(timeout=60, trust_env=bool(request.get("trust_env", False)))


def diagnostic_stream_client(request):
    from evaluator.stream_client import StreamAgentClient

    fields = {key: request[key] for key in ("session_id", "task_id", "template_id", "org_id", "task_name",
                                            "url", "origin", "referer", "payload")}
    return StreamAgentClient.from_options(request, login_session=request["credential"], **fields)


def wait_until_idle(request, timeout_seconds, interval=15.0):
    """Wait until the previous turn and its queue have cleared."""
    body = {"sessionId": request.get("session_id"), "taskId": request.get("task_id")}
    headers = diagnostic_headers(request)
    deadline = time.time() + max(0.0, timeout_seconds)
    with diagnostic_client(request) as client:
        while True:
            try:
                status = client.post(
                    WORKBENCH_ORIGIN + "/cc-control/api/user/mid-platform/session/status", json=body, headers=headers
                ).json()
                pending = client.post(
                    WORKBENCH_ORIGIN + "/cc-control/api/user/mid-platform/task/pending-sessions", json=body, headers=headers
                ).json()
                state = str((status.get("data") or {}).get("sessionStatus") or "")
                queued = len((pending.get("data") or {}).get("list") or [])
            except Exception as exc:
                print(f"  会话状态查询失败（{type(exc).__name__}），按空闲继续", flush=True)
                return True
            if state != "运行中" and queued == 0:
                return True
            if time.time() > deadline:
                return False
            print(f"  平台仍在执行上一轮（状态 {state or '未知'}，排队 {queued} 条），等待空闲…", flush=True)
            time.sleep(interval)


def fetch_history(request):
    body = {"sessionId": request.get("session_id"), "taskId": request.get("task_id")}
    headers = diagnostic_headers(request)
    records = []
    offset = 0
    with diagnostic_client(request) as client:
        while True:
            payload = client.post(
                WORKBENCH_ORIGIN + "/cc-control/api/user/mid-platform/session/history",
                json={**body, "limit": 120, "offset": offset},
                headers=headers,
            ).json()
            data = payload.get("data") or {}
            chunk = data.get("data") or []
            records.extend(chunk)
            if str(data.get("hasMore")).lower() != "true" or not chunk:
                return records
            offset = int(data.get("nextOffset") or offset + len(chunk))
