"""Water-company SSE adapter. A disconnected stream is never a completed turn."""
from __future__ import annotations

import json
import codecs
import re
import time
from collections import Counter
from datetime import datetime, timezone
from itertools import islice
from typing import Iterable
from urllib.parse import urlsplit

import httpx

from evaluator.models import AgentAnswer, CaseContract, RunContext
from evaluator.performance_trace import PERFORMANCE_EVENT, retain_earlier_performance
from evaluator.platform_session import STREAM_URL, authorization_status, platform_headers, valid_platform_id
from evaluator.process_trace import TERMINAL_KINDS, TraceRecorder
from evaluator.report_evaluation import artifact_records

TIME_KEYS = {"period", "businessyearmonth", "yearmonth", "ym", "start_date", "end_date", "date_start", "date_end"}


def site_origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" if parts.netloc else ""


def sse_frames(lines: Iterable[str]):
    data, event = [], ""
    for line in lines:
        if not line:
            if data:
                yield event, "\n".join(data)
            data, event = [], ""
        elif not line.startswith(":"):
            field, sep, value = line.partition(":")
            value = value[1:] if value.startswith(" ") else value
            if field == "data" and sep:
                data.append(value)
            elif field == "event":
                event = value
    # An unterminated frame is not evidence of completion.


def output_text(response: dict) -> str:
    answer = ""
    for item in response.get("output") or []:
        if item.get("role") != "assistant":
            continue
        parts = []
        for part in item.get("content") or []:
            if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                parts.append(part["text"])
        if parts:
            answer = "\n".join(parts)
    return answer


def public_remote_error(payload: dict, response: dict, credential: str) -> dict:
    raw = payload.get("error") or response.get("error") or {}
    if not raw and (payload.get("message") or payload.get("code")):
        raw = {"message": payload.get("message"), "code": payload.get("code")}
    if not raw:
        details = payload.get("incomplete_details") or response.get("incomplete_details")
        if isinstance(details, dict) and details.get("reason"):
            raw = {"code": "incomplete", "message": details.get("reason")}
    if isinstance(raw, str):
        raw = {"message": raw}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key in ("code", "type", "message"):
        value = raw.get(key)
        if not isinstance(value, (str, int)):
            continue
        text = str(value).replace(credential, "[REDACTED]") if credential else str(value)
        text = re.sub(r"(?i)Bearer\s+\S+", "Bearer [REDACTED]", text)
        text = re.sub(r"(?i)(password|token|api[_-]?key|cookie|session_id)\s*[:=]\s*[^\s,;]+", r"\1=[REDACTED]", text)
        out[key] = text[:1000]
    return out


def public_platform_error(payload: dict, credential: str) -> dict:
    """Keep public business codes/messages from a non-stream response."""
    if not isinstance(payload, dict):
        return {}
    out = {}
    for key in ("respCode", "code", "respMsg", "message", "msg"):
        value = payload.get(key)
        if not isinstance(value, (str, int)):
            continue
        text = str(value).replace(credential, "[REDACTED]") if credential else str(value)
        text = re.sub(r"(?i)Bearer\s+\S+", "Bearer [REDACTED]", text)
        text = re.sub(r"(?i)(password|token|api[_-]?key|cookie|session_id)\s*[:=]\s*[^\s,;]+",
                      r"\1=[REDACTED]", text)
        out[key] = text[:1000]
    if isinstance(payload.get("success"), bool):
        out["success"] = payload["success"]
    out.update(public_remote_error(payload, {}, credential))
    return out


def safe_time_hints(item: dict) -> list:
    """Extract validated dates from tool arguments without retaining the payload."""
    if not isinstance(item, dict) or item.get("type") != "function_call":
        return []
    raw = item.get("arguments")
    try:
        payload = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, json.JSONDecodeError):
        return []
    hints = []

    def walk(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if str(key).lower() in TIME_KEYS:
                    text = str(child)
                    if re.fullmatch(r"20\d{2}(?:0[1-9]|1[0-2])|20\d{2}[-/](?:0[1-9]|1[0-2])(?:[-/]\d{2})?", text):
                        hints.append({"field": str(key).lower(), "value": text})
                elif isinstance(child, (dict, list)):
                    walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(payload)
    return hints[:20]


class StreamAgentClient:
    sequential = True
    supports_followups = True

    @classmethod
    def from_options(cls, options, **request):
        return cls(
            **request,
            read_timeout=float(options.get("read_timeout_seconds", 1800)),
            total_timeout=float(options.get("total_timeout_seconds", 1800)),
            headers_timeout=float(options.get("headers_timeout_seconds", 60)),
            max_stream_bytes=int(options.get("max_stream_bytes", 64_000_000)),
            retries=int(options.get("retries") or 0),
            retry_backoff_seconds=float(options.get("retry_backoff_seconds") or 5),
            trust_env=bool(options.get("trust_env", False)),
        )

    def __init__(self, *, session_id: str, task_id: str, template_id: str = "", org_id: str,
                 login_session: str, task_name: str = "", url: str = STREAM_URL,
                 origin: str = "", referer: str = "", payload: dict | None = None,
                 model_code: str = "",
                 read_timeout: float = 1800, total_timeout: float = 1800, headers_timeout: float = 60,
                 max_stream_bytes: int = 64_000_000,
                 retries: int = 0,
                 retry_backoff_seconds: float = 5.0, trust_env: bool = False, transport=None,
                 on_session_created=None):
        self.url = url or STREAM_URL
        # 同源头随地址走：平台换域名时这里自动跟随，避免 Origin/Referer 与目标站点不一致被拒。
        site = site_origin(self.url)
        self.origin = origin or site
        self.referer = referer or (site + "/" if site else "")
        self.payload = dict(payload or {})
        self.model_code = str(model_code or "").strip()
        self.session_id = session_id
        self.task_id = task_id
        self.template_id = str(template_id or "").strip()
        self.org_id = org_id
        self.login_session = login_session
        self.task_name = task_name
        self.read_timeout = read_timeout
        self.total_timeout = total_timeout
        # 等响应头的独立上限：平台没动静时不要用读超时干等十分钟。
        self.headers_timeout = headers_timeout
        # 报告会输出大量过程数据和表格，30 分钟任务需要高于普通问数的数据上限。
        self.max_stream_bytes = max(1, int(max_stream_bytes))
        # 只有平台明确回终态失败才重发；断流时服务端可能仍在跑，重发会被排队成新的一轮。
        self.retries = max(0, int(retries or 0))
        self.retry_backoff_seconds = max(0.0, float(retry_backoff_seconds or 0))
        self.transport = transport
        self.trust_env = trust_env
        self.halted = False
        self.uncertain = False
        self.authorization_expired = False
        self.on_session_created = on_session_created

    def ready_to_ask(self):
        return bool((self.session_id or self.on_session_created)
                    and all((self.task_id, self.org_id, self.login_session)))

    def close(self):
        pass

    def ask(self, case: CaseContract, run_context: RunContext, *, on_request_start=None) -> AgentAnswer:
        answer = AgentAnswer(case_id=case.case_id, question=case.question, http_url=self.url,
                             http_status=0, completion_status="unknown")
        if self.halted:
            answer.error = "SESSION_BLOCKED: previous turn did not complete"
            answer.completion_status = "not_sent"
            return answer
        if not self.ready_to_ask():
            answer.error = "PLATFORM_NOT_CONFIGURED"
            answer.completion_status = "not_sent"
            return answer
        attempts = []
        previous = {}
        for index in range(self.retries + 1):
            if index:
                time.sleep(self.retry_backoff_seconds)
            answer = self._ask_once(case, run_context, on_request_start=on_request_start if not index else None)
            if index:
                retain_earlier_performance(previous, answer.response_body)
            attempts.append({"attempt": index + 1, "completion_status": answer.completion_status,
                             "error": answer.error, "latency_ms": answer.latency_ms})
            if index == self.retries or not self._retryable(answer):
                break
            previous = answer.response_body
        answer.retries = len(attempts) - 1
        answer.timings["attempts"] = len(attempts)
        answer.response_body["attempts"] = attempts
        if answer.completion_status != "completed" or answer.error:
            self.halted = True
        self.uncertain = answer.completion_status == "unknown"
        return answer

    def _retryable(self, answer: AgentAnswer) -> bool:
        """平台已明确结束这一轮且没有产出时才重发；断流和鉴权失败都不重发。"""
        return (bool(answer.request_body.get("sessionId")) and answer.completion_status == "failed"
                and str(answer.error or "").startswith("REMOTE_RESPONSE."))

    def _ask_once(self, case: CaseContract, run_context: RunContext, *, on_request_start=None) -> AgentAnswer:
        answer = AgentAnswer(case_id=case.case_id, question=case.question, http_url=self.url,
                             http_status=0, completion_status="unknown")
        body = dict(self.payload)
        body.update(sessionId=self.session_id, taskId=self.task_id, message=case.question)
        if self.template_id:
            body["templateId"] = self.template_id
        else:
            body.pop("templateId", None)
        if self.task_name:
            body["taskName"] = self.task_name
        if self.model_code:
            body["modelCode"] = self.model_code
        answer.request_body = body
        headers = platform_headers(self.login_session, self.org_id, self.origin, self.referer)
        headers["accept"] = "text/event-stream"
        started = time.perf_counter()
        elapsed = lambda: round((time.perf_counter() - started) * 1000, 2)
        timings = dict(started_at=datetime.now(timezone.utc).isoformat(), headers_ms=None,
                       first_body_ms=None, first_answer_ms=None, completed_ms=None,
                       server_duration_ms=None)
        counts, events, text_parts, time_hints = Counter(), [], {}, []
        # 过程条目单独收集：只留 output_item 与终态事件，够还原「执行记录」时间轴。
        recorder = TraceRecorder(self.login_session)
        response_id = None
        total_bytes = 0
        remote_error = {}
        artifacts = {}
        try:
            timeouts = httpx.Timeout(self.read_timeout, read=self.headers_timeout, connect=15).as_dict()
            with httpx.Client(transport=self.transport, follow_redirects=False, trust_env=self.trust_env) as client:
                started = time.perf_counter()
                timings["started_at"] = datetime.now(timezone.utc).isoformat()
                if on_request_start:
                    on_request_start(timings["started_at"], started)
                with client.stream("POST", self.url, json=body, headers=headers, extensions={"timeout": timeouts}) as response:
                    timings["headers_ms"] = elapsed()
                    # HTTPX reads the body lazily using the same request timeout extension.
                    timeouts["read"] = self.read_timeout
                    answer.http_status = response.status_code
                    content_type = response.headers.get("content-type", "").lower()
                    auth_payload = None
                    if "application/json" in content_type and response.is_success:
                        try:
                            auth_payload = json.loads(b"".join(islice(response.iter_bytes(chunk_size=8192), 4)))
                        except ValueError:
                            pass
                    if observed := authorization_status(response.status_code, auth_payload):
                        self.authorization_expired = observed == "expired"
                        answer.error = "PLATFORM_AUTH_EXPIRED" if self.authorization_expired else "PLATFORM_AUTH_DENIED"
                        answer.completion_status = "not_sent"
                        return answer
                    response.raise_for_status()
                    if "text/event-stream" not in content_type:
                        remote_error = public_platform_error(auth_payload, self.login_session)
                        raise ValueError("NOT_SSE_RESPONSE")

                    def bounded_lines():
                        nonlocal total_bytes
                        decoder, buffer = codecs.getincrementaldecoder("utf-8")(), ""
                        for chunk in response.iter_bytes():
                            if timings["first_body_ms"] is None:
                                timings["first_body_ms"] = elapsed()
                            total_bytes += len(chunk)
                            if total_bytes > self.max_stream_bytes:
                                raise ValueError("STREAM_SIZE_LIMIT")
                            if elapsed() > self.total_timeout * 1000:
                                raise TimeoutError("STREAM_TOTAL_TIMEOUT")
                            buffer += decoder.decode(chunk)
                            while "\n" in buffer:
                                line, buffer = buffer.split("\n", 1)
                                yield line.rstrip("\r")
                        decoder.decode(b"", final=True)

                    for event_name, raw in sse_frames(bounded_lines()):
                        if raw == "[DONE]":
                            # The observed protocol has response.* events; DONE alone is unverified.
                            continue
                        payload = json.loads(raw)
                        if not isinstance(payload, dict):
                            raise ValueError("INVALID_EVENT")
                        kind = str(payload.get("type") or event_name)
                        counts[kind] += 1
                        if len(events) < 2000:
                            events.append({"type": kind, "elapsed_ms": elapsed()})
                        if kind == PERFORMANCE_EVENT:
                            recorder.add(kind, elapsed(), payload)
                            continue
                        if kind == "response.output_item.done":
                            item = payload.get("item") or {}
                            if isinstance(item, dict) and item.get("type"):
                                recorder.add(str(item["type"]), elapsed(), item)
                        if case.report_spec and kind in {"response.output_item.done", "response.completed", "response.done"}:
                            for artifact in artifact_records(payload, self.login_session):
                                key = (artifact["name"], artifact["format"])
                                if key in artifacts and not artifact.get("content"):
                                    continue
                                if len(artifacts) < 30 or key in artifacts:
                                    artifacts[key] = artifact
                        if kind in TERMINAL_KINDS:
                            recorder.add(kind, elapsed(), {"type": kind})
                        incoming_session = payload.get("session_id") or payload.get("sessionId")
                        if incoming_session:
                            if not self.session_id and self.on_session_created:
                                if not valid_platform_id(incoming_session, self.login_session):
                                    raise ValueError("INVALID_SESSION_ID")
                                self.on_session_created(incoming_session)
                                self.session_id = incoming_session
                            elif incoming_session != self.session_id:
                                raise ValueError("SESSION_MISMATCH")
                        obj = payload.get("response") or {}
                        if not isinstance(obj, dict):
                            raise ValueError("INVALID_RESPONSE_OBJECT")
                        incoming_id = obj.get("id") or payload.get("response_id")
                        if incoming_id:
                            if response_id and incoming_id != response_id:
                                raise ValueError("RESPONSE_MISMATCH")
                            response_id = incoming_id
                        if kind == "response.output_text.delta":
                            delta = payload.get("delta")
                            if not isinstance(delta, str):
                                raise ValueError("INVALID_TEXT_DELTA")
                            key = (payload.get("output_index", 0), payload.get("content_index", 0))
                            text_parts[key] = text_parts.get(key, "") + delta
                            if delta and timings["first_answer_ms"] is None:
                                timings["first_answer_ms"] = elapsed()
                        elif kind in {"response.output_item.added", "response.output_item.done"}:
                            for hint in safe_time_hints(payload.get("item") or {}):
                                if hint not in time_hints:
                                    time_hints.append(hint)
                        elif kind in {"response.completed", "response.done"}:
                            if obj.get("status") != "completed":
                                raise ValueError("UNCONFIRMED_TERMINAL_STATUS")
                            if not self.session_id:
                                raise ValueError("SESSION_ID_MISSING")
                            final_text = output_text(obj)
                            last_index = max((k[0] for k in text_parts), default=0)
                            answer.text = final_text or "\n".join(text_parts[k] for k in sorted(text_parts) if k[0] == last_index)
                            answer.completion_status = "completed"
                            timings["completed_ms"] = elapsed()
                            if not answer.text.strip() and not artifacts:
                                answer.error = "EMPTY_COMPLETED_ANSWER"
                            break
                        elif kind in {"response.failed", "response.incomplete", "response.cancelled", "error"}:
                            remote_error = public_remote_error(payload, obj, self.login_session)
                            answer.error = f"REMOTE_{kind.upper()}"
                            answer.completion_status = "failed" if self.session_id and kind != "error" else "unknown"
                            break
                    else:
                        answer.error = "STREAM_EOF_WITHOUT_COMPLETION"
        except Exception as exc:
            if timings["headers_ms"] is None and isinstance(exc, httpx.ReadTimeout):
                answer.error = "STREAM_ERROR:NoResponseHeaders"
                answer.completion_status = "unknown"
                timings["headers_timeout_hit"] = True
            else:
                # Exception strings / tool payloads can contain credentials or internal reasoning.
                answer.error = f"STREAM_ERROR:{type(exc).__name__}"
                if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                    answer.completion_status = "not_sent"
                if isinstance(exc, ValueError) and str(exc).isupper():
                    answer.error += ":" + str(exc)
                elif type(exc) is TimeoutError and str(exc) == "STREAM_TOTAL_TIMEOUT":
                    answer.error += ":STREAM_TOTAL_TIMEOUT"
        finally:
            if not answer.text:
                answer.text = "\n".join(text_parts[k] for k in sorted(text_parts))
            answer.latency_ms = int(elapsed())
            timings["transport_total_ms"] = elapsed()
            timings["received_bytes"] = total_bytes
            timings["finished_at"] = datetime.now(timezone.utc).isoformat()
            answer.timings = timings
            answer.response_body = {"answer": answer.text, "completion_status": answer.completion_status,
                                    "response_id": response_id, "event_counts": dict(counts),
                                    "events": events, "timings": timings, "time_hints": time_hints,
                                    "error": answer.error,
                                    # 过程明细由 repository 单独落 process.json，不进 agent_answer.json
                                    "process": recorder.items(),
                                    "process_truncated": recorder.truncated,
                                    "performance_truncated": recorder.performance_truncated}
            if self.on_session_created and self.session_id:
                answer.response_body["session_id"] = self.session_id
            if remote_error:
                answer.response_body["remote_error"] = remote_error
            if artifacts:
                answer.response_body["report_artifacts"] = list(artifacts.values())
            # Defense in depth if a response echoes the login cookie.
            if self.login_session:
                answer.text = answer.text.replace(self.login_session, "[REDACTED]")
                answer.response_body["answer"] = answer.text
        return answer
