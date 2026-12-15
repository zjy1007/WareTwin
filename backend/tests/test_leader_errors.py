import sys

import pytest

from app.ai import copilot, leader_plan


def test_missing_sdk_is_distinct_from_missing_key(monkeypatch):
    with pytest.raises(copilot.ModelSetupError, match="OPENAI_API_KEY"):
        leader_plan.plan({})
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setitem(sys.modules, "openai", None)
    with pytest.raises(copilot.ModelSetupError, match="缺少 openai SDK"):
        leader_plan.plan({})
    assert copilot._client() is None


@pytest.mark.parametrize("status,code,label", [
    (401, None, "鉴权"), (403, None, "权限"), (404, None, "未找到"),
    (429, "insufficient_quota", "额度"), (429, None, "限流"), (503, None, "服务暂时异常"),
    (504, None, "超时"), (400, None, "结构化输出"), (None, None, "未分类"),
])
def test_provider_error_does_not_expose_response(status, code, label):
    exc = RuntimeError("private-provider-body")
    exc.status_code = status
    exc.code = code
    message = leader_plan.failure_message(exc)
    assert label in message and "private-provider-body" not in message
