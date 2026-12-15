"""Two bounded, read-only Leader calls on immutable incident evidence."""
import json
import os
from typing import Literal

from pydantic import BaseModel
from .copilot import _client


class Judgement(BaseModel):
    action: Literal["CHECK_CANDIDATES", "PROPOSE", "HOLD"]
    summary: str
    references: list[str]
    robot_id: str | None


def grounded_result(packet, result):
    evidence = packet["evidence"]
    required = [key for key, item in evidence.items() if item.get("role") in ("ROBOT", "FLEET")]
    if "initial_candidates" in evidence:
        required.append("initial_candidates")
    if packet["stage"] == "FINAL":
        required.append("fleet_recheck")
        if "competing_assignment" in evidence:
            required.append("competing_assignment")
    result["source_references"] = result["references"]
    result["references"] = list(dict.fromkeys([*required, *result["references"]]))
    if result["action"] == "PROPOSE":
        initial = evidence["initial_candidates"]["ranking"][0]
        check = evidence["fleet_recheck"]
        best = check["candidates"][0]
        chosen = best["robot_id"]
        if chosen != result["robot_id"] or (initial == chosen and check["first_task"]):
            raise ValueError("候选与复核快照冲突")
        changed = initial != chosen
        result["change"] = "SWITCH" if changed else "KEEP"
        reason = f"{initial} 已接单 {check['first_task']}。" if check["first_task"] else ""
        verdict = f"从 {initial} 改荐 {chosen}" if changed else f"保留首选 {chosen}"
        result["model_summary"] = result["summary"]
        result["summary"] = (f"{verdict}。{reason}{chosen} 在合格候选中排名第一，"
                             f"评分 {best['score']}，距取货点 {best['distance_m']} 米，电量 {best['battery']}%。")
    return result


def analyse(packet: dict) -> dict:
    initial = packet["stage"] == "INITIAL"
    refs = list(packet["evidence"])
    candidate = packet["candidate"]
    action = "CHECK_CANDIDATES" if initial and candidate else "PROPOSE" if candidate else "HOLD"
    if not os.environ.get("OPENAI_API_KEY"):
        summary = ("原单未取货，替代任务可从原取货点接替。请 Fleet 核验初选车当前任务与路线。"
                   if initial and candidate else packet["finding"])
        return grounded_result(packet, dict(action=action, summary=summary, references=refs, robot_id=candidate, mode="规则演练"))
    client = _client()
    if client is None:
        raise ValueError("模型客户端不可用")
    schema = Judgement.model_json_schema()
    schema["additionalProperties"] = False
    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    options = {"extra_body": {"enable_thinking": False}} if model.startswith("qwen3.6-flash") else {}
    response = client.chat.completions.create(
        model=model, temperature=0, **options,
        response_format={"type": "json_schema", "json_schema": {
            "name": "squad_judgement", "strict": True, "schema": schema}},
        messages=[{"role": "system", "content": "你是仓储 Incident Leader。综合带编号的证据，用中文概括判断与待核实问题。INITIAL 有初选时派 CHECK_CANDIDATES；FINAL 有合格候选则 PROPOSE。仅在缺少初选、任务链断裂或存在交接风险时 HOLD。等待人工确认、未复核空闲状态正是派发 CHECK_CANDIDATES 的理由。references 只能逐字复制 evidence 的顶层键，禁止填写子字段路径、事件编号、任务编号或说明文字。CHECK_CANDIDATES 和 PROPOSE 的 robot_id 都必须等于输入 candidate，HOLD 时 robot_id=null。摘要限 90 字，省略证据编号。引用 initial_candidates，FINAL 还需引用 fleet_recheck 和存在的 competing_assignment。INITIAL 摘要写明取货状态、初选车和要求 Fleet 核验的事项。FINAL 摘要对比初选和复核，只有初选和最终相同才可说保留，否则明确说明从哪台改荐到哪台。"},
                  {"role": "user", "content": json.dumps({**packet, "allowed_references": refs}, ensure_ascii=False)}])
    result = Judgement.model_validate_json(response.choices[0].message.content).model_dump()
    if (not result["references"] or not set(result["references"]) <= set(refs)
            or not result["summary"].strip() or len(result["summary"]) > 1000
            or result["action"] not in (action, "HOLD")
            or result["robot_id"] != (None if result["action"] == "HOLD" else candidate)):
        raise ValueError("模型结果与本轮证据不一致")
    return grounded_result(packet, dict(**result, mode="模型分析", model=response.model if hasattr(response, "model") else model))
