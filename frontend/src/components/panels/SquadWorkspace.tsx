import { useState } from "react";
import { SelectedRobotPanel, LiveCameraPanel, EventLogPanel } from "./RightPanels";
import { useStore } from "../../state/store";
import { squadRequest, useSquads, type TaskReference } from "../../services/squads";
const tabs = ["详情", "Squad", "What-if", "队长"] as const;
const labels: Record<string, string> = { INVESTIGATING: "调查中", WAITING_APPROVAL: "等待审批", EXECUTING: "执行中", VERIFYING: "验证中", RESOLVED: "已解决", BLOCKED: "已阻塞", CANCELLED: "已取消" };

export function SquadWorkspace({ collapsed, onToggle }: { collapsed: boolean; onToggle: () => void }) {
  const [tab, setTab] = useState<typeof tabs[number]>("Squad");
  const [section, setSection] = useState("进展");
  const [focusedTask, setFocusedTask] = useState<TaskReference | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<{ text: string; tick: number; citations: Array<{ robot_id?: string; task_id?: string; squad_id?: string; event_id?: string }> } | null>(null);
  const data = useSquads();
  const d = data.detail;
  const store = useStore();
  function robot(id: string) { store.select(id); setTab("详情"); const r = store.twin.robots[id]; if (r) { store.setActiveFloor(r.floor); store.focus(r.position); } }
  function task(t: TaskReference) {
    const completed = d?.incident.evidence.replacement_task?.id === t.id && d.verification?.business_recovered;
    const retained = completed ? d?.verification?.business_evidence : null;
    const current = store.twin.tasks[t.id] ?? retained?.task ?? (completed ? { ...t, status: "COMPLETED", assigned_robot: retained?.event?.robot_id ?? t.assigned_robot } : t);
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
  async function ask(q: string) {
    setBusy(true); setError("");
    try { setAnswer(await squadRequest("factory-leader", { question: q })); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  const proposal = d?.decisions[d.decisions.length - 1];
  const chain = d ? [d.incident.evidence.original_task_after ?? d.incident.evidence.original_task, d.incident.evidence.replacement_task].filter((t): t is TaskReference => !!t) : [];
  return <aside className="col-right squad-workspace" aria-label="协作工作台">
    <header className="workspace-heading">{!collapsed && <div><small>OPERATIONS WORKSPACE</small><h3>协作工作台</h3></div>}<button onClick={onToggle} aria-label={collapsed ? "展开协作工作台" : "收起协作工作台"} aria-expanded={!collapsed}>{collapsed ? "‹" : "›"}</button></header>
    <nav className="workspace-tabs" aria-label="工作台导航">{tabs.map((t) => <button key={t} className={tab === t ? "active" : ""} aria-pressed={tab === t} onClick={() => { setTab(t); if (collapsed) onToggle(); }}>{t}{t === "Squad" && <sup>{data.squads.length}</sup>}</button>)}</nav>
    <div className="workspace-content" hidden={collapsed}>
      {(error || data.error) && <p role="alert">{error || data.error}</p>}
      {!data.online && <p className="workspace-demo">请连接后端以查询真实协作记录。</p>}
      <div hidden={tab !== "详情"}><SelectedRobotPanel /><LiveCameraPanel /><EventLogPanel /></div>
      <div hidden={tab !== "Squad"}>
        <button className="btn" onClick={() => store.setDrawer("scenarios")}>打开 R07 验证场景</button>
        <button className="btn" onClick={() => data.refresh()}>刷新小队</button>
        {!d && <p>尚无故障小队。准备场景后注入故障开始调查。</p>}
        {data.squads.length > 0 && <select aria-label="选择小队" value={data.selected} onChange={(e) => data.select(e.target.value)}>{data.squads.map((s) => <option key={s.id} value={s.id}>{s.robot_id} · {labels[s.status]} · {s.id.slice(0, 11)}</option>)}</select>}
        {d && <>
          <small>{d.id} · 运行 {d.run_id}</small><h2><button className="cite" onClick={() => robot(d.incident.robot_id)}>{d.incident.robot_id}</button> 故障处理</h2>
          <p role="status">{labels[d.status] ?? d.status}</p>{d.reason && <p>{d.reason}</p>}
          <p>故障 Tick {d.incident.fault_tick} · <button className="cite" onClick={() => store.setModal("audit")}>{d.incident.source_event_id}</button></p>
          {focusedTask && <section className="squad-card" aria-label="所选任务详情"><h3>{focusedTask.id} · 任务详情</h3><p>{focusedTask.status} · {focusedTask.source} → {focusedTask.destination}</p><p>承接机器人 {focusedTask.assigned_robot ?? "待分配"}</p><button className="btn" onClick={() => setFocusedTask(null)}>关闭任务详情</button></section>}
          <p>任务链：{chain.length ? chain.map((t, i) => <span key={t.id}>{i > 0 && " → "}<button className="cite" onClick={() => task(t)}>{t.id}</button></span>) : "无原任务，仅设备恢复"}</p>
          <div className="workspace-metrics"><div><b>{d.verification?.device_recovered ? "已通过" : "待验证"}</b>设备恢复</div><div><b>{d.verification && !d.verification.business_applicable ? "不适用" : d.verification?.business_recovered ? "已完成" : "待完成"}</b>任务恢复</div></div>
          <div className="workspace-subtabs">{["进展", "任务", "活动"].map((s) => <button className={section === s ? "active" : ""} key={s} onClick={() => setSection(s)}>{s}</button>)}</div>
          {section === "任务" && d.tasks.map((t) => <div className="squad-card" key={t.id}><strong>{t.role} Agent · {t.status}</strong><p>尝试 {t.attempt_count} 次 {t.result && `· 证据 Tick ${t.result.tick}`}</p><p>{t.result?.summary ?? t.error}</p>{t.attempts.map((a) => <p key={a.number}>#{a.number} {a.status} {a.error}</p>)}{t.status === "FAILED" && <button disabled={busy} onClick={() => act(`squad-tasks/${t.id}/retry`)}>重试调查</button>}</div>)}
          {section === "活动" && d.comments.map((c) => <div className="squad-card" key={c.id}>#{c.event_sequence} · {c.text}</div>)}
          {section === "进展" && <>
            <p>调查 {d.tasks.filter((t) => t.status === "COMPLETED").length}/2 · 稳定观察 {d.verification?.stable_ticks ?? 0}/10 Tick</p>
            {proposal && <div className="squad-card"><h3>解除 {d.incident.robot_id} 仿真故障 · 方案 v{proposal.version}</h3><p>{proposal.basis.summary}</p><small>{proposal.id}</small>
              {d.status === "WAITING_APPROVAL" && <><button className="workspace-primary" disabled={busy || !data.online} onClick={() => act(`squads/${d.id}/approve`, { decision_id: proposal.id, version: proposal.version, approved: true })}>批准解除 {d.incident.robot_id} 仿真故障</button><button className="btn" disabled={busy} onClick={() => act(`squads/${d.id}/approve`, { decision_id: proposal.id, version: proposal.version, approved: false })}>拒绝方案</button></>}
            </div>}
            {d.commands.map((c) => <p key={c.id}>命令 {c.id} · {c.status} · 应用 Tick {c.applied_tick ?? "—"}</p>)}
            {d.status === "BLOCKED" && <><button className="btn" disabled={busy} onClick={() => act(`squads/${d.id}/reinvestigate`)}>重新调查</button><button className="btn" disabled={busy} onClick={() => act(`squads/${d.id}/reverify`)}>重新验证</button></>}
            {d.verification && <details><summary>设备与任务验证证据</summary><pre style={{whiteSpace: "pre-wrap", overflowWrap: "anywhere"}}>{JSON.stringify(d.verification, null, 2)}</pre></details>}
            <details><summary>查看持久化证据（{d.evidence.length}）</summary>{d.evidence.map((e) => <details key={e.id}><summary>{e.kind} · Tick {e.tick}</summary><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify(e.body, null, 2)}</pre></details>)}</details>
          </>}
        </>}
      </div>
      <div hidden={tab !== "What-if"}><h2>仓储 What-if</h2><p>复制当前仓储仿真，比较候选场景。恢复审批由 Squad 中的真实方案处理。</p><button className="workspace-primary" onClick={() => store.setDrawer("whatif")}>打开仓储 What-if 工具</button></div>
      <div hidden={tab !== "队长"}><h2>Factory Leader</h2><p>查询当前运行的仓库、小队和待审批事项。</p>{["仓库摘要", "小队进展", "待审批事项"].map((q) => <button className="chip" disabled={busy || !data.online} key={q} onClick={() => ask(q)}>{q}</button>)}
        <form onSubmit={(e) => { e.preventDefault(); void ask(question); }}><input aria-label="队长查询" value={question} onChange={(e) => setQuestion(e.target.value)} /><button className="btn" disabled={busy || !data.online}>查询</button></form>
        {answer && <><p style={{ whiteSpace: "pre-wrap" }}>{answer.text}</p><small>查询 Tick {answer.tick}</small><p>{answer.citations.map((c, i) => <button className="cite" key={i} onClick={() => { if (c.robot_id) robot(c.robot_id); else if (c.squad_id) { data.select(c.squad_id); setTab("Squad"); } else store.setModal(c.task_id ? "tasks" : "audit"); }}>{c.robot_id ?? c.task_id ?? c.squad_id?.slice(0, 11) ?? c.event_id}</button>)}</p></>}
      </div>
    </div>{!collapsed && <footer className="workspace-footer">● 后端持久化协作数据 · {data.online ? "已连接" : "离线"}</footer>}
  </aside>;
}
