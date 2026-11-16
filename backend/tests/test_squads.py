"""M2 integration tests: transactions, source receipts, leases and paused work."""
import asyncio
from copy import deepcopy
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from app.main import TwinServer, app
from app.sim import squad_scenario
from app.squads.agents import investigate_fleet


@pytest.fixture
def setup(tmp_path):
    server = TwinServer(db_path=str(tmp_path / "collaboration.db"))
    engine, prepared = squad_scenario.prepare(server.layout, server.run_id)
    engine, evidence = squad_scenario.fail(engine, prepared)
    server.engine = engine
    server.paused = True
    yield server, evidence
    server.db.close()


def intake(server):
    events = deepcopy(server.engine.new_events)
    server.squads.consume(server.run_id, events)
    squad = server.squads.list_squads(server.run_id)[0]
    return server.squads.detail(squad["id"]), events


def result_for(task, state):
    return {"run_id": task["incident"]["run_id"], "role": task["role"], "tick": state["sim"]["tick"],
            "references": [{"event_id": task["incident"]["source_event_id"]}]}


def test_one_fault_cycle_creates_one_incident_squad_and_two_tasks(setup):
    server, evidence = setup
    detail, events = intake(server)
    assert detail["status"] == "INVESTIGATING"
    assert {t["role"] for t in detail["tasks"]} == {"ROBOT", "FLEET"}
    assert all(t["status"] == "PENDING" for t in detail["tasks"])
    for _ in range(10):
        server.squads.consume(server.run_id, events)
    # Even a different event id while still offline belongs to this fault cycle.
    extra = deepcopy(next(e for e in events if e["type"] == "ROBOT_OFFLINE"))
    extra["id"] = "E-extra"
    server.squads.consume(server.run_id, [extra])
    assert len(server.squads.list_squads()) == 1
    assert server.db.conn.execute("SELECT COUNT(*) FROM squad_incidents").fetchone()[0] == 1
    assert server.db.conn.execute("SELECT COUNT(*) FROM squad_tasks").fetchone()[0] == 2
    assert len(server.squads.events()) == 1
    assert len([t for t in server.engine.state["tasks"].values() if t["parent_task_id"] == evidence["original_task_id"]]) == 1


def test_both_independent_agents_persist_structured_evidence_without_restoring_device(setup):
    server, evidence = setup
    detail, _ = intake(server)
    assert server.squad_worker.poll(server.run_id, deepcopy(server.engine.state)) == 2
    detail = server.squads.detail(detail["id"])
    assert detail["investigation_complete"] and detail["status"] == "INVESTIGATING"
    assert len(detail["evidence"]) == 3
    results = {t["role"]: t["result"] for t in detail["tasks"]}
    for task in detail["tasks"]:
        assert task["status"] == "COMPLETED" and len(task["attempts"]) == 1
        assert task["result"]["run_id"] == server.run_id
        assert task["result"]["tick"] == evidence["fault_tick"]
        assert {"event_id": evidence["failure_event_id"]} in task["result"]["references"]
    assert results["ROBOT"]["safe_to_clear"]
    assert results["FLEET"]["replacement_task"]["id"] == evidence["replacement_task_id"]
    assert results["FLEET"]["original_task"]["status"] == "TRANSFERRED"
    assert server.engine.state["robots"]["R07"]["fsm"] == "OFFLINE"


def test_worker_first_failure_retries_and_preserves_attempt_history(setup):
    server, _ = setup
    detail, _ = intake(server)
    calls = 0
    def flaky(incident, state):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("temporary tool error")
        return investigate_fleet(incident, state)
    server.squad_worker.handlers["FLEET"] = flaky
    now = time.time()
    server.squad_worker.poll(server.run_id, server.engine.state, now=now)
    server.squad_worker.poll(server.run_id, server.engine.state, now=now + 1)
    detail = server.squads.detail(detail["id"])
    task = next(t for t in detail["tasks"] if t["role"] == "FLEET")
    assert detail["investigation_complete"]
    assert [a["status"] for a in task["attempts"]] == ["FAILED", "COMPLETED"]
    assert len([e for e in detail["evidence"] if e["task_id"] == task["id"]]) == 1


def test_expired_attempt_cannot_overwrite_new_attempt_even_before_reclaim(setup):
    server, _ = setup
    detail, _ = intake(server)
    store = server.squads
    old = store.claim(now=10)
    assert not store.complete(old["lease_token"], result_for(old, server.engine.state), now=40)
    new = store.claim(now=41)
    assert new["id"] == old["id"] and new["lease_token"] != old["lease_token"]
    expected = result_for(new, server.engine.state)
    assert store.complete(new["lease_token"], expected, now=42)
    assert not store.complete(old["lease_token"], {**expected, "tick": 9999}, now=43)
    assert not store.fail(old["lease_token"], "late failure", now=43)
    task = next(t for t in store.detail(detail["id"])["tasks"] if t["id"] == old["id"])
    assert task["result"] == expected
    assert [a["status"] for a in task["attempts"]] == ["EXPIRED", "COMPLETED"]


def test_three_failures_block_and_manual_retry_keeps_attempts(setup):
    server, _ = setup
    detail, _ = intake(server)
    store = server.squads
    now = time.time()
    for n in range(3):
        task = store.claim(now=now + n)
        assert task["role"] == "FLEET"
        assert store.fail(task["lease_token"], "tool unavailable", now=now + n)
    blocked = store.detail(detail["id"])
    assert blocked["status"] == "BLOCKED" and "tool unavailable" in blocked["reason"]
    assert store.claim(now=now + 5) is None
    failed = next(t for t in blocked["tasks"] if t["status"] == "FAILED")
    store.retry(failed["id"])
    with pytest.raises(ValueError): store.retry(failed["id"])
    server.squad_worker.poll(server.run_id, server.engine.state, now=now + 6)
    detail = store.detail(detail["id"])
    assert detail["investigation_complete"]
    fleet = next(t for t in detail["tasks"] if t["role"] == "FLEET")
    assert fleet["attempt_count"] == 4 and len(fleet["attempts"]) == 4


def test_failed_intake_transaction_rolls_back_receipt_and_partial_squad(setup):
    server, _ = setup
    server.db.conn.execute("CREATE TEMP TRIGGER fail_task BEFORE INSERT ON squad_tasks BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    with pytest.raises(sqlite3.IntegrityError):
        server.squads.consume(server.run_id, server.engine.new_events)
    for table in ("squads", "squad_incidents", "squad_tasks", "squad_source_events", "squad_fault_cycles", "squad_events"):
        assert server.db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    server.db.conn.execute("DROP TRIGGER fail_task")
    detail, _ = intake(server)
    assert len(detail["tasks"]) == 2


def test_failed_result_commit_never_marks_task_complete(setup):
    server, _ = setup
    detail, _ = intake(server)
    task = server.squads.claim(now=10)
    server.db.conn.execute("CREATE TEMP TRIGGER fail_evidence BEFORE INSERT ON squad_evidence BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    with pytest.raises(sqlite3.IntegrityError):
        server.squads.complete(task["lease_token"], result_for(task, server.engine.state), now=11)
    current = next(t for t in server.squads.detail(detail["id"])["tasks"] if t["id"] == task["id"])
    assert current["status"] == "RUNNING" and current["result"] is None
    assert current["attempts"][0]["status"] == "RUNNING"
    server.db.conn.execute("DROP TRIGGER fail_evidence")
    fresh = server.squads.claim(now=41)
    assert server.squads.complete(fresh["lease_token"], result_for(fresh, server.engine.state), now=42)


def test_db_outage_retains_fault_events_and_retries_while_paused(setup, monkeypatch):
    server, _ = setup
    consume = server.squads.consume
    def unavailable(*args): raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(server.squads, "consume", unavailable)
    asyncio.run(server.after_ticks())
    assert not server.engine.new_events and len(server._pending_events) == 1
    assert server.squads.list_squads() == []
    tick = server.engine.state["sim"]["tick"]
    monkeypatch.setattr(server.squads, "consume", consume)
    server.collaboration_maintenance()
    assert not server._pending_events
    detail = server.squads.detail(server.squads.list_squads()[0]["id"])
    assert detail["investigation_complete"]
    assert server.engine.state["sim"]["tick"] == tick
    assert server.db.query_events(server.run_id, types=["ROBOT_OFFLINE"])


def test_audit_retry_is_idempotent_and_keeps_collaboration_consistent(setup, monkeypatch):
    server, _ = setup
    insert = server.db.insert_events
    def commit_then_lose_ack(*args):
        insert(*args)
        raise sqlite3.OperationalError("ack lost")
    monkeypatch.setattr(server.db, "insert_events", commit_then_lose_ack)
    asyncio.run(server.after_ticks())
    assert len(server._pending_events) == 1
    monkeypatch.setattr(server.db, "insert_events", insert)
    server.collaboration_maintenance()
    assert len(server.squads.list_squads()) == 1
    assert len(server.db.query_events(server.run_id, types=["ROBOT_OFFLINE"])) == 1


def test_reset_cancels_leases_and_retains_delayed_old_run_events(setup, monkeypatch):
    server, _ = setup
    detail, _ = intake(server)
    task = server.squads.claim()
    old_run = server.run_id
    server.capture_events()
    server.reset()
    server.collaboration_maintenance()
    assert server.squads.detail(detail["id"])["status"] == "CANCELLED"
    assert not server.squads.complete(task["lease_token"], result_for(task, server.engine.state))
    assert server.squads.list_squads(server.run_id) == []
    assert server.db.query_events(old_run, types=["ROBOT_OFFLINE"])
    with pytest.raises(ValueError): server.squads.retry(task["id"])


def test_unconsumed_fault_arriving_after_reset_stays_cancelled(setup):
    server, _ = setup
    old_run = server.run_id
    server.reset()
    server.collaboration_maintenance()
    squad = server.squads.list_squads(old_run)[0]
    assert squad["status"] == "CANCELLED"
    assert all(t["status"] == "CANCELLED" for t in server.squads.detail(squad["id"])["tasks"])


def test_restart_keeps_history_and_cancels_old_run(setup):
    server, _ = setup
    detail, _ = intake(server)
    task = server.squads.claim()
    path = server.db.conn.execute("PRAGMA database_list").fetchone()[2]
    restarted = TwinServer(db_path=path)
    try:
        previous = restarted.squads.detail(detail["id"])
        assert previous["status"] == "CANCELLED"
        assert next(t for t in previous["tasks"] if t["id"] == task["id"])["attempts"][0]["status"] == "CANCELLED"
        assert restarted.squads.claim() is None
    finally:
        restarted.db.close()


def test_external_recovery_is_not_squad_success_and_next_fault_is_new_cycle(setup):
    server, _ = setup
    detail, events = intake(server)
    server.engine.new_events = []
    server.engine.clear_injection("ROBOT_FAILURE", "R07")
    server.squads.consume(server.run_id, server.engine.new_events)
    old = server.squads.detail(detail["id"])
    assert old["status"] == "BLOCKED" and "外部恢复" in old["reason"]
    assert old["incident"]["recovery"]["type"] == "ROBOT_ONLINE"
    server.engine.new_events = []
    server.engine.inject({"kind": "ROBOT_FAILURE", "robot_id": "R07"})
    server.engine.step()
    server.squads.consume(server.run_id, server.engine.new_events)
    assert {s["cycle"] for s in server.squads.list_squads()} == {1, 2}
    # Replaying the old offline event cannot affect the new cycle.
    server.squads.consume(server.run_id, events)
    assert len(server.squads.list_squads()) == 2


def test_ordinary_fault_without_task_is_device_only(tmp_path):
    server = TwinServer(db_path=str(tmp_path / "ordinary.db"))
    try:
        server.engine.inject({"kind": "ROBOT_FAILURE", "robot_id": "R07"})
        server.engine.step()
        asyncio.run(server.after_ticks())
        detail = server.squads.detail(server.squads.list_squads()[0]["id"])
        fleet = next(t for t in detail["tasks"] if t["role"] == "FLEET")
        assert fleet["result"]["scope"] == "DEVICE_ONLY"
        assert not server.engine.state["tasks"]
    finally:
        server.db.close()


def test_rest_paused_worker_and_sequence_replay(tmp_path, monkeypatch):
    import app.main as main
    isolated = TwinServer(db_path=str(tmp_path / "api.db"))
    monkeypatch.setattr(main, "server", isolated)
    with TestClient(app) as client:
        run_id = client.post("/api/v1/scenarios/r07/start", json={"confirm_reset": True}).json()["run_id"]
        started = time.perf_counter()
        response = client.post("/api/v1/scenarios/r07/fail", json={"run_id": run_id})
        assert response.status_code == 200
        squads = client.get("/api/v1/squads", params={"run_id": run_id}).json()
        assert len(squads) == 1
        detail = client.get("/api/v1/squads/" + squads[0]["id"]).json()
        assert detail["investigation_complete"]
        assert time.perf_counter() - started < 2
        assert isolated.paused and isolated.engine.state["sim"]["tick"] == 1
        events = client.get("/api/v1/squad-events").json()
        cursor = events[-1]["sequence"]
        assert client.get("/api/v1/squad-events", params={"after_sequence": cursor}).json() == []
        assert client.get("/api/v1/squad-events", params={"after_sequence": -1}).status_code == 422
        assert client.get("/api/v1/squads/missing").status_code == 404
        assert client.post("/api/v1/squad-tasks/missing/retry").status_code == 404
        assert client.post("/api/v1/squad-tasks/" + detail["tasks"][0]["id"] + "/retry").status_code == 409
    isolated.db.close()


def test_wall_clock_loop_retries_while_simulation_remains_paused(setup):
    server, _ = setup
    async def check():
        investigated = asyncio.Event()
        calls = 0
        def flaky(incident, state):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("first attempt failed")
            result = investigate_fleet(incident, state)
            investigated.set()
            return result
        server.squad_worker.handlers["FLEET"] = flaky
        tick = server.engine.state["sim"]["tick"]
        loop = asyncio.create_task(server.run())
        try:
            await asyncio.wait_for(investigated.wait(), timeout=3)
            detail = server.squads.detail(server.squads.list_squads()[0]["id"])
            assert detail["investigation_complete"]
            assert server.engine.state["sim"]["tick"] == tick
        finally:
            loop.cancel()
            with pytest.raises(asyncio.CancelledError): await loop
    asyncio.run(check())


def test_three_expired_leases_block_without_accepting_late_results(setup):
    server, _ = setup
    detail, _ = intake(server)
    for now in (10, 41, 72):
        task = server.squads.claim(now=now)
        assert task["role"] == "FLEET"
    assert server.squads.claim(now=103) is None
    current = server.squads.detail(detail["id"])
    assert current["status"] == "BLOCKED"
    fleet = next(t for t in current["tasks"] if t["role"] == "FLEET")
    assert fleet["status"] == "FAILED" and len(fleet["attempts"]) == 3
    assert all(a["status"] == "EXPIRED" for a in fleet["attempts"])
    assert not server.squads.complete(task["lease_token"], result_for(task, server.engine.state), now=104)
