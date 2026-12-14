"""Validate executor telemetry and calculate durations on a single clock."""
from collections import defaultdict
from math import isfinite
import re


PERFORMANCE_EVENT = "query_metric.performance.v1"
MAX_PERFORMANCE_EVENTS = 2000
STAGE_LABELS = {
    "routing": "入口路由", "rules_load": "规则加载", "role_context": "角色上下文",
    "entity_resolution": "组织解析", "plan_compile": "计划编译", "authority": "权限查询",
    "invoke": "CLI 调用", "response_parse": "CLI 响应解析", "pagination": "分页",
    "organization_supplement": "组织补查", "period_fallback": "选期回退",
    "postprocess": "数据合并与后处理", "report_section": "报告章节取证", "model": "模型调用",
    "python": "Python 执行",
}
STATUSES = {"ok", "empty", "error", "timeout", "skipped", "partial", "reused"}
STATUS_LABELS = {"ok": "成功", "empty": "空结果", "error": "失败", "timeout": "超时",
                 "skipped": "已跳过", "partial": "部分完成", "reused": "已复用"}
CODE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")
ID = re.compile(r"[a-f0-9]{32}")
FINGERPRINT = re.compile(r"[a-f0-9]{64}")
PERIOD = re.compile(r"20[0-9]{2}-(?:0[1-9]|1[0-2])")


def milliseconds(value):
    if type(value) in (int, float) and 0 <= value <= 1_000_000_000 and isfinite(value):
        return value
    return None


def safe_performance_event(payload, secret=""):
    if not isinstance(payload, dict):
        return None

    def safe_text(key, pattern):
        value = payload.get(key)
        if isinstance(value, str) and pattern.fullmatch(value) and (not secret or secret not in value):
            return value
        return None

    request_id = safe_text("request_id", ID)
    trace_id = safe_text("trace_id", ID)
    stage = safe_text("stage", CODE)
    status = safe_text("status", CODE)
    duration = milliseconds(payload.get("duration_ms"))
    attempt = payload.get("attempt")
    page_no = payload.get("page_no")
    command = safe_text("command_code", CODE)
    fingerprint = safe_text("request_fingerprint", FINGERPRINT)
    if (not request_id or not trace_id or stage not in STAGE_LABELS or status not in STATUSES
            or duration is None or type(attempt) is not int or not 1 <= attempt <= 10000
            or (page_no is not None and (type(page_no) is not int or not 0 <= page_no <= 1000000))
            or (payload.get("command_code") is not None and not command)
            or (payload.get("request_fingerprint") is not None and not fingerprint)):
        return None

    event = dict(request_id=request_id, trace_id=trace_id, stage=stage, status=status,
                 command_code=command, request_fingerprint=fingerprint, duration_ms=duration,
                 attempt=attempt, page_no=page_no)
    for key, pattern in (("section", CODE), ("metric_id", CODE), ("retry_reason", CODE),
                         ("requested_period", PERIOD), ("actual_period", PERIOD)):
        if value := safe_text(key, pattern):
            event[key] = value
    if (start := milliseconds(payload.get("started_ms"))) is not None:
        event["started_ms"] = start
    planned = payload.get("planned_commands")
    if type(planned) is int and 0 <= planned <= 1000000:
        event["planned_commands"] = planned
    if type(payload.get("evidence_reused")) is bool:
        event["evidence_reused"] = payload["evidence_reused"]
    return event


def covered_ms(intervals):
    """Count overlapping wall-clock intervals only once."""
    total = end = 0
    for start, finish in sorted(intervals):
        total += max(0, finish - max(start, end))
        end = max(end, finish)
    return round(total, 2)


def retain_earlier_performance(previous, current):
    """保留先前请求的独立埋点，当前请求继续拥有自己的 SSE 时间轴。"""
    earlier = [item for item in (previous.get("process") or []) if item.get("kind") == PERFORMANCE_EVENT]
    if not earlier and not previous.get("performance_truncated"):
        return
    kept = []
    performance_count = 0
    for item in earlier + (current.get("process") or []):
        if item.get("kind") == PERFORMANCE_EVENT:
            performance_count += 1
            if performance_count > MAX_PERFORMANCE_EVENTS:
                continue
        kept.append(dict(item, seq=len(kept) + 1))
    current["process"] = kept
    current["performance_truncated"] = bool(previous.get("performance_truncated")
                                          or current.get("performance_truncated")
                                          or performance_count > MAX_PERFORMANCE_EVENTS)


def summarize_performance(events):
    by_stage = defaultdict(list)
    for event in events:
        by_stage[event["stage"]].append(event)
    summaries = []
    for stage, rows in by_stage.items():
        by_request = defaultdict(list)
        for row in rows:
            if "started_ms" in row:
                start = row["started_ms"]
                by_request[row["request_id"], row["trace_id"]].append((start, start + row["duration_ms"]))
        complete = all("started_ms" in row for row in rows)
        summaries.append({
            "stage": stage, "label": STAGE_LABELS[stage], "count": len(rows),
            "total_covered_ms": round(sum(covered_ms(spans) for spans in by_request.values()), 2) if complete else None,
        })
    return summaries


def summarize_sections(events):
    by_section = defaultdict(list)
    for event in events:
        if section := event.get("section"):
            by_section[event["request_id"], event["trace_id"], section].append(event)

    summaries = []
    for (request_id, trace_id, section), rows in by_section.items():
        terminal = next((row for row in reversed(rows) if row["stage"] == "report_section"), None)
        invokes = [row for row in rows if row["stage"] == "invoke" and row["status"] not in {"skipped", "reused"}]
        pages = {(row["request_fingerprint"], row["page_no"]) for row in invokes
                 if row["request_fingerprint"] and row["page_no"] is not None and row["status"] in {"ok", "empty"}}
        calls = [row for row in rows if row["stage"] in {"authority", "invoke"}
                 and row["status"] not in {"skipped", "reused"}]
        summaries.append(dict(request_id=request_id, trace_id=trace_id, section=section,
                              planned_commands=terminal.get("planned_commands") if terminal else None,
                              invokes=len(invokes), pages=len(pages), retries=sum(row["attempt"] > 1 for row in calls),
                              status=terminal["status"] if terminal else None,
                              duration_ms=terminal["duration_ms"] if terminal else None,
                              evidence_reused=terminal.get("evidence_reused") if terminal else None))
    return summaries
