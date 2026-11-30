import json
from datetime import datetime, timezone
from io import BytesIO

import httpx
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
            "checks": {key: {"status": "MATCH", "reason": "符合检查要求", "evidence": text[:20]}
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
            text = "产销差专项报告\n水量平衡项与归因结论。"
        else:
            text = ""
            response["artifacts"] = [{"id": "report-file-1", "name": "balance.html",
                                      "content": "<html><p>产销差专项报告，水量平衡项与归因结论。</p></html>"}]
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
