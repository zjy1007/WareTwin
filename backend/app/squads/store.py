from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any


def identifier(prefix: str) -> str:
    return prefix + uuid.uuid4().hex


class SquadStore:
    """All writes run synchronously on the server event loop in one transaction.

    No public method awaits or performs a tool call inside a transaction. Lease
    tokens fence late attempts; comments are never used to infer completion.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self.conn.executescript(Path(__file__).with_name("schema.sql").read_text())
        self.active_run = ""

    def _rows(self, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        cursor = self.conn.execute(sql, args)
        return [dict(zip([c[0] for c in cursor.description], row)) for row in cursor.fetchall()]

    def _event(self, run_id: str, squad_id: str, kind: str, payload: dict, text: str, now: float) -> None:
        seq = self.conn.execute(
            "INSERT INTO squad_events(run_id,squad_id,type,created_at,payload) VALUES(?,?,?,?,?)",
            (run_id, squad_id, kind, now, json.dumps(payload))).lastrowid
        self.conn.execute("INSERT INTO squad_comments VALUES(?,?,?,?,?,?)",
                          (identifier("C-"), squad_id, "INCIDENT_LEADER", now, text, seq))

    def _cancel_tasks(self, squad_id: str, now: float, reason: str) -> None:
        self.conn.execute("""UPDATE squad_attempts SET status='CANCELLED',finished_at=?,error=?
            WHERE status='RUNNING' AND task_id IN (SELECT id FROM squad_tasks WHERE squad_id=?)""", (now, reason, squad_id))
        self.conn.execute("""UPDATE squad_tasks SET status='CANCELLED',lease_token=NULL,lease_until=NULL,error=?
            WHERE squad_id=? AND status IN ('PENDING','RUNNING')""", (reason, squad_id))

    def activate_run(self, run_id: str) -> None:
        now = time.time()
        with self.conn:
            for command in self._rows("SELECT * FROM squad_commands WHERE run_id<>? AND status IN ('PENDING','APPLIED')", (run_id,)):
                receipt = json.loads(command["receipt"]) if command["receipt"] else None
                confirmed = receipt and self.conn.execute("SELECT 1 FROM squad_source_events WHERE run_id=? AND event_id=?",
                                                          (command["run_id"], receipt["event_id"])).fetchone()
                if not confirmed:
                    self.conn.execute("UPDATE squad_commands SET status='UNCERTAIN' WHERE id=?", (command["id"],))
            for squad in self._rows("SELECT * FROM squads WHERE run_id<>? AND status NOT IN ('CANCELLED','RESOLVED')", (run_id,)):
                reason = "运行已重置或服务重启；旧引擎不可恢复"
                self._cancel_tasks(squad["id"], now, reason)
                self.conn.execute("UPDATE squads SET status='CANCELLED',reason=?,updated_at=? WHERE id=?", (reason, now, squad["id"]))
                self._event(squad["run_id"], squad["id"], "SQUAD_CANCELLED", {}, reason, now)
        self.active_run = run_id

    def consume(self, run_id: str, events: list[dict[str, Any]]) -> None:
        """Receipt, cycle, incident, two tasks and outbox commit atomically."""
        now = time.time()
        with self.conn:
            for event in events:
                if event["type"] == "TASK_COMPLETED" and event.get("task_id"):
                    self.conn.execute("INSERT OR IGNORE INTO squad_task_completions VALUES(?,?,?,?)",
                                      (run_id, event["task_id"], event["tick"], json.dumps(event)))
                    continue
                if event["type"] not in ("ROBOT_OFFLINE", "ROBOT_ONLINE") or not event.get("robot_id"):
                    continue
                inserted = self.conn.execute("INSERT OR IGNORE INTO squad_source_events VALUES(?,?,?)",
                                             (run_id, event["id"], json.dumps(event))).rowcount
                if not inserted:
                    continue
                robot_id = event["robot_id"]
                rows = self._rows("SELECT * FROM squad_fault_cycles WHERE run_id=? AND robot_id=?", (run_id, robot_id))
                previous = rows[0] if rows else None
                if event["type"] == "ROBOT_ONLINE":
                    if previous and previous["active"]:
                        self.conn.execute("UPDATE squad_fault_cycles SET active=0 WHERE run_id=? AND robot_id=?", (run_id, robot_id))
                        incident = self._rows("SELECT * FROM squad_incidents WHERE run_id=? AND robot_id=? AND cycle=?",
                                              (run_id, robot_id, previous["cycle"]))[0]
                        self.conn.execute("UPDATE squad_incidents SET recovery=? WHERE id=?", (json.dumps(event), incident["id"]))
                        squad = self._rows("SELECT * FROM squads WHERE incident_id=?", (incident["id"],))[0]
                        command_id = (event.get("payload") or {}).get("command_id")
                        commanded = self._rows("SELECT * FROM squad_commands WHERE id=? AND squad_id=? AND run_id=? AND cycle=? AND status='APPLIED'",
                                               (command_id, squad["id"], run_id, previous["cycle"]))
                        if commanded and json.loads(commanded[0]["receipt"])["event_id"] == event["id"]:
                            self._event(run_id, squad["id"], "COMMAND_RECOVERY_OBSERVED", {"event_id": event["id"], "tick": event["tick"]}, "观察到已批准命令对应的设备上线事件", now)
                            continue
                        if squad["status"] not in ("CANCELLED", "RESOLVED"):
                            reason = "外部恢复：故障已由小队之外解除，未执行小队恢复命令"
                            self._cancel_tasks(squad["id"], now, reason)
                            self.conn.execute("UPDATE squads SET status='BLOCKED',reason=?,updated_at=? WHERE id=?", (reason, now, squad["id"]))
                            self._event(run_id, squad["id"], "EXTERNAL_RECOVERY", {"event_id": event["id"], "tick": event["tick"]}, reason, now)
                    continue
                if previous and previous["active"]:
                    continue  # a different event id while still offline is the same fault cycle
                cycle = previous["cycle"] + 1 if previous else 1
                self.conn.execute("INSERT OR REPLACE INTO squad_fault_cycles VALUES(?,?,?,1)", (run_id, robot_id, cycle))
                iid, sid = identifier("INC-"), identifier("SQ-")
                payload = event.get("payload") or {}
                self.conn.execute("INSERT INTO squad_incidents VALUES(?,?,?,?,?,?,?,NULL)",
                                  (iid, run_id, robot_id, cycle, event["id"], event["tick"], json.dumps(payload)))
                # Old-run events retained during a DB outage are still recorded,
                # but can never schedule work against the new engine.
                active = run_id == self.active_run
                status = "INVESTIGATING" if active else "CANCELLED"
                reason = None if active else "旧运行延迟送达；禁止操作当前引擎"
                self.conn.execute("INSERT INTO squads(id,incident_id,run_id,status,created_at,updated_at,reason) VALUES(?,?,?,?,?,?,?)",
                                  (sid, iid, run_id, status, now, now, reason))
                for role in ("ROBOT", "FLEET"):
                    self.conn.execute("INSERT INTO squad_tasks(id,squad_id,role,status) VALUES(?,?,?,?)",
                                      (identifier("TASK-"), sid, role, "PENDING" if active else "CANCELLED"))
                self.conn.execute("INSERT INTO squad_evidence VALUES(?,?,NULL,?,?,?,?)",
                                  (identifier("EV-"), sid, run_id, event["tick"], "FAULT_EVENT", json.dumps(event)))
                self._event(run_id, sid, "SQUAD_CREATED", {"incident_id": iid, "robot_id": robot_id, "cycle": cycle,
                            "event_id": event["id"], "tick": event["tick"]}, "已创建小队，独立派发 Robot 与 Fleet 调查", now)

    def _block(self, task: dict, error: str, now: float) -> None:
        squad = self._rows("SELECT * FROM squads WHERE id=?", (task["squad_id"],))[0]
        self.conn.execute("UPDATE squads SET status='BLOCKED',reason=?,updated_at=? WHERE id=?", ("调查失败：" + error, now, squad["id"]))
        self._event(squad["run_id"], squad["id"], "INVESTIGATION_FAILED", {"task_id": task["id"], "error": error}, "调查失败：" + error, now)

    def claim(self, *, now: float | None = None, lease_seconds: float = 30) -> dict[str, Any] | None:
        now = time.time() if now is None else now
        with self.conn:
            for task in self._rows("""SELECT t.* FROM squad_tasks t JOIN squads s ON s.id=t.squad_id
                    WHERE s.run_id=? AND s.status='INVESTIGATING' AND t.status='RUNNING' AND t.lease_until<=?""", (self.active_run, now)):
                self.conn.execute("UPDATE squad_attempts SET status='EXPIRED',finished_at=?,error='lease expired' WHERE token=?", (now, task["lease_token"]))
                exhausted = task["attempt_count"] >= 3 * (task["retry_generation"] + 1)
                self.conn.execute("UPDATE squad_tasks SET status=?,lease_token=NULL,lease_until=NULL,error='lease expired' WHERE id=?",
                                  ("FAILED" if exhausted else "PENDING", task["id"]))
                if exhausted:
                    self._block(task, "lease expired after 3 attempts", now)
            rows = self._rows("""SELECT t.* FROM squad_tasks t JOIN squads s ON s.id=t.squad_id
                WHERE s.run_id=? AND s.status='INVESTIGATING' AND t.status='PENDING' AND t.available_at<=?
                ORDER BY s.created_at,t.role LIMIT 1""", (self.active_run, now))
            if not rows:
                return None
            task = rows[0]
            token, number = identifier("LEASE-"), task["attempt_count"] + 1
            self.conn.execute("UPDATE squad_tasks SET status='RUNNING',attempt_count=?,lease_token=?,lease_until=? WHERE id=?",
                              (number, token, now + lease_seconds, task["id"]))
            self.conn.execute("INSERT INTO squad_attempts(token,task_id,number,started_at,lease_until,status) VALUES(?,?,?,?,?,'RUNNING')",
                              (token, task["id"], number, now, now + lease_seconds))
            incident = self._rows("SELECT i.* FROM squad_incidents i JOIN squads s ON s.incident_id=i.id WHERE s.id=?", (task["squad_id"],))[0]
            task.update(lease_token=token, attempt_count=number, incident=incident)
            self._event(incident["run_id"], task["squad_id"], "TASK_STARTED", {"task_id": task["id"], "role": task["role"], "attempt": number}, f"{task['role']} Agent 开始第 {number} 次调查", now)
            return task

    def _leased(self, token: str, now: float) -> dict | None:
        rows = self._rows("""SELECT t.*,s.run_id FROM squad_tasks t JOIN squads s ON s.id=t.squad_id
            WHERE t.lease_token=? AND t.status='RUNNING' AND t.lease_until>?
            AND s.status='INVESTIGATING' AND s.run_id=?""", (token, now, self.active_run))
        return rows[0] if rows else None

    def complete(self, token: str, result: dict, *, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        with self.conn:
            task = self._leased(token, now)
            if not task:
                return False
            if result.get("run_id") != task["run_id"] or result.get("role") != task["role"] or not isinstance(result.get("tick"), int) or not result.get("references"):
                raise ValueError("investigation result requires matching run, role, tick and references")
            body = json.dumps(result)
            self.conn.execute("INSERT INTO squad_evidence VALUES(?,?,?,?,?,?,?)",
                              (identifier("EV-"), task["squad_id"], task["id"], task["run_id"], result["tick"], "INVESTIGATION", body))
            self.conn.execute("UPDATE squad_attempts SET status='COMPLETED',finished_at=?,result=? WHERE token=?", (now, body, token))
            self.conn.execute("UPDATE squad_tasks SET status='COMPLETED',result=?,error=NULL,lease_token=NULL,lease_until=NULL WHERE id=?", (body, task["id"]))
            self.conn.execute("UPDATE squads SET updated_at=? WHERE id=?", (now, task["squad_id"]))
            self._event(task["run_id"], task["squad_id"], "TASK_COMPLETED", {"task_id": task["id"], "role": task["role"], "tick": result["tick"]}, f"{task['role']} Agent 调查结果及证据已保存", now)
            return True

    def fail(self, token: str, error: str, *, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        error = error[:1000]
        with self.conn:
            task = self._leased(token, now)
            if not task:
                return False
            exhausted = task["attempt_count"] >= 3 * (task["retry_generation"] + 1)
            self.conn.execute("UPDATE squad_attempts SET status='FAILED',finished_at=?,error=? WHERE token=?", (now, error, token))
            self.conn.execute("UPDATE squad_tasks SET status=?,error=?,lease_token=NULL,lease_until=NULL,available_at=? WHERE id=?",
                              ("FAILED" if exhausted else "PENDING", error, now + 0.25, task["id"]))
            self._event(task["run_id"], task["squad_id"], "TASK_ATTEMPT_FAILED", {"task_id": task["id"], "attempt": task["attempt_count"], "error": error}, "调查尝试失败：" + error, now)
            if exhausted:
                self._block(task, error, now)
            return True

    def retry(self, task_id: str) -> None:
        now = time.time()
        with self.conn:
            rows = self._rows("""SELECT t.*,s.run_id,s.status AS squad_status FROM squad_tasks t JOIN squads s ON s.id=t.squad_id WHERE t.id=?""", (task_id,))
            if not rows:
                raise KeyError(task_id)
            task = rows[0]
            if task["run_id"] != self.active_run or task["status"] != "FAILED" or task["squad_status"] != "BLOCKED":
                raise ValueError("only failed investigation tasks in the current blocked run can be retried")
            self.conn.execute("UPDATE squad_tasks SET status='PENDING',retry_generation=retry_generation+1,available_at=?,error=NULL WHERE id=?", (now, task_id))
            remaining = self.conn.execute("SELECT COUNT(*) FROM squad_tasks WHERE squad_id=? AND status='FAILED'", (task["squad_id"],)).fetchone()[0]
            if not remaining:
                self.conn.execute("UPDATE squads SET status='INVESTIGATING',reason=NULL,updated_at=? WHERE id=?", (now, task["squad_id"]))
            self._event(task["run_id"], task["squad_id"], "TASK_RETRIED", {"task_id": task_id}, "人工重试调查；保留历史尝试", now)

    def list_squads(self, run_id: str | None = None) -> list[dict]:
        sql = "SELECT s.*,i.robot_id,i.cycle,i.fault_tick FROM squads s JOIN squad_incidents i ON s.incident_id=i.id"
        return self._rows(sql + (" WHERE s.run_id=?" if run_id else "") + " ORDER BY s.created_at DESC", (run_id,) if run_id else ())

    def detail(self, squad_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM squads WHERE id=?", (squad_id,))
        if not rows:
            return None
        squad = rows[0]
        incident = self._rows("SELECT * FROM squad_incidents WHERE id=?", (squad["incident_id"],))[0]
        incident["evidence"] = json.loads(incident["evidence"])
        incident["recovery"] = json.loads(incident["recovery"]) if incident["recovery"] else None
        squad["incident"] = incident
        tasks = self._rows("SELECT * FROM squad_tasks WHERE squad_id=? ORDER BY role", (squad_id,))
        for task in tasks:
            task["result"] = json.loads(task["result"]) if task["result"] else None
            task["attempts"] = self._rows("SELECT * FROM squad_attempts WHERE task_id=? ORDER BY number", (task["id"],))
            for attempt in task["attempts"]:
                attempt["result"] = json.loads(attempt["result"]) if attempt["result"] else None
        squad["decisions"] = self._rows("SELECT * FROM squad_decisions WHERE squad_id=? ORDER BY version", (squad_id,))
        for decision in squad["decisions"]:
            decision["basis"] = json.loads(decision["basis"])
        squad["approvals"] = self._rows("SELECT a.* FROM squad_approvals a JOIN squad_decisions d ON d.id=a.decision_id WHERE d.squad_id=? ORDER BY a.created_at", (squad_id,))
        squad["commands"] = self._rows("SELECT * FROM squad_commands WHERE squad_id=? ORDER BY created_at", (squad_id,))
        for command in squad["commands"]:
            command["receipt"] = json.loads(command["receipt"]) if command["receipt"] else None
        verification = self.conn.execute("SELECT progress FROM squad_verifications WHERE squad_id=?", (squad_id,)).fetchone()
        squad["verification"] = json.loads(verification[0]) if verification else None
        squad["tasks"] = tasks
        squad["investigation_complete"] = len(tasks) == 2 and all(t["status"] == "COMPLETED" for t in tasks)
        squad["comments"] = self._rows("SELECT * FROM squad_comments WHERE squad_id=? ORDER BY event_sequence", (squad_id,))
        squad["evidence"] = self._rows("SELECT * FROM squad_evidence WHERE squad_id=? ORDER BY rowid", (squad_id,))
        for evidence in squad["evidence"]:
            evidence["body"] = json.loads(evidence["body"])
        return squad

    def events(self, after_sequence: int = 0, limit: int = 200) -> list[dict]:
        rows = self._rows("SELECT * FROM squad_events WHERE sequence>? ORDER BY sequence LIMIT ?", (after_sequence, limit))
        for row in rows:
            row["payload"] = json.loads(row["payload"])
        return rows
