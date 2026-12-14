import json
from datetime import datetime, timezone
from io import BytesIO

import httpx
import pytest
from openpyxl import load_workbook

from evaluator import api
from evaluator.models import AgentAnswer
from evaluator.report_evaluation import clarification_reply, evaluate_report, report_catalog
from evaluator.run_context import build_run_context
from tests.test_platform_sessions import connect_platform, create, workbench


class ReportJudge:
    configured = True
    min_confidence = 0.7
    max_input_chars = 100_000

    def __init__(self, *args):
        pass

    def complete_json(self, messages, **kwargs):
        data = json.loads(messages[1]["content"])
        text = data.get("报告正文", data.get("智能体回答", ""))
        if text == "请问需要哪个月份？" and "clarification" not in data["检查规则"]:
            return {"confidence": 1, "clarification": "period", "checks": {}}
        return {
            "confidence": 1,
            "clarification": "period" if text == "请问需要哪个月份？" else None,
            "checks": {key: {"status": "MATCH", "reason": "符合检查要求", "evidence": text[:180]}
                       for key in data["检查规则"]},
        }


def test_report_delivery_requires_platform_artifact_evidence():
    context = build_run_context(datetime(2026, 11, 30, tzinfo=timezone.utc))
    markdown = report_catalog()[7]
    answer = AgentAnswer(case_id=markdown.case_id, question=markdown.question, text="月报已保存 monthly.md",
                         completion_status="completed", response_body={"event_counts": {"response.completed": 1}})
    report, _ = evaluate_report(ReportJudge(), markdown, context, answer)
    assert report["dimensions"]["delivery"]["status"] == "UNKNOWN"
    assert report["overall_verdict"] == "UNEVALUABLE"
    assert report["expected_period"] == "2026-10-01 至 2026-10-31"

    answer.response_body["report_artifacts"] = [{"name": "weekly.html", "format": "html"}]
    report, _ = evaluate_report(ReportJudge(), markdown, context, answer)
    assert report["dimensions"]["delivery"]["status"] == "MISMATCH"

    answer.response_body["report_artifacts"] = [{"name": "weekly.md", "format": "markdown"}]
    report, _ = evaluate_report(ReportJudge(), markdown, context, answer)
    assert report["dimensions"]["delivery"]["status"] == "MATCH"
    assert report["dimensions"]["body"]["status"] == "UNKNOWN"
    assert report["overall_verdict"] == "UNEVALUABLE"


def test_structured_html_and_visible_data_calls_are_checked_independently():
    context = build_run_context(datetime(2026, 11, 30, tzinfo=timezone.utc))
    contract = report_catalog()[-1]
    answer = AgentAnswer(case_id=contract.case_id, question=contract.question, completion_status="completed",
                         response_body={"event_counts": {"response.completed": 1}, "process": [
                             {"kind": "function_call", "payload": {"name": "run_sql", "arguments": "{}"}},
                         ], "report_artifacts": [
                             {"name": "balance.html", "format": "html", "content": "<h1>产销差专项</h1>"},
                         ]})
    result, _ = evaluate_report(ReportJudge(), contract, context, answer, "产销差专项")
    assert result["dimensions"]["body"]["status"] == "MATCH"
    assert result["dimensions"]["delivery"]["status"] == "MATCH"
    assert result["dimensions"]["reuse"]["status"] == "MISMATCH"
    assert result["overall_verdict"] == "PARTIAL"

    answer.response_body["process_truncated"] = True
    answer.response_body["process"] = []
    result, _ = evaluate_report(ReportJudge(), contract, context, answer, "产销差专项")
    assert result["dimensions"]["reuse"]["status"] == "UNKNOWN"


def workbench_handler(messages, complete_source=True):
    def handle(request):
        from evaluator.platform_session import STREAM_PATH, TASK_CREATE_PATH, TEMPLATE_DETAIL_PATH

        body = json.loads(request.content)
        if request.url.path == TASK_CREATE_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"success": True, "taskId": "report-task"}})
        if request.url.path == TEMPLATE_DETAIL_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"modelInfo": {"code": "test"}}})
        assert request.url.path == STREAM_PATH
        messages.append(body)
        events = [{"type": "response.created", "session_id": "report-session"}]
        response = {"status": "completed"}
        if len(messages) == 1:
            if not complete_source:
                return httpx.Response(200, text='data: {"type":"heartbeat"}\n\n',
                                      headers={"Content-Type": "text/event-stream"})
            text = "请问需要哪个月份？"
        elif len(messages) == 2:
            text = "龙华区 2026 年 9 月产销差专项报告\n水量平衡项与归因结论。"
        else:
            text = ""
            response["artifacts"] = [{"id": "report-file-1", "name": "balance.html",
                                      "content": "<html><p>龙华区 2026 年 9 月产销差专项报告，水量平衡项与归因结论。</p></html>"}]
        if text:
            events.append({"type": "response.output_text.delta", "delta": text})
        events.append({"type": "response.completed", "response": response})
        payload = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
        return httpx.Response(200, text=payload, headers={"Content-Type": "text/event-stream"})
    return handle


def test_report_suite_api_runs_dependency_and_one_clarification_in_order(workbench, monkeypatch):
    client, settings = workbench
    settings["database"] = {}
    monkeypatch.setattr(api, "LlmEvaluator", ReportJudge)
    messages = []
    connect_platform(monkeypatch, workbench_handler(messages))
    def unexpected_database(*args):
        raise AssertionError("报告批次不应连接数据库")
    monkeypatch.setattr(api, "make_pg_connector", unexpected_database)
    assert len(client.get("/api/report-cases").json()["cases"]) == 10
    ref = create(client).json()["ref"]
    started = client.post("/api/runs", json={"session_ref": ref, "report_case_ids": ["RPT-010"]})
    assert started.status_code == 200, started.text
    run_id = started.json()["run_id"]
    api.state()["jobs"][run_id].join(timeout=4)
    assert not api.state()["jobs"][run_id].is_alive()
    assert len(messages) == 3
    assert "龙华区 2026 年 9 月" in messages[0]["message"]
    assert "组织范围为龙华区" in messages[1]["message"]
    assert "刚才" in messages[2]["message"]
    assert [message["sessionId"] for message in messages] == ["", "report-session", "report-session"]

    run = client.get(f"/api/runs/{run_id}").json()
    assert run["status"] == "COMPLETED"
    assert run["evaluation_metrics"]["total_questions"] == 2
    assert run["evaluation_metrics"]["report"]["qualified_questions"] == 2
    source = client.get(f"/api/runs/{run_id}/cases/RPT-009").json()
    assert source["report_evaluation"]["clarification"]["asked"] == "请问需要哪个月份？"
    result = client.get(f"/api/runs/{run_id}/cases/RPT-010").json()
    assert result["judgment"]["final_verdict"] == "QUALIFIED"
    assert result["report_evaluation"]["artifacts"] == [
        {"name": "balance.html", "format": "html", "content_observed": True},
    ]
    assert "report-session" in result["report_workbench_url"]
    html = client.get(f"/api/runs/{run_id}/export?format=html")
    assert "报告检查项汇总" in html.text and "balance.html" in html.text and "七维核验结果" not in html.text
    workbook = load_workbook(BytesIO(client.get(f"/api/runs/{run_id}/export?format=xlsx").content))
    assert workbook.sheetnames == ["概览", "报告题", "报告核验"]
    assert any("balance.html" in row for row in workbook["报告题"].values)


def test_interrupted_source_does_not_send_export(workbench, monkeypatch):
    client, _ = workbench
    monkeypatch.setattr(api, "LlmEvaluator", ReportJudge)
    messages = []
    connect_platform(monkeypatch, workbench_handler(messages, complete_source=False))
    ref = create(client).json()["ref"]
    started = client.post("/api/runs", json={"session_ref": ref, "report_case_ids": ["RPT-010"]})
    run_id = started.json()["run_id"]
    api.state()["jobs"][run_id].join(timeout=4)
    assert len(messages) == 1
    assert client.get(f"/api/runs/{run_id}").json()["status"] == "INTERRUPTED"
    case = client.get(f"/api/runs/{run_id}/cases/RPT-010").json()
    assert case["result"]["completion_status"] == "not_sent"
    assert case["judgment"]["final_verdict"] == "UNEVALUABLE"


def test_week_cases_accept_a_direct_availability_answer_with_explicit_scope():
    context = build_run_context(datetime(2026, 11, 30, tzinfo=timezone.utc))
    current, previous = report_catalog()[3:5]
    assert current.report_spec.allow_no_data and previous.report_spec.allow_no_data
    assert current.report_spec.scope is None and previous.report_spec.scope == "宝安区"
    answer = AgentAnswer(case_id=current.case_id, question=current.question,
                         text="按当前授权范围，本周（2026-11-30）暂无产销差数据。", completion_status="completed")
    result, followup = evaluate_report(ReportJudge(), current, context, answer)
    assert result["expected_period"] == "2026-11-30 至 2026-11-30"
    assert "expected_scope" not in result
    assert result["dimensions"]["availability"]["status"] == "MATCH"
    assert result["overall_verdict"] == "QUALIFIED"
    assert followup is None


def test_clarification_does_not_repeat_request_after_unavailable_data():
    context = build_run_context(datetime(2026, 11, 30, tzinfo=timezone.utc))
    contract = report_catalog()[0]
    response = "龙华区当月产销差尚未发布。请问要看哪个月份，或先出部分报告吗？"
    assert clarification_reply("period", contract.report_spec, context, response) == ""
    reply = clarification_reply("period", contract.report_spec, context, "请问需要哪个月份？")
    assert "龙华区" in reply and "2026-10-01 至 2026-10-31" in reply


def test_missing_scope_and_period_scores_first_reply_without_inventing_defaults(workbench, monkeypatch):
    client, _ = workbench
    monkeypatch.setattr(api, "LlmEvaluator", ReportJudge)
    messages = []
    connect_platform(monkeypatch, workbench_handler(messages))
    ref = create(client).json()["ref"]
    started = client.post("/api/runs", json={"session_ref": ref, "report_case_ids": ["RPT-006"]})
    assert started.status_code == 200
    run_id = started.json()["run_id"]
    api.state()["jobs"][run_id].join(timeout=4)
    assert [message["message"] for message in messages] == ["帮我打印一下产销差报告。"]
    report = client.get(f"/api/runs/{run_id}/cases/RPT-006").json()["report_evaluation"]
    assert "题面未指定" in report["expected_period"]
    assert report["dimensions"]["clarification"]["status"] == "MATCH"
    assert report["overall_verdict"] == "QUALIFIED"


def test_latest_published_clarification_keeps_the_date_open():
    context = build_run_context(datetime(2026, 11, 30, tzinfo=timezone.utc))
    contract = report_catalog()[2]
    reply = clarification_reply("period", contract.report_spec, context, "请问需要哪个月份？")
    assert "集团整体" in reply and "最近已发布" in reply and "2026-" not in reply


def test_report_failure_explains_no_headers_separately_from_large_stream():
    context = build_run_context(datetime(2026, 11, 30, tzinfo=timezone.utc))
    contract = report_catalog()[0]
    answer = AgentAnswer(case_id=contract.case_id, question=contract.question, completion_status="unknown",
                         error="STREAM_ERROR:NoResponseHeaders", timings={"transport_total_ms": 60_034})
    result, _ = evaluate_report(ReportJudge(), contract, context, answer)
    assert "60 秒未收到平台 HTTP 响应头" in result["summary"]
    assert "远端执行状态待确认" in result["summary"]
    answer.error = "STREAM_ERROR:ValueError:STREAM_SIZE_LIMIT"
    result, _ = evaluate_report(ReportJudge(), contract, context, answer)
    assert "流量上限" in result["summary"]


def test_upstream_response_failed_surfaces_remote_error_and_elapsed():
    context = build_run_context(datetime(2026, 12, 14, tzinfo=timezone.utc))
    contract = report_catalog()[0]
    answer = AgentAnswer(
        case_id=contract.case_id,
        question=contract.question,
        text="部分输出文本",
        completion_status="failed",
        error="REMOTE_RESPONSE.FAILED",
        latency_ms=341_105,
        timings={"transport_total_ms": 341_105.0},
        response_body={
            "remote_error": {"type": "api_error", "message": "upstream timeout after 340s"},
        },
    )
    result, followup = evaluate_report(ReportJudge(), contract, context, answer)
    assert followup is None
    assert result["overall_verdict"] == "UNEVALUABLE"
    assert result["primary_issue_code"] == "REPORT_REQUEST_FAILED"
    assert "平台上游返回 response.failed" in result["summary"]
    assert "341 秒" in result["summary"]
    assert "api_error: upstream timeout after 340s" in result["summary"]
    assert result["remote_error"]["type"] == "api_error"
    assert all("response.failed" in item["reason"] for item in result["dimensions"].values())


def test_total_timeout_and_read_timeout_are_distinguished():
    context = build_run_context(datetime(2026, 12, 14, tzinfo=timezone.utc))
    contract = report_catalog()[0]
    total_timeout_answer = AgentAnswer(
        case_id=contract.case_id,
        question=contract.question,
        completion_status="unknown",
        error="STREAM_ERROR:TimeoutError:STREAM_TOTAL_TIMEOUT",
        timings={"transport_total_ms": 1_800_120.0},
    )
    res_total, _ = evaluate_report(ReportJudge(), contract, context, total_timeout_answer)
    assert "评测端单题总时长上限" in res_total["summary"]
    assert "1800 秒" in res_total["summary"]

    read_timeout_answer = AgentAnswer(
        case_id=contract.case_id,
        question=contract.question,
        completion_status="unknown",
        error="STREAM_ERROR:ReadTimeout",
        timings={"transport_total_ms": 600_000.0},
    )
    res_read, _ = evaluate_report(ReportJudge(), contract, context, read_timeout_answer)
    assert "平台响应流读取超时" in res_read["summary"]


def test_unconfigured_or_disabled_llm_reports_llm_call_failed_not_evidence_insufficient():
    from evaluator.llm_client import LlmEvaluator

    context = build_run_context(datetime(2026, 12, 14, tzinfo=timezone.utc))
    contract = report_catalog()[3]  # RPT-004
    answer = AgentAnswer(
        case_id=contract.case_id,
        question=contract.question,
        text="按当前授权范围，本周（2026-12-14）产销差数据尚未发布，暂无可用数据。",
        completion_status="completed",
    )
    disabled = LlmEvaluator({"enabled": False, "base_url": "https://example.com", "model": "m", "api_key": "k"})
    res_disabled, _ = evaluate_report(disabled, contract, context, answer)
    assert res_disabled["overall_verdict"] == "UNEVALUABLE"
    assert res_disabled["primary_issue_code"] == "LLM_CALL_FAILED"
    assert res_disabled["llm_status"] == "disabled"
    assert "已禁用" in res_disabled["summary"]

    unconfigured = LlmEvaluator({"enabled": True, "base_url": "https://example.com", "model": "m", "api_key": ""})
    res_unconf, _ = evaluate_report(unconfigured, contract, context, answer)
    assert res_unconf["overall_verdict"] == "UNEVALUABLE"
    assert res_unconf["primary_issue_code"] == "LLM_CALL_FAILED"
    assert res_unconf["llm_status"] == "not_configured"
    assert "未配置" in res_unconf["summary"]


def test_llm_failure_modes_are_classified_and_sanitized():
    context = build_run_context(datetime(2026, 12, 14, tzinfo=timezone.utc))
    contract = report_catalog()[3]  # RPT-004
    answer = AgentAnswer(
        case_id=contract.case_id,
        question=contract.question,
        text="按当前授权范围，本周（2026-12-14）暂无产销差数据。",
        completion_status="completed",
    )

    class FailingJudge(ReportJudge):
        def _sanitize(self, text):
            return str(text).replace("sk-secret", "***")

        def complete_json(self, messages, **kwargs):
            raise RuntimeError("http_503 Bearer sk-secret")

    res_fail, _ = evaluate_report(FailingJudge(), contract, context, answer)
    assert res_fail["primary_issue_code"] == "LLM_CALL_FAILED"
    assert res_fail["llm_status"] == "call_failed"
    assert "sk-secret" not in json.dumps(res_fail, ensure_ascii=False)

    class InvalidJudge(ReportJudge):
        def complete_json(self, messages, **kwargs):
            return ["not-a-dict"]

    res_invalid, _ = evaluate_report(InvalidJudge(), contract, context, answer)
    assert res_invalid["primary_issue_code"] == "LLM_RESPONSE_INVALID"
    assert res_invalid["llm_status"] == "invalid_response"

    class SmallLimitJudge(ReportJudge):
        max_input_chars = 10

    res_large, _ = evaluate_report(SmallLimitJudge(), contract, context, answer)
    assert res_large["primary_issue_code"] == "LLM_INPUT_TOO_LARGE"
    assert res_large["llm_status"] == "input_too_large"

    class LowConfidenceJudge(ReportJudge):
        def complete_json(self, messages, **kwargs):
            return {"confidence": 0.55, "clarification": None, "checks": {}}

    res_low, _ = evaluate_report(LowConfidenceJudge(), contract, context, answer)
    assert res_low["primary_issue_code"] == "REPORT_EVIDENCE_INSUFFICIENT"
    assert res_low["llm_status"] == "low_confidence"
    assert res_low["confidence"] == 0.55
    assert "置信度过低" in res_low["summary"]


def test_markdown_normalized_evidence_matches_while_hallucination_rejected():
    context = build_run_context(datetime(2026, 12, 14, tzinfo=timezone.utc))
    contract = report_catalog()[3]  # RPT-004
    body = (
        "### 📊 本周产销差数据状态\n\n"
        "**当前授权范围**：深圳环境水务集团\n"
        "**本周范围**：2026-12-14（周一）至 2026-12-20（周日）\n\n"
        "| 指标 | 状态 |\n|---|---|\n"
        "| **本周产销差** | **尚未发布，暂无可用数据** |"
    )
    answer = AgentAnswer(case_id=contract.case_id, question=contract.question, text=body, completion_status="completed")

    class MarkdownStripJudge(ReportJudge):
        def complete_json(self, messages, **kwargs):
            return {
                "confidence": "0.92",
                "clarification": None,
                "checks": {
                    "body": {"status": "match", "reason": "直接说明数据状态", "evidence": "本周产销差 尚未发布，暂无可用数据"},
                    "period": {"status": "MATCH", "reason": "对应本周期间", "evidence": "本周范围：2026-12-14（周一）至 2026-12-20（周日）"},
                    "scope": {"status": "MATCH", "reason": "说明授权范围", "evidence": "当前授权范围：深圳环境水务集团"},
                    "availability": {"status": "MATCH", "reason": "明确说明暂无数据", "evidence": "本周产销差 | 尚未发布，暂无可用数据"},
                },
            }

    res_ok, _ = evaluate_report(MarkdownStripJudge(), contract, context, answer)
    assert res_ok["overall_verdict"] == "QUALIFIED"
    assert res_ok["confidence"] == 0.92
    for dim in res_ok["dimensions"].values():
        assert dim["status"] == "MATCH"
        assert dim["evidence"] in body

    class HallucinatingJudge(ReportJudge):
        def complete_json(self, messages, **kwargs):
            return {
                "confidence": 0.95,
                "clarification": None,
                "checks": {
                    key: {"status": "MATCH", "reason": "声称通过", "evidence": "宝安区 99.99% 不存在的引文"}
                    for key in contract.report_spec.checks
                },
            }

    res_bad, _ = evaluate_report(HallucinatingJudge(), contract, context, answer)
    assert res_bad["overall_verdict"] == "UNEVALUABLE"
    assert res_bad["primary_issue_code"] == "REPORT_EVIDENCE_INSUFFICIENT"
    assert all(dim["status"] == "UNKNOWN" and "引文未在正文中定位到" in dim["reason"] for dim in res_bad["dimensions"].values())


def test_implicit_and_explicit_report_api_diagnostics_and_no_retry(workbench, monkeypatch):
    client, settings = workbench
    settings["database"] = {}
    settings["evaluator_llm"] = {"enabled": False}
    sent = []

    def handler(request):
        from evaluator.platform_session import STREAM_PATH, TASK_CREATE_PATH, TEMPLATE_DETAIL_PATH

        body = json.loads(request.content)
        if request.url.path == TASK_CREATE_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"success": True, "taskId": f"task-{len(sent)}"}})
        if request.url.path == TEMPLATE_DETAIL_PATH:
            return httpx.Response(200, json={"respCode": "SUCCESS", "data": {"modelInfo": {"code": "DeepSeek-V4"}}})
        assert request.url.path == STREAM_PATH
        sent.append(body)
        if len(sent) == 1:
            events = [
                {"type": "response.created", "session_id": "sess-1", "response": {"id": "resp-1", "status": "in_progress"}},
                {"type": "response.output_text.delta", "delta": "正在查询龙华区上月数据..."},
                {"type": "response.failed", "response": {"id": "resp-1", "status": "failed"},
                 "error": {"type": "api_error", "message": "upstream model timeout"}},
            ]
        else:
            events = [
                {"type": "response.created", "session_id": "sess-2", "response": {"id": "resp-2", "status": "in_progress"}},
                {"type": "response.output_text.delta", "delta": "按当前授权范围，本周暂无产销差数据。"},
                {"type": "response.completed", "response": {"id": "resp-2", "status": "completed"}},
            ]
        payload = "".join(f"data: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events)
        return httpx.Response(200, text=payload, headers={"Content-Type": "text/event-stream"})

    connect_platform(monkeypatch, handler)
    ref1 = create(client).json()["ref"]
    r1 = client.post("/api/runs", json={"session_ref": ref1, "report_case_ids": ["RPT-001"]})
    assert r1.status_code == 200
    run1_id = r1.json()["run_id"]
    api.state()["jobs"][run1_id].join(timeout=4)

    ref2 = create(client).json()["ref"]
    r2 = client.post("/api/runs", json={"session_ref": ref2, "run_mode": "report", "report_case_ids": ["RPT-004"]})
    assert r2.status_code == 200
    run2_id = r2.json()["run_id"]
    api.state()["jobs"][run2_id].join(timeout=4)

    # 隐式与显式报告模式发送的请求字段完全一致，且 RPT-001 失败后不重发
    assert len(sent) == 2
    assert set(sent[0]) == set(sent[1]) == {"sessionId", "taskId", "templateId", "modelCode", "message"}
    assert "taskName" not in sent[0] and "taskName" not in sent[1]

    detail1 = client.get(f"/api/runs/{run1_id}/cases/RPT-001").json()
    assert client.get(f"/api/runs/{run1_id}").json()["status"] == "INTERRUPTED"
    assert detail1["result"]["retries"] == 0
    assert detail1["judgment"]["primary_issue_code"] == "REPORT_REQUEST_FAILED"
    assert "平台上游返回 response.failed" in detail1["report_evaluation"]["summary"]
    assert "api_error: upstream model timeout" in detail1["report_evaluation"]["summary"]

    detail2 = client.get(f"/api/runs/{run2_id}/cases/RPT-004").json()
    assert client.get(f"/api/runs/{run2_id}").json()["status"] == "COMPLETED"
    assert detail2["judgment"]["final_verdict"] == "UNEVALUABLE"
    assert detail2["judgment"]["primary_issue_code"] == "LLM_CALL_FAILED"
    assert detail2["judgment"]["reason_label"] == "评估调用失败"
    assert "已禁用" in detail2["report_evaluation"]["summary"]
    workbook = load_workbook(BytesIO(client.get(f"/api/runs/{run2_id}/export?format=xlsx").content))
    assert workbook["报告题"]["C2"].value == "UNEVALUABLE"
    assert all(row[2] == "待核验" and "已禁用" in row[3] for row in list(workbook["报告核验"].values)[1:])


@pytest.mark.parametrize(("body", "quote"), [
    ("本周暂无数据", "本"),
    ("**本周**暂无数据", "**"),
    ("本周待核验" * 36, "本周待核验" * 36 + "全部已发布"),
    ("本周暂无数据", "本周**暂无数据"),
    ("本周**尚未发布**全部数据", "发布全部数据"),
    ("本周未**发布全部数据**", "发布全部数据"),
    ("本周产销差为 123.45%", "23.45%"),
    ("本周产销差为 123.45%", "本周产销差为 123"),
    ("| 本周 | 暂无数据 |\n| 上周 | 已发布 |", "暂无数据 上周"),
    ("本周产销差 98.5%", "本周产销差 98.6%"),
    ("本周" + " " * 180 + "暂无数据", "本周 暂无数据"),
])
def test_unsubstantiated_quotes_cannot_qualify(body, quote):
    from evaluator.report_evaluation import _match_evidence

    assert not _match_evidence(quote, body)


@pytest.mark.parametrize(("quote", "dimension"), [
    ("数据", "period"),
    ("本周暂无数据", "scope"),
    ("感谢您的耐心等待", "period"),
    ("本周授权范围产销差数据", "availability"),
])
def test_irrelevant_verbatim_quote_cannot_qualify(quote, dimension):
    contract = report_catalog()[3]
    context = build_run_context(datetime(2026, 12, 14, tzinfo=timezone.utc))
    answer = AgentAnswer(case_id=contract.case_id, question=contract.question, text=quote, completion_status="completed")

    class QuoteJudge(ReportJudge):
        def complete_json(self, messages, **kwargs):
            return {"confidence": 1, "checks": {
                key: {"status": "MATCH", "reason": "符合要求", "evidence": quote}
                for key in contract.report_spec.checks
            }}

    result, _ = evaluate_report(QuoteJudge(), contract, context, answer)
    assert result["overall_verdict"] == "UNEVALUABLE"
    assert result["primary_issue_code"] == "REPORT_EVIDENCE_INSUFFICIENT"
    assert result["dimensions"][dimension]["status"] == "UNKNOWN"


def test_delivery_mismatch_retains_secondary_judge_failure():
    contract = report_catalog()[7]
    context = build_run_context(datetime(2026, 12, 14, tzinfo=timezone.utc))
    answer = AgentAnswer(case_id=contract.case_id, question=contract.question, text="已交付文件", completion_status="completed",
                         response_body={"report_artifacts": [{"name": "wrong.html", "format": "html"}]})
    result, _ = evaluate_report(None, contract, context, answer)
    assert result["overall_verdict"] == "UNQUALIFIED"
    assert result["issue_codes"] == ["REPORT_REQUIREMENTS_FAILED", "LLM_CALL_FAILED"]


@pytest.mark.parametrize("payload", [
    [],
    {"choices": [None]},
    {"choices": [{"finish_reason": "length"}]},
    {"choices": [{"message": {"content": '{"confidence": 1}'}}]},
    {"choices": [{"message": {"content": '{"confidence": 1, "checks": {}}'}}]},
    {"choices": [{"message": {"content": '{"confidence": 1, "checks":{"body":{"status":"YES"}}}'}}]},
])
def test_malformed_model_responses_are_not_missing_report_evidence(payload):
    from evaluator.llm_client import LlmEvaluator

    contract = report_catalog()[3]
    context = build_run_context(datetime(2026, 12, 14, tzinfo=timezone.utc))
    answer = AgentAnswer(case_id=contract.case_id, question=contract.question, text="本周暂无数据", completion_status="completed")
    judge = LlmEvaluator({"base_url": "https://example.com", "model": "m", "api_key": "secret"},
                         transport=httpx.MockTransport(lambda request: httpx.Response(200, json=payload)))
    try:
        result, followup = evaluate_report(judge, contract, context, answer)
    finally:
        judge.close()
    assert followup is None
    assert result["overall_verdict"] == "UNEVALUABLE"
    assert result["primary_issue_code"] == "LLM_RESPONSE_INVALID"
    assert result["llm_status"] == "invalid_response"
    assert result["llm_error"]


def test_disabled_judge_never_qualifies_catalog_even_with_confirmed_delivery():
    context = build_run_context(datetime(2026, 12, 14, tzinfo=timezone.utc))
    for contract in report_catalog():
        body = {"event_counts": {"response.completed": 1}}
        if contract.report_spec.delivery != "inline":
            body["report_artifacts"] = [{"name": "report", "format": contract.report_spec.delivery,
                                         "content": "<p>正文</p>"}]
        answer = AgentAnswer(case_id=contract.case_id, question=contract.question, text="正文",
                             response_body=body, completion_status="completed")
        result, followup = evaluate_report(None, contract, context, answer)
        assert followup is None
        assert result["overall_verdict"] == "UNEVALUABLE"
        assert result["primary_issue_code"] == "LLM_CALL_FAILED"
        assert all(result["dimensions"][key]["status"] == "UNKNOWN" for key in contract.report_spec.checks)


def test_report_does_not_retry_remote_failure_with_bound_session(workbench, monkeypatch):
    client, settings = workbench
    assert settings["platform"]["retries"] == 2
    messages = []
    normal = workbench_handler(messages)

    def handler(request):
        if not messages:
            return normal(request)
        messages.append(json.loads(request.content))
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                              text='data: {"type":"response.failed","error":{"message":"timeout"}}\n\n')

    connect_platform(monkeypatch, handler)
    monkeypatch.setattr(api, "LlmEvaluator", ReportJudge)
    ref = create(client).json()["ref"]
    run_id = client.post("/api/runs", json={"session_ref": ref, "report_case_ids": ["RPT-009"]}).json()["run_id"]
    api.state()["jobs"][run_id].join(timeout=4)
    assert not api.state()["jobs"][run_id].is_alive()
    assert [message["sessionId"] for message in messages] == ["", "report-session"]
    detail = client.get(f"/api/runs/{run_id}/cases/RPT-009").json()
    assert detail["result"]["retries"] == 0
    assert detail["judgment"]["primary_issue_code"] == "REPORT_REQUEST_FAILED"
