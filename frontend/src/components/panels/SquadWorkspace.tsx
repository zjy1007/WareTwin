import { SquadProgress } from "./SquadProgress";
import { LeaderCommandCenter } from "./LeaderCommandCenter";
import { useEffect, useRef, useState } from "react";
import { SquadIncident } from "./SquadIncident";
import { useCollaboration } from "../../state/collaboration";
import { SelectedRobotPanel, LiveCameraPanel, EventLogPanel } from "./RightPanels";
import { useStore } from "../../state/store";
import { squadRequest, useSquads, type TaskReference } from "../../services/squads";
const tabs = ["详情", "Squad", "What-if", "队长"] as const;
const labels: Record<string, string> = { INVESTIGATING: "调查中", WAITING_APPROVAL: "等待审批", EXECUTING: "执行中", VERIFYING: "验证中", RESOLVED: "已解决", BLOCKED: "已阻塞", CANCELLED: "已取消" };

export function SquadWorkspace({ collapsed, onToggle }: { collapsed: boolean; onToggle: () => void }) {
  const [tab, setTab] = useState<typeof tabs[number]>("Squad");
  const [fromLeader, setFromLeader] = useState(false);
  const contentRef = useRef<HTMLDivElement>(null);
  const leaderScroll = useRef(0);
  const [focusedTask, setFocusedTask] = useState<TaskReference | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const data = useSquads();
  const openedSquad = useCollaboration((s) => s.openedSquad);
  const focusMessage = useCollaboration((s) => s.focusMessage);
  useEffect(() => {
    if (openedSquad) { data.select(openedSquad); setTab("Squad"); if (collapsed) onToggle(); }
  }, [openedSquad, focusMessage]);
  const d = data.detail;
  const store = useStore();
  function focusRobot(id: string) { store.select(id); const r = store.twin.robots[id]; if (r) { store.setActiveFloor(r.floor); store.focus(r.position); } }
  function robot(id: string) { store.select(id); setTab("详情"); const r = store.twin.robots[id]; if (r) { store.setActiveFloor(r.floor); store.focus(r.position); } }
  function task(t: TaskReference) {
    const completed = d?.incident.evidence.replacement_task?.id === t.id && d.verification?.business_recovered;
    const retained = completed ? d?.verification?.business_evidence : null;
    const current = retained?.task ?? (completed ? { ...t, status: "COMPLETED", assigned_robot: retained?.event?.robot_id ?? t.assigned_robot } : store.twin.tasks[t.id] ?? t);
    setFocusedTask(current);
    const location = store.locations[current.source];
    if (location) { store.setActiveFloor(location.floor ?? 1); store.focus([location.access_point[0], 0, location.access_point[1]]); }
  }
  async function act(path: string, body: unknown = {}) {
    setBusy(true); setError("");
    try { await squadRequest(path, body); await data.refresh(); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  function openSquad(id: string) { leaderScroll.current = contentRef.current?.scrollTop ?? 0; setFromLeader(true); setFocusedTask(null); data.select(id); useCollaboration.getState().open(id); setTab("Squad"); }
  return <aside className="col-right squad-workspace" aria-label="协作工作台">
    <header className="workspace-heading">{!collapsed && <div><small>OPERATIONS WORKSPACE</small><h3>协作工作台</h3></div>}<button onClick={onToggle} aria-label={collapsed ? "展开协作工作台" : "收起协作工作台"} aria-expanded={!collapsed}>{collapsed ? "‹" : "›"}</button></header>
    <nav className="workspace-tabs" aria-label="工作台导航">{tabs.map((t) => <button key={t} className={tab === t ? "active" : ""} aria-pressed={tab === t} onClick={() => { setTab(t); if (collapsed) onToggle(); }}>{t}{t === "Squad" && <sup>{data.squads.length}</sup>}</button>)}</nav>
    <div ref={contentRef} className="workspace-content" hidden={collapsed}>
      {(error || data.error) && <p role="alert">{error || data.error}</p>}
      {!data.online && <p className="workspace-demo">请连接后端以查询真实协作记录。</p>}
      <div hidden={tab !== "详情"}><SelectedRobotPanel /><LiveCameraPanel /><EventLogPanel /></div>
      <div hidden={tab !== "Squad"}>
        <button className="btn" onClick={() => store.setDrawer("scenarios")}>打开 R07 验证场景</button>
        <button className="btn" onClick={() => data.refresh()}>刷新小队</button>
        {!d && <p>尚无故障小队。打开 R07 验证场景，重置并准备后注入故障；调查、审批和恢复验收将在此连续展示。</p>}
        {data.squads.length > 0 && <select aria-label="选择小队" value={data.selected} onChange={(e) => data.select(e.target.value)}>{data.squads.map((s) => <option key={s.id} value={s.id}>{s.robot_id} · {labels[s.status]} · {s.id.slice(0, 11)}</option>)}</select>}
        {d && <>
          <SquadIncident onReturn={fromLeader ? () => { setTab("队长"); setFromLeader(false); requestAnimationFrame(() => { if (contentRef.current) contentRef.current.scrollTop = leaderScroll.current; }); } : undefined} key={d.id} detail={d} busy={busy} online={data.online && !data.error} onAct={act} onRobot={focusRobot} />
          <details className="squad-technical"><summary>处理进度、任务链与验收详情</summary><SquadProgress detail={d} busy={busy} online={data.online} onAct={act} onRobot={robot} onTask={task} /></details>
          {focusedTask && <section className="squad-card" aria-label="所选任务详情"><h3>{focusedTask.id} · 任务详情</h3><p>{focusedTask.status} · {focusedTask.source} → {focusedTask.destination}</p><p>承接机器人 {focusedTask.assigned_robot ?? "待分配"}</p><button className="btn" onClick={() => setFocusedTask(null)}>关闭任务详情</button></section>}
          <details className="squad-technical"><summary>技术详情 · Agent、命令与原始证据</summary>
            <p>小队 {d.id} · 运行 {d.run_id}</p>
            {d.tasks.map((t) => <div className="squad-card" key={t.id}><strong>{t.role} Agent · {t.status}</strong><p>尝试 {t.attempt_count} 次 {t.result && `· 证据 Tick ${t.result.tick}`}</p><p>{t.result?.summary ?? t.error}</p>{t.attempts.map((a) => <p key={a.number}>#{a.number} {a.status} {a.error}</p>)}{t.status === "FAILED" && <button className="btn" disabled={busy || !data.online} onClick={() => act(`squad-tasks/${t.id}/retry`)}>重试调查</button>}</div>)}
            {d.commands.map((c) => <p key={c.id}>命令 {c.id} · {c.status} · 应用 Tick {c.applied_tick ?? "—"}</p>)}
            {d.verification && <details><summary>设备与任务验证证据</summary><pre>{JSON.stringify(d.verification, null, 2)}</pre></details>}
            <details><summary>持久化证据（{d.evidence.length}）</summary>{d.evidence.map((e) => <details key={e.id}><summary>{e.kind} · Tick {e.tick}</summary><pre>{JSON.stringify(e.body, null, 2)}</pre></details>)}</details>
          </details>
        </>}
      </div>
      <div hidden={tab !== "What-if"}><h2>仓储 What-if</h2><p>复制当前仓储仿真，比较候选场景。恢复审批由 Squad 中的真实方案处理。</p><button className="workspace-primary" onClick={() => store.setDrawer("whatif")}>打开仓储 What-if 工具</button></div>
      <div hidden={tab !== "队长"}><LeaderCommandCenter runId={data.runId} online={data.online} stale={!!data.error} onSquad={openSquad} onRobot={focusRobot} /></div>
    </div>{!collapsed && <footer className="workspace-footer">● 后端持久化协作数据 · {data.online ? "已连接" : "离线"}</footer>}
  </aside>;
}
