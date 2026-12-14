# -*- coding: utf-8 -*-
"""过程采集：命令解析、状态归一化与记录上限。"""
import json

from evaluator.models import AgentAnswer
from evaluator.performance_trace import PERFORMANCE_EVENT
from evaluator.process_trace import TraceRecorder, build_process, parse_cli_invocations


def _answer(entries, *, latency_ms=1000, timings=None):
    return AgentAnswer(
        case_id="T-001",
        question="q",
        text="",
        latency_ms=latency_ms,
        timings=timings or {"transport_total_ms": 1234.5},
        response_body={"process": entries},
    )


def _call(code, *, call_id="c1", t_ms=100, params="--param pageNo=0"):
    command = f"cd /root && leakage-agent-cli invoke {code} {params}"
    return {
        "kind": "function_call",
        "t_ms": t_ms,
        "payload": {
            "type": "function_call",
            "name": "exec",
            "call_id": call_id,
            "arguments": json.dumps({"command": command, "timeout": 120}, ensure_ascii=False),
        },
    }


def _output(text, *, call_id="c1", t_ms=600, details=None):
    payload = {"type": "function_call_output", "call_id": call_id,
               "output": json.dumps({"content": [{"type": "text", "text": text}],
                                     "details": details or {"status": "completed", "exitCode": 0}}, ensure_ascii=False)}
    return {"kind": "function_call_output", "t_ms": t_ms, "payload": payload}


def test_parse_direct_cli_and_heredoc_invoke():
    direct = "leakage-agent-cli invoke year_missed_rate --param pageNo=0 --param pageSize=100"
    assert parse_cli_invocations(direct) == [
        {"code": "year_missed_rate", "params": {"pageNo": "0", "pageSize": "100"}}
    ]
    heredoc = (
        "cd /root/.openclaw/workspace/x && python3 << 'EOF'\n"
        "def invoke(code, params):\n"
        "    pass\n"
        'd = invoke("leak_detection_efficiency_details", {"pageNumber": 1, "fgs": "宝安水务集团"})\n'
        "EOF"
    )
    assert parse_cli_invocations(heredoc) == [
        {"code": "leak_detection_efficiency_details", "params": {"pageNumber": 1, "fgs": "宝安水务集团"}}
    ]


def test_multiple_probes_use_max_rows_and_any_success_is_ok():
    from evaluator.process_trace import _outcome, _row_count

    mixed = "bz_bm empty -> totalRows: 0 | bz_bm futian -> totalRows: 4634"
    assert _row_count(mixed) == 4634
    assert _outcome({}, mixed) == "ok"
    assert _outcome({}, "a -> totalRows: 0 b -> totalRows: 0") == "empty"


def test_step_carries_code_params_and_status():
    entries = [
        _call("year_missed_rate"),
        _output("== 宝安 == totalRows= 0 rows= 0"),
    ]
    process = build_process(_answer(entries))
    steps = process["timeline"]
    steps = [item["step"] for item in steps if item["kind"] == "step"]
    assert len(steps) == 1
    step = steps[0]
    assert step["codes"] == ["year_missed_rate"]
    assert step["params"] == {"pageNo": "0"}
    assert step["status"] == "empty"
    assert step["rows"] == 0
    assert process["review"]["stats"]["tool_calls"] == 1
    # 只查一次就为空，无法判断是参数问题还是业务无数据：只作为观察，不算过程问题。
    assert process["review"]["findings"] == []
    assert process["review"]["observations"]


def test_timeout_is_distinguished_from_error():
    entries = [
        _call("water_supply_pipe_maintenance_work"),
        _output(
            "no new output\n\nProcess exited with signal SIGTERM.",
            details={"status": "failed", "exitSignal": "SIGTERM", "exitReason": "overall-timeout", "timedOut": True},
        ),
    ]
    process = build_process(_answer(entries))
    step = [item["step"] for item in process["timeline"] if item["kind"] == "step"][0]
    assert step["status"] == "timeout"
    assert "TOOL_TIMEOUT" in process["flags"]


def test_reasoning_and_narration_join_timeline():
    entries = [
        {"kind": "reasoning", "t_ms": 50, "payload": {"type": "reasoning", "summary": [{"type": "summary_text", "text": "先确认口径"}]}},
        {"kind": "message", "t_ms": 80, "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "改为按月查询"}]}},
        _call("year_missed_rate"),
        _output("totalRows= 2242 rows= 100"),
    ]
    process = build_process(_answer(entries))
    kinds = [item["kind"] for item in process["timeline"]]
    assert kinds == ["thought", "note", "step"]
    assert process["summary"]["thoughts"] == 1
    assert process["summary"]["notes"] == 1


def test_recorder_redacts_secret_and_caps_items():
    recorder = TraceRecorder("SESSION-ABC")
    recorder.add("message", 1, {"type": "message", "content": [{"type": "output_text", "text": "cookie=SESSION-ABC"}]})
    items = recorder.items()
    assert "SESSION-ABC" not in json.dumps(items, ensure_ascii=False)
    assert "[REDACTED]" in json.dumps(items, ensure_ascii=False)

    from evaluator.process_trace import MAX_ITEMS

    for index in range(MAX_ITEMS + 5):
        recorder.add("message", index, {"type": "message"})
    assert len(recorder.items()) == MAX_ITEMS
    assert recorder.truncated is True


def test_timeline_reports_offsets_and_merges_parallel_tools():
    process = build_process(_answer([
        _call("first", call_id="a", t_ms=0), _call("second", call_id="b", t_ms=35),
        _output("ok", call_id="a", t_ms=80), _output("ok", call_id="b", t_ms=100),
        _call("pending", call_id="c", t_ms=110), _output("ok", call_id="missing", t_ms=120),
    ]))
    assert process["tool_covered_ms"] == 100
    assert [row["timing"] for row in process["timeline"]] == [
        {"started_ms": 0, "duration_ms": 80, "finished_ms": 80},
        {"started_ms": 35, "duration_ms": 65, "finished_ms": 100},
        {"started_ms": 110, "duration_ms": None, "finished_ms": None},
        {"started_ms": None, "duration_ms": None, "finished_ms": 120},
    ]


def test_performance_trace_validates_and_summarizes_report_section():
    event = dict(request_id="a" * 32, trace_id="b" * 32, stage="invoke", command_code="month_diff_rate",
                 request_fingerprint="c" * 64, section="production_sales_gap", status="ok", duration_ms=20,
                 attempt=1, page_no=0, started_ms=10, password="do-not-retain", response={"rows": ["private"]})
    recorder = TraceRecorder("login-secret")
    recorder.add(PERFORMANCE_EVENT, 45, event)
    recorder.add(PERFORMANCE_EVENT, 50, dict(event, attempt=2, started_ms=20, retry_reason="remote_error"))
    recorder.add(PERFORMANCE_EVENT, 53, dict(event, duration_ms=float("nan")))
    recorder.add(PERFORMANCE_EVENT, 56, dict(event, command_code="login-secret"))
    recorder.add(PERFORMANCE_EVENT, 57, dict(event, stage="authority", started_ms=None, page_no=None))
    recorder.add(PERFORMANCE_EVENT, 60, dict(event, stage="report_section", planned_commands=1,
                                             evidence_reused=False, started_ms=0, duration_ms=50))
    raw = json.dumps(recorder.items())
    assert all(secret not in raw for secret in ("password", "do-not-retain", "private", "login-secret"))
    performance = build_process(_answer(recorder.items()))["performance"]
    assert len(performance["events"]) == 4
    stages = {row["stage"]: row for row in performance["stages"]}
    assert stages["invoke"]["total_covered_ms"] == 30
    assert stages["authority"]["total_covered_ms"] is None
    section, = performance["sections"]
    assert (section["invokes"], section["pages"], section["retries"], section["planned_commands"]) == (2, 1, 1, 1)
