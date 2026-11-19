import asyncio
import pytest
from fastapi.testclient import TestClient
from app.main import TwinServer, app
from app.sim import squad_scenario

@pytest.fixture
def s(tmp_path):
    s=TwinServer(db_path=str(tmp_path/'command.db'))
    engine,e=squad_scenario.prepare(s.layout,s.run_id)
    engine.confirm_dispatch=True
    s.engine,_=squad_scenario.fail(engine,e)
    s.paused=True
    asyncio.run(s.after_ticks())
    yield s
    s.db.close()

def test_real_decisions_unique_and_metrics(s):
    a=s.command_center.snapshot(); b=s.command_center.snapshot()
    assert a['metrics']==b['metrics']
    assert a['metrics']['decisions']==2
    assert a['metrics']['executing']==0
    assert len(a['squads'])==1
    assert {d['kind'] for d in a['decisions']}=={'REPAIR','DISPATCH'}
    assert [d['id'] for d in a['decisions']]==[d['id'] for d in b['decisions']]
    assert all(d['evidence']['fault_event_id'] for d in a['decisions'])

def test_dispatch_approve_idempotency_and_tracking(s):
    center=s.command_center
    d=next(d for d in center.snapshot()['decisions'] if d['kind']=='DISPATCH')
    body=dict(version=d['version'],action='APPROVE',client_id='approve1')
    first=center.act(d['id'],body)
    assert first['status']=='APPROVED'
    again=center.act(d['id'],body)
    assert again['history']==first['history']
    assert not s.squads._rows('SELECT * FROM squad_dispatch_commands')
    executed=center.execute(d['id'],dict(version=first['version'],client_id='execute1'))
    assert executed['status']=='EXECUTING'
    assert center.execute(d['id'],dict(version=first['version'],client_id='execute1'))['status']=='EXECUTING'
    assert len(s.squads._rows('SELECT * FROM squad_dispatch_commands'))==1
    assert not s.squads._rows('SELECT * FROM squad_commands')
    with pytest.raises(ValueError,match='变化'): center.act(d['id'],{**body,'client_id':'new'})

def test_stale_robot_and_reset_cannot_execute(s):
    d=next(d for d in s.command_center.snapshot()['decisions'] if d['kind']=='DISPATCH')
    s.engine.state['robots'][d['target']['robot_id']]['current_task_id']='busy'
    with pytest.raises(ValueError): s.command_center.act(d['id'],dict(version=1,action='APPROVE',client_id='x'))
    s.reset()
    with pytest.raises(ValueError,match='当前运行'): s.command_center.act(d['id'],dict(version=1,action='APPROVE',client_id='reset'))

def test_repair_is_applied_but_not_complete(s):
    d=next(d for d in s.command_center.snapshot()['decisions'] if d['kind']=='REPAIR')
    result=s.command_center.act(d['id'],dict(version=1,action='APPROVE',client_id='r'))
    assert result['status']=='APPROVED'
    assert s.engine.state['robots']['R07']['fsm']=='OFFLINE'
    result=s.command_center.execute(d['id'],dict(version=result['version'],client_id='execute-repair'))
    assert result['status']=='PENDING_VERIFICATION'
    assert s.engine.state['robots']['R07']['fsm']!='OFFLINE'
    assert s.squads._rows('SELECT * FROM squad_commands')[0]['status']=='APPLIED'
    assert s.command_center.snapshot()['metrics']['completed']==0

def test_defer_analyze_and_coordination_no_control(s):
    center=s.command_center
    d=center.snapshot()['decisions'][0]
    deferred=center.act(d['id'],dict(version=1,action='DEFER',client_id='defer'))
    assert deferred['status']=='DEFERRED'
    analysis=center.act(d['id'],dict(version=2,action='ANALYZE',client_id='analysis',question='请复核候选可用性'))
    assert analysis['status']=='PENDING_EVALUATION'
    assert center.rows('leader_coordination_tasks',s.run_id)[0]['status']=='COMPLETED'
    before=s.engine.clone().state
    body=dict(question='协调小队',client_id='coord')
    c=center.command(body)
    assert c['status']=='SUCCEEDED'
    assert c['coordination_task']['scope']=='ANALYSIS_ONLY'
    assert center.command(body)['id']==c['id']
    assert s.engine.state==before
    snap=center.snapshot()
    assert snap['commands'][0]['agent_run_id']==snap['agent_runs'][0]['id']
    assert any(m['kind']=='COORDINATION_RESULT' for m in s.squad_chat.messages(d['squad_ids'][0],limit=100)['messages'])

def test_command_feasibility_and_failure_are_persisted(s):
    result=s.command_center.command(dict(question='评估 R07 的任务交给 R05 是否可行',client_id='feasible'))
    assert result['intent']=='FEASIBILITY'
    assert any('R05' in a for a in result['analysis'])
    s.reset()
    result=s.command_center.command(dict(question='协调小队',client_id='empty'))
    assert result['status']=='FAILED'
    assert '没有' in result['error']

def test_api_versions_and_validation(s,monkeypatch):
    monkeypatch.setattr('app.main.server',s)
    with TestClient(app) as client:
        snap=client.get('/api/v1/command-center').json()
        d=snap['decisions'][0]
        path='/api/v1/command-center/decisions/'+d['id']
        assert client.post(path,json=dict(version=99,action='APPROVE',client_id='bad')).status_code==409
        assert client.post(path,json=dict(version=1,action='MOVE',client_id='bad')).status_code==422
        assert client.post('/api/v1/command-center/commands',json=dict(question='查看风险',client_id='risk')).json()['status']=='QUEUED'
        s.command_center.poll()
        assert s.command_center.snapshot()['commands'][0]['status']=='SUCCEEDED', s.command_center.snapshot()['commands']


def test_async_queue_and_timeout(s):
    c=s.command_center.submit(dict(client_id='queued',question='查看风险'))
    assert c['status']=='QUEUED'
    assert s.command_center.submit(dict(client_id='queued',question='查看风险'))['id']==c['id']
    s.command_center.poll()
    assert s.command_center.rows('leader_commands',s.run_id)[0]['status']=='SUCCEEDED'
    late=s.command_center.submit(dict(client_id='late',question='协调小队'))
    late['created_at']-=60
    import json
    with s.db.conn: s.db.conn.execute('UPDATE leader_commands SET body=? WHERE id=?',(json.dumps(late),late['id']))
    s.command_center.poll()
    assert next(x for x in s.command_center.rows('leader_commands',s.run_id) if x['id']==late['id'])['status']=='TIMED_OUT'


def test_conflict_projects_one_multi_squad_decision(s):
    first=s.command_center.snapshot()['squads'][0]['id']
    task=s.engine.create_task('TRANSPORT','HIGH','PACK-01','OUTBOUND-1')
    robot=s.engine.state['robots']['R08']
    ranked,lifts=s.engine.rank_candidates(task,[robot])
    s.engine.assign_task(task,robot,ranked,lifts)
    s.engine.inject({'kind':'ROBOT_FAILURE','robot_id':'R08'})
    s.engine.step()
    asyncio.run(s.after_ticks())
    second=next(d['id'] for d in s.squads.list_squads(s.run_id) if d['robot_id']=='R08')
    c1=s.squad_chat.candidates(first,s.engine)['candidates']
    c2=s.squad_chat.candidates(second,s.engine)['candidates']
    rid=next(c['robot_id'] for c in c1 if c['robot_id'] in [x['robot_id'] for x in c2])
    s.squad_chat.propose(first,s.engine,rid,'one')
    s.squad_chat.propose(second,s.engine,rid,'two')
    snapshot=s.command_center.snapshot()
    conflict=next(d for d in snapshot['decisions'] if d['kind']=='COORDINATION')
    assert set(conflict['squad_ids'])=={first,second}
    assert snapshot['metrics']['decisions']==5
    assert len(snapshot['fault_events'])==2


def test_global_approvals_track_real_business_completion(s):
    center=s.command_center
    decisions=center.snapshot()['decisions']
    for d in decisions:
        approved=center.act(d['id'],dict(version=d['version'],action='APPROVE',client_id=d['kind']))
        center.execute(d['id'],dict(version=approved['version'],client_id='execute-'+d['kind']))
    asyncio.run(s.after_ticks())
    assert center.snapshot()['metrics']['completed']==0
    for _ in range(6000):
        s.engine.step()
        asyncio.run(s.after_ticks())
        if s.squads.list_squads(s.run_id)[0]['status']=='RESOLVED': break
    snap=center.snapshot()
    assert snap['metrics']['completed']==1
    assert all(d['status']=='COMPLETED' for d in snap['decisions'])


def test_policy_evidence_and_rejection_require_reason(s):
    d=next(d for d in s.command_center.snapshot()['decisions'] if d['kind']=='REPAIR')
    assert d['riskLevel']=='MEDIUM' and d['approvalMode']=='HUMAN_REQUIRED'
    assert d['physicalVerificationStatus']=='UNVERIFIED'
    assert d['safetyCheckStatus']=='READY'
    assert all(e['validity']=='VERIFIED' for e in d['evidence_items'] if e['source']!='RULE_ENGINE')
    with pytest.raises(ValueError,match='原因'):
        s.command_center.act(d['id'],dict(action='REJECT',version=d['version'],client_id='no-reason'))
    rejected=s.command_center.act(d['id'],dict(action='REJECT',version=d['version'],client_id='reject',reason='现场设备尚未检查'))
    assert rejected['history'][-1]['reason']=='现场设备尚未检查'
    assert rejected['status']=='REJECTED'
    with pytest.raises(ValueError): s.command_center.act(d['id'],dict(action='APPROVE',version=rejected['version'],client_id='bad-reapprove'))


def test_analysis_revision_invalidates_previous_approval(s):
    d=s.command_center.snapshot()['decisions'][0]
    with pytest.raises(ValueError,match='问题'):
        s.command_center.act(d['id'],dict(action='ANALYZE',version=d['version'],client_id='no-question'))
    revised=s.command_center.act(d['id'],dict(action='ANALYZE',version=d['version'],client_id='ask',question='请确认是否空载'))
    current=next(x for x in s.command_center.snapshot()['decisions'] if x['id']==d['id'])
    assert current['planVersion']==2
    with pytest.raises(ValueError,match='变化'):
        s.command_center.act(d['id'],dict(action='APPROVE',version=d['version'],client_id='old'))
    assert revised['history'][-1]['question']=='请确认是否空载'


def test_evidence_expires_by_cycle_and_tick_and_execution_rechecks(s):
    d=next(d for d in s.command_center.snapshot()['decisions'] if d['kind']=='DISPATCH')
    approved=s.command_center.act(d['id'],dict(action='APPROVE',version=d['version'],client_id='approve'))
    assert not s.squads._rows('SELECT * FROM squad_dispatch_commands')
    s.engine.state['robots'][d['target']['robot_id']]['current_task_id']='busy'
    with pytest.raises(ValueError): s.command_center.execute(d['id'],dict(version=approved['version'],client_id='execute'))
    assert not s.squads._rows('SELECT * FROM squad_dispatch_commands')
    s.engine.state['sim']['tick']+=400
    snap=s.command_center.snapshot()
    repair=next(x for x in snap['decisions'] if x['kind']=='REPAIR')
    assert all(e['validity']=='STALE' for e in repair['evidence_items'] if e['source']!='RULE_ENGINE')
