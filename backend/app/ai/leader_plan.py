"""One structured, externally auditable decision per round."""
import json
import os
from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from .copilot import ModelSetupError, require_client as _client


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["CHECK", "PROPOSE", "HOLD"]
    checks: list[Literal["FLEET.ranking", "FLEET.conflicts", "FLEET.transfer",
                         "ROBOT.telemetry", "ROBOT.load"]]
    robot_id: str
    summary: str
    references: list[str]


SYSTEM = """你是仓储 Incident Leader。故障设备及转交原单始终属于 R07，候选车仅负责接替。距离已计入评分，摘要只陈述综合排序、实时资格及任务取舍，不做距离比较。根据编号证据自主选择补查、推荐或暂缓。给出面向调度员的中文判断摘要（90字以内），说明事实、影响和行动，禁止编造。references 逐字复制本轮 evidence 顶层键。
CHECK 自选1至3项未查过的只读能力，可组合。FLEET.ranking 查全队实时资格、占用和排序，FLEET.conflicts 查上游急单与授权车辆冲突，FLEET.transfer 查任务链，ROBOT.telemetry 独立核验车辆在线空闲状态，ROBOT.load 核验故障车载荷。说明为什么需要查。CHECK 和 HOLD 时 robot_id 填空字符串。
待分配工单仅代表潜在需求，专线授权不代表占用。对于唯一授权车，用“仍空闲，只有该车能承担急单”描述事实，禁止说独占或锁定。实时合格的车辆仍然空闲，须区分主动预留与已接单。若上轮有 validation_error，请纠正该错误。若放弃仍合格的高分车，明确两车均可执行本单，并用“若派出…会导致…，因此选择…”解释机会成本。摘要用自然中文，避免工具代码。初选仅是历史快照。推荐前必须取得实时资格；有上游急单必须了解资源冲突。实时排序缺失时可由设备侧交叉核实，不可重复查询。双通道离线必须 HOLD，历史初选不证明在线。最多四轮，最后一轮不能 CHECK。证据齐备就 PROPOSE，只能选实时合格车辆，robot_id 填车号。默认择优，若有其他合格车，应为更紧急任务保留唯一授权资源。综合评分与业务代价，自主决定，明确所选车辆及对比理由。引用实时排序以及影响选择的冲突或设备证据。非 CHECK 时 checks 为空。"""


def plan(packet):
    client = _client()
    model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
    options = {"extra_body": {"enable_thinking": False}} if model.startswith("qwen3.6-flash") else {}
    schema = Plan.model_json_schema()
    schema["properties"]["references"]["items"]["enum"] = list(packet["evidence"])
    tools = schema["properties"]["checks"]["items"]
    remaining = [tool for tool in tools["enum"] if tool not in packet["evidence"]]
    if remaining and packet["round"] < 4:
        tools["enum"] = remaining
    else:
        schema["properties"]["action"]["enum"] = ["PROPOSE", "HOLD"]
    response = client.with_options(max_retries=0, timeout=30).chat.completions.create(
        model=model, temperature=0, **options,
        response_format={"type": "json_schema", "json_schema": {
            "name": "leader_plan", "strict": True, "schema": schema}},
        messages=[{"role": "system", "content": SYSTEM},
                  {"role": "user", "content": json.dumps(packet, ensure_ascii=False)}])
    result = Plan.model_validate_json(response.choices[0].message.content)
    return dict(**result.model_dump(), model=response.model or model, mode="模型分析")

def failure_message(exc):
    """Only expose controlled explanations, never provider bodies or credentials."""
    if isinstance(exc, ModelSetupError):
        return str(exc)
    status = getattr(exc, "status_code", None)
    code = str(getattr(exc, "code", "")).lower()
    if status == 401 or code == "invalid_api_key":
        return "模型鉴权失败，请检查 API Key 是否有效，以及密钥与服务地址是否属于同一区域。"
    if status == 402 or any(tag in code for tag in ("insufficient_quota", "arrearage", "insufficient_balance", "allocationquota", "freequota")):
        return "模型服务额度或余额不足，请检查百炼账户的额度和计费状态。"
    if status == 403:
        return "模型访问被拒绝，请检查工作空间权限和模型开通状态。"
    if status == 404 or code == "model_not_found":
        return "未找到模型或接口，请检查 OPENAI_MODEL 和 OPENAI_BASE_URL。"
    if status == 429:
        return "模型服务已限流，请稍后重新补查。"
    if isinstance(exc, TimeoutError) or type(exc).__name__ == "APITimeoutError" or status in (408, 504):
        return "模型请求超时，请检查网络后重新补查。"
    if isinstance(exc, ConnectionError) or type(exc).__name__ == "APIConnectionError":
        return "无法连接模型服务，请检查网络、代理和 OPENAI_BASE_URL。"
    if status in (400, 422):
        return "模型服务拒绝请求，请检查模型是否支持当前结构化输出参数。"
    if isinstance(status, int) and status >= 500:
        return "模型服务暂时异常，请稍后重新补查。"
    if isinstance(exc, (ValidationError, IndexError, json.JSONDecodeError)):
        return "模型回复为空或格式不符合决策要求，请重新补查。"
    return "模型分析遇到未分类异常，请重新补查。若仍失败，请检查后端日志。"
