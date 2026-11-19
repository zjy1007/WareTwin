from __future__ import annotations

import json
import time
from .store import SquadStore


class Verifier:
    def __init__(self, store: SquadStore):
        self.store = store
        self.conn = store.conn

    def progress(self, squad_id: str) -> dict | None:
        row = self.conn.execute('SELECT progress FROM squad_verifications WHERE squad_id=?', (squad_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def observe(self, state: dict) -> None:
        tick = state['sim']['tick']
        for squad in self.store.list_squads(self.store.active_run):
            if squad['status'] in ('CANCELLED', 'RESOLVED'):
                continue
            incident = self.store._rows('SELECT * FROM squad_incidents WHERE id=?', (squad['incident_id'],))[0]
            captured = json.loads(incident['evidence'])
            replacement = captured.get('replacement_task')
            p = self.progress(squad['id']) or {'device_recovered': False, 'business_recovered': replacement is None,
                    'business_applicable': replacement is not None, 'stable_ticks': 0, 'last_tick': None,
                    'device_deadline': None, 'business_deadline': squad['fault_tick'] + 6000,
                    'device_evidence': None, 'business_evidence': None, 'blocked_kind': None}
            if replacement and replacement.get('dispatch_policy') == 'SQUAD_CONFIRM':
                live = state['tasks'].get(replacement['id'])
                if 'business_started_tick' not in p:
                    p['business_started_tick'] = None
                    p['business_deadline'] = None
                if p['business_started_tick'] is None and live and live.get('assigned_tick') is not None:
                    p['business_started_tick'] = live['assigned_tick']
                    p['business_deadline'] = live['assigned_tick'] + 6000
                p['waiting_dispatch_ticks'] = (p['business_started_tick'] if p['business_started_tick'] is not None else tick) - squad['fault_tick']
            before = (p['device_recovered'], p['business_recovered'])
            if replacement and not p['business_recovered']:
                task = state['tasks'].get(replacement['id'])
                if task and task['status'] == 'COMPLETED':
                    p['business_recovered'] = True
                    p['business_evidence'] = {'run_id': squad['run_id'], 'tick': task['completed_tick'], 'task': dict(task)}
                if not p['business_recovered']:
                    completed = self.conn.execute('SELECT event FROM squad_task_completions WHERE run_id=? AND task_id=?', (squad['run_id'], replacement['id'])).fetchone()
                    if completed:
                        event = json.loads(completed[0])
                        p['business_recovered'] = True
                        p['business_evidence'] = {'run_id': squad['run_id'], 'tick': event['tick'], 'event': event, 'task_id': replacement['id']}
            command_rows = self.store._rows("SELECT * FROM squad_commands WHERE squad_id=? AND status='APPLIED'", (squad['id'],))
            reason = None
            if squad['status'] == 'VERIFYING' and command_rows:
                command = command_rows[-1]
                robot = state['robots'][squad['robot_id']]
                cycle = self.store._rows('SELECT * FROM squad_fault_cycles WHERE run_id=? AND robot_id=?', (squad['run_id'], squad['robot_id']))[0]
                if p['device_deadline'] is None:
                    p['device_deadline'] = command['applied_tick'] + 100
                fault = robot['fsm'] == 'OFFLINE' or cycle['cycle'] != command['cycle']
                clear = not fault and f"off-{squad['robot_id']}" not in state['alerts']
                if fault:
                    p['device_recovered'] = False
                    p['stable_ticks'] = 0
                    p['blocked_kind'] = 'REFAULT'
                    reason = '验证期间设备再次故障或故障周期变化，禁止自动重复恢复'
                elif not p['device_recovered']:
                    if clear and tick > command['applied_tick'] and tick != p['last_tick']:
                        p['stable_ticks'] = p['stable_ticks'] + 1 if p['last_tick'] == tick - 1 else 1
                    elif not clear:
                        p['stable_ticks'] = 0
                    if p['stable_ticks'] >= 10:
                        p['device_recovered'] = True
                        p['device_evidence'] = {'run_id': squad['run_id'], 'tick': tick, 'stable_ticks': p['stable_ticks'],
                                                'robot_id': squad['robot_id'], 'command_id': command['id'], 'receipt': json.loads(command['receipt'])}
                    elif tick >= p['device_deadline']:
                        p['blocked_kind'] = 'DEVICE_TIMEOUT'
                        reason = '设备验证超过 100 个仿真 Tick，尚未取得连续 10 Tick 稳定证据'
                if not reason and replacement and not p['business_recovered'] and p['business_deadline'] is not None and tick >= p['business_deadline']:
                    p['blocked_kind'] = 'BUSINESS_TIMEOUT'
                    reason = '替代任务在累计 6000 个运行 Tick 内未完成'
            if replacement and not p['business_recovered']:
                live = state['tasks'].get(replacement['id'])
                if live and live['status'] in ('TRANSFERRED', 'FAILED', 'CANCELLED') and p.get('blocked_kind') != 'BUSINESS_INTERRUPTED':
                    p['blocked_kind'] = 'BUSINESS_INTERRUPTED'
                    reason = '承接任务已中断，请查看关联的新故障小队；不能将原任务记为已完成'
            p['last_tick'] = tick
            with self.conn:
                self.conn.execute('INSERT OR REPLACE INTO squad_verifications VALUES(?,?)', (squad['id'], json.dumps(p)))
                if before != (p['device_recovered'], p['business_recovered']):
                    self.store._event(squad['run_id'], squad['id'], 'VERIFICATION_UPDATED', p, '设备恢复与任务恢复结果已分别更新', time.time())
                if reason:
                    self.conn.execute("UPDATE squads SET status='BLOCKED',reason=?,updated_at=? WHERE id=?", (reason, time.time(), squad['id']))
                    self.store._event(squad['run_id'], squad['id'], 'VERIFICATION_BLOCKED', p, reason, time.time())
                elif squad['status'] == 'VERIFYING' and p['device_recovered'] and p['business_recovered']:
                    self.conn.execute("UPDATE squads SET status='RESOLVED',reason=NULL,updated_at=? WHERE id=?", (time.time(), squad['id']))
                    self.store._event(squad['run_id'], squad['id'], 'SQUAD_RESOLVED', p, '设备稳定恢复及关联任务完成，闭环验证通过', time.time())

    def retry(self, squad_id: str, state: dict) -> None:
        d = self.store.detail(squad_id)
        if not d:
            raise KeyError(squad_id)
        p = self.progress(squad_id)
        if d['run_id'] != self.store.active_run or d['status'] != 'BLOCKED' or not p or p['blocked_kind'] not in ('DEVICE_TIMEOUT', 'BUSINESS_TIMEOUT'):
            raise ValueError('仅当前运行中验证超时的小队可重新验证；再故障须人工处理')
        tick = state['sim']['tick']
        p.update(blocked_kind=None, device_deadline=tick + 100, business_deadline=tick + 6000,
                 last_tick=tick, stable_ticks=0)
        with self.conn:
            self.conn.execute('UPDATE squad_verifications SET progress=? WHERE squad_id=?', (json.dumps(p), squad_id))
            self.conn.execute("UPDATE squads SET status='VERIFYING',reason=NULL WHERE id=?", (squad_id,))
            self.store._event(d['run_id'], squad_id, 'VERIFICATION_RETRIED', p, '人工重新验证，开启新的验证预算并保留已有结果', time.time())
