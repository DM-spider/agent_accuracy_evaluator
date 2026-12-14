import socket
import threading
import time
from datetime import datetime, timezone

from evaluator.models import CaseContract, RunContext
from evaluator.stream_client import StreamAgentClient


def _context() -> RunContext:
    return RunContext(
        run_id="r1",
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
    return CaseContract(case_id="C1", question="q", result_type="stat", numeric_evaluable=True)


def test_no_response_headers_fails_fast():
    """平台连响应头都不回时，应按 headers_timeout 熔断，而不是等满读超时。"""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    accepted = threading.Event()

    def serve():
        try:
            conn, _ = server.accept()
            accepted.set()
            conn.recv(65536)
            time.sleep(3)
            conn.close()
        except OSError:
            pass

    threading.Thread(target=serve, daemon=True).start()
    try:
        client = StreamAgentClient(
            session_id="s",
            task_id="t",
            template_id="x",
            org_id="o",
            login_session="cookie",
            url=f"http://127.0.0.1:{port}/stream",
            headers_timeout=0.3,
            read_timeout=30,
            total_timeout=30,
        )
        started = time.time()
        answer = client.ask(_case(), _context())
        elapsed = time.time() - started
    finally:
        server.close()

    assert accepted.is_set()
    assert elapsed < 2
    assert answer.error == "STREAM_ERROR:NoResponseHeaders"
    assert answer.completion_status == "unknown"
    assert answer.timings.get("headers_timeout_hit") is True


def test_body_can_arrive_after_the_header_timeout():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    body = (b'data: {"type":"response.output_text.delta","delta":"OK"}\n\n'
            b'data: {"type":"response.completed","response":{"status":"completed"}}\n\n')

    def serve():
        conn, _ = server.accept()
        with conn:
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: "
                         + str(len(body)).encode() + b"\r\n\r\n")
            time.sleep(0.3)
            conn.sendall(body)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        client = StreamAgentClient(session_id="s", task_id="t", template_id="x", org_id="o", login_session="cookie",
                                   url=f"http://127.0.0.1:{port}/stream", headers_timeout=0.2, read_timeout=2)
        answer = client.ask(_case(), _context())
        assert answer.completion_status == "completed" and answer.text == "OK"
    finally:
        server.close()
        thread.join(timeout=2)


def test_total_timeout_preserves_stream_total_timeout_code():
    import httpx

    class SlowStream(httpx.SyncByteStream):
        def __iter__(self):
            yield b'data: {"type":"heartbeat"}\n\n'
            time.sleep(0.08)
            yield b'data: {"type":"heartbeat"}\n\n'

    def handle(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=SlowStream())

    client = StreamAgentClient(
        session_id="s",
        task_id="t",
        template_id="tpl",
        org_id="o",
        login_session="secret",
        total_timeout=0.04,
        read_timeout=5,
        headers_timeout=5,
        transport=httpx.MockTransport(handle),
    )
    answer = client.ask(_case(), _context())
    assert answer.error == "STREAM_ERROR:TimeoutError:STREAM_TOTAL_TIMEOUT"
    assert answer.completion_status == "unknown"


def test_from_options_defaults_match_report_budget_and_incomplete_details():
    import httpx

    client = StreamAgentClient.from_options(
        {},
        session_id="s",
        task_id="t",
        template_id="tpl",
        org_id="o",
        login_session="secret",
    )
    assert client.read_timeout == 1800
    assert client.total_timeout == 1800
    assert client.max_stream_bytes == 64_000_000

    payload = (
        'data: {"type":"response.incomplete","response":{"id":"r1","status":"incomplete",'
        '"incomplete_details":{"reason":"max_output_tokens"}}}\n\n'
    )
    client2 = StreamAgentClient(
        session_id="s",
        task_id="t",
        template_id="tpl",
        org_id="o",
        login_session="secret",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, text=payload)
        ),
    )
    answer = client2.ask(_case(), _context())
    assert answer.error == "REMOTE_RESPONSE.INCOMPLETE"
    assert answer.completion_status == "failed"
    assert answer.response_body["remote_error"]["message"] == "max_output_tokens"


def test_flat_remote_error_preserves_public_details_without_credentials():
    import httpx

    from evaluator.report_evaluation import request_failure_reason

    payload = 'data: {"type":"error","code":"timeout","message":"Bearer secret token=abc","debug":"private"}\n\n'
    client = StreamAgentClient(
        session_id="s", task_id="t", template_id="tpl", org_id="o", login_session="secret",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, headers={"content-type": "text/event-stream"}, text=payload)
        ),
    )
    answer = client.ask(_case(), _context())
    assert answer.error == "REMOTE_ERROR"
    assert answer.completion_status == "unknown"
    assert answer.response_body["remote_error"] == {"code": "timeout", "message": "Bearer [REDACTED] token=[REDACTED]"}
    assert "平台上游返回 error" in request_failure_reason(answer)
