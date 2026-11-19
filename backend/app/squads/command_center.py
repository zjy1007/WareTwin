"""Global decisions project existing controlled operations; coordination is analysis only."""
import json
import re
import time
import threading
from .store import identifier
from .decision_detail import project

PENDING = ('PENDING_EVALUATION', 'PENDING_APPROVAL', 'DEFERRED')


class CommandCenter:
    def __init__(self, server):
        self.server = server
        self._poll_lock = threading.Lock()
        self.conn = server.db.conn
        self.conn.executescript('''
        CREATE TABLE IF NOT EXISTS leader_decisions(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,source_key TEXT NOT NULL,body TEXT NOT NULL,UNIQUE(run_id,source_key));
        CREATE TABLE IF NOT EXISTS leader_commands(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,client_id TEXT NOT NULL,body TEXT NOT NULL,UNIQUE(run_id,client_id));
        CREATE TABLE IF NOT EXISTS leader_coordination_tasks(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS leader_agent_runs(id TEXT PRIMARY KEY,run_id TEXT NOT NULL,task_id TEXT NOT NULL,status TEXT NOT NULL,body TEXT NOT NULL);
        ''')

    def rows(self, table, run):
        return [json.loads(r[0]) for r in self.conn.execute(f'SELECT body FROM {table} WHERE run_id=? ORDER BY rowid', (run,))]

    def save(self, d):
        self.conn.execute('INSERT INTO leader_decisions VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body', (d['id'],d['run_id'],d['source_key'],json.dumps(d)))

    def sync(self):
        s = self.server
        run = s.run_id
        old = {d['source_key']:d for d in self.rows('leader_decisions',run)}
        details = [s.squads.detail(x['id']) for x in s.squads.list_squads(run)]
        live = [d for d in details if d['status'] not in ('RESOLVED','CANCELLED')]
        seen = set()
        def put(key,kind,title,ids,description,evidence,target=None,priority='MEDIUM'):
            seen.add(key)
            d = old.get(key) or dict(id=identifier('LD-'),run_id=run,source_key=key,status='PENDING_APPROVAL',created_at=time.time(),history=[],version=1)
            d.update(kind=kind,title=title,squad_ids=ids,description=description,evidence=evidence,target=target,priority=priority,recommendation='现场核实并提交记录；恢复和调度需要独立审批。' if kind=='MANUAL' else '查看关联证据后批准当前版本；执行结果以真实命令与验收为准。')
            self.save(d)
            return d
        with self.conn:
            for d in live:
                sid,rid = d['id'],d['incident']['robot_id']
                evidence = {'fault_event_id':d['incident']['source_event_id'],'fault_tick':d['incident']['fault_tick'],'tasks':d['tasks'],'verification':d['verification'],'recovery_commands':d['commands'],'human_reviews':[m for m in s.squad_chat.messages(sid,limit=100)['messages'] if m['kind']=='REVIEW']}
                if d['status']=='BLOCKED':
                    put('manual:'+sid,'MANUAL',rid+' 人工核实',[sid],d['reason'] or '处置受阻',evidence,priority='HIGH')
                for p in d['decisions']:
                    if p['status']=='PROPOSED' and d['status']=='WAITING_APPROVAL':
                        put('repair:'+p['id'],'REPAIR',rid+' 设备恢复审批',[sid],p['basis']['summary'],evidence,{'id':p['id'],'version':p['version']})
                c=s.squad_chat.candidates(sid,s.engine)
                p=c['proposal']
                if c['task'] and c['task'].get('dispatch_hold') and (not p or p['status']!='PROPOSED' or c['reason']):
                    put('dispatch-review:'+sid,'DISPATCH_REVIEW',rid+' 任务接替待评估',[sid],c['reason'] or '当前提案已失效或被驳回，请在小队中刷新候选或改选机器人。',evidence,priority='HIGH')
                if p and p['status']=='PROPOSED' and not c['reason']:
                    put('dispatch:'+p['id'],'DISPATCH',rid+' 运输任务接替审批',[sid],f"建议 {p['robot_id']} 接替 {p['task_id']}；确认时将重新校验可用性。",{**evidence,'candidates':c['candidates']},{'id':p['id'],'version':p['version'],'robot_id':p['robot_id'],'task_id':p['task_id']},'HIGH')
            claims={}
            for d in live:
                p=s.squad_chat.candidates(d['id'],s.engine)['proposal']
                if p and p['status']=='PROPOSED': claims.setdefault(p['robot_id'],[]).append(d['id'])
            for rid,ids in claims.items():
                if len(ids)>1:
                    put('conflict:'+rid+':'+','.join(sorted(ids)),'COORDINATION',rid+' 跨小队候选资源冲突',ids,'多个待确认提案选择同一机器人；候选提案尚不占用资源。',{'robot_id':rid},priority='HIGH')
            for key,d in old.items():
                # Source operations remain authoritative, including actions made in a squad.
                if key not in seen and d['kind'] in ('REPAIR','DISPATCH','MANUAL','COORDINATION','DISPATCH_REVIEW') and d['status'] not in ('COMPLETED','REJECTED','CANCELLED','EXECUTION_FAILED'):
                    related=[x for x in details if x['id'] in d['squad_ids']]
                    if related and (all(x['status']=='RESOLVED' for x in related) or (d['kind']=='REPAIR' and all((x['verification'] or {}).get('device_recovered') for x in related))): status='COMPLETED'
                    elif d['kind']=='REPAIR':
                        source=next((p for x in related for p in x['decisions'] if p['id']==d['target']['id']),None)
                        status='APPROVED' if source and source['status']=='APPROVED' else 'CANCELLED'
                        if any(c['status']=='APPLIED' for x in related for c in x['commands']): status='PENDING_VERIFICATION'
                        if related and any(x['status']=='BLOCKED' for x in related): status='BLOCKED'
                        if source and source['status']=='REJECTED': status='REJECTED'
                    elif d['kind']=='DISPATCH':
                        task=s.engine.state['tasks'].get(d['target']['task_id'])
                        completed=any((x['verification'] or {}).get('business_recovered') for x in related)
                        status='COMPLETED' if completed else 'EXECUTING' if task and task['assigned_robot']==d['target']['robot_id'] and task['status'] in ('ASSIGNED','IN_PROGRESS') else 'CANCELLED'
                    else: status='COMPLETED' if d['kind']=='COORDINATION' else 'CANCELLED'
                    if status!=d['status']:
                        d['status']=status; d['version']+=1
                        d['history'].append({'at':time.time(),'actor':'SYSTEM','action':status,'reason':'；'.join(x['reason'] for x in related if x.get('reason')) or None,'version':d['version']})
                        self.save(d)
        return details

    def snapshot(self):
        details=self.sync()
        decisions=self.rows('leader_decisions',self.server.run_id)
        decisions.sort(key=lambda d: ({'HIGH':0,'MEDIUM':1,'LOW':2}[d['priority']],d['created_at']))
        live=[d for d in details if d['status'] not in ('CANCELLED','RESOLVED')]
        def is_executing(d):
            captured=d['incident']['evidence'].get('replacement_task')
            task=self.server.engine.state['tasks'].get(captured['id']) if captured else None
            return d['status'] not in ('BLOCKED','RESOLVED','CANCELLED') and (d['status'] in ('INVESTIGATING','EXECUTING','VERIFYING') or bool(task and task['status'] in ('ASSIGNED','IN_PROGRESS')))
        squads=[dict(executing=is_executing(d),id=d['id'],robot_id=d['incident']['robot_id'],status=d['status'],reason=d['reason'],fault_event_id=d['incident']['source_event_id'],fault_tick=d['incident']['fault_tick'],latest=d['comments'][-1]['text'] if d['comments'] else '等待调查',verification=d['verification']) for d in details]
        return dict(run_id=self.server.run_id,tick=self.server.engine.state['sim']['tick'],updated_at=time.time(),metrics={'intervention':sum(d['status']=='BLOCKED' for d in live),'decisions':sum(d['status'] in PENDING for d in decisions),'executing':sum(is_executing(d) for d in live),'completed':sum(d['status']=='RESOLVED' for d in details)},squads=squads,fault_events=[dict(id=d['incident']['source_event_id'],robot_id=d['incident']['robot_id'],tick=d['incident']['fault_tick'],squad_id=d['id']) for d in details],decisions=[project(self,d) for d in decisions],commands=self.rows('leader_commands',self.server.run_id),coordination_tasks=self.rows('leader_coordination_tasks',self.server.run_id),agent_runs=[dict(id=r[0],task_id=r[1],status=r[2],**json.loads(r[3])) for r in self.conn.execute('SELECT id,task_id,status,body FROM leader_agent_runs WHERE run_id=?',(self.server.run_id,))])

    def act(self,did,body):
        self.sync()
        d=next((d for d in self.rows('leader_decisions',self.server.run_id) if d['id']==did),None)
        if not d: raise ValueError('决策不属于当前运行')
        if any(h.get('client_id')==body['client_id'] for h in d['history']): return d
        if d['version']!=body['version'] or (d['status'] not in PENDING and not (body['action']=='ANALYZE' and d['status'] in ('REJECTED','EXECUTION_FAILED','BLOCKED'))): raise ValueError('决策已变化，请刷新后重试')
        action=body['action']; s=self.server
        if action=='REJECT' and not body.get('reason','').strip(): raise ValueError('驳回必须填写原因')
        if action=='ANALYZE' and not body.get('question','').strip(): raise ValueError('请输入补充分析问题')
        sid=d['squad_ids'][0]
        result=None
        if action=='APPROVE':
            if d['kind']=='REPAIR':
                t=d['target']; command=s.squad_decisions.approve(sid,t['id'],t['version'],True,'local-operator')
                result=command
                status='APPROVED'
            elif d['kind']=='DISPATCH':
                t=d['target']; candidate=s.squad_chat.candidates(sid,s.engine)
                if candidate['reason'] or not any(c['robot_id']==t['robot_id'] for c in candidate['candidates']): raise ValueError('指定机器人或任务已不可用，请重新分析')
                status='APPROVED'
            else:
                # Approval dispatches analysis requests, never equipment instructions.
                result=self.coordinate(d['squad_ids'],d['title'],body['client_id'])
                status='PENDING_EVALUATION'
        elif action=='REJECT':
            if d['kind']=='DISPATCH':
                with self.conn:
                    self.conn.execute("UPDATE squad_dispatch_proposals SET status='REJECTED' WHERE id=? AND status='PROPOSED'",(d['target']['id'],))
            if d['kind']=='REPAIR': s.squad_decisions.approve(sid,d['target']['id'],d['target']['version'],False,'local-operator')
            status='REJECTED'
        elif action=='DEFER': status='DEFERRED'
        else:
            result=self.coordinate(d['squad_ids'],'补充分析：'+body.get('question',d['title']),body['client_id']); status=d['status'] if d['status'] in ('REJECTED','EXECUTION_FAILED','BLOCKED') else 'PENDING_EVALUATION'
            d['plan_version']=d.get('plan_version',1)+1
        with self.conn:
            d['status']=status;d['version']+=1
            d['history'].append(dict(at=time.time(),actor='local-operator',action=action,client_id=body['client_id'],result=result,reason=body.get('reason'),question=body.get('question'),version=d['version']))
            self.save(d)
        return d

    def execute(self, did, body):
        self.sync()
        d=next((x for x in self.rows('leader_decisions',self.server.run_id) if x['id']==did),None)
        if not d: raise ValueError('决策不属于当前运行')
        if any(h.get('client_id')==body['client_id'] for h in d['history']): return project(self,d)
        if d['version']!=body['version'] or d['status']!='APPROVED': raise ValueError('仅可执行当前已批准版本')
        s=self.server; t=d['target']; sid=d['squad_ids'][0]
        try:
            if d['kind']=='REPAIR':
                commands=s.squads.detail(sid)['commands']
                command=next(c for c in commands if c['status']=='PENDING')
                s.engine,result=s.squad_decisions.execute(command['id'],s.engine,s.run_id)
                status='PENDING_VERIFICATION'
            elif d['kind']=='DISPATCH':
                s.engine,result=s.squad_chat.confirm(sid,t['id'],t['version'],s.engine)
                status='EXECUTING'
            else: raise ValueError('该事项不支持设备或任务执行')
        except (ValueError, StopIteration) as e:
            with self.conn:
                d.update(status='EXECUTION_FAILED',version=d['version']+1)
                d['history'].append(dict(at=time.time(),actor='RULE_ENGINE',action='EXECUTION_FAILED',reason=str(e) or '源命令不可用',client_id=body['client_id'],version=d['version']))
                self.save(d)
            raise ValueError(str(e) or '源命令不可用')
        with self.conn:
            d.update(status=status,version=d['version']+1)
            d['history'].append(dict(at=time.time(),actor='SIMULATION_ENGINE',action='EXECUTE',result=result,client_id=body['client_id'],version=d['version']))
            self.save(d)
        return project(self,d)

    def coordinate(self,ids,question,key):
        s=self.server
        task=dict(id=key,status='RUNNING',scope='ANALYSIS_ONLY',squad_ids=ids,created_at=time.time(),summary=question)
        with self.conn:
            self.conn.execute('INSERT OR IGNORE INTO leader_coordination_tasks VALUES(?,?,?)',(key,s.run_id,json.dumps(task)))
            for sid in ids:
                detail=s.squads.detail(sid)
                s.squad_chat.message(detail,'INCIDENT_LEADER','COORDINATION_REQUEST','全局队长请求分析：'+question,s.engine.state['sim']['tick'],'coord:'+key,payload={'coordination_id':key})
                findings='；'.join(t['result']['summary'] for t in detail['tasks'] if t.get('result')) or '调查尚未完成'
                s.squad_chat.message(detail,'FLEET','COORDINATION_RESULT','当前证据：'+findings+'。实际任务指派须独立确认。',s.engine.state['sim']['tick'],'coord-result:'+key)
            task.update(status='COMPLETED',completed_at=time.time(),summary='已向关联小队派发分析请求并取得规则证据；没有执行设备控制。')
            self.conn.execute('UPDATE leader_coordination_tasks SET body=? WHERE id=?',(json.dumps(task),key))
        return task

    def submit(self, body):
        run=self.server.run_id
        old=next((c for c in self.rows('leader_commands',run) if c['client_id']==body['client_id']),None)
        if old: return old
        if not body['question'].strip(): raise ValueError('请输入问题或协调请求')
        c=dict(id=identifier('LC-'),client_id=body['client_id'],run_id=run,question=body['question'].strip(),status='QUEUED',intent='PENDING',squad_ids=body.get('squad_ids') or [],requested_squad_ids=body.get('squad_ids'),created_at=time.time(),agent_run_id=identifier('AR-'))
        with self.conn:
            self.conn.execute('INSERT INTO leader_commands VALUES(?,?,?,?)',(c['id'],run,c['client_id'],json.dumps(c)))
            self.conn.execute('INSERT INTO leader_agent_runs VALUES(?,?,?,?,?)',(c['agent_run_id'],run,c['id'],'QUEUED',json.dumps({'accepted_at':c['created_at'],'mode':'RULES'})))
        return c

    def poll(self):
        if not self._poll_lock.acquire(blocking=False): return
        try:
            self._poll_one()
        finally:
            self._poll_lock.release()

    def _poll_one(self):
        for c in self.rows('leader_commands',self.server.run_id):
            if c['status'] not in ('QUEUED','RUNNING'): continue
            try:
                if time.time()-c['created_at']>30:
                    raise TimeoutError('分析任务等待超过 30 秒；未执行设备操作')
                self.command(dict(client_id=c['client_id'],question=c['question'],squad_ids=c.get('requested_squad_ids')),resume=True)
            except Exception as e:
                c.update(status='TIMED_OUT' if isinstance(e,TimeoutError) else 'FAILED',error=str(e),completed_at=time.time())
                with self.conn:
                    self.conn.execute('UPDATE leader_commands SET body=? WHERE id=?',(json.dumps(c),c['id']))
                    self.conn.execute('UPDATE leader_agent_runs SET status=? WHERE id=?',(c['status'],c['agent_run_id']))
            break  # Bound analysis work per maintenance cycle.

    def command(self,body,resume=False):
        s=self.server
        existing=next((c for c in self.rows('leader_commands',s.run_id) if c['client_id']==body['client_id']),None)
        if existing and not resume:return existing
        snap=self.snapshot(); question=body['question']; now=time.time()
        ids=body.get('squad_ids') or [x['id'] for x in snap['squads'] if x['status'] not in ('RESOLVED','CANCELLED')]
        valid={x['id'] for x in snap['squads'] if x['status'] not in ('RESOLVED','CANCELLED')}
        if not set(ids)<=valid: raise ValueError('关联小队已结束或属于旧运行')
        robot_ids=re.findall(r'R\d+',question.upper())
        if robot_ids: ids=[x['id'] for x in snap['squads'] if x['id'] in ids and x['robot_id'] in robot_ids]
        intent='COORDINATE' if any(w in question for w in ('协调','派发','发起')) else 'RISK' if any(w in question for w in ('风险','冲突','超时')) else 'FEASIBILITY' if len(robot_ids)>=2 else 'SUMMARY'
        c=dict(id=identifier('LC-'),client_id=body['client_id'],run_id=s.run_id,question=question,status='RUNNING',intent=intent,squad_ids=ids,created_at=now,agent_run_id=identifier('AR-'))
        # Persist accepted execution separately from its result.
        if existing:
            c.update(id=existing['id'],agent_run_id=existing['agent_run_id'],created_at=existing['created_at'])
        with self.conn:
            self.conn.execute('INSERT INTO leader_commands VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body',(c['id'],s.run_id,c['client_id'],json.dumps(c)))
            self.conn.execute('INSERT INTO leader_agent_runs VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status,body=excluded.body',(c['agent_run_id'],s.run_id,c['id'],'RUNNING',json.dumps({'started_at':now,'mode':'RULES'})))
        try:
            selected=[d for d in snap['decisions'] if set(d['squad_ids']) & set(ids) and d['status'] in PENDING]
            c['analysis']=[f"活跃小队 {sum(x['status'] not in ('RESOLVED','CANCELLED') for x in snap['squads'])} 个；待介入 {snap['metrics']['intervention']} 个；待决策 {snap['metrics']['decisions']} 项。"]
            c['analysis'] += [d['title']+'：'+d['description'] for d in selected]
            if intent=='RISK':
                for x in snap['squads']:
                    if x['id'] not in ids: continue
                    robot=s.engine.state['robots'].get(x['robot_id'])
                    if robot and (robot['battery']<=20 or robot['load']['current']):
                        c['analysis'].append(f"{robot['id']}：电量 {robot['battery']:.0f}%，载荷 {robot['load']['current']}；需核实供电与载荷交接。")
                    c['analysis'].append(f"{x['robot_id']} 故障距当前 {snap['tick']-x['fault_tick']} Tick；当前 {x['status']}。")
            if intent=='FEASIBILITY' and len(robot_ids)>=2:
                for sid in ids:
                    candidates=s.squad_chat.candidates(sid,s.engine)
                    match=next((x for x in candidates['candidates'] if x['robot_id']==robot_ids[-1]),None)
                    c['analysis'].append(f"{robot_ids[-1]} 当前候选评估："+(json.dumps(match,ensure_ascii=False) if match else candidates['reason'] or '当前不可用')+'；需通过独立提案确认执行。')
            if intent=='COORDINATE':
                if not ids: raise ValueError('没有符合条件的活跃小队')
                c['coordination_task']=self.coordinate(ids,question,c['id'])
            c['decision_ids']=[d['id'] for d in selected];c['status']='SUCCEEDED'
        except Exception as e:
            c['status']='FAILED';c['error']=str(e)
        c['completed_at']=time.time()
        with self.conn:
            self.conn.execute('UPDATE leader_commands SET body=? WHERE id=?',(json.dumps(c),c['id']))
            self.conn.execute('UPDATE leader_agent_runs SET status=?,body=? WHERE id=?',(c['status'],json.dumps({'started_at':now,'completed_at':c['completed_at'],'mode':'RULES'}),c['agent_run_id']))
        return c
