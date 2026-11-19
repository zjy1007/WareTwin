import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.main import TwinServer, app
from app.sim import squad_scenario


@pytest.fixture
def server(tmp_path):
    s = TwinServer(db_path=str(tmp_path / 'chat.db'), dispatch_policy='SQUAD_CONFIRM')
    engine, prepared = squad_scenario.prepare(s.layout, s.run_id)
    engine.confirm_dispatch = True
    s.engine, _ = squad_scenario.fail(engine, prepared)
    s.paused = True
    asyncio.run(s.after_ticks())
    yield s
    s.db.close()


def detail(s):
    return s.squads.detail(s.squads.list_squads(s.run_id)[0]['id'])


def replacement(s):
    return s.engine.state['tasks'][detail(s)['incident']['evidence']['replacement_task']['id']]


def test_fault_task_is_held_before_same_tick_scheduler(server):
    t = replacement(server)
    assert t['dispatch_hold'] and t['status'] == 'WAITING' and t['assigned_robot'] is None
    for _ in range(50):
        server.engine.step()
    assert t['status'] == 'WAITING'
    assert server.squad_chat.candidates(detail(server)['id'], server.engine)['proposal']


def test_confirm_alternative_and_idempotency(server):
    sid = detail(server)['id']
    candidates = server.squad_chat.candidates(sid, server.engine)
    rid = candidates['candidates'][1]['robot_id']
    p = server.squad_chat.propose(sid, server.engine, rid, 'manual')
    assert server.squad_chat.propose(sid, server.engine, rid, 'manual')['id'] == p['id']
    server.engine, command = server.squad_chat.confirm(sid, p['id'], p['version'], server.engine)
    assert replacement(server)['assigned_robot'] == rid
    assert not replacement(server)['dispatch_hold']
    assert server.squad_chat.confirm(sid, p['id'], p['version'], server.engine)[1]['id'] == command['id']
    assert server.engine.state['robots']['R07']['fsm'] == 'OFFLINE'
    assert not detail(server)['commands']  # Dispatch must not masquerade as a repair.
    asyncio.run(server.after_ticks())
    messages = server.squad_chat.messages(sid)['messages']
    assigned = [m for m in messages if m['payload'].get('event_type') == 'TASK_ASSIGNED']
    assert len(assigned) == 1 and assigned[0]['sender_id'] == rid


def test_busy_robot_rejects_without_reassigning(server):
    sid = detail(server)['id']
    p = server.squad_chat.candidates(sid, server.engine)['proposal']
    server.engine.state['robots'][p['robot_id']]['current_task_id'] = 'other-task'
    with pytest.raises(ValueError, match='不可用'):
        server.squad_chat.confirm(sid, p['id'], p['version'], server.engine)
    assert replacement(server)['assigned_robot'] is None
    assert server.squad_chat.candidates(sid, server.engine)['proposal']['status'] == 'REJECTED'


def test_old_version_and_old_run_cannot_execute(server):
    sid = detail(server)['id']
    old = server.squad_chat.candidates(sid, server.engine)['proposal']
    p = server.squad_chat.propose(sid, server.engine, old['robot_id'], 'new-version')
    with pytest.raises(ValueError, match='失效'):
        server.squad_chat.confirm(sid, old['id'], old['version'], server.engine)
    server.reset()
    with pytest.raises(ValueError, match='只读'):
        server.squad_chat.confirm(sid, p['id'], p['version'], server.engine)


def test_query_and_plain_mentions_are_not_commands(server):
    sid = detail(server)['id']
    body = {'kind': 'TEXT', 'text': '@R15 接替并恢复 R07', 'client_message_id': 'text'}
    sent = server.squad_chat.post(sid, server.engine.state, body)
    assert server.squad_chat.post(sid, server.engine.state, body)['id'] == sent['id']
    assert replacement(server)['assigned_robot'] is None
    server.squad_chat.post(sid, server.engine.state, {'kind': 'QUERY', 'action': 'QUERY_STATUS', 'target_robot_id': 'R07', 'client_message_id': 'query'})
    replies = [m for m in server.squad_chat.messages(sid)['messages'] if m['kind'] == 'QUERY_REPLY']
    assert len(replies) == 1 and replies[0]['payload']['snapshot']['fsm'] == 'OFFLINE'


def test_event_replay_and_message_pagination(server):
    sid = detail(server)['id']
    event = json.loads(server.db.conn.execute("SELECT event FROM squad_source_events WHERE run_id=?", (server.run_id,)).fetchone()[0])
    for _ in range(3):
        server.squad_chat.consume(server.run_id, [event])
        server.squad_chat.project_comments()
    all_messages = server.squad_chat.messages(sid, limit=100)['messages']
    assert len([m for m in all_messages if m['source_event_id'] == event['id']]) == 1
    newest = server.squad_chat.messages(sid, limit=2)
    older = server.squad_chat.messages(sid, before=newest['messages'][0]['sequence'], limit=100)
    assert newest['has_more']
    assert [m['id'] for m in older['messages'] + newest['messages']] == [m['id'] for m in all_messages]


def test_db_failure_does_not_apply_engine_command(server):
    sid = detail(server)['id']
    p = server.squad_chat.candidates(sid, server.engine)['proposal']
    server.db.conn.execute("CREATE TEMP TRIGGER reject_dispatch BEFORE INSERT ON squad_dispatch_commands BEGIN SELECT RAISE(ABORT,'disk full'); END")
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        server.squad_chat.confirm(sid, p['id'], p['version'], server.engine)
    assert replacement(server)['dispatch_hold']
    assert replacement(server)['assigned_robot'] is None
    assert server.squad_chat.candidates(sid, server.engine)['proposal']['status'] == 'PROPOSED'


def test_loaded_fault_cannot_create_another_pickup(tmp_path):
    s = TwinServer(db_path=str(tmp_path / 'loaded.db'))
    engine, prepared = squad_scenario.prepare(s.layout, s.run_id)
    engine.confirm_dispatch = True
    engine.state['robots']['R07']['load']['current'] = 1
    engine.inject({'kind': 'ROBOT_FAILURE', 'robot_id': 'R07'})
    engine.step()
    s.engine = engine
    asyncio.run(s.after_ticks())
    data = s.squad_chat.candidates(detail(s)['id'], s.engine)
    assert '载货' in data['reason'] and not data['candidates']
    assert replacement(s)['dispatch_hold']
    s.db.close()


def test_waiting_for_human_does_not_spend_business_budget(server):
    server.engine.state['sim']['tick'] = 7000
    server.squad_verifier.observe(server.engine.state)
    v = detail(server)['verification']
    assert v['business_deadline'] is None
    assert v['waiting_dispatch_ticks'] > 6000


def test_full_replacement_and_repair_flow(server):
    sid = detail(server)['id']
    p = server.squad_chat.candidates(sid, server.engine)['proposal']
    server.engine, _ = server.squad_chat.confirm(sid, p['id'], p['version'], server.engine)
    d = detail(server)
    decision = d['decisions'][-1]
    command = server.squad_decisions.approve(sid, decision['id'], decision['version'], True, 'test')
    server.engine, _ = server.squad_decisions.execute(command['id'], server.engine, server.run_id)
    asyncio.run(server.after_ticks())
    for _ in range(6000):
        server.engine.step()
        server.squad_verifier.observe(server.engine.state)
        asyncio.run(server.after_ticks())
        if detail(server)['status'] == 'RESOLVED':
            break
    assert detail(server)['status'] == 'RESOLVED'
    messages = server.squad_chat.messages(sid, limit=100)['messages']
    for event_type in ('TASK_ASSIGNED', 'TASK_STARTED', 'TASK_COMPLETED'):
        records = [m for m in messages if m['payload'].get('event_type') == event_type and m['kind'] == 'EVENT']
        assert len(records) == 1 and records[0]['robot_id'] == p['robot_id']
    assert detail(server)['verification']['business_deadline'] == 6001
    assert server.squad_chat.confirm(sid, p['id'], p['version'], server.engine)[1]['status'] == 'APPLIED'


def test_api_rejects_unknown_query_and_confirms_version(server, monkeypatch):
    monkeypatch.setattr('app.main.server', server)
    sid = detail(server)['id']
    with TestClient(app) as client:
        assert client.post(f'/api/v1/squads/{sid}/messages', json={'client_message_id': 'bad', 'kind': 'QUERY', 'action': 'MOVE'}).status_code == 422
        p = client.get(f'/api/v1/squads/{sid}/dispatch-candidates').json()['proposal']
        path = f"/api/v1/squads/{sid}/dispatch-proposals/{p['id']}/confirm"
        assert client.post(path, json={'version': 99}).status_code == 409
        assert client.post(path, json={'version': p['version']}).status_code == 200
        assert client.get(f'/api/v1/squads/{sid}/messages').json()['messages']


def test_two_squads_cannot_claim_the_same_robot(server):
    first = detail(server)['id']
    task = server.engine.create_task('TRANSPORT', 'HIGH', 'PACK-01', 'OUTBOUND-1')
    robot = server.engine.state['robots']['R08']
    ranked, lifts = server.engine.rank_candidates(task, [robot])
    server.engine.assign_task(task, robot, ranked, lifts)
    server.engine.inject({'kind': 'ROBOT_FAILURE', 'robot_id': 'R08'})
    server.engine.step()
    asyncio.run(server.after_ticks())
    second = next(s['id'] for s in server.squads.list_squads(server.run_id) if s['robot_id'] == 'R08')
    c1 = server.squad_chat.candidates(first, server.engine)['candidates']
    c2 = server.squad_chat.candidates(second, server.engine)['candidates']
    rid = next(c['robot_id'] for c in c1 if c['robot_id'] in [x['robot_id'] for x in c2])
    p1 = server.squad_chat.propose(first, server.engine, rid, 'competition1')
    p2 = server.squad_chat.propose(second, server.engine, rid, 'competition2')
    server.engine, _ = server.squad_chat.confirm(first, p1['id'], p1['version'], server.engine)
    with pytest.raises(ValueError, match='不可用'):
        server.squad_chat.confirm(second, p2['id'], p2['version'], server.engine)
    assert server.engine.state['robots'][rid]['current_task_id'] == p1['task_id']
    assert server.engine.state['tasks'][p2['task_id']]['assigned_robot'] is None


def test_replacement_failure_links_new_squad(server):
    sid = detail(server)['id']
    p = server.squad_chat.candidates(sid, server.engine)['proposal']
    server.engine, _ = server.squad_chat.confirm(sid, p['id'], p['version'], server.engine)
    asyncio.run(server.after_ticks())
    server.engine.inject({'kind': 'ROBOT_FAILURE', 'robot_id': p['robot_id']})
    server.engine.step()
    asyncio.run(server.after_ticks())
    messages = server.squad_chat.messages(sid, limit=100)['messages']
    interruption = next(m for m in messages if m['kind'] == 'INTERRUPTED')
    linked = server.squads.detail(interruption['payload']['related_squad_id'])
    assert linked['incident']['robot_id'] == p['robot_id']
    assert not server.squads.detail(sid)['verification']['business_recovered']


def test_no_task_fault_has_no_transport_success(server):
    server.engine.inject({'kind': 'ROBOT_FAILURE', 'robot_id': 'R08'})
    server.engine.step()
    asyncio.run(server.after_ticks())
    sid = next(s['id'] for s in server.squads.list_squads(server.run_id) if s['robot_id'] == 'R08')
    data = server.squad_chat.candidates(sid, server.engine)
    assert data['task'] is None and not data['candidates']
    assert '无关联任务' in data['reason']
    assert not any(m['kind'] == 'EVENT' and m['payload'].get('event_type') == 'TASK_COMPLETED' for m in server.squad_chat.messages(sid)['messages'])


def test_agent_context_reply_and_review_are_durable_without_control(server):
    sid = detail(server)['id']
    before = json.dumps(server.engine.state, sort_keys=True)
    for role in ('Leader', 'Robot', 'Fleet'):
        body = {'kind': 'TEXT', 'text': f'@{role} 应该怎么办？', 'client_message_id': role}
        server.squad_chat.post(sid, server.engine.state, body)
        server.squad_chat.post(sid, server.engine.state, body)
    server.squad_chat.post(sid, server.engine.state, {'kind': 'REVIEW', 'text': '已检查电源，需现场维修', 'client_message_id': 'review'})
    messages = server.squad_chat.messages(sid, limit=100)['messages']
    replies = [m for m in messages if m['kind'] == 'AGENT_REPLY']
    assert len(replies) == 3
    assert {m['sender_id'] for m in replies} == {'INCIDENT_LEADER', 'ROBOT', 'FLEET'}
    assert all(m['payload']['context']['fault_event_id'] == detail(server)['incident']['source_event_id'] for m in replies)
    assert any(m['kind'] == 'REVIEW_RECORDED' for m in messages)
    assert json.dumps(server.engine.state, sort_keys=True) == before
