"""Versioned proposals and human-approved, loop-serialized simulation commands."""
from __future__ import annotations

import json
import time
from .store import SquadStore, identifier


class DecisionService:
    def __init__(self, store: SquadStore):
        self.store = store
        self.conn = store.conn

    def block(self, squad: dict, reason: str, now: float) -> None:
        self.conn.execute("UPDATE squads SET status='BLOCKED',reason=?,updated_at=? WHERE id=?", (reason, now, squad['id']))
        self.store._event(squad['run_id'], squad['id'], 'DECISION_BLOCKED', {}, reason, now)

    def propose(self, state: dict) -> None:
        now = time.time()
        for squad in self.store.list_squads(self.store.active_run):
            if squad['status'] != 'INVESTIGATING':
                continue
            detail = self.store.detail(squad['id'])
            if not detail['investigation_complete']:
                continue
            results = {t['role']: t['result'] for t in detail['tasks']}
            robot = state['robots'].get(squad['robot_id'])
            with self.conn:
                if not results['ROBOT']['safe_to_clear'] or not robot or robot['fsm'] != 'OFFLINE':
                    self.block(squad, '设备不满足空载故障恢复条件，请人工检查', now)
                    continue
                version = self.conn.execute('SELECT COALESCE(MAX(version),0)+1 FROM squad_decisions WHERE squad_id=?', (squad['id'],)).fetchone()[0]
                decision_id = identifier('DEC-')
                basis = {'task_ids': [t['id'] for t in detail['tasks']], 'results': results,
                         'summary': '仅解除仿真设备故障；替代任务继续由 Fleet Manager 调度，任务完成另行验证。'}
                self.conn.execute('INSERT INTO squad_decisions VALUES(?,?,?,?,?,?,?,?,?)',
                                  (decision_id, squad['id'], version, squad['run_id'], squad['cycle'], 'CLEAR_ROBOT_FAILURE', 'PROPOSED', json.dumps(basis), now))
                self.conn.execute("UPDATE squads SET status='WAITING_APPROVAL',reason=NULL,updated_at=? WHERE id=?", (now, squad['id']))
                self.store._event(squad['run_id'], squad['id'], 'DECISION_PROPOSED', {'decision_id': decision_id, 'version': version}, '两份调查已完成，等待人工批准解除仿真故障', now)

    def approve(self, squad_id: str, decision_id: str, version: int, approved: bool, actor: str) -> dict | None:
        now = time.time()
        detail = self.store.detail(squad_id)
        if detail is None:
            raise KeyError(squad_id)
        if detail['run_id'] != self.store.active_run:
            raise ValueError('旧运行方案不可审批或执行')
        rows = self.store._rows('SELECT * FROM squad_decisions WHERE id=? AND squad_id=? AND version=?', (decision_id, squad_id, version))
        if not rows:
            raise ValueError('方案 ID 或版本不匹配')
        latest = self.conn.execute('SELECT MAX(version) FROM squad_decisions WHERE squad_id=?', (squad_id,)).fetchone()[0]
        if version != latest:
            raise ValueError('方案已被新版本替代')
        existing = self.store._rows('SELECT * FROM squad_approvals WHERE decision_id=?', (decision_id,))
        if existing:
            if bool(existing[0]['approved']) != approved:
                raise ValueError('已审批方案不能改变审批结果')
            commands = self.store._rows('SELECT * FROM squad_commands WHERE decision_id=?', (decision_id,))
            return commands[0] if commands else None
        if detail['status'] != 'WAITING_APPROVAL':
            raise ValueError('小队当前不处于等待审批状态')
        with self.conn:
            self.conn.execute('INSERT INTO squad_approvals VALUES(?,?,?,?,?)', (decision_id, version, int(approved), actor, now))
            self.conn.execute('UPDATE squad_decisions SET status=? WHERE id=?', ('APPROVED' if approved else 'REJECTED', decision_id))
            if not approved:
                self.block(detail, '人工拒绝方案；可重新调查生成新版本', now)
                self.store._event(detail['run_id'], squad_id, 'APPROVAL_REJECTED', {'decision_id': decision_id, 'version': version, 'actor': actor}, '人工拒绝恢复方案', now)
                return None
            cid = identifier('CMD-')
            self.conn.execute('INSERT INTO squad_commands VALUES(?,?,?,?,?,?,?,NULL,NULL,?)',
                              (cid, decision_id, squad_id, detail['run_id'], detail['incident']['cycle'], decision_id + ':' + str(version), 'PENDING', now))
            self.conn.execute("UPDATE squads SET status='EXECUTING',updated_at=? WHERE id=?", (now, squad_id))
            self.store._event(detail['run_id'], squad_id, 'APPROVAL_GRANTED', {'decision_id': decision_id, 'version': version, 'actor': actor, 'command_id': cid}, '人工批准方案，已创建唯一恢复命令', now)
        return self.store._rows('SELECT * FROM squad_commands WHERE id=?', (cid,))[0]

    def execute(self, command_id: str, engine, run_id: str):
        """Called only on the engine event loop, with no await between checks and apply.

        Prepare the engine change on a clone, commit receipt, then install it before
        yielding. If the process dies in that gap the old run is isolated on restart.
        """
        rows = self.store._rows('SELECT * FROM squad_commands WHERE id=?', (command_id,))
        if not rows:
            raise KeyError(command_id)
        command = rows[0]
        if command['run_id'] != run_id or run_id != self.store.active_run:
            raise ValueError('命令属于旧运行，禁止执行')
        if command['status'] == 'APPLIED':
            return engine, command
        if command['status'] != 'PENDING':
            raise ValueError('命令状态不允许执行，需人工核实')
        detail = self.store.detail(command['squad_id'])
        decision = self.store._rows('SELECT * FROM squad_decisions WHERE id=?', (command['decision_id'],))[0]
        approval = self.store._rows('SELECT * FROM squad_approvals WHERE decision_id=?', (decision['id'],))
        cycle = self.store._rows('SELECT * FROM squad_fault_cycles WHERE run_id=? AND robot_id=?', (run_id, detail['incident']['robot_id']))
        robot = engine.state['robots'].get(detail['incident']['robot_id'])
        valid = (detail['status'] == 'EXECUTING' and decision['action'] == 'CLEAR_ROBOT_FAILURE'
                 and decision['status'] == 'APPROVED' and approval and approval[0]['approved']
                 and approval[0]['version'] == decision['version'] and cycle and cycle[0]['active']
                 and cycle[0]['cycle'] == command['cycle'] and robot and robot['fsm'] == 'OFFLINE'
                 and robot['load']['current'] == 0 and not robot['lift_id'] and not robot['lift_stage'])
        if not valid:
            with self.conn:
                self.conn.execute("UPDATE squad_commands SET status='REJECTED' WHERE id=?", (command_id,))
                self.block(detail, '命令前置条件已变化，未执行恢复；请重新调查或核实外部恢复', time.time())
            raise ValueError('命令前置条件已变化，拒绝执行')
        candidate = engine.clone()
        candidate.new_events = list(engine.new_events)
        candidate.clear_injection('ROBOT_FAILURE', robot['id'], command_id=command_id)
        online = next(e for e in reversed(candidate.new_events) if e['type'] == 'ROBOT_ONLINE' and e.get('robot_id') == robot['id'])
        receipt = {'command_id': command_id, 'run_id': run_id, 'cycle': command['cycle'],
                   'tick': candidate.state['sim']['tick'], 'event_id': online['id'], 'robot_id': robot['id']}
        with self.conn:
            self.conn.execute("UPDATE squad_commands SET status='APPLIED',applied_tick=?,receipt=? WHERE id=?", (receipt['tick'], json.dumps(receipt), command_id))
            self.conn.execute("UPDATE squads SET status='VERIFYING',updated_at=? WHERE id=?", (time.time(), detail['id']))
            self.store._event(run_id, detail['id'], 'COMMAND_APPLIED', receipt, '恢复命令已应用；设备与业务结果待验证', time.time())
        return candidate, self.store._rows('SELECT * FROM squad_commands WHERE id=?', (command_id,))[0]

    def reinvestigate(self, squad_id: str) -> None:
        detail = self.store.detail(squad_id)
        if not detail:
            raise KeyError(squad_id)
        if detail['run_id'] != self.store.active_run or detail['status'] != 'BLOCKED':
            raise ValueError('只能重新调查当前运行中阻塞的小队')
        if self.conn.execute("SELECT 1 FROM squad_commands WHERE squad_id=? AND status IN ('APPLIED','UNCERTAIN')", (squad_id,)).fetchone():
            raise ValueError('已应用或待核实命令不能重复恢复，请重新验证或人工核实')
        if detail['incident']['recovery']:
            raise ValueError('故障已由外部恢复，不再生成恢复方案')
        with self.conn:
            self.conn.execute("UPDATE squad_tasks SET status='PENDING',result=NULL,error=NULL,lease_token=NULL,lease_until=NULL,retry_generation=retry_generation+1,available_at=0 WHERE squad_id=?", (squad_id,))
            self.conn.execute("UPDATE squads SET status='INVESTIGATING',reason=NULL WHERE id=?", (squad_id,))
            self.store._event(detail['run_id'], squad_id, 'REINVESTIGATION_REQUESTED', {}, '人工要求重新调查；保留旧方案、审批和尝试', time.time())
