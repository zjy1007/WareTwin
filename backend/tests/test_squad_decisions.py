import asyncio
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.main import TwinServer, app
from app.sim import squad_scenario


@pytest.fixture
def server(tmp_path):
    s = TwinServer(db_path=str(tmp_path / 'decisions.db'))
    engine, prepared = squad_scenario.prepare(s.layout, s.run_id)
    s.engine, _ = squad_scenario.fail(engine, prepared)
    s.paused = True
    asyncio.run(s.after_ticks())
    yield s
    s.db.close()


def detail(s):
    return s.squads.detail(s.squads.list_squads(s.run_id)[0]['id'])


def approve(s):
    d = detail(s)
    p = d['decisions'][-1]
    return s.squad_decisions.approve(d['id'], p['id'], p['version'], True, 'test-operator')


def test_proposal_requires_both_results_and_never_recovers_without_approval(server):
    d = detail(server)
    assert d['status'] == 'WAITING_APPROVAL'
    assert d['investigation_complete']
    assert len(d['decisions']) == 1
    assert d['decisions'][0]['action'] == 'CLEAR_ROBOT_FAILURE'
    for _ in range(20):
        server.engine.step()
        server.collaboration_maintenance()
    assert server.engine.state['robots']['R07']['fsm'] == 'OFFLINE'
    assert not detail(server)['commands']
    assert len(detail(server)['decisions']) == 1


def test_duplicate_approval_and_execution_apply_once(server):
    command = approve(server)
    assert approve(server)['id'] == command['id']
    server.engine, applied = server.squad_decisions.execute(command['id'], server.engine, server.run_id)
    assert applied['status'] == 'APPLIED'
    for _ in range(10):
        server.engine, again = server.squad_decisions.execute(command['id'], server.engine, server.run_id)
        assert again == applied
    assert server.engine.state['robots']['R07']['fsm'] != 'OFFLINE'
    assert len([e for e in server.engine.new_events if e['type'] == 'ROBOT_ONLINE']) == 1
    asyncio.run(server.after_ticks())
    d = detail(server)
    assert d['status'] == 'VERIFYING'
    assert len(d['approvals']) == len(d['commands']) == 1
    assert not any('外部恢复' in c['text'] for c in d['comments'])


def test_reject_and_reinvestigate_versions_and_stale_approval(server):
    d = detail(server)
    p = d['decisions'][0]
    assert server.squad_decisions.approve(d['id'], p['id'], 1, False, 'operator') is None
    assert detail(server)['status'] == 'BLOCKED'
    assert not detail(server)['commands']
    server.squad_decisions.reinvestigate(d['id'])
    server.collaboration_maintenance()
    current = detail(server)
    assert [p['version'] for p in current['decisions']] == [1, 2]
    with pytest.raises(ValueError):
        server.squad_decisions.approve(d['id'], p['id'], 1, True, 'operator')
    with pytest.raises(ValueError):
        server.squad_decisions.approve(d['id'], current['decisions'][-1]['id'], 1, True, 'operator')
    assert len(current['evidence']) == 5


def test_reset_and_restart_do_not_replay_pending_command(server):
    command = approve(server)
    old_id = detail(server)['id']
    server.reset()
    assert server.squads.detail(old_id)['status'] == 'CANCELLED'
    assert server.squads.detail(old_id)['commands'][0]['status'] == 'UNCERTAIN'
    with pytest.raises(ValueError):
        server.squad_decisions.execute(command['id'], server.engine, server.run_id)


def test_external_recovery_rejects_pending_command(server):
    command = approve(server)
    server.engine.clear_injection('ROBOT_FAILURE', 'R07')
    with pytest.raises(ValueError):
        server.squad_decisions.execute(command['id'], server.engine, server.run_id)
    asyncio.run(server.after_ticks())
    assert detail(server)['status'] == 'BLOCKED'
    assert '外部恢复' in detail(server)['reason']
    assert detail(server)['commands'][0]['status'] == 'REJECTED'


def test_receipt_failure_does_not_mutate_live_engine(server):
    command = approve(server)
    server.db.conn.execute("CREATE TEMP TRIGGER fail_receipt BEFORE UPDATE OF receipt ON squad_commands BEGIN SELECT RAISE(ABORT,'disk full'); END")
    with pytest.raises(sqlite3.IntegrityError):
        server.squad_decisions.execute(command['id'], server.engine, server.run_id)
    assert server.engine.state['robots']['R07']['fsm'] == 'OFFLINE'
    assert detail(server)['commands'][0]['status'] == 'PENDING'
    server.db.conn.execute('DROP TRIGGER fail_receipt')
    server.engine, _ = server.squad_decisions.execute(command['id'], server.engine, server.run_id)
    assert server.engine.state['robots']['R07']['fsm'] == 'IDLE'


def test_applied_command_on_restart_preserves_receipt_but_cancels_squad(server):
    command = approve(server)
    server.engine, _ = server.squad_decisions.execute(command['id'], server.engine, server.run_id)
    d = detail(server)
    path = server.db.conn.execute('PRAGMA database_list').fetchone()[2]
    restarted = TwinServer(db_path=path)
    try:
        old = restarted.squads.detail(d['id'])
        assert old['status'] == 'CANCELLED'
        assert old['commands'][0]['receipt']['command_id'] == command['id']
        assert old['commands'][0]['status'] == 'UNCERTAIN'
        with pytest.raises(ValueError):
            restarted.squad_decisions.execute(command['id'], restarted.engine, restarted.run_id)
    finally:
        restarted.db.close()


def test_approval_api_restores_once_and_resumes_one_times(server, monkeypatch):
    import app.main as main
    monkeypatch.setattr(main, 'server', server)
    d = detail(server)
    p = d['decisions'][0]
    with TestClient(app) as client:
        body = {'decision_id': p['id'], 'version': p['version'], 'approved': True}
        a = client.post(f"/api/v1/squads/{d['id']}/approve", json=body)
        assert a.status_code == 200, a.text
        assert a.json()['status'] == 'VERIFYING'
        assert not server.paused and server.speed == 1
        b = client.post(f"/api/v1/squads/{d['id']}/approve", json=body)
        assert b.status_code == 200
        assert len(b.json()['commands']) == 1
        command_id = b.json()['commands'][0]['id']
        assert client.post(f'/api/v1/squad-commands/{command_id}/execute').status_code == 200
        assert len(server.db.query_events(server.run_id, types=['ROBOT_ONLINE'])) == 1


def test_restart_retains_confirmed_command_receipt(server):
    command = approve(server)
    server.engine, _ = server.squad_decisions.execute(command['id'], server.engine, server.run_id)
    asyncio.run(server.after_ticks())
    d = detail(server)
    server.reset()
    assert server.squads.detail(d['id'])['commands'][0]['status'] == 'APPLIED'


def test_reset_before_approval_cannot_authorize_old_proposal(server):
    d = detail(server)
    proposal = d['decisions'][-1]
    server.reset()
    with pytest.raises(ValueError):
        server.squad_decisions.approve(d['id'], proposal['id'], proposal['version'], True, 'operator')
    old = server.squads.detail(d['id'])
    assert old['status'] == 'CANCELLED'
    assert old['approvals'] == [] and old['commands'] == []
