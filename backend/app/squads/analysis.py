"""R07 semantic dispatch review. All writes and engine reads run on the simulation loop."""
import json
import logging
import os
import time
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from uuid import uuid4

from ..ai.leader_plan import failure_message, plan
from ..ai.squad_leader import analyse
from ..sim.squad_scenario import pending_orders
from . import inquiry
from ..sim.astar import astar, to_cell


def preview(engine, task, rid):
    robot = engine.state["robots"][rid]
    floor = robot["floor"]
    source, dest = (engine.loc[task[key]] for key in ("source", "destination"))
    if any(place.get("floor", 1) != floor for place in (source, dest)):
        return []
    start = to_cell(robot["position"][0], robot["position"][2])
    pickup, drop = (to_cell(*p["access_point"]) for p in (source, dest))
    grid = engine.grids[floor]
    blocked = engine._blocked_cells(rid, floor)
    first = astar(grid, start, pickup, blocked=blocked)
    second = astar(grid, pickup, drop, blocked=blocked)
    return [] if first is None or second is None else [start, *first, *second]


class LeaderReview:
    def __init__(self, server):
        self.server = server
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="squad-leader")
        self.job = None
        self.branch = None
        self.sid = None
        self.finished = False

    def reset(self, branch=None):
        if self.job:
            self.job.cancel()
        self.job = None
        self.server.squad_chat.unverified_run = self.server.run_id if branch == "unknown" else None
        self.branch = branch
        self.sid = None
        self.finished = False

    def save(self, detail, phase, body, sender, message, rid=None, *, in_transaction=False, **extra):
        s = self.server
        tick = s.engine.state["sim"]["tick"]
        judgement = body.get("judgement", {}) if phase in ("DECISION", "REQUESTED", "HOLD") else {}
        with nullcontext() if in_transaction else s.db.conn:
            s.db.conn.execute("INSERT OR REPLACE INTO squad_leader_reviews VALUES(?,?,?,?)",
                              (detail["id"], s.run_id, phase, json.dumps(body)))
            s.squad_chat.message(detail, sender, "LEADER_" + phase, message, tick,
                                 body["analysis_id"] + ":" + phase + ":" + str(body.get("round", 0)) + str(extra.get("tool","")), robot_id=rid, task_id=body["task_id"],
                                 payload=dict(bubble=bool(rid) and not body.get("autonomous"), phase=phase, analysis_id=body["analysis_id"], evidence=body["evidence"],
                                              mode=body.get("mode"), model=judgement.get("model"), round=body.get("round"),
                                              references=extra.pop("references", judgement.get("references", [])),
                                              change=judgement.get("change"),
                                              **extra))

    def retry(self, sid, expected_id):
        row = self.server.db.conn.execute(
            "SELECT phase,body FROM squad_leader_reviews WHERE squad_id=? AND run_id=?",
            (sid, self.server.run_id)).fetchone()
        if not row or sid != self.sid:
            raise ValueError("本次分析不属于当前演练")
        body = json.loads(row[1])
        if body.get("retry_of") == expected_id:
            return body["analysis_id"]
        if expected_id != body["analysis_id"] or row[0] not in ("FAILED", "HOLD"):
            raise ValueError("只能重试当前等待核实或失败的分析")
        d = self.server.squads.detail(sid)
        snap = self.server.squad_chat.candidates(sid, self.server.engine)
        if snap["proposal"] or not snap["task"] or not snap["task"].get("dispatch_hold"):
            raise ValueError("接替任务状态已变化")
        ids = [c["robot_id"] for c in snap["candidates"]]
        body.update(analysis_id="AR-" + uuid4().hex, retry_of=expected_id, initial=next(iter(ids), None),
                    candidate=next(iter(ids), None), finding=snap["reason"] or "重新采集初选快照")
        body["evidence"].pop("fleet_recheck", None)
        body["evidence"]["initial_candidates"] = dict(tick=snap["tick"], ranking=ids)
        body.pop("judgement", None)
        if body.get("autonomous"):
            body["evidence"] = {e["id"]: e["body"] for e in d["evidence"]}
            self.prepare(body, snap)
        self.save(d, "INITIAL", body, "FLEET", body["finding"], body["candidate"])
        self.finished = False
        return body["analysis_id"]

    def packet(self, stage, body):
        return dict(stage=stage, candidate=body["candidate"], evidence=deepcopy(body["evidence"]),
                    finding=body["finding"])

    def poll(self):
        s = self.server
        if not self.branch or self.finished or (self.job is not None and not self.job.done()):
            return
        if self.sid is None:
            squads = s.squads.list_squads(s.run_id)
            self.sid = next((x["id"] for x in squads if x["robot_id"] == "R07"), None)
        if not self.sid:
            return
        d = s.squads.detail(self.sid)
        if not d["investigation_complete"]:
            return
        row = s.db.conn.execute("SELECT phase,body FROM squad_leader_reviews WHERE squad_id=?", (self.sid,)).fetchone()
        phase, body = (row[0], json.loads(row[1])) if row else (None, {})
        if phase in ("DECISION", "HOLD", "FAILED", "SUPERSEDED"):
            self.finished = True
            return
        current = s.squad_chat.candidates(self.sid, s.engine)
        own_key = body.get("analysis_id")
        proposal = current["proposal"]
        if proposal and proposal["client_message_id"] != own_key:
            if body:
                self.save(d, "SUPERSEDED", body, "INCIDENT_LEADER", "人工提案已取代本轮分析。")
            self.finished = True
            return
        ids = [x["robot_id"] for x in current["candidates"]]
        if not phase:
            if not current["task"]:
                self.finished = True
                return
            evidence = {e["id"]: e["body"] for e in d["evidence"]}
            evidence["initial_candidates"] = dict(tick=current["tick"], ranking=ids)
            body = dict(analysis_id="AR-" + uuid4().hex, task_id=current["task"]["id"], initial=next(iter(ids), None),
                        candidate=next(iter(ids), None), evidence=evidence,
                        finding=current["reason"] or "初选完成，等待核验")
            if os.getenv("OPENAI_API_KEY") or self.branch in ("conflict", "unknown"):
                self.prepare(body, current)
            self.save(d, "INITIAL", body, "FLEET", body["finding"], body["candidate"])
            return
        if body.get("autonomous"):
            self.advance(d, phase, body, current)
            return
        if phase in ("INITIAL", "CHECKED", "READING", "COMPARING"):
            if self.job is None:
                stage = "INITIAL" if phase in ("INITIAL", "READING") else "FINAL"
                if stage == "INITIAL":
                    self.save(d, "READING", body, "INCIDENT_LEADER", "正在核对设备调查和任务转交记录", body["initial"])
                else:
                    self.save(d, "COMPARING", body, "INCIDENT_LEADER", "正在比较初选与 Fleet 复核快照", body["candidate"])
                self.job = self.pool.submit(analyse, self.packet(stage, body))
                return
            if not self.job.done():
                return
            try:
                result = self.job.result()
            except Exception as exc:
                self.save(d, "FAILED", body, "INCIDENT_LEADER",
                          f"分析未完成（{type(exc).__name__}），可使用候选卡人工改选。")
                self.finished = True
                return
            finally:
                self.job = None
            body.update(mode=result["mode"], judgement=result)
            body[phase] = result
            if result["action"] == "HOLD":
                self.save(d, "HOLD", body, "INCIDENT_LEADER", result["summary"])
            elif phase == "READING":
                self.save(d, "REQUESTED", body, "INCIDENT_LEADER", result["summary"], body["initial"])
            elif not proposal and (not ids or ids[0] != body["candidate"] or current["reason"]):
                self.save(d, "HOLD", body, "INCIDENT_LEADER", "复核后候选再次变化，请刷新候选并核实。")
            else:
                rid = body["candidate"]
                path = preview(s.engine, current["task"], rid)

                def record(pid, version):
                    body["proposal_id"] = pid
                    self.save(d, "DECISION", body, "INCIDENT_LEADER", result["summary"], rid,
                              in_transaction=True, proposal_id=pid, version=version, path=path)

                s.squad_chat.propose(self.sid, s.engine, rid, own_key, automatic=True, on_proposed=record)
            return
        if phase == "REQUESTED":
            engine = s.engine
            first = body["initial"]
            if self.branch == "occupied" and first in ids and "competing_assignment" not in body["evidence"]:
                # Fixture owns this competing transport. Commit the evidence before installing its clone.
                engine = engine.clone()
                engine.new_events = deepcopy(s.engine.new_events)
                task = engine.create_task("TRANSPORT", "HIGH", "PACK-01", "OUTBOUND-1")
                robot = engine.state["robots"][first]
                ranked, lifts = engine.rank_candidates(task, [robot])
                engine.assign_task(task, robot, ranked, lifts)
                body["evidence"]["competing_assignment"] = deepcopy(engine.new_events[-1])
            fresh = s.squad_chat.candidates(self.sid, engine)
            ranking = [c["robot_id"] for c in fresh["candidates"]]
            chosen = next(iter(ranking), None)
            busy_task = engine.state["robots"][first]["current_task_id"]
            finding = fresh["reason"] or (f"{first} 当前承担 {busy_task}，复核后推荐 {chosen}。"
                                          if busy_task else f"复核后首选为 {chosen}，当前空闲且路线可达。")
            body.update(candidate=chosen, finding=finding)
            body["evidence"]["fleet_recheck"] = dict(tick=fresh["tick"], candidates=fresh["candidates"],
                                                       unavailable=fresh["unavailable"], first_task=busy_task)
            self.save(d, "CHECKED", body, "FLEET", finding, chosen)
            s.engine = engine

    def prepare(self, body, snap):
        evidence = {v["role"]: dict(summary=v["summary"], tick=v["tick"], fault_robot="R07",
                                     source_id=key)
                    for key, v in body["evidence"].items() if v.get("role") in ("ROBOT", "FLEET") and "summary" in v
                    and "references" in v}
        evidence["initial_candidates"] = dict(tick=snap["tick"], candidates=inquiry.ranking(snap),
                                               ranking=[c["robot_id"] for c in snap["candidates"]],
                                               urgent_count=len(pending_orders(self.branch)))
        body.update(autonomous=True, round=0, history=[], evidence=evidence, queue=[], started=time.monotonic())

    def advance(self, d, phase, body, snap):
        s = self.server
        first = body["initial"]
        if time.monotonic() - body["started"] > 120:
            self.job = None
            self.save(d, "FAILED", body, "INCIDENT_LEADER", "分析超时，请重新核验。")
            return
        if phase == "INITIAL" and self.branch == "occupied" and not body.get("retry_of") and first:
            engine = s.engine.clone()
            engine.new_events = deepcopy(s.engine.new_events)
            task = engine.create_task("TRANSPORT", "HIGH", "PACK-01", "OUTBOUND-1")
            robot = engine.state["robots"][first]
            ranked, lifts = engine.rank_candidates(task, [robot])
            engine.assign_task(task, robot, ranked, lifts)
            s.engine = engine
        if time.monotonic() < body.get("show_until", 0):
            return
        if body["queue"]:
            body["show_until"] = time.monotonic() + 1.25
            tool = body["queue"].pop(0)
            obs = inquiry.observe(tool, self.branch, snap, s.engine, body)
            body["evidence"][tool] = obs
            focus = "R07" if tool == "ROBOT.load" else first
            if obs.get("candidates"):
                focus = obs["candidates"][0]["robot_id"]
            self.save(d, "CHECKED", body, obs["role"], obs["summary"], focus,
                      tool=tool, references=[tool])
            return
        if self.job is None:
            body["round"] += 1
            stage = "READING" if body["round"] == 1 else "COMPARING"
            label = "核对故障、载荷和转交记录" if stage == "READING" else "结合补查回报，权衡候选与任务风险"
            self.save(d, stage, body, "INCIDENT_LEADER", label, first)
            self.job = self.pool.submit(plan, deepcopy(inquiry.packet(body)))
            return
        try:
            result = self.job.result()
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Leader analysis %s round %s failed: %s (cause=%s)",
                body["analysis_id"], body["round"], type(exc).__name__, type(exc.__cause__).__name__)
            self.save(d, "FAILED", body, "INCIDENT_LEADER", failure_message(exc))
            return
        finally:
            self.job = None
        error = inquiry.validate(body, result, snap)
        body["history"].append(result)
        if error:
            body.pop("judgement", None)
            result["validation_error"] = error
            self.save(d, "REJECTED" if body["round"] < 4 else "HOLD", body, "INCIDENT_LEADER",
                      "校验未通过：" + error, first)
            return
        body.update(mode=result["mode"], judgement=result, queue=result["checks"].copy())
        if result["action"] == "CHECK":
            body["show_until"] = time.monotonic() + 1.5
            self.save(d, "REQUESTED", body, "INCIDENT_LEADER", result["summary"], first, checks=result["checks"])
        elif result["action"] == "HOLD":
            self.save(d, "HOLD", body, "INCIDENT_LEADER", result["summary"], first)
        else:
            rid = result["robot_id"]
            body["candidate"] = rid
            result["change"] = "KEEP" if first == rid else "SWITCH"
            path = preview(s.engine, snap["task"], rid)

            def record(pid, version):
                body["proposal_id"] = pid
                self.save(d, "DECISION", body, "INCIDENT_LEADER", result["summary"], rid,
                          in_transaction=True, proposal_id=pid, version=version, path=path)

            s.squad_chat.propose(self.sid, s.engine, rid, body["analysis_id"], automatic=True, on_proposed=record)
