"""Event-backed robot messages and human-confirmed replacement dispatch.

All mutation methods run on TwinServer's event loop without awaits. Engine writes
are prepared on a clone and installed by the caller only after the DB commits.
"""
from __future__ import annotations

import json
import math
import re
import time
from copy import deepcopy

from .store import SquadStore, identifier
from ..sim.astar import astar, to_cell
from ..sim.engine import TH


class SquadChat:
    def __init__(self, store: SquadStore):
        self.store = store
        self.conn = store.conn
        self.unverified_run = None

    def _detail(self, sid: str, *, writable=False) -> dict:
        d = self.store.detail(sid)
        if not d:
            raise KeyError(sid)
        if writable and (d['run_id'] != self.store.active_run or d['status'] in ('CANCELLED', 'RESOLVED')):
            raise ValueError('旧运行或已结束的小队只读')
        return d

    def _decode(self, row: dict) -> dict:
        return {**row, 'payload': json.loads(row['payload'])}

    def message(self, d: dict, sender: str, kind: str, text: str, tick: int, key: str,
                *, robot_id=None, task_id=None, source_event_id=None, reply_to=None, payload=None) -> dict:
        old = self.store._rows('SELECT * FROM squad_messages WHERE squad_id=? AND dedup_key=?', (d['id'], key))
        if old:
            return self._decode(old[0])
        now = time.time()
        mid = identifier('MSG-')
        sender_type = 'ROBOT' if robot_id and sender == robot_id else 'USER' if sender == 'OPERATOR' else 'AGENT'
        body = payload or {}
        sequence = self.conn.execute('INSERT INTO squad_events(run_id,squad_id,type,created_at,payload) VALUES(?,?,?,?,?)',
                                     (d['run_id'], d['id'], 'MESSAGE_CREATED', now, '{}')).lastrowid
        self.conn.execute('INSERT INTO squad_messages VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                          (mid, sequence, d['run_id'], d['id'], sender_type, sender, kind, text, json.dumps(body),
                           robot_id, task_id, source_event_id, reply_to, now, tick, key))
        message = self._decode(self.store._rows('SELECT * FROM squad_messages WHERE id=?', (mid,))[0])
        self.conn.execute('UPDATE squad_events SET payload=? WHERE sequence=?', (json.dumps({'message': message}), sequence))
        return message

    def messages(self, sid: str, before=0, after=0, limit=50) -> dict:
        self._detail(sid)
        rows = self.store._rows('SELECT * FROM squad_messages WHERE squad_id=? AND sequence>? '
                               + ('AND sequence<? ' if before else '') + 'ORDER BY sequence DESC LIMIT ?',
                               (sid, after, before, limit + 1) if before else (sid, after, limit + 1))
        return {'messages': [self._decode(r) for r in reversed(rows[:limit])], 'has_more': len(rows) > limit}

    def activate_run(self, run_id: str) -> None:
        with self.conn:
            self.conn.execute("UPDATE squad_dispatch_proposals SET status='CANCELLED' WHERE run_id<>? AND status='PROPOSED'", (run_id,))

    def consume(self, run_id: str, events: list[dict]) -> None:
        if not events:
            return
        details = [self.store.detail(s['id']) for s in self.store.list_squads(run_id)]
        with self.conn:
            for event in events:
                kind, rid, tid = event['type'], event.get('robot_id'), event.get('task_id')
                for d in details:
                    incident = d['incident']
                    captured = incident['evidence']
                    replacement = captured.get('replacement_task')
                    replacement_id = replacement['id'] if replacement else None
                    message = None
                    data = {'bubble': True, 'event_type': kind}
                    if kind == 'ROBOT_OFFLINE' and event['id'] == incident['source_event_id']:
                        before = captured.get('robot_before', {})
                        load = before.get('load', {}).get('current', 0)
                        original = captured.get('original_task')
                        message = (f"我已离线，当前载荷 {load}。" +
                                   (f"任务 {original['id']} 中断：{original['source']} → {original['destination']}。" if original else '本次没有运输任务。') +
                                   ('尚未取货，等待小队处理。' if original and not load else '载荷交接需要人工处理。' if load else ''))
                        data['position'] = before.get('position')
                    elif kind == 'ROBOT_ONLINE' and incident.get('recovery') and event['id'] == incident['recovery']['id']:
                        message = '设备已上线，恢复结果以小队验证为准。'
                    elif tid and tid == replacement_id:
                        if kind == 'TASK_ASSIGNED':
                            message = f"已接到 {tid}：{replacement['source']} → {replacement['destination']}。暂停时等待仿真继续运行。"
                        elif kind == 'TASK_STARTED':
                            message = f"已在 {replacement['source']} 取货，下一站 {replacement['destination']}。"
                        elif kind == 'TASK_COMPLETED':
                            message = f"已送达 {replacement['destination']}，任务 {tid} 完成。"
                    if message:
                        self.message(d, rid or 'SYSTEM', 'EVENT', message, event['tick'], 'event:' + event['id'],
                                     robot_id=rid, task_id=tid or replacement_id, source_event_id=event['id'], payload=data)
                    if kind == 'ROBOT_OFFLINE' and replacement_id:
                        interrupted = (event.get('payload') or {}).get('original_task')
                        if interrupted and interrupted['id'] == replacement_id:
                            related = next((x['id'] for x in details if x['incident']['source_event_id'] == event['id']), None)
                            self.message(d, 'INCIDENT_LEADER', 'INTERRUPTED', f"承接机器人 {rid} 再次故障，任务 {replacement_id} 中断，需查看新的故障小队。",
                                         event['tick'], 'interrupted:' + event['id'], robot_id=rid, task_id=replacement_id,
                                         source_event_id=event['id'], payload={'related_squad_id': related})

    def project_comments(self) -> None:
        # Durable deduplication allows replay after a failed maintenance cycle.
        rows = self.store._rows("""SELECT c.*,s.run_id,e.type,e.payload FROM squad_comments c
            JOIN squads s ON s.id=c.squad_id JOIN squad_events e ON e.sequence=c.event_sequence
            LEFT JOIN squad_messages m ON m.squad_id=c.squad_id AND m.dedup_key='comment:'||c.event_sequence
            WHERE m.id IS NULL AND s.run_id=? ORDER BY c.event_sequence LIMIT 200""", (self.store.active_run,))
        with self.conn:
            for c in rows:
                payload = json.loads(c['payload'])
                author = payload.get('role', 'INCIDENT_LEADER')
                text = c['text']
                if c['type'] == 'TASK_COMPLETED' and payload.get('task_id'):
                    task = self.store._rows('SELECT role,result FROM squad_tasks WHERE id=?', (payload['task_id'],))
                    if task and task[0]['result']:
                        author = task[0]['role']
                        text = json.loads(task[0]['result'])['summary']
                self.message({'id': c['squad_id'], 'run_id': c['run_id']}, author, 'PROGRESS', text,
                             payload.get('tick', 0), 'comment:' + str(c['event_sequence']), payload={'event_type': c['type'], **payload})

    def post(self, sid: str, state: dict, body: dict) -> dict:
        d = self._detail(sid, writable=True)
        key = 'client:' + body['client_message_id']
        old = self.store._rows('SELECT * FROM squad_messages WHERE squad_id=? AND dedup_key=?', (sid, key))
        if old:
            return self._decode(old[0])
        rid = body.get('target_robot_id')
        robot = state['robots'].get(rid) if rid else None
        if rid and not robot:
            raise ValueError('机器人不存在')
        kind, action = body['kind'], body.get('action')
        if kind == 'QUERY' and (not robot or action not in ('QUERY_STATUS', 'QUERY_TASK')):
            raise ValueError('请选择机器人和支持的查询操作')
        text = body.get('text', '').strip()
        if kind in ('TEXT', 'REVIEW') and not text:
            raise ValueError('消息不能为空')
        if kind == 'QUERY':
            text = f"@{rid} " + ('查询状态' if action == 'QUERY_STATUS' else '查询任务')
        tick = state['sim']['tick']
        with self.conn:
            sent = self.message(d, 'OPERATOR', kind, text, tick, key, payload={'mentions': [rid] if rid else list(dict.fromkeys(r for r in re.findall(r'@(R\d+)\b', text) if r in state['robots'])), 'action': action})
            if kind == 'REVIEW':
                self.message(d, 'SYSTEM', 'REVIEW_RECORDED', '人工核实结果已记录，设备恢复仍需独立审批与验证。', tick, 'review:' + sent['id'], reply_to=sent['id'])
            mention = re.match(r'@(Leader|Robot|Fleet)\b', text, re.I) if kind == 'TEXT' else None
            if mention:
                role = {'leader': 'INCIDENT_LEADER', 'robot': 'ROBOT', 'fleet': 'FLEET'}[mention[1].lower()]
                r = state['robots'].get(d['incident']['robot_id'])
                findings = [t['result']['summary'] for t in d['tasks'] if t.get('result') and (role == 'INCIDENT_LEADER' or t['role'] == role)]
                summary = '；'.join(findings) or '调查尚未完成，请等待调查结果。'
                current = f"{r['id']} 当前 {r['fsm']}，电量 {r['battery']:.0f}%，载荷 {r['load']['current']}。" if r else ''
                self.message(d, role, 'AGENT_REPLY', current + summary + (' 当前阻塞原因：' + d['reason'] if d.get('reason') else '') + '（基于当前故障上下文的规则分析）', tick, 'agent:' + sent['id'], reply_to=sent['id'], payload={'context': {'squad_id': sid, 'fault_event_id': d['incident']['source_event_id']}})
            if kind == 'QUERY':
                task = state['tasks'].get(robot['current_task_id'])
                reply = (f"状态 {robot['fsm']}，电量 {robot['battery']:.0f}%，载荷 {robot['load']['current']}，F{robot['floor']}。" if action == 'QUERY_STATUS'
                         else f"当前任务 {task['id']}：{task['source']} → {task['destination']}，{task['status']}。" if task else '当前没有执行中的运输任务。')
                self.message(d, rid, 'QUERY_REPLY', reply, tick, 'reply:' + sent['id'], robot_id=rid,
                             reply_to=sent['id'], payload={'snapshot': deepcopy(robot if action == 'QUERY_STATUS' else task)})
        return sent

    def candidates(self, sid: str, engine) -> dict:
        d = self._detail(sid)
        captured = d['incident']['evidence']
        replacement = captured.get('replacement_task')
        task = engine.state['tasks'].get(replacement['id']) if replacement and d['run_id'] == self.store.active_run else None
        reason = None
        if d['run_id'] != self.store.active_run or d['status'] in ('RESOLVED', 'CANCELLED'):
            reason = '旧运行或已结束的小队只读'
        elif not replacement:
            reason = '本次无关联任务，仅处理设备恢复'
        elif not task or task['status'] != 'WAITING' or not task.get('dispatch_hold'):
            reason = '任务已分配、结束或由自动调度管理'
        elif captured.get('robot_before', {}).get('load', {}).get('current', 0):
            reason = '载货故障，需要人工处理载荷交接，不能再次取货'
        elif not d['investigation_complete']:
            reason = '等待 Robot 与 Fleet 调查完成'
        proposals = self.store._rows('SELECT * FROM squad_dispatch_proposals WHERE squad_id=? ORDER BY version DESC LIMIT 1', (sid,))
        proposal = {**proposals[0], 'candidates': json.loads(proposals[0]['candidates'])} if proposals else None
        result = {'task': deepcopy(task or replacement), 'candidates': [], 'unavailable': [], 'reason': reason,
                  'proposal': proposal, 'tick': engine.state['sim']['tick'], 'run_id': self.store.active_run}
        if reason:
            return result
        eligible = []
        for r in engine.state['robots'].values():
            why = self._unavailable(engine, r, task)
            if why:
                result['unavailable'].append({'robot_id': r['id'], 'reason': why})
            else:
                eligible.append(r)
        ranked, _ = engine.rank_candidates(task, eligible)
        result['candidates'] = ranked
        if not ranked:
            result['reason'] = '没有可用机器人，任务继续等待指派'
        return result

    def _unavailable(self, engine, r, task):
        if r['fsm'] != 'IDLE' or r['status'] in ('OFFLINE', 'ERROR') or r['current_task_id']:
            return '离线或正在执行其他任务'
        if r['load']['current'] or r['lift_id'] or r['lift_stage']:
            return '载货或占用货梯'
        if r['battery'] <= TH['BATTERY_WARNING']:
            return '电量不足'
        if r['load']['capacity'] < task['load_units']:
            return '载荷容量不足'
        source, dest = engine.loc.get(task['source']), engine.loc.get(task['destination'])
        if not source or not dest:
            return '任务位置无效'
        sf, df = source.get('floor', 1), dest.get('floor', 1)
        if r['floor'] == sf and astar(engine.grids[sf], to_cell(r['position'][0], r['position'][2]), to_cell(*source['access_point']), blocked=engine._blocked_cells(r['id'], sf)) is None:
            return '当前无法到达取货点'
        if sf == df and astar(engine.grids[sf], to_cell(*source['access_point']), to_cell(*dest['access_point']), blocked=engine._blocked_cells(r['id'], sf)) is None:
            return '当前运输路线不可达'
        if r['floor'] != sf or sf != df:
            if not any(not engine.state['lifts'][l['id']]['fault'] and engine.lift_cost(r, l) < math.inf for l in engine.layout['lifts']):
                return '没有可用跨楼层货梯'
        return None

    def propose(self, sid: str, engine, rid: str | None, client_id: str, *, automatic=False, on_proposed=None) -> dict:
        d = self._detail(sid, writable=True)
        existing = self.store._rows('SELECT * FROM squad_dispatch_proposals WHERE squad_id=? AND client_message_id=?', (sid, client_id))
        if existing:
            return {**existing[0], 'candidates': json.loads(existing[0]['candidates'])}
        result = self.candidates(sid, engine)
        if result['reason']:
            raise ValueError(result['reason'])
        rid = rid or result['candidates'][0]['robot_id']
        if self.unverified_run == d['run_id'] and d['incident']['robot_id'] == 'R07':
            raise ValueError('实时状态缺失，暂缓指派')
        if rid not in [c['robot_id'] for c in result['candidates']]:
            raise ValueError('机器人当前不可用，请刷新候选')
        pid = identifier('DP-')
        version = (result['proposal']['version'] if result['proposal'] else 0) + 1
        with self.conn:
            self.conn.execute("UPDATE squad_dispatch_proposals SET status='SUPERSEDED' WHERE squad_id=? AND status='PROPOSED'", (sid,))
            self.conn.execute('INSERT INTO squad_dispatch_proposals VALUES(?,?,?,?,?,?,?,?,?,?)',
                              (pid, sid, d['run_id'], result['task']['id'], rid, version, 'PROPOSED', json.dumps(result['candidates']), result['tick'], client_id))
            if not automatic:
                self.message(d, 'OPERATOR', 'DISPATCH_REQUEST', f"@{rid} 请求指派替代任务 {result['task']['id']}，等待确认。", result['tick'], 'request:' + client_id, payload={'mentions': [rid]})
            self.message(d, 'INCIDENT_LEADER', 'DISPATCH_PROPOSAL', f"建议由 @{rid} 接替 {result['task']['id']}。请确认指派；推荐不占用机器人。", result['tick'], 'proposal:' + pid,
                         task_id=result['task']['id'], payload={'proposal_id': pid, 'version': version, 'mentions': [rid], 'candidates': result['candidates']})
            if on_proposed is not None:
                on_proposed(pid, version)
        return self.candidates(sid, engine)['proposal']

    def recommend(self, engine, skip=None) -> None:
        # A single initial recommendation; refresh/change is explicit, not a stream of proposals.
        rows = self.store._rows("""SELECT s.id FROM squads s LEFT JOIN squad_dispatch_proposals p ON p.squad_id=s.id
            WHERE s.run_id=? AND s.status NOT IN ('CANCELLED','RESOLVED') AND p.id IS NULL""", (self.store.active_run,))
        for row in rows:
            if row['id'] == skip:
                continue
            result = self.candidates(row['id'], engine)
            task = result['task']
            if not task or not task.get('dispatch_hold'):
                continue
            if not result['reason']:
                self.propose(row['id'], engine, None, 'auto:' + task['id'], automatic=True)
            else:
                d = self._detail(row['id'])
                with self.conn:
                    self.message(d, 'FLEET', 'DISPATCH_WAITING', result['reason'], result['tick'], 'waiting:' + result['reason'], task_id=task['id'])

    def confirm(self, sid: str, pid: str, version: int, engine):
        d = self._detail(sid)
        if d['run_id'] != self.store.active_run:
            raise ValueError('旧运行的小队只读')
        proposals = self.store._rows('SELECT * FROM squad_dispatch_proposals WHERE id=? AND squad_id=? AND version=?', (pid, sid, version))
        if not proposals:
            raise ValueError('提案或版本不匹配')
        proposal = proposals[0]
        commands = self.store._rows('SELECT * FROM squad_dispatch_commands WHERE proposal_id=?', (pid,))
        if commands:
            return engine, commands[0]
        self._detail(sid, writable=True)
        if proposal['status'] != 'PROPOSED':
            raise ValueError('提案已失效，请刷新候选')
        result = self.candidates(sid, engine)
        chosen = next((c for c in result['candidates'] if c['robot_id'] == proposal['robot_id']), None)
        if result['reason'] or not chosen:
            why = result['reason'] or '推荐机器人已不可用，请重新选择'
            with self.conn:
                self.conn.execute("UPDATE squad_dispatch_proposals SET status='REJECTED' WHERE id=?", (pid,))
                self.message(d, 'INCIDENT_LEADER', 'DISPATCH_REJECTED', why, result['tick'], 'reject:' + pid)
            raise ValueError(why)
        candidate = engine.clone()
        candidate.new_events = deepcopy(engine.new_events)
        task = candidate.state['tasks'][proposal['task_id']]
        robot = candidate.state['robots'][proposal['robot_id']]
        cands, lifts = candidate.rank_candidates(task, [candidate.state['robots'][c['robot_id']] for c in result['candidates']])
        cid = identifier('DC-')
        candidate.assign_task(task, robot, cands, lifts, command_id=cid)
        task.update(dispatch_hold=False, dispatch_hold_reason=None)
        event = candidate.new_events[-1]
        receipt = {'task_id': task['id'], 'robot_id': robot['id'], 'event_id': event['id'], 'run_id': d['run_id'], 'tick': result['tick']}
        with self.conn:
            self.conn.execute('INSERT INTO squad_dispatch_commands VALUES(?,?,?,?,?,?,?)', (cid, pid, sid, d['run_id'], 'APPLIED', json.dumps(receipt), result['tick']))
            self.conn.execute("UPDATE squad_dispatch_proposals SET status='APPLIED' WHERE id=?", (pid,))
            self.message(d, 'OPERATOR', 'DISPATCH_CONFIRMED', f"确认 @{robot['id']} 执行 {task['id']}。", result['tick'], 'confirm:' + pid,
                         task_id=task['id'], payload={'command_id': cid, 'mentions': [robot['id']], 'receipt': receipt})
        return candidate, self.store._rows('SELECT * FROM squad_dispatch_commands WHERE id=?', (cid,))[0]
