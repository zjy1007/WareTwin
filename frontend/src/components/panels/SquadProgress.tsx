import { useStore } from "../../state/store";
import { simControl } from "../../simulation/runner";
import type { SquadDetail, TaskReference } from "../../services/squads";

const stages = ["故障", "调查", "审批", "执行", "验证", "完成"];
const statusLabels: Record<string, string> = { INVESTIGATING: "调查中", WAITING_APPROVAL: "等待审批", EXECUTING: "执行中", VERIFYING: "验证中", RESOLVED: "闭环完成", BLOCKED: "已阻塞", CANCELLED: "已取消" };
const taskLabels: Record<string, string> = { ASSIGNED: "已分配", PENDING: "待分配", WAITING: "待分配", FAILED: "失败", IN_PROGRESS: "执行中", COMPLETED: "已完成", TRANSFERRED: "已转交", CANCELLED: "已取消" };

type Props = { detail: SquadDetail; busy: boolean; online: boolean; onAct: (path: string, body?: unknown) => Promise<void>; onRobot: (id: string) => void; onTask: (task: TaskReference) => void };
export function SquadProgress({ detail: d, busy, online, onAct, onRobot, onTask }: Props) {
  const liveTasks = useStore((s) => s.twin.tasks);
  const paused = useStore((s) => s.paused);
  const v = d.verification;
  const proposal = d.decisions[d.decisions.length - 1];
  const original = d.incident.evidence.original_task_after ?? d.incident.evidence.original_task;
  const captured = d.incident.evidence.replacement_task;
  const retained = v?.business_evidence;
  const replacement = captured ? (v?.business_recovered
    ? { ...(retained?.task ?? liveTasks[captured.id] ?? captured), status: "COMPLETED", assigned_robot: retained?.task?.assigned_robot ?? retained?.event?.robot_id ?? liveTasks[captured.id]?.assigned_robot ?? captured.assigned_robot }
    : liveTasks[captured.id] ?? captured) : null;
  const applied = d.commands.filter((c) => c.status === "APPLIED");
  const active = ({ INVESTIGATING: 1, WAITING_APPROVAL: 2, EXECUTING: 3, VERIFYING: 4, RESOLVED: 5 } as Record<string, number>)[d.status]
    ?? (v?.blocked_kind ? 4 : 1);
  const terminal = d.status === "BLOCKED" || d.status === "CANCELLED";
  const headings: Record<string, string> = {
    INVESTIGATING: "正在检查设备故障与任务影响", WAITING_APPROVAL: `批准解除 ${d.robot_id} 仿真故障`,
    EXECUTING: "方案已批准，等待恢复指令应用", VERIFYING: v?.device_recovered ? "设备验证已通过，等待业务验证" : "恢复指令已应用，正在验证结果",
    RESOLVED: v?.business_applicable === false ? "设备已稳定恢复" : "设备恢复，受影响任务已完成", BLOCKED: "处理已阻塞，需要人工介入", CANCELLED: "本次处理已取消",
  };
  return <div className="squad-progress">
    <div className="squad-title-row"><h2><button className="squad-robot" onClick={() => onRobot(d.robot_id)}>{d.robot_id}</button> 故障处理</h2><span className={`squad-status status-${d.status}`} role="status">{statusLabels[d.status] ?? d.status}</span></div>
    <p className="squad-meta">故障发生于 Tick {d.incident.fault_tick} · <button className="squad-text-button" onClick={() => useStore.getState().setModal("audit")}>查看故障事件</button></p>
    <ol className="squad-stages" aria-label="故障处理阶段">{stages.map((label, i) => <li key={label} className={`${!terminal && i < active ? "complete" : ""} ${!terminal && i === active ? "current" : ""}`} aria-current={!terminal && i === active ? "step" : undefined}>{!terminal && i < active ? "✓ " : ""}{label}</li>)}</ol>
    <section className="squad-card squad-next" aria-label="当前进展和下一步">
      <div className="squad-eyebrow">{d.status === "WAITING_APPROVAL" ? "下一步 · 需要你审批" : d.status === "RESOLVED" ? "验证通过" : terminal ? "需要关注" : "正在进行"}</div>
      <h3>{headings[d.status] ?? statusLabels[d.status] ?? d.status}</h3>
      {d.reason && <p className="squad-blocked-reason">{d.reason}</p>}
      {d.status === "INVESTIGATING" && <p>已完成 {d.tasks.filter((t) => t.status === "COMPLETED").length}/{d.tasks.length} 项调查。调查完成后生成恢复方案；失败的调查可在技术详情中重试。</p>}
      {d.status === "WAITING_APPROVAL" && proposal && <><p>{proposal.basis.summary}</p><p>批准后将创建恢复命令。设备需连续稳定 10 Tick；关联运输任务需完成后才能闭环。</p><button className="workspace-primary" disabled={busy || !online} onClick={() => onAct(`squads/${d.id}/approve`, { decision_id: proposal.id, version: proposal.version, approved: true })}>批准恢复方案 · v{proposal.version}</button><button className="btn" disabled={busy || !online} onClick={() => onAct(`squads/${d.id}/approve`, { decision_id: proposal.id, version: proposal.version, approved: false })}>拒绝方案</button></>}
      {d.status === "EXECUTING" && <p>已创建 {d.commands.length} 条命令，已应用 {applied.length} 条。应用后自动进入验证阶段。</p>}
      {d.status === "VERIFYING" && <p>{paused ? "仿真已暂停，稳定观察和运输任务无法继续推进。请继续运行仿真。" : "仿真运行中，正在观察设备稳定性和关联任务完成情况。"}</p>}
      {(d.status === "EXECUTING" || d.status === "VERIFYING") && paused && <button className="workspace-primary" disabled={!online || busy} onClick={() => simControl.play()}>继续运行仿真</button>}
      {d.status === "RESOLVED" && <p>{v?.business_applicable === false ? "本次无关联运输任务，设备稳定验证已通过。" : `${d.robot_id} 已通过稳定验证；${replacement?.id ?? "关联任务"} 已完成${replacement?.assigned_robot ? `，承接机器人 ${replacement.assigned_robot}` : ""}。`}处理记录和验收证据已保留。</p>}
      {d.status === "CANCELLED" && <p>本次记录仅供回看，请选择当前运行的小队或准备新的演练。</p>}
      {d.status === "BLOCKED" && v?.blocked_kind === "REFAULT" && <p>设备再次故障，请先人工核实设备状态。本次恢复命令不能重复执行。</p>}
      {d.status === "BLOCKED" && <div className="squad-actions">{!d.commands.some((c) => ["APPLIED", "UNCERTAIN"].includes(c.status)) && <button className="btn" disabled={busy || !online} onClick={() => onAct(`squads/${d.id}/reinvestigate`)}>重新调查</button>}{["DEVICE_TIMEOUT", "BUSINESS_TIMEOUT"].includes(v?.blocked_kind ?? "") && <button className="btn" disabled={busy || !online} onClick={() => onAct(`squads/${d.id}/reverify`)}>重新验证</button>}</div>}
    </section>
    <section className="squad-card" aria-label="受影响的运输任务"><h3>受影响的运输任务</h3>{original ? <><div className="squad-task-chain">{[original, replacement].filter((t): t is TaskReference => !!t).map((t, i) => <div className="squad-task-link" key={t.id}>{i > 0 && <span aria-hidden="true">→</span>}<button className="squad-task-node" onClick={() => onTask(t)}><strong>{t.id} · {i === 0 ? "原任务" : "替代任务"}</strong><span>{t.assigned_robot ?? "待承接"} · {taskLabels[t.status] ?? t.status}</span></button></div>)}</div><p>{original.source} → {original.destination}</p>{!replacement && <p>尚无替代任务记录。</p>}</> : <p>本次无关联运输任务，仅验证设备恢复。</p>}</section>
    <section className="squad-card" aria-label="恢复验收"><h3>恢复验收</h3><div className="squad-verification-row"><span>设备恢复</span><strong className={v?.device_recovered ? "squad-success" : ""}>{v?.device_recovered ? "✓ 稳定验证通过" : d.status === "VERIFYING" ? `观察中 · ${v?.stable_ticks ?? 0}/10 Tick` : "待验证"}</strong></div>{d.status === "VERIFYING" && !v?.device_recovered && <progress max={10} value={Math.min(v?.stable_ticks ?? 0, 10)} aria-label="设备连续稳定观察" />}
      <div className="squad-verification-row"><span>业务恢复</span><strong className={v?.business_applicable !== false && v?.business_recovered ? "squad-success" : ""}>{v?.business_applicable === false ? "不适用 · 无关联任务" : v?.business_recovered ? "✓ 替代任务已完成" : "等待关联任务完成"}</strong></div>
      {v?.device_evidence && <p>设备：Tick {v.device_evidence.tick} · 连续稳定 {v.device_evidence.stable_ticks} Tick</p>}{retained && <p>业务：Tick {retained.tick} · {replacement?.id}{replacement?.assigned_robot && ` · ${replacement.assigned_robot}`}</p>}
    </section>
    <section className="squad-history" aria-label="处理时间线"><h3>处理时间线</h3><ol><li><strong>故障发生</strong><p>Tick {d.incident.fault_tick} · {d.robot_id} 故障</p></li>{d.comments.map((c) => <li key={c.id}><strong>{c.text}</strong><p>记录 #{c.event_sequence}{c.created_at != null && ` · ${new Date(c.created_at * 1000).toLocaleTimeString("zh-CN", { hour12: false })}`}</p></li>)}</ol></section>
  </div>;
}
