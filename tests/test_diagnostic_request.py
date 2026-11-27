import json

import pytest

from evaluator.diagnostic_request import parse_diagnostic_request
from evaluator.platform_session import STREAM_URL


def command(cookie="test-cookie", url=STREAM_URL, site="https://assistant.sz-water.com.cn", site_headers=True):
    body = json.dumps(dict(sessionId="chat-2", taskId="task-2", templateId="tpl-2", taskName="leakage-skill", modelCode="deepseek-v4-flash", message="原问题"), ensure_ascii=False)
    headers = f"-H 'content-type: application/json' \\\n-H 'x-org-id: org-2' \\\n"
    if site_headers:
        headers += f"-H 'Origin: {site}' \\\n-H 'Referer: {site}/szleakage-workspace/' \\\n"
    return f"curl '{url}' \\\n{headers}-b 'SESSION_ID={cookie}' \\\n--data-raw '{body}'"


def test_extract_browser_curl_without_executing_message():
    fields = parse_diagnostic_request(command())
    assert fields == dict(session_id="chat-2", task_id="task-2", template_id="tpl-2", task_name="leakage-skill", org_id="org-2", credential="test-cookie",
                          url=STREAM_URL, origin="https://assistant.sz-water.com.cn", referer="https://assistant.sz-water.com.cn/szleakage-workspace/",
                          payload=dict(sessionId="chat-2", taskId="task-2", templateId="tpl-2", taskName="leakage-skill", modelCode="deepseek-v4-flash"))
    assert "原问题" not in str(fields)


def test_address_and_same_origin_come_from_diagnostic_request():
    fields = parse_diagnostic_request(command(site_headers=False))
    assert fields["url"] == STREAM_URL
    assert fields["origin"] == "https://assistant.sz-water.com.cn"
    assert fields["referer"] == "https://assistant.sz-water.com.cn/"


@pytest.mark.parametrize("suffix", [" ; echo secret", " -H 'x-session-id: conflicting'", " --data-raw '{}'", " --insecure"])
def test_invalid_curl_fails_without_exposing_cookie(suffix):
    with pytest.raises(ValueError) as caught:
        parse_diagnostic_request(command(cookie="private-credential") + suffix)
    assert "private-credential" not in str(caught.value)


def test_wrong_endpoint_and_malformed_json_are_rejected():
    with pytest.raises(ValueError):
        parse_diagnostic_request(command(url="https://example.com"))
    with pytest.raises(ValueError):
        parse_diagnostic_request(command(url="https://aiemployee.sz-water.com.cn/cc-control/api/user/mid-platform/session/message/stream"))
    with pytest.raises(ValueError):
        parse_diagnostic_request(command().replace('"sessionId"', 'broken'))
