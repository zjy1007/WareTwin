import { useEffect, useState } from 'react';
import { useStore } from '../../state/store';
import { useCollaboration } from '../../state/collaboration';
import type { SquadDetail } from '../../services/squads';
import { SquadChat } from './SquadChat';
import { SquadProgress } from './SquadProgress';

const labels: Record<string, string> = { INVESTIGATING: '调查中', WAITING_APPROVAL: '等待审批', EXECUTING: '执行中', VERIFYING: '验证中', RESOLVED: '处理完成', BLOCKED: '处理阻塞', CANCELLED: '已取消' };
export function SquadIncident({ detail: d, online, busy, onAct, onRobot, onReturn }: {
  onReturn?: () => void; detail: SquadDetail; online: boolean; busy: boolean;
  onAct: (path: string, body?: unknown) => Promise<void>; onRobot: (id: string) => void;
}) {
  const [tab, setTab] = useState('处理概览');
  const [requirements, setRequirements] = useState(false);
  const focus = useCollaboration(s => s.focusMessage);
  const robot = useStore(s => s.twin.robots[d.incident.robot_id]);
  const tasks = useStore(s => s.twin.tasks);
  useEffect(() => { if (focus || onReturn) setTab('Agent 协作'); }, [focus, !!onReturn]);
  const rid = d.incident.robot_id;
  const original = d.incident.evidence.original_task;
  const captured = d.incident.evidence.replacement_task;
  const replacement = captured ? tasks[captured.id] ?? captured : null;
  const loaded = replacement?.dispatch_hold_reason?.includes('载货') || (replacement?.dispatch_hold && robot && robot.load.current > 0);
  const blocked = d.status === 'BLOCKED' || loaded;
  const reason = loaded ? '载货故障，需要人工处理载荷交接，不能再次取货。' : d.reason;
  const stage = ({ INVESTIGATING: 1, WAITING_APPROVAL: 2, EXECUTING: 3, VERIFYING: 4, RESOLVED: 5, BLOCKED: d.verification?.blocked_kind ? 4 : 3, CANCELLED: 0 } as Record<string, number>)[d.status] ?? 0;
  return <section className={`incident-design ${tab === 'Agent 协作' ? 'incident-chat-active' : ''}`}>
    <header className="incident-title"><div><small>OPERATIONS / SQUAD</small><h2>故障协同处理</h2></div><span className={`incident-badge ${blocked ? 'warning' : ''}`}>{labels[d.status] ?? d.status}</span></header>
    <section className="incident-surface"><div className="incident-title"><h3><button className="squad-text-button" onClick={() => onRobot(rid)}>♧ {rid}</button> · 移动机器人</h3><span className="incident-badge">{blocked ? '待人工处理' : labels[d.status]}</span></div><p>{reason ?? (d.status === 'RESOLVED' ? '设备与关联业务已完成验收。' : '正在协同调查设备状态与运输任务影响。')}</p><small>Tick {d.incident.fault_tick} · Squad {d.id.slice(0, 12)}…</small></section>
    <div className="incident-title"><h3>处置进度</h3><span className={blocked ? 'incident-warning' : ''}>{blocked ? '等待人工处理' : labels[d.status]}</span></div>
    <ol className="incident-steps" aria-label="处置进度">{['发现', '调查', '决策', '执行', '验证', '完成'].map((s, i) => <li key={s} className={i < stage ? 'done' : i === stage ? blocked ? 'blocked' : 'current' : ''} aria-current={i === stage ? 'step' : undefined}><span />{s}</li>)}</ol>
    <nav className="incident-tabs" aria-label="故障处理视图">{['处理概览', 'Agent 协作', '事件记录'].map(t => <button key={t} aria-pressed={tab === t} onClick={() => setTab(t)}>{t}</button>)}</nav>
    {tab === '处理概览' && <>
      {blocked && <section className="incident-intervention"><h3>⚠ 需要人工介入</h3><p>{reason ?? '请核实设备状态与调查证据。'}</p><button className="workspace-primary" onClick={() => setRequirements(!requirements)} aria-expanded={requirements}>查看人工处理要求 →</button>{requirements && <div><p>{loaded ? '请现场确认货物位置并完成载荷交接；当前版本尚不支持在线确认交接，刷新推荐不会解除限制。' : '请核对电源、载荷、货梯占用及故障周期。处理后可在更多操作中重新调查；已有恢复命令不得重复执行。'}</p><button className="btn" onClick={() => onRobot(rid)}>定位 {rid}</button></div>}</section>}
      <section className="incident-surface"><h3>诊断与处置摘要</h3><dl className="incident-summary"><div><dt>设备状态</dt><dd>{robot ? `${robot.fsm} · ${Math.round(robot.battery)}%` : '当前运行无此设备'}</dd></div><div><dt>关联运输任务</dt><dd>{original?.id ?? '无'}</dd></div><div><dt>业务接替</dt><dd>{!captured ? '不适用' : d.verification?.business_recovered ? '已完成' : replacement?.dispatch_hold ? loaded ? '等待货物交接' : '等待确认指派' : replacement?.assigned_robot ?? '等待处理'}</dd></div><div><dt>设备验收</dt><dd>{d.verification?.device_recovered ? '稳定验证通过' : '待验证'}</dd></div></dl><details><summary>查看诊断证据</summary>{d.tasks.map(t => <p key={t.id}>{t.role} · {t.result?.summary ?? t.error ?? t.status}</p>)}</details></section>
      <button className="incident-agent-entry" onClick={() => setTab('Agent 协作')}><strong>☏ Agent 协作 →</strong><span>查看 {rid} 故障上下文、群消息与任务指派</span></button>
    </>}
    <div hidden={tab !== 'Agent 协作'}><SquadChat onBack={onReturn ?? (() => setTab('处理概览'))} detail={d} online={online} busy={busy} onAct={onAct} onRobot={onRobot} /></div>
    {tab === '事件记录' && <section className="incident-timeline"><h3>故障处理时间线</h3><ol><li><strong>故障发生</strong><p>Tick {d.incident.fault_tick} · {rid} 状态异常</p></li>{d.comments.map(c => <li key={c.id}><strong>{c.text}</strong><p>记录 #{c.event_sequence}{c.created_at ? ` · ${new Date(c.created_at * 1000).toLocaleTimeString('zh-CN')}` : ''}</p></li>)}</ol></section>}
    <footer className="incident-footer"><small>{rid} · Squad 工作台</small><details><summary>••• 更多操作</summary><SquadProgress detail={d} online={online} busy={busy} onAct={onAct} onRobot={onRobot} onTask={() => useStore.getState().setModal('tasks')} /></details></footer>
  </section>;
}
