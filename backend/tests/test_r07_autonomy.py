import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import main
from app.ai.leader_plan import Plan
from app.squads import analysis


def answer(action, text, refs, checks=(), rid=""):
    return dict(action=action, robot_id=rid, checks=list(checks), summary=text,
                references=refs, mode="模型分析", model="stub")


@pytest.mark.parametrize("branch", ["conflict", "unknown", "occupied", "available"])
def test_autonomous_review(tmp_path, monkeypatch, branch):
    packets = []

    def plan(packet):
        packets.append(packet)
        assert "branch" not in packet and "candidate" not in packet
        evidence = packet["evidence"]
        if packet["round"] == 1:
            return answer("CHECK", "先查设备和实时资格", ["initial_candidates"],
                          ["ROBOT.telemetry", "FLEET.ranking"])
        if branch == "unknown":
            assert evidence["FLEET.ranking"]["unknown"] and evidence["ROBOT.telemetry"]["unknown"]
            return answer("HOLD", "无法确认", ["ROBOT.telemetry"])
        rows = evidence["FLEET.ranking"]["candidates"]
        if branch == "conflict":
            assert [r["robot_id"] for r in rows[:2]] == ["R09", "R05"]
            if packet["round"] == 2:
                return answer("CHECK", "急单需要哪些车辆", ["initial_candidates"], ["FLEET.conflicts"])
            assert evidence["FLEET.conflicts"]["orders"][0]["eligible"] == ["R09"]
            summary = "R09被急单占用，改荐R05" if packet["round"] == 3 else "R09空闲，留给急单，推荐R05"
            return answer("PROPOSE", summary, ["FLEET.ranking", "FLEET.conflicts"], rid="R05")
        if branch == "available":
            return answer("CHECK", "重复查询", ["FLEET.ranking"], ["FLEET.ranking"])
        assert rows[0]["robot_id"] == "R05" and evidence["FLEET.ranking"]["first_task"]
        return answer("PROPOSE", "首选已接单，改荐R05", ["FLEET.ranking"], rid="R05")

    server = main.TwinServer(db_path=str(tmp_path / "run.db"))
    monkeypatch.setattr(main, "server", server)
    monkeypatch.setattr(analysis, "plan", plan)
    clock = iter(range(0, 1000, 2))
    monkeypatch.setattr(analysis, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    api = TestClient(main.app)
    run = api.post("/api/v1/scenarios/r07/start", json={"confirm_reset": True, "leader_branch": branch}).json()["run_id"]
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    api.post("/api/v1/scenarios/r07/fail", json={"run_id": run}).raise_for_status()
    sid = server.squads.list_squads(run)[0]["id"]
    for _ in range(150):
        server.collaboration_maintenance()
        if server.leader_review.finished:
            break
        time.sleep(.005)
    phase, raw = server.db.conn.execute("SELECT phase,body FROM squad_leader_reviews WHERE squad_id=?", (sid,)).fetchone()
    body = json.loads(raw)
    assert 1 <= len(packets) == body["round"] <= 4
    proposal = server.squad_chat.candidates(sid, server.engine)["proposal"]
    if branch in ("unknown", "available"):
        assert phase == "HOLD" and proposal is None
        if branch == "unknown":
            with pytest.raises(ValueError, match="暂缓指派"):
                server.squad_chat.propose(sid, server.engine, "R09", "manual")
        else:
            assert body["round"] == 4
    else:
        assert phase == "DECISION" and proposal["robot_id"] == "R05"
        if branch == "conflict":
            assert body["round"] == 4 and "空闲" in body["history"][2]["validation_error"]
            assert body["judgement"]["summary"] == "R09空闲，留给急单，推荐R05"
    server.db.close()


def test_cannot_issue_write_commands():
    with pytest.raises(ValidationError):
        Plan(action="CHECK", checks=["FLEET.assign"], robot_id="", summary="调度", references=["FLEET"])


def test_reference_schema_is_scoped_to_current_round(monkeypatch):
    from app.ai import leader_plan
    from app.squads.inquiry import packet

    evidence = {"ROBOT": {"source_id": "EV-123", "summary": "空载"}}
    request = packet(dict(evidence=evidence, task_id="A3813", round=1, history=[]))

    def create(**args):
        schema = args["response_format"]["json_schema"]["schema"]
        assert schema["properties"]["references"]["items"]["enum"] == ["ROBOT"]
        assert "EV-123" not in args["messages"][1]["content"]
        content = json.dumps(dict(action="HOLD", checks=[], references=["ROBOT"], robot_id="", summary="待查"))
        return SimpleNamespace(model="stub", choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(leader_plan, "_client", lambda: SimpleNamespace(with_options=lambda **kw: client))
    assert leader_plan.plan(request)["references"] == ["ROBOT"]
    assert evidence["ROBOT"]["source_id"] == "EV-123"


@pytest.mark.parametrize("bad", ["R09被急单独占，建议R05", "R09被急单锁定，建议R05",
                                  "R09仍空闲，但R05更近，建议R05"])
def test_rejects_contradictory_claims(bad):
    from app.squads.inquiry import validate
    rows = [dict(robot_id=r, score=s, distance_m=m, battery=96, health=99)
            for r, s, m in [("R09", .894, 33), ("R05", .871, 41)]]
    snapshot = dict(reason=None, candidates=rows, task=dict(dispatch_hold=True))
    evidence = {"initial_candidates": {"urgent_count": 1}, "FLEET.ranking": {"candidates": rows},
                "FLEET.conflicts": {"orders": [{"eligible": ["R09"], "assigned_robot": None}]}}
    body = dict(round=3, evidence=evidence, task_id="A3813", history=[])
    assert validate(body, answer("PROPOSE", bad, list(evidence), rid="R05"), snapshot)
