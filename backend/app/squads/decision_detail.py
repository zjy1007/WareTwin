"""Backend policy and evidence projections. No physical-device authority is implied."""
import time


def project(center, d):
    s=center.server
    related=[s.squads.detail(sid) for sid in d['squad_ids']]
    related=[x for x in related if x]
    status=d['status']; kind=d['kind']
    controls=kind in ('REPAIR','DISPATCH')
    # Conservative installed policy: no autonomous equipment operations configured.
    risk='HIGH' if kind in ('DISPATCH','COORDINATION','MANUAL','DISPATCH_REVIEW') else 'MEDIUM'
    approval=next((h for h in reversed(d['history']) if h['action'] in ('APPROVE','REJECT')),None)
    approved=bool(approval and approval['action']=='APPROVE')
    commands=[c for x in related for c in x['commands']]
    if kind=='DISPATCH': commands=s.squads._rows('SELECT * FROM squad_dispatch_commands WHERE proposal_id=?',(d['target']['id'],))
    applied=any(c['status']=='APPLIED' for c in commands)
    if not approval:
        source_approvals=[a for x in related for a in x.get('approvals',[]) if kind=='REPAIR' and a['decision_id']==d['target']['id']]
        approved=bool(source_approvals and source_approvals[-1]['approved']) or applied
    failed=any(c['status'] in ('REJECTED','UNCERTAIN','FAILED') for c in commands) or status=='EXECUTION_FAILED'
    execution='FAILED' if failed else 'SUCCEEDED' if applied else 'QUEUED' if approved and controls else 'NOT_STARTED'
    verified=bool(related) and all((x['verification'] or {}).get('device_recovered' if kind=='REPAIR' else 'business_recovered') for x in related) if controls else False
    verification='PASSED' if verified else 'FAILED' if any((x['verification'] or {}).get('blocked_kind') for x in related) else 'PENDING' if applied else 'NOT_STARTED'
    evidence=[]
    for x in related:
        cycles=s.squads._rows('SELECT cycle FROM squad_fault_cycles WHERE run_id=? AND robot_id=?',(s.run_id,x['incident']['robot_id']))
        current_cycle=cycles[0]['cycle'] if cycles else None
        for t in x['tasks']:
            result=t.get('result') or {}
            validity='MISSING' if not result else 'STALE' if x['run_id']!=s.run_id or (result.get('cycle') is not None and result['cycle']!=current_cycle) or (not applied and result.get('tick') is not None and s.engine.state['sim']['tick']-result['tick']>300) else 'VERIFIED' if t['status']=='COMPLETED' else 'PENDING'
            if validity!='STALE' and t['role']=='ROBOT' and result.get('safe_to_clear') is False: validity='UNSATISFIED'
            evidence.append(dict(id=t['id'],source=t['role'],summary=result.get('summary') or '暂无调查结论',validity=validity,collected_tick=result.get('tick'),collected_at=next((a.get('finished_at') for a in reversed(t.get('attempts',[])) if a.get('finished_at')),None),data=result,measurements=([{'name':'电量','value':result['robot']['battery'],'unit':'%'},{'name':'载荷','value':result['robot']['load']['current'],'unit':'单位'}] if result.get('robot') else []),event_id=x['incident']['source_event_id']))
    evidence.append(dict(id='policy:'+d['id'],source='RULE_ENGINE',summary='当前仅连接仿真控制通道，尚无真实设备恢复验收。',validity='PENDING',collected_tick=s.engine.state['sim']['tick'],collected_at=time.time(),data={'environment':'SIMULATION','physical_verification':'UNVERIFIED'},event_id=related[0]['incident']['source_event_id'] if related else '暂无数据'))
    checks=[]
    for x in related:
        robot=s.engine.state['robots'].get(x['incident']['robot_id'])
        if kind=='REPAIR':
            conditions={'设备故障仍存在':bool(robot and robot['fsm']=='OFFLINE'),'设备空载':bool(robot and robot['load']['current']==0),'未占用货梯':bool(robot and not robot['lift_id'] and not robot['lift_stage']),'当前运行与故障周期一致':x['run_id']==s.run_id and x['incident']['cycle']==s.squads._rows('SELECT cycle FROM squad_fault_cycles WHERE run_id=? AND robot_id=?',(s.run_id,x['incident']['robot_id']))[0]['cycle']}
            checks.extend(dict(name=k,status='SATISFIED' if v else 'UNSATISFIED') for k,v in conditions.items())
        elif kind=='DISPATCH':
            c=s.squad_chat.candidates(x['id'],s.engine)
            eligible=any(r['robot_id']==d['target']['robot_id'] for r in c['candidates'])
            checks.append(dict(name='指定机器人与替代任务实时可用',status='SATISFIED' if eligible else 'UNSATISFIED'))
    safety='PASSED' if applied else 'FAILED' if failed else 'READY' if checks and all(x['status']=='SATISFIED' for x in checks) else 'NOT_SATISFIED' if checks else 'NOT_APPLICABLE'
    title='解除仿真故障状态' if kind=='REPAIR' else '确认替代任务承接机器人' if kind=='DISPATCH' else '派发补充调查分析'
    effect='解除仿真故障标记，进入稳定观察。' if kind=='REPAIR' else '将替代任务分配给提案指定机器人；继续仿真后才会取送货。' if kind=='DISPATCH' else '获取关联小队规则分析，不改变设备或运输任务。'
    risk_text='仿真故障解除不代表真实设备已恢复；运输任务独立验收。' if kind=='REPAIR' else '候选可能变化；设备再次故障或任务中断会导致运输失败。' if kind=='DISPATCH' else '分析不能替代现场核实或设备安全授权。'
    timeline=[dict(at=d['created_at'],actor='Leader',action='PROPOSED',label='生成决策建议',version=1,result=None)]
    names={'APPROVE':'人工批准方案','REJECT':'人工驳回方案','DEFER':'暂缓决策','ANALYZE':'请求补充分析','EXECUTE':'执行指令处理','EXECUTION_FAILED':'执行失败','PENDING_VERIFICATION':'执行成功，等待验收','EXECUTING':'任务正在执行','COMPLETED':'决策流程完成','CANCELLED':'决策已失效','BLOCKED':'处置或验收受阻'}
    timeline += [dict(**h,label=names.get(h['action'],h['action'])) for h in d['history']]
    if not approval and kind=='REPAIR':
        timeline += [dict(at=a['created_at'],actor=a['actor'],action='APPROVE' if a['approved'] else 'REJECT',label='关联 Squad 中的审批记录',result=a) for x in related for a in x.get('approvals',[]) if a['decision_id']==d['target']['id']]
    if not any(h['action']=='EXECUTE' for h in d['history']):
        timeline += [dict(at=c.get('created_at'),actor='SIMULATION_ENGINE',action='SOURCE_COMMAND',label='关联源命令记录',result=c) for c in commands]
    timeline.sort(key=lambda h:h['at'] or 0)
    return {**d,'planVersion':d.get('plan_version',1),'riskLevel':risk,'approvalMode':'HUMAN_REQUIRED','approvalStatus':'REJECTED' if approval and not approved else 'APPROVED' if approved else 'PENDING','safetyCheckStatus':safety,'executionStatus':execution,'verificationStatus':verification,'physicalVerificationStatus':'UNVERIFIED','policy':{'id':'simulation-conservative-v1','autonomousExecutionEnabled':False,'environment':'SIMULATION','authorization':'LOCAL_OPERATOR','unsupported':['真实设备网关授权','企业角色权限','自动执行策略']},'proposal':dict(title=title,description=d['description'],expected_effect=effect,key_risk=risk_text,reason=d['recommendation'],environment='SIMULATION',scope=[dict(squad_id=x['id'],robot_id=x['incident']['robot_id'],fault_event_id=x['incident']['source_event_id']) for x in related]),'evidence_items':evidence,'safety_checks':checks,'related_squads':[dict(id=x['id'],name=x['incident']['robot_id']+' 故障协作',robot_id=x['incident']['robot_id'],status=x['status'],fault_event_id=x['incident']['source_event_id']) for x in related],'execution':dict(commands=commands,verification=[x['verification'] for x in related],next_step='本决策仿真验收已完成，真实设备仍未验证' if verified else '等待仿真运行并验收' if applied else '批准后由独立执行入口重新校验',executor='SIMULATION_ENGINE' if controls else 'RULE_AGENTS'),'timeline':timeline,'completed_at':next((h['at'] for h in reversed(d['history']) if h['action']=='COMPLETED'),None),'observed_at':time.time(),'observed_tick':s.engine.state['sim']['tick']}
