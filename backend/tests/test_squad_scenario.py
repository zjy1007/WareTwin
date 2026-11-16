"""M1: deterministic fixture, native transfer, safe reset and durable evidence."""
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from app.db import TwinDB
from app.main import TwinServer, app
from app.schema import TwinState
from app.sim import squad_scenario
from app.sim.navgrid import load_layout


def test_deterministic_preparation_and_native_transfer():
    a, prepared = squad_scenario.prepare(load_layout(), "run-a")
    b, _ = squad_scenario.prepare(load_layout(), "run-a")
    assert a.state == b.state
    task = a.state["tasks"][prepared["original_task_id"]]
    r = a.state["robots"]["R07"]
    assert r["load"]["current"] == 0 and r["current_task_id"] == task["id"]
    assert task["started_tick"] is None and task["status"] == "ASSIGNED"
    assert not r["lift_id"] and not r["lift_stage"]
    assert all(r["fsm"] == "IDLE" for rid, r in a.state["robots"].items() if rid != "R07")
    failed, evidence = squad_scenario.fail(a, prepared)
    assert a.state["robots"]["R07"]["fsm"] != "OFFLINE"  # clone isolation
    assert failed.state["robots"]["R07"]["fsm"] == "OFFLINE"
    assert failed.state["robots"]["R07"]["velocity"] == 0
    original = failed.state["tasks"][task["id"]]
    replacement = failed.state["tasks"][evidence["replacement_task_id"]]
    assert original["status"] == "TRANSFERRED"
    assert replacement["parent_task_id"] == original["id"]
    assert replacement["assigned_robot"] != "R07"
    assert evidence["fault_tick"] == 1 and evidence["before_failure"]["tick"] == 0
    assert evidence["before_failure"]["robot"]["load"]["current"] == 0
    TwinState.model_validate(failed.state)
    # Native clear restores the device; the replacement remains independent.
    failed.clear_injection("ROBOT_FAILURE", "R07")
    assert failed.state["robots"]["R07"]["fsm"] == "IDLE"
    assert any(e["type"] == "ROBOT_ONLINE" for e in failed.new_events)
    for _ in range(6000):
        if replacement["status"] == "COMPLETED":
            break
        failed.step()
    assert replacement["status"] == "COMPLETED"


@pytest.mark.parametrize("change", ["loaded", "picked", "lift", "floor", "missing", "location"])
def test_rejects_unsafe_or_stale_preconditions(change):
    engine, evidence = squad_scenario.prepare(load_layout(), "run")
    task = engine.state["tasks"][evidence["original_task_id"]]
    r = engine.state["robots"]["R07"]
    if change == "loaded": r["load"]["current"] = 1
    if change == "picked": task["started_tick"] = 1
    if change == "lift": r["lift_id"] = "LIFT-1"
    if change == "floor": r["floor"] = 2
    if change == "missing": engine.state["tasks"].clear()
    if change == "location": task["source"] = "does-not-exist"
    before = deepcopy(engine.state)
    with pytest.raises(ValueError): squad_scenario.fail(engine, evidence)
    assert engine.state == before


@pytest.fixture
def client(tmp_path, monkeypatch):
    import app.main as main
    isolated = TwinServer(db_path=str(tmp_path / "twin.db"))
    monkeypatch.setattr(main, "server", isolated)
    with TestClient(app) as c:
        yield c, isolated
    isolated.db.close()


def test_api_requires_confirmation_repeats_safely_and_isolates_reset(client):
    c, server = client
    old_run = server.run_id
    assert c.post("/api/v1/scenarios/r07/start", json={}).status_code == 400
    assert server.run_id == old_run
    prepared = c.post("/api/v1/scenarios/r07/start", json={"confirm_reset": True}).json()
    assert prepared["run_id"] != old_run and server.paused and server.seed == 42
    with c.websocket_connect("/ws") as ws:
        assert ws.receive_json()["state"]["sim"]["mode"] == "PAUSED"
    result = c.post("/api/v1/scenarios/r07/fail", json={"run_id": prepared["run_id"]})
    assert result.status_code == 200
    evidence = result.json()
    for _ in range(10):
        assert c.post("/api/v1/scenarios/r07/fail", json={"run_id": prepared["run_id"]}).json() == evidence
    assert len([t for t in server.engine.state["tasks"].values() if t["parent_task_id"] == prepared["original_task_id"]]) == 1
    assert c.get("/api/v1/scenarios/r07").json() == evidence
    db = TwinDB(server.db.conn.execute("PRAGMA database_list").fetchone()[2])
    assert db.get_squad_scenario(prepared["run_id"]) == evidence
    db.close()
    assert c.get("/api/events", params={"type": "ROBOT_OFFLINE"}).json()[0]["id"] == evidence["failure_event_id"]
    c.post("/api/sim", json={"action": "RESET"})
    assert c.post("/api/v1/scenarios/r07/fail", json={"run_id": prepared["run_id"]}).status_code == 409
    assert c.get("/api/v1/scenarios/r07").status_code == 404
    assert server.db.get_squad_scenario(prepared["run_id"]) == evidence


def test_failed_evidence_write_does_not_change_live_engine(client, monkeypatch):
    c, server = client
    c.post("/api/v1/scenarios/r07/start", json={"confirm_reset": True})
    before = deepcopy(server.engine.state)
    def unavailable(*args): raise RuntimeError("database unavailable")
    monkeypatch.setattr(server.db, "save_squad_scenario", unavailable)
    with pytest.raises(RuntimeError, match="database unavailable"):
        c.post("/api/v1/scenarios/r07/fail", json={"run_id": server.run_id})
    assert server.engine.state == before
    assert server.db.get_squad_scenario(server.run_id)["phase"] == "PREPARED"
