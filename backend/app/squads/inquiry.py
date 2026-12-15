"""Read-only specialist observations and validation for the R07 review."""
import re

from ..sim.squad_scenario import pending_orders


def ranking(snapshot):
    return [{k: c[k] for k in ("robot_id", "score", "distance_m", "battery", "health")}
            for c in snapshot["candidates"]]


def observe(tool, branch, snapshot, engine, body):
    first = body["initial"]
    robots = engine.state["robots"]
    rows = ranking(snapshot)
    data = dict(tick=snapshot["tick"], role=tool.split(".")[0])
    if branch == "unknown" and tool in ("ROBOT.telemetry", "FLEET.ranking"):
        return dict(**data, unknown=True, summary="实时状态通道离线，无法确认车辆空闲资格。")
    if tool == "FLEET.ranking":
        busy = robots[first]["current_task_id"] if first else None
        label = f"{first} 已接单 {busy}。" if busy else ""
        return dict(**data, candidates=rows, first_task=busy,
                    shortest_distance_m=min((r["distance_m"] for r in rows), default=None), summary=label + (snapshot["reason"] or
                    "合格顺序 " + " › ".join(f"{c['robot_id']}（{c['score']}）" for c in rows[:3])))
    if tool == "FLEET.conflicts":
        orders = pending_orders(branch)
        for order in orders:
            order["eligible"] = [c["robot_id"] for c in rows if c["robot_id"] in order["certified"]]
            order["impact"] = ("当前可以自由调派。若将唯一适配车派给本单，该急单将无车可用。"
                               if len(order["eligible"]) == 1 else "无唯一资源依赖")
        return dict(**data, orders=orders, summary="；".join(
            f"{o['id']} 急单尚未分配。当前可承担该急单的空闲车辆为 {', '.join(o['eligible']) or '无'}"
            for o in orders) or "暂无上游急单冲突。")
    if tool == "FLEET.transfer":
        task = snapshot["task"]
        return dict(**data, summary=f"{task['parent_task_id']} → {task['id']}，{task['status']}",
                    dispatch_hold=task.get("dispatch_hold"))
    if tool == "ROBOT.load":
        load = robots["R07"]["load"]["current"]
        return dict(**data, summary=f"R07 当前载荷 {load}，设备状态 {robots['R07']['status']}")
    if tool == "ROBOT.telemetry":
        states = {rid: [robots[rid]["status"], robots[rid]["fsm"], robots[rid]["current_task_id"]]
                  for rid in body["evidence"]["initial_candidates"]["ranking"]}
        return dict(**data, states=states, summary="设备回报 " + "，".join(
            f"{rid} {v[2] or v[1]}" for rid, v in list(states.items())[:2]))
    raise ValueError("未授权工具")


def packet(body):
    evidence = {key: {k: v for k, v in item.items() if k != "source_id"}
                for key, item in body["evidence"].items()}
    return dict(round=body["round"], task=body["task_id"], evidence=evidence,
                previous=body["history"])


def validate(body, result, snapshot):
    ev = packet(body)["evidence"]
    refs = set(result["references"])
    checks = result["checks"]
    action = result["action"]
    rid = result["robot_id"]
    if not result["summary"].strip() or not refs or not refs <= ev.keys():
        return "摘要或证据引用无效"
    if bool(rid) != (action == "PROPOSE") or bool(checks) != (action == "CHECK"):
        return "动作与目标不一致"
    if action == "CHECK":
        if body["round"] >= 4 or len(checks) > 3 or len(set(checks)) != len(checks) or set(checks) & ev.keys():
            return "补查重复或超过轮次上限"
    if action == "PROPOSE":
        rows = ranking(snapshot)
        if snapshot["reason"] or not snapshot["task"].get("dispatch_hold") or not any(c["robot_id"] == rid for c in rows):
            return "接替车辆或任务状态已变化"
        if "FLEET.ranking" not in refs or ev["FLEET.ranking"].get("candidates") != rows:
            return "缺少一致的实时资格证据"
        if ev["initial_candidates"]["urgent_count"] and "FLEET.conflicts" not in refs:
            return "缺少急单资源核验依据"
        if re.search("更近|更远|最近|最短|更短|距离优势|距离较", result["summary"]):
            return "请只说明综合排序和任务取舍，距离数据由候选卡展示"
        first = rows[0]["robot_id"]
        summary = result["summary"]
        if re.search(rf"{re.escape(first)}[^。，；]{{0,20}}(?:已接单|已占用|被[^。，；]*占用|不可用|不合格|忙碌)", summary):
            return f"{first} 当前空闲合格，不能称其已占用或不可用"
        if ev["initial_candidates"]["urgent_count"] and re.search("独占|锁定|已预留|已占用", summary):
            return "待分配急单尚未占用任何车辆。请说明哪台车有唯一授权和若调走它的业务后果"
        if rid != first and ("不可用" in summary or "不合格" in summary or "已被占" in summary):
            return f"{first} 和 {rid} 均可执行本单，请用机会成本说明主动取舍"
        if rid != first and first not in summary:
            return f"请说明放弃合格首选 {first} 的具体原因"
        if rid not in summary:
            return "摘要未指明所选车辆"
    return None
