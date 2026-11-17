import { useEffect, useRef, useState } from "react";
import { squadRequest, type SquadSummary } from "../../services/squads";
import { buildLeaderOverview } from "./leader-overview-model";

type Citation = { robot_id?: string; task_id?: string; squad_id?: string; event_id?: string };
type Answer = { text: string; tick: number; run_id: string; citations: Citation[] };
type Props = { squads: SquadSummary[]; runId: string | null; online: boolean; stale: boolean; onSquad: (id: string) => void; onCitation: (citation: Citation) => void; onScenarios: () => void };
const statusLabels: Record<string, string> = { INVESTIGATING: "调查中", WAITING_APPROVAL: "待审批", EXECUTING: "执行中", VERIFYING: "验证中", RESOLVED: "闭环完成", BLOCKED: "需介入", CANCELLED: "已取消" };
const progressLabels: Record<string, string> = { INVESTIGATING: "Robot 与 Fleet 分别调查，队长等待证据汇总。", EXECUTING: "方案已批准，正在执行恢复命令。", VERIFYING: "持续验证设备稳定性与关联任务完成情况。" };

export function LeaderOverview({ squads, runId, online, stale, onSquad, onCitation, onScenarios }: Props) {
  const overview = buildLeaderOverview(squads, runId);
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const request = useRef(0);
  useEffect(() => {
    request.current++; setAnswer(null); setError(""); setBusy(false);
    return () => { request.current++; };
  }, [runId, online]);
  async function ask(q: string) {
    if (!q.trim() || !online || !runId || stale || busy) return;
    const id = ++request.current;
    setQuestion(q); setBusy(true); setError(""); setAnswer(null);
    try {
      const reply = await squadRequest<Answer>("factory-leader", { question: q.trim() });
      if (id !== request.current) return;
      if (reply.run_id !== runId) throw new Error("运行已切换，请等待总览更新后重新查询。");
      setAnswer(reply);
    } catch (e) { if (id === request.current) setError((e as Error).message); }
    finally { if (id === request.current) setBusy(false); }
  }
  const ready = online && !!runId;
  function row(squad: SquadSummary, description?: string) {
    return <div className="leader-squad-row" key={squad.id}>
      <div><strong>{squad.robot_id} · {statusLabels[squad.status] ?? squad.status}</strong>
        <small>{squad.cycle != null ? `第 ${squad.cycle} 次故障` : `小队 ${squad.id.slice(0, 11)}`}{squad.fault_tick != null && ` · Tick ${squad.fault_tick}`}</small>
        {description && <p>{description}</p>}
      </div><button className="btn" disabled={!ready || stale} onClick={() => onSquad(squad.id)}>查看小队</button>
    </div>;
  }
  return <div className="leader-overview">
    <header className="leader-heading"><h2>队长总览</h2><span className="leader-caption">{!online ? "后端未连接" : stale ? "数据更新中断" : runId ? "当前运行" : "正在同步"}</span></header>
    <p className="leader-subtitle">判断当前局面，推动小队完成处置。</p>
    <dl className="leader-metrics" aria-label="当前运行的小队统计">{[["需介入", overview.blocked.length], ["待审批", overview.approvals.length], ["处理中", overview.ongoing.length], ["已完成", overview.resolved.length]].map(([label, count]) => <div key={label}><dt>{label}</dt><dd>{ready ? count : "—"}</dd></div>)}</dl>
    {ready ? <>
      {stale && <p className="leader-warning" role="status">显示上次成功同步的记录，请等待连接恢复后操作。</p>}
      <section className="squad-card leader-judgment" aria-label="队长判断">
        <div className="leader-section-heading"><h3>队长判断</h3><span className="leader-rule-label">规则汇总</span></div>
        <p className="leader-conclusion">{overview.heading}</p><p>{overview.summary}</p>
        {overview.blocked.length > 0 && overview.approvals.length > 0 && <p>另有 {overview.approvals.length} 个方案等待审批，可在下方查看。</p>}
        {overview.focus && <button className="leader-next-link" disabled={stale} onClick={() => onSquad(overview.focus.id)}><span>建议先查看</span><strong>{overview.focus.robot_id} · {overview.focus.status === "BLOCKED" ? overview.grouped[0].title : "恢复方案"}</strong><span aria-hidden="true">↗</span></button>}
      </section>
      {overview.focus?.status === "BLOCKED" && <section aria-label="优先查看的小队" className="leader-focus squad-card">
        <div className="leader-section-heading"><h3>{overview.focus.robot_id} · 机器人恢复受阻</h3><span className="leader-warning">人工核实</span></div>
        <p>{overview.focus.reason ?? "需要查看小队证据，确认阻塞原因。"}</p>
        <div className="leader-next-step"><span>队长下一步</span><p>{overview.next}</p></div>
        <button className="btn primary" disabled={stale} onClick={() => onSquad(overview.focus.id)}>查看小队与证据 ↗</button>
      </section>}
      {overview.blocked.length > 0 && <section aria-label="需要介入的小队"><div className="leader-section-heading"><h3>需要介入 <span>{overview.blocked.length}</span></h3><small>按处理原因归类</small></div>
        {overview.grouped.map((group) => <details className="leader-group" key={group.key}><summary><span>{group.title}</span><span>{group.squads.length} 个小队 <span className="leader-chevron">⌄</span></span></summary><p>{group.next}</p>{group.squads.map((s) => row(s, s.reason ?? undefined))}</details>)}
      </section>}
      {overview.approvals.length > 0 && <section className="leader-section" aria-label="待审批方案"><div className="leader-section-heading"><h3>待审批方案 <span>{overview.approvals.length}</span></h3></div><p>查看 Robot 与 Fleet 的调查证据后，在对应小队中审批。</p>{overview.approvals.map((s) => row(s))}</section>}
      {overview.ongoing.length > 0 && <section className="leader-section" aria-label="正在推进的小队"><div className="leader-section-heading"><h3>正在推进 <span>{overview.ongoing.length}</span></h3></div>{overview.ongoing.map((s) => row(s, progressLabels[s.status]))}</section>}
      {!overview.current.length && <button className="btn" disabled={stale} onClick={onScenarios}>打开故障场景</button>}
      {(overview.resolved.length > 0 || overview.cancelled.length > 0) && <details className="leader-group leader-history"><summary><span>已完成与已取消</span><span>{overview.resolved.length + overview.cancelled.length} 个小队 <span className="leader-chevron">⌄</span></span></summary><p>仅显示当前运行的历史结果；不代表设备当前健康状态。</p>{overview.resolved.map((s) => row(s, "该次事故的恢复验证已通过。"))}{overview.cancelled.map((s) => row(s, s.reason ?? "本次处置已取消。"))}</details>}
    </> : <p className="leader-empty">{online ? "正在读取当前运行与小队记录…" : "连接后端后，将显示真实的小队判断、待审批方案和处置进展。"}</p>}
    <section className="leader-query" aria-label="查询队长汇总"><h3>问队长</h3><p>当前提供规则汇总，查询结果以快照保留。</p>
      <div className="leader-prompts">{["仓库摘要", "小队进展", "待审批事项"].map((q) => <button className="chip" disabled={!ready || stale || busy} key={q} onClick={() => void ask(q)}>{q}</button>)}</div>
      <form onSubmit={(e) => { e.preventDefault(); void ask(question); }}><input aria-label="队长查询" value={question} onChange={(e) => setQuestion(e.target.value)} placeholder="查询当前仓库与小队汇总…" disabled={!ready || stale} /><button className="btn" disabled={!ready || stale || busy || !question.trim()}>{busy ? "查询中…" : "查询"}</button></form>
      {error && <p role="alert" className="leader-warning">{error}</p>}
      {answer && <div className="leader-answer" aria-live="polite"><small>查询快照 · Tick {answer.tick}</small><p>{answer.text.split("\n").slice(0, 2).join("\n")}</p><details className="leader-group"><summary>完整回复与证据引用 <span className="leader-chevron">⌄</span></summary><p className="leader-answer-text">{answer.text}</p><div className="leader-citations">{answer.citations.map((c, i) => <button className="cite" key={i} onClick={() => onCitation(c)}>{c.robot_id ?? c.task_id ?? c.squad_id?.slice(0, 11) ?? c.event_id}</button>)}</div></details></div>}
    </section>
    {runId && <details className="leader-technical"><summary>运行信息</summary><p>运行 {runId} · 当前运行 {overview.current.length} 个小队。完整编号和证据在小队详情中查看。</p></details>}
  </div>;
}
