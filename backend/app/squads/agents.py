"""Two independent rule handlers. No LLM, engine mutations or comments as input."""
from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from .store import SquadStore


def base_result(incident: dict, state: dict, role: str) -> dict:
    return {"run_id": incident["run_id"], "tick": state["sim"]["tick"], "role": role,
            "fault_tick": incident["fault_tick"], "cycle": incident["cycle"],
            "references": [{"robot_id": incident["robot_id"]}, {"event_id": incident["source_event_id"]}]}


def investigate_robot(incident: dict, state: dict[str, Any]) -> dict:
    robot = state["robots"].get(incident["robot_id"])
    if not robot:
        raise ValueError("incident robot missing from current run")
    result = base_result(incident, state, "ROBOT")
    safe = robot["fsm"] == "OFFLINE" and robot["load"]["current"] == 0 and not robot["lift_id"] and not robot["lift_stage"]
    result.update(robot=deepcopy(robot), fault_present=robot["fsm"] == "OFFLINE", safe_to_clear=safe,
                  summary="设备故障仍在，空载且未进入货梯" if safe else "设备不满足空载故障恢复前置条件")
    return result


def investigate_fleet(incident: dict, state: dict[str, Any]) -> dict:
    captured = json.loads(incident["evidence"])
    original_at_fault = captured.get("original_task_after")
    replacement_at_fault = captured.get("replacement_task")
    result = base_result(incident, state, "FLEET")
    if not original_at_fault:
        result.update(scope="DEVICE_ONLY", original_task=None, replacement_task=None,
                      summary="故障时无原任务，仅跟踪设备恢复；不创建替代任务")
        return result
    if not replacement_at_fault or replacement_at_fault["parent_task_id"] != original_at_fault["id"]:
        raise ValueError("missing or invalid original/replacement task chain")
    original = state["tasks"].get(original_at_fault["id"], original_at_fault)
    replacement = state["tasks"].get(replacement_at_fault["id"], replacement_at_fault)
    if original["status"] != "TRANSFERRED":
        raise ValueError("original task is not TRANSFERRED")
    result["references"].extend([{"task_id": original["id"]}, {"task_id": replacement["id"]}])
    result.update(scope="DEVICE_AND_TASK", original_task=deepcopy(original), replacement_task=deepcopy(replacement),
                  task_query_tick=state["sim"]["tick"],
                  replacement_observation="LIVE" if replacement["id"] in state["tasks"] else "AT_FAULT",
                  summary=("原任务已转交；替代任务等待人工确认指派，设备恢复与任务完成分别跟踪"
                           if replacement.get("dispatch_hold") else
                           "原任务已转交；替代任务由 Fleet Manager 调度，设备恢复与任务完成分别跟踪"))
    return result


class InvestigationWorker:
    def __init__(self, store: SquadStore) -> None:
        self.store = store
        self.handlers = {"ROBOT": investigate_robot, "FLEET": investigate_fleet}

    def poll(self, run_id: str, state: dict, *, now: float | None = None) -> int:
        if run_id != self.store.active_run:
            return 0
        completed = 0
        # Bounded synchronous work per wall-clock poll. The handlers copy their
        # evidence; no await allows engine stepping or reset during this poll.
        for _ in range(2):
            task = self.store.claim(now=now)
            if task is None:
                break
            try:
                result = self.handlers[task["role"]](task["incident"], state)
            except Exception as error:
                self.store.fail(task["lease_token"], f"{type(error).__name__}: {error}", now=now)
                continue
            # Persistence errors propagate: never turn a failed commit into a
            # completed task. A later poll expires/reclaims the durable lease.
            if self.store.complete(task["lease_token"], result, now=now):
                completed += 1
        return completed
