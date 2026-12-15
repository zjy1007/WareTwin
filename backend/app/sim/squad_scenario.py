"""M1 development fixture. Only fresh runs are prepared; normal dispatch is unchanged."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from .astar import astar, is_walkable, to_cell
from .engine import SimEngine, TH
from .rules import task_error

ROBOT_ID = "R07"
SOURCE = "PACK-01"
DESTINATION = "OUTBOUND-1"


def check_unloaded_assignment(engine: SimEngine, task: dict[str, Any]) -> None:
    r = engine.state["robots"].get(ROBOT_ID)
    if not r or r["fsm"] == "OFFLINE" or r["load"]["current"] != 0:
        raise ValueError("R07 must be online and unloaded")
    if r["lift_id"] or r["lift_stage"] or engine.rt[ROBOT_ID].lift_id:
        raise ValueError("R07 must not be using a lift")
    if task["status"] != "ASSIGNED" or task["assigned_robot"] != ROBOT_ID or r["current_task_id"] != task["id"]:
        raise ValueError("R07 must hold the original assigned task")
    if task["started_tick"] is not None:
        raise ValueError("R07 must not have picked up the load")
    err = task_error(engine.loc, task["type"], task["source"], task["destination"])
    if err:
        raise ValueError(err)
    source, destination = engine.loc[task["source"]], engine.loc[task["destination"]]
    floor = r["floor"]
    if source.get("floor", 1) != floor or destination.get("floor", 1) != floor:
        raise ValueError("scenario task must stay on R07's floor")
    grid = engine.grids[floor]
    position = to_cell(r["position"][0], r["position"][2])
    src, dst = to_cell(*source["access_point"]), to_cell(*destination["access_point"])
    if not is_walkable(grid, *position) or astar(grid, position, src) is None or astar(grid, src, dst) is None:
        raise ValueError("scenario positions must be walkable and connected")


def prepare(layout: dict[str, Any], run_id: str) -> tuple[SimEngine, dict[str, Any]]:
    engine = SimEngine(layout, seed=42)
    r = engine.state["robots"].get(ROBOT_ID)
    if not r or r["fsm"] != "IDLE" or r["current_task_id"] or r["battery"] <= TH["BATTERY_WARNING"]:
        raise ValueError("R07 is unavailable for scenario preparation")
    # Explicit fixture assignment; no changes to Fleet Manager scoring or transfer.
    task = engine.create_task("TRANSPORT", "HIGH", SOURCE, DESTINATION)
    task.update(status="ASSIGNED", assigned_robot=ROBOT_ID, assigned_tick=0)
    r["current_task_id"] = task["id"]
    engine._set_fsm(r, "TASK_ASSIGNED")
    check_unloaded_assignment(engine, task)
    engine.emit("TASK_ASSIGNED", "SIMULATION", "INFO", "R07 validation fixture assignment", robot_id=ROBOT_ID, task_id=task["id"])
    engine.emit("SCENARIO_INJECTED", "SIMULATION", "INFO", "R07 validation scenario prepared: unloaded, assigned and ready for failure", robot_id=ROBOT_ID, task_id=task["id"], payload={"run_id": run_id, "seed": 42, "scenario": "R07_SQUAD"})
    engine.state["sim"].update(mode="PAUSED", speed=1)
    evidence = {"run_id": run_id, "seed": 42, "robot_id": ROBOT_ID, "phase": "PREPARED",
                "original_task_id": task["id"], "replacement_task_id": None, "fault_tick": None,
                "prepared_tick": 0, "before_failure": None, "failure_event_id": None}
    return engine, evidence


def fail(engine: SimEngine, evidence: dict[str, Any]) -> tuple[SimEngine, dict[str, Any]]:
    """Apply on a clone so failed validation/persistence cannot partially mutate live state."""
    task = engine.state["tasks"].get(evidence["original_task_id"])
    if not task:
        raise ValueError("original task is missing")
    check_unloaded_assignment(engine, task)
    candidate = engine.clone()
    candidate.new_events = deepcopy(engine.new_events)
    record = deepcopy(evidence)
    record["before_failure"] = {"run_id": evidence["run_id"], "tick": engine.state["sim"]["tick"],
                                "robot": deepcopy(engine.state["robots"][ROBOT_ID]), "task": deepcopy(task)}
    candidate.inject({"kind": "ROBOT_FAILURE", "robot_id": ROBOT_ID})
    candidate.step()
    replacements = [t for t in candidate.state["tasks"].values() if t["parent_task_id"] == task["id"]]
    if len(replacements) != 1 or candidate.state["tasks"][task["id"]]["status"] != "TRANSFERRED":
        raise ValueError("failure must transfer to exactly one replacement task")
    event = next(e for e in reversed(candidate.new_events) if e["type"] == "ROBOT_OFFLINE" and e.get("robot_id") == ROBOT_ID)
    record.update(phase="FAULT_INJECTED", replacement_task_id=replacements[0]["id"],
                  fault_tick=event["tick"], failure_event_id=event["id"])
    candidate.state["sim"].update(mode="PAUSED", speed=1)
    return candidate, record


def pending_orders(branch):
    """Read-only upstream work orders. These do not allocate a simulated vehicle."""
    if branch == "conflict":
        return [dict(id="EXP-17", priority="CRITICAL", status="待接单，尚未分配，未占用车辆", assigned_robot=None,
                     qualification="加急专线授权", certified=["R09"])]
    return []
