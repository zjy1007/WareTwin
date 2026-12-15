import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from app import main


@pytest.mark.parametrize("branch", ["available", "occupied"])
def test_leader_dispatch_to_verification(tmp_path, monkeypatch, branch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    server = main.TwinServer(db_path=str(tmp_path / "run.db"))
    monkeypatch.setattr(main, "server", server)
    api = TestClient(main.app)
    prepared = api.post("/api/v1/scenarios/r07/start", json={"confirm_reset": True, "leader_branch": branch}).json()
    run = prepared["run_id"]
    assert api.post("/api/v1/scenarios/r07/fail", json={"run_id": run}).is_success
    sid = server.squads.list_squads(run)[0]["id"]
    for _ in range(100):
        server.collaboration_maintenance()
        if server.leader_review.finished:
            break
        time.sleep(0.005)
    review = server.db.conn.execute("SELECT phase,body FROM squad_leader_reviews WHERE squad_id=?", (sid,)).fetchone()
    assert review[0] == "DECISION"
    body = json.loads(review[1])
    assert (body["initial"] == body["candidate"]) == (branch == "available")
    result = server.squad_chat.candidates(sid, server.engine)
    proposal = result["proposal"]
    assert proposal["robot_id"] == body["candidate"]
    before = server.squad_chat.messages(sid)["messages"]
    assert [m["payload"]["phase"] for m in before if m["kind"].startswith("LEADER_")] == [
        "INITIAL", "READING", "REQUESTED", "CHECKED", "COMPARING", "DECISION"]
    assert body["judgement"]["change"] == ("KEEP" if branch == "available" else "SWITCH")
    assert {"initial_candidates", "fleet_recheck"} <= set(body["judgement"]["references"])
    assert next(m for m in before if m["kind"] == "LEADER_DECISION")["payload"]["path"]
    confirmed = api.post(f"/api/v1/squads/{sid}/dispatch-proposals/{proposal['id']}/confirm",
                         json={"version": proposal["version"]})
    assert confirmed.is_success, confirmed.text
    decision = server.squads.detail(sid)["decisions"][-1]
    assert api.post(f"/api/v1/squads/{sid}/approve", json={
        "decision_id": decision["id"], "version": decision["version"], "approved": True}).is_success
    async def finish():
        for _ in range(6000):
            server.engine.step()
            server.squad_verifier.observe(server.engine.state)
            await server.after_ticks()
            if server.squads.detail(sid)["status"] == "RESOLVED":
                break
    asyncio.run(finish())
    detail = server.squads.detail(sid)
    assert detail["status"] == "RESOLVED"
    events = server.squad_chat.messages(sid, limit=100)["messages"]
    assert any(m["payload"].get("event_type") == "TASK_COMPLETED" and m["robot_id"] == body["candidate"] for m in events)
    report = dict(branch=branch, run_id=run, squad_id=sid, mode=body["mode"], initial=body["initial"],
                  chosen=body["candidate"], messages=events, dispatch=confirmed.json(),
                  verification=detail["verification"], status=detail["status"])
    (tmp_path / "evidence.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(branch, run, body["initial"], body["candidate"], detail["status"], tmp_path)
    server.db.close()


def test_model_refuses_unknown_evidence_and_can_hold(monkeypatch):
    from types import SimpleNamespace
    from app.ai import squad_leader

    output = dict(action="HOLD", summary="交接证据待核实", references=["missing"], robot_id=None)

    def create(**kwargs):
        assert kwargs["response_format"]["json_schema"]["strict"]
        message = SimpleNamespace(content=json.dumps(output))
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setenv("OPENAI_API_KEY", "test-fixture")
    monkeypatch.setattr(squad_leader, "_client", lambda: client)
    packet = dict(stage="INITIAL", candidate="R09", evidence={"fault": {"loaded": True}}, finding="")
    with pytest.raises(ValueError, match="证据"):
        squad_leader.analyse(packet)
    output["references"] = ["fault"]
    assert squad_leader.analyse(packet)["action"] == "HOLD"


def test_failed_model_recheck_can_retry_without_duplicate_proposal(tmp_path, monkeypatch):
    from app.squads import analysis

    server = main.TwinServer(db_path=str(tmp_path / "retry.db"))
    monkeypatch.setattr(main, "server", server)
    api = TestClient(main.app)
    run = api.post("/api/v1/scenarios/r07/start", json={"confirm_reset": True, "leader_branch": "occupied"}).json()["run_id"]
    normal = analysis.analyse

    def fail_final(packet):
        if packet["stage"] == "FINAL":
            raise TimeoutError()
        return normal(packet)

    monkeypatch.setattr(analysis, "analyse", fail_final)
    api.post("/api/v1/scenarios/r07/fail", json={"run_id": run}).raise_for_status()
    sid = server.squads.list_squads(run)[0]["id"]

    def wait_for(phase):
        for _ in range(100):
            server.collaboration_maintenance()
            row = server.db.conn.execute("SELECT phase, body FROM squad_leader_reviews WHERE squad_id=?", (sid,)).fetchone()
            if row and row[0] == phase:
                return json.loads(row[1])
            time.sleep(0.005)
        pytest.fail("missing phase: " + phase)

    failed = wait_for("FAILED")
    assert server.squad_chat.candidates(sid, server.engine)["proposal"] is None
    monkeypatch.setattr(analysis, "analyse", normal)
    url = f"/api/v1/squads/{sid}/analyses"
    request = {"analysis_id": failed["analysis_id"]}
    first = api.post(url, json=request)
    first.raise_for_status()
    assert api.post(url, json=request).json() == first.json()
    retried = wait_for("DECISION")
    assert retried["candidate"] == failed["candidate"]
    assert retried["evidence"]["competing_assignment"] == failed["evidence"]["competing_assignment"]
    assert server.squad_chat.candidates(sid, server.engine)["proposal"]["version"] == 1
    server.db.close()


@pytest.mark.parametrize("first,expected", [("R09", "从 R09 改荐 R05"), ("R05", "保留首选 R05")])
def test_verdict_uses_snapshots_and_repairs_incomplete_citations(first, expected):
    from app.ai.squad_leader import grounded_result

    evidence = {
        "initial_candidates": {"ranking": [first]},
        "fleet_recheck": {"first_task": "A3814" if first == "R09" else None,
                          "candidates": [dict(robot_id="R05", distance_m=41, score=0.871, battery=98)]},
    }
    if first == "R09":
        evidence["competing_assignment"] = {"robot_id": first, "task_id": "A3814"}
    result = grounded_result(dict(stage="FINAL", evidence=evidence),
                             dict(action="PROPOSE", robot_id="R05", summary="维持推荐 R05",
                                  references=["initial_candidates"]))
    assert result["summary"].startswith(expected)
    assert set(result["references"]) == set(evidence)
    assert result["source_references"] == ["initial_candidates"]
