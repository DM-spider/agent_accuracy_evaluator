"""Isolated localhost fixture for ui_login.cjs. Run with python -m tests.ui_login_fixture."""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from uuid import uuid4

import httpx
import pytest
import uvicorn

from evaluator.platform_session import TEMPLATE_ORG_LIST_PATH
from tests import test_ux_login_opt as t


def handle(req):
    path = req.url.path
    if path == t.TASK_CREATE_PATH:
        time.sleep(.18)
        data = {"success": True, "taskId": uuid4().hex}
    elif path == t.TEMPLATE_DETAIL_PATH:
        data = {"modelInfo": {"code": "MODEL"}}
    elif path == TEMPLATE_ORG_LIST_PATH:
        data = [{"id": "tpl1", "name": "模拟模板"}]
    elif path == t.LLM_LIST_PATH:
        data = [{"code": "MODEL", "isDefault": True}]
    elif path == t.STREAM_PATH:
        time.sleep(1.6)
        return t._sse_ok(uuid4().hex, "模拟结果")
    else:
        raise AssertionError(path)
    return httpx.Response(200, json={"respCode": "SUCCESS", "data": data})


class MockSql(t.StubSqlExecutor):
    def query(self, sql_template, params=None):
        result = super().query(sql_template, params)
        result.executed_sql = "SELECT '202607' AS period"
        return result


if __name__ == "__main__":
    with TemporaryDirectory() as root, pytest.MonkeyPatch.context() as mp:
        t._client(Path(root), mp)
        for slot, account in [("primary", "13800000001"), ("secondary", "13900000002")]:
            t._attach_login(slot, label="Demo-" + slot, mobile=account)
        t._connect(mp, handle)
        original = t.PlatformConnection.list_templates
        mp.setattr(t.PlatformConnection, "list_templates", lambda self: original(self, transport=httpx.MockTransport(handle)))
        mp.setattr(t.api, "SqlExecutor", lambda **kwargs: MockSql(rows=[{"模拟序号": i} for i in range(13)]))

        @t.app.get("/fixture")
        def fixture():
            return {"mock": True}

        uvicorn.run(t.app, host="127.0.0.1", port=18764, lifespan="off", access_log=False)
