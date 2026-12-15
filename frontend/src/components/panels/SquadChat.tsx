import { LeaderTrace } from "./LeaderTrace";
import { useEffect, useRef, useState } from "react";
import { squadRequest, type SquadDetail, type TaskReference } from "../../services/squads";
import { useCollaboration, type ChatMessage } from "../../state/collaboration";
import { useStore } from "../../state/store";
import { simControl } from "../../simulation/runner";

type Candidate = { robot_id: string; score: number; distance_m: number; battery: number; workload: string; congestion: number; health: number };
type Proposal = { id: string; robot_id: string; version: number; status: string; task_id: string; candidates: Candidate[] };
type Dispatch = { task: TaskReference | null; candidates: Candidate[]; unavailable: Array<{ robot_id: string; reason: string }>; reason: string | null; proposal: Proposal | null; tick: number };
const EMPTY_MESSAGES: ChatMessage[] = [];
const authors: Record<string, string> = { OPERATOR: "你", INCIDENT_LEADER: "队长", ROBOT: "Robot · 设备调查", FLEET: "Fleet · 调度调查", SYSTEM: "系统" };
const statusLabels: Record<string, string> = { WAITING: "等待指派", ASSIGNED: "已接单", IN_PROGRESS: "运输执行中", COMPLETED: "已完成", TRANSFERRED: "再次中断", FAILED: "执行失败", CANCELLED: "已取消" };

export function SquadChat({ detail: d, online, busy, onAct, onRobot, onBack }: {
  onBack?: () => void; detail: SquadDetail; online: boolean; busy: boolean;
  onAct: (path: string, body?: unknown) => Promise<void>; onRobot: (id: string) => void;
}) {
  const runId = useCollaboration((s) => s.runId);
  const messages = useCollaboration((s) => s.messages[d.id] ?? EMPTY_MESSAGES);
  const focusMessage = useCollaboration((s) => s.focusMessage);
  const robots = useStore((s) => s.twin.robots);
  const followed = useCollaboration(s => s.follow);
  const paused = useStore((s) => s.paused);
  const liveTasks = useStore((s) => s.twin.tasks);
  const [dispatch, setDispatch] = useState<Dispatch | null>(null);
  const [text, setText] = useState("");
  const [agent, setAgent] = useState("Leader");
  const [target, setTarget] = useState(d.incident.robot_id);
  const [operation, setOperation] = useState("TEXT");
  const [panel, setPanel] = useState("");
  const [review, setReview] = useState("");
  const [wide, setWide] = useState(false);
  const showTools = false;
  const showRequirements = panel === 'review';
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [hasMore, setHasMore] = useState(false);
  const [unread, setUnread] = useState(false);
  const list = useRef<HTMLDivElement>(null);
  const atBottom = useRef(true);
  const readonly = !online || runId !== d.run_id || ['CANCELLED', 'RESOLVED'].includes(d.status);
  const locked = readonly || sending || busy;
  const captured = d.incident.evidence.replacement_task;
  const retained = d.verification?.business_evidence;
  const replacement = captured ? d.verification?.business_recovered
    ? { ...(retained?.task ?? liveTasks[captured.id] ?? dispatch?.task ?? captured), status: 'COMPLETED', assigned_robot: retained?.task?.assigned_robot ?? retained?.event?.robot_id ?? liveTasks[captured.id]?.assigned_robot ?? captured.assigned_robot }
    : liveTasks[captured.id] ?? dispatch?.task ?? captured : null;
  const original = d.incident.evidence.original_task_after ?? d.incident.evidence.original_task;
  const proposal = dispatch?.proposal;
  const latest = messages.slice().reverse().find(m => m.payload.analysis_id);
  const steps = latest ? messages.filter(m => m.payload.analysis_id === latest.payload.analysis_id) : [];
  const traceVisible = latest &&
    (!latest.payload.proposal_id || !proposal || proposal.id === latest.payload.proposal_id);
  const repair = d.decisions[d.decisions.length - 1];
  const mention = /@([a-z0-9]*)$/i.exec(text);
  const mentions = mention ? ['Leader', 'Robot', 'Fleet', ...Object.keys(robots)].filter((rid) => rid.toLowerCase().startsWith(mention[1].toLowerCase())).slice(0, 8) : [];
  const recipients = [...new Set([d.incident.robot_id, ...messages.flatMap((m) => m.robot_id ? [m.robot_id] : [])])];
  const scrollToBottom = () => { if (list.current) list.current.scrollTop = list.current.scrollHeight; atBottom.current = true; setUnread(false); };

  async function loadHistory(before?: number) {
    const page = await squadRequest<{ messages: ChatMessage[]; has_more: boolean }>(`squads/${d.id}/messages${before ? `?before_sequence=${before}` : ''}`);
    const previousHeight = list.current?.scrollHeight ?? 0;
    useCollaboration.getState().ingest(page.messages);
    setHasMore(page.has_more);
    if (before) requestAnimationFrame(() => { if (list.current) list.current.scrollTop += list.current.scrollHeight - previousHeight; });
  }
  async function refreshDispatch() {
    setDispatch(await squadRequest<Dispatch>(`squads/${d.id}/dispatch-candidates`));
  }
  useEffect(() => {
    if (!online) return;
    let stopped = false;
    const poll = async () => {
      try {
        const next = await squadRequest<Dispatch>(`squads/${d.id}/dispatch-candidates`);
        if (!stopped) setDispatch(next);
      } catch (e) { if (!stopped) setError((e as Error).message); }
    };
    void loadHistory().catch((e) => { if (!stopped) setError(e.message); });
    void poll();
    const timer = setInterval(poll, 2000);
    return () => { stopped = true; clearInterval(timer); };
  }, [d.id, online]);
  useEffect(() => {
    if (traceVisible && latest && !focusMessage && atBottom.current) {
      list.current?.querySelector(".leader-trace .trace-row:last-child")?.scrollIntoView({block:"nearest"});
    } else if (atBottom.current) scrollToBottom(); else setUnread(true);
  }, [messages.length]);
  useEffect(() => {
    if (!focusMessage) return;
    const node = document.getElementById(`chat-${focusMessage}`);
    if (node) { node.scrollIntoView({ block: "center" }); atBottom.current = false; }
  }, [focusMessage, messages.length]);

  async function execute(fn: () => Promise<unknown>) {
    if (locked) return;
    setSending(true); setError("");
    try { await fn(); await refreshDispatch(); await loadHistory(); }
    catch (e) { setError((e as Error).message); await refreshDispatch().catch(() => {}); }
    finally { setSending(false); }
  }
  function propose(rid?: string) {
    return execute(() => squadRequest(`squads/${d.id}/dispatch-proposals`, { client_message_id: crypto.randomUUID(), target_robot_id: rid ?? null }));
  }
  function send() {
    if (operation === 'DISPATCH') { void propose(target); return; }
    void execute(async () => {
      await squadRequest(`squads/${d.id}/messages`, {
        client_message_id: crypto.randomUUID(), kind: operation === 'TEXT' ? 'TEXT' : 'QUERY',
        text: operation === 'TEXT' && agent && !/^@/.test(text.trim()) ? `@${agent} ${text}` : text, target_robot_id: operation === 'TEXT' ? null : target,
        action: operation === 'TEXT' ? null : operation,
      });
      setText("");
    });
  }
  return <section className={`squad-chat messenger-layout ${wide ? "messenger-wide" : ""}`} aria-label="Squad 协作群">
    <header className="chat-heading"><button className="btn" aria-label="返回处理概览" onClick={onBack}>‹</button><h2>{d.incident.robot_id} 故障协作群</h2><div><button className="btn" aria-label="查看群成员" onClick={() => setPanel(panel === 'members' ? '' : 'members')}>♙</button><button className="btn" aria-label="更多菜单" onClick={() => setPanel(panel === 'more' ? '' : 'more')}>•••</button></div></header>
    <div className="chat-members" hidden={!showTools}><span>队长 · Robot · Fleet</span>{recipients.map((rid) => <button key={rid} className="squad-text-button" onClick={() => onRobot(rid)}>@{rid}</button>)}</div>
    <div className="messenger-scroll" ref={list} onScroll={() => { const el = list.current; if (el) atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 45; }}>
    <details className="chat-task-summary"><summary>当前任务与恢复结果</summary><section className="squad-card chat-task" aria-label="当前运输任务"><div className="leader-section-heading"><h3>业务接替</h3><strong>{d.verification?.business_recovered && d.verification.business_applicable ? '✓ 已完成' : replacement?.dispatch_hold ? '等待确认指派' : replacement ? statusLabels[replacement.status] ?? replacement.status : '不适用'}</strong></div>
      {original ? <><p>{original.source} → {original.destination}</p><p>{original.id} 原任务 → {replacement?.id ?? '等待替代任务'}</p><p>承接机器人：{replacement?.assigned_robot ? <button className="squad-text-button" onClick={() => onRobot(replacement.assigned_robot!)}>@{replacement.assigned_robot}</button> : '等待指派'}</p></> : <p>本次没有运输任务，仅处理设备恢复。</p>}
      <div className="chat-device-result"><span>设备恢复</span><strong>{d.verification?.device_recovered ? '✓ 稳定验证通过' : d.status === 'WAITING_APPROVAL' ? '等待恢复审批' : d.status === 'VERIFYING' ? `稳定观察 ${d.verification?.stable_ticks ?? 0}/10 Tick` : d.status === 'BLOCKED' ? '需要人工核实' : '处理中'}</strong></div>
    </section>
    </details>
    {!online && <p className="chat-notice">后端未连接，群内控制不可用。</p>}
    <div className="chat-messages" role="log" aria-label="群消息" onScroll={() => { const el = list.current; if (el) { atBottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 45; if (atBottom.current) setUnread(false); } }}>
      {hasMore && <button className="chat-history-button" disabled={sending} onClick={() => { atBottom.current = false; void loadHistory(messages[0]?.sequence).catch((e) => setError(e.message)); }}>加载更早消息</button>}
      {!messages.length && <p>暂无群消息，旧小队记录可在下方技术详情中查看。</p>}
      {messages.filter(m => !(traceVisible && steps.includes(m) && !["HOLD","FAILED"].includes(m.payload.phase ?? "")) && !(m.kind === 'PROGRESS' && (m.text.includes('开始第') || m.text.includes('已创建小队')))).map((m) => <article id={`chat-${m.id}`} key={m.id} className={`chat-message ${m.sender_type === 'USER' ? 'chat-user' : ''} ${m.kind === 'PROGRESS' && (m.text.includes('开始第') || m.text.includes('已创建小队')) ? 'chat-light-event' : ''} ${focusMessage === m.id ? 'chat-focused' : ''}`}>
        <span className={`chat-avatar avatar-${m.sender_id.toLowerCase()}`} aria-hidden="true">{m.sender_type === 'USER' ? '人' : m.sender_id === 'INCIDENT_LEADER' ? '♛' : '🤖'}</span>
        <div className="chat-message-body"><div className="chat-message-heading"><strong>{m.sender_type === 'ROBOT' ? <button onClick={() => onRobot(m.sender_id)}>{m.sender_id}</button> : ({ ROBOT: 'Robot', FLEET: 'Fleet', INCIDENT_LEADER: '队长', OPERATOR: '你' } as Record<string, string>)[m.sender_id] ?? authors[m.sender_id] ?? m.sender_id}</strong>{m.sender_type !== 'USER' && <span className="chat-role-tag">{m.sender_type === 'ROBOT' ? '设备代理' : m.sender_id === 'SYSTEM' ? '系统' : 'Agent'}</span>}</div><div className="chat-bubble-line"><div className="chat-bubble">
        <p>{m.text}</p>
        {m.payload.phase && m.robot_id && <button className="squad-text-button" onClick={() => onRobot(m.robot_id!)}>定位 {m.robot_id}</button>}
        {m.payload.analysis_id && ["HOLD","FAILED"].includes(m.payload.phase ?? "") &&
          messages.slice().reverse().find(item => item.payload.analysis_id)?.id === m.id &&
          <button className="btn" disabled={locked} onClick={() => void execute(() => squadRequest(`squads/${d.id}/analyses`, {analysis_id:m.payload.analysis_id}))}>重新补查</button>}
        {m.payload.evidence && <details><summary>{m.payload.mode ?? "协作调查"} · 查看证据</summary><pre style={{whiteSpace:"pre-wrap",overflowWrap:"anywhere"}}>{JSON.stringify(m.payload.evidence, null, 2)}</pre></details>}
        {!!m.payload.mentions?.length && <div className="chat-mentions">{m.payload.mentions.map((rid) => <button className="squad-text-button" key={rid} onClick={() => onRobot(rid)}>@{rid}</button>)}</div>}
        {m.kind === 'DISPATCH_PROPOSAL' && <small>{proposal && proposal.id === m.payload.proposal_id ? ({ PROPOSED: '待确认 · 操作卡见下方', APPLIED: '指派已应用', REJECTED: '候选已变化，请重新选择', SUPERSEDED: '已由新提案替代', CANCELLED: '已取消' } as Record<string, string>)[proposal.status] : '历史推荐 · 请以当前指派卡为准'}</small>}
        {m.payload.related_squad_id && <button className="btn" onClick={() => useCollaboration.getState().open(m.payload.related_squad_id!)}>查看新故障小队</button>}
        {m.source_event_id && <details className="chat-evidence"><summary>事件依据</summary><span>{m.source_event_id} · {m.task_id ?? '设备事件'}</span></details>}
      </div><time className="chat-message-time" dateTime={new Date(m.created_at * 1000).toISOString()}>{new Date(m.created_at * 1000).toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit' })}</time></div></div></article>)}
      {d.status === 'BLOCKED' && <article className="chat-intervention-card"><small>Squad · 系统</small><h3>⚠ 需要人工介入</h3><p>{d.reason ?? '请现场核实设备与任务状态。'}</p><dl><dt>设备</dt><dd>{d.incident.robot_id} · 移动机器人</dd><dt>当前状态</dt><dd>{robots[d.incident.robot_id]?.fsm ?? '未知'} · 电量 {Math.round(robots[d.incident.robot_id]?.battery ?? 0)}%</dd></dl><button className="workspace-primary" onClick={() => setPanel('review')} aria-expanded={showRequirements}>查看人工处理要求 →</button></article>}
    </div>
    {traceVisible && <LeaderTrace key={latest.payload.analysis_id} steps={steps} onRobot={onRobot}/>}
    {unread && <button className="chat-unread btn" onClick={scrollToBottom}>有新消息 ↓</button>}
    {replacement?.dispatch_hold && <section className="squad-card chat-dispatch" aria-label="任务指派卡">
      <div className="leader-section-heading"><h3>{dispatch?.reason?.includes('载货') ? '任务接替已暂停 · 等待货物交接' : traceVisible && !proposal ? (['HOLD','FAILED'].includes(latest.payload.phase ?? '') ? '等待重新补查' : '正在分析接替方案') : '队长推荐 · 等待你确认'}</h3><small>候选快照 Tick {dispatch?.tick ?? '—'}</small></div>
      {dispatch?.reason && <p className="chat-notice">{dispatch.reason}</p>}
      {proposal?.status === 'PROPOSED' && <><p><strong>@{proposal.robot_id}</strong> 接替 {proposal.task_id} · v{proposal.version}</p><button className="workspace-primary" disabled={locked || !!dispatch?.reason} onClick={() => void execute(() => squadRequest(`squads/${d.id}/dispatch-proposals/${proposal.id}/confirm`, { version: proposal.version }))}>确认指派 {proposal.robot_id}</button></>}

      <details><summary>查看候选与改选</summary>{dispatch?.candidates.map((c) => <div className="chat-candidate" key={c.robot_id}><div><strong>@{c.robot_id} · 评分 {c.score}</strong><small>{c.distance_m} m · 电量 {c.battery}% · {c.workload === 'LOW' ? '低' : c.workload === 'MEDIUM' ? '中' : '高'}工作量</small></div><button className="btn" disabled={locked} onClick={() => void propose(c.robot_id)}>选择</button></div>)}{dispatch?.unavailable.map((c) => <p key={c.robot_id}>@{c.robot_id} · {c.reason}</p>)}</details>
      <button className="btn" disabled={locked} onClick={() => void propose()}>刷新推荐</button>
    </section>}
    {d.status === 'WAITING_APPROVAL' && repair && <section className="squad-card chat-repair" aria-label="设备恢复审批卡"><h3>设备恢复方案 · v{repair.version}</h3><p>{repair.basis.summary}</p><p>业务指派与设备恢复独立审批。</p><button className="workspace-primary" disabled={locked} onClick={() => onAct(`squads/${d.id}/approve`, { decision_id: repair.id, version: repair.version, approved: true })}>批准恢复 {d.incident.robot_id}</button><button className="btn" disabled={locked} onClick={() => onAct(`squads/${d.id}/approve`, { decision_id: repair.id, version: repair.version, approved: false })}>拒绝恢复方案</button></section>}
    {replacement?.assigned_robot && replacement.status !== 'COMPLETED' && !readonly &&
      <button className="btn" onClick={() => useCollaboration.getState().setFollow(followed === replacement.assigned_robot ? null : replacement.assigned_robot)}>
        {followed === replacement.assigned_robot ? '结束跟车' : '跟随接替车 ' + replacement.assigned_robot}</button>}
    {paused && !readonly && replacement?.assigned_robot && replacement.status !== 'COMPLETED' && <button className="btn" onClick={() => simControl.play()}>已接单，继续运行仿真</button>}
    {error && <p role="alert" className="chat-notice">{error}</p>}
    </div><div className="chat-dock"><div className="chat-quick-actions" aria-label="群快捷操作">{[['investigate','重新调查'],['verify','重新检测'],['review','人工核实'],['device','设备控制'],['dispatch','查询/指派']].map(([id,label]) => <button key={id} className="btn" disabled={!online || (id === 'investigate' && (readonly || d.status !== 'BLOCKED' || d.commands.some(c => ['APPLIED','UNCERTAIN'].includes(c.status))))} onClick={() => setPanel(id)}>{label}</button>)}</div>
    <form className="chat-composer" onSubmit={(e) => { e.preventDefault(); setOperation('TEXT'); void execute(async () => { await squadRequest(`squads/${d.id}/messages`, { client_message_id: crypto.randomUUID(), kind: 'TEXT', text: agent && !/^@/.test(text.trim()) ? `@${agent} ${text}` : text }); setText(''); }); }}>
      <textarea aria-label="群消息内容" rows={2} placeholder="输入消息…" disabled={locked} value={text} onChange={(e) => { setText(e.target.value); }} maxLength={2000} />
      {mentions.length > 0 && <div className="chat-mention-picker" aria-label="选择提及的机器人">{mentions.map((rid) => <button type="button" className="chip" key={rid} onClick={() => { setText(text.replace(/@[a-z0-9]*$/i, `@${rid} `)); if (['Leader', 'Robot', 'Fleet'].includes(rid)) setAgent(rid); else setTarget(rid); }}>@{rid}</button>)}</div>}
      <div className="chat-send-row"><small>{''}</small><button className="btn primary" disabled={locked || !text.trim()}>{sending ? '提交中…' : '发送'}</button></div>
    </form></div>
    {panel && <section className="chat-review-panel" role="dialog" aria-label="协作操作面板"><header><h3>{({members:'群成员',more:'更多',review:'人工核实',verify:'重新检测',investigate:'重新调查',device:'设备控制',dispatch:'查询/指派'} as Record<string,string>)[panel]}</h3><button className="btn" onClick={() => setPanel('')}>关闭</button></header>
      {panel === 'members' && <p>Leader · Robot · Fleet · {recipients.join(' · ')}</p>}
      {panel === 'more' && <button className="btn" onClick={() => { setWide(!wide); setPanel(''); }}>{wide ? '还原侧栏' : '展开宽屏'}</button>}
      {panel === 'review' && <><p>{d.reason ?? dispatch?.reason ?? '请检查电源、载荷和货梯占用。'}</p><p>现场核实记录不会直接解除故障或完成载荷交接。</p><textarea aria-label="现场核实结果" value={review} onChange={e => setReview(e.target.value)} maxLength={2000} /><button className="btn" disabled={locked || !review.trim()} onClick={() => void execute(async () => { await squadRequest(`squads/${d.id}/messages`, {kind:'REVIEW',client_message_id:crypto.randomUUID(),text:review}); setReview(''); setPanel(''); })}>提交核实结果</button></>}
      {panel === 'verify' && <><p>设备：{d.verification?.device_recovered ? '稳定验证通过' : `稳定观察 ${d.verification?.stable_ticks ?? 0}/10 Tick`}；业务：{d.verification?.business_applicable === false ? '不适用' : d.verification?.business_recovered ? '已完成' : '未完成'}</p><button className="btn" disabled={locked || !['DEVICE_TIMEOUT','BUSINESS_TIMEOUT'].includes(d.verification?.blocked_kind ?? '')} onClick={() => onAct(`squads/${d.id}/reverify`)}>确认重新验证</button></>}
      {panel === 'investigate' && <><p>将重新生成调查证据，不会直接恢复设备。</p><button className="btn" disabled={locked || d.status !== 'BLOCKED' || d.commands.some(c => ['APPLIED','UNCERTAIN'].includes(c.status))} onClick={() => onAct(`squads/${d.id}/reinvestigate`)}>确认重新调查</button></>}
      {panel === 'device' && <><p>设备恢复须通过小队恢复审批；审批后由后端检查前置条件并追踪命令。</p><button className="btn" onClick={() => onRobot(d.incident.robot_id)}>定位设备</button>{d.status === 'WAITING_APPROVAL' && repair && <button className="btn" disabled={locked} onClick={() => onAct(`squads/${d.id}/approve`, {decision_id:repair.id,version:repair.version,approved:true})}>批准恢复方案 v{repair.version}</button>}</>}
      {panel === 'dispatch' && <>      <label className="chat-agent-recipient">发送给<select aria-label="选择 Agent" value={agent} disabled={locked} onChange={e => setAgent(e.target.value)}><option value="Leader">@Leader</option><option value="Robot">@Robot</option><option value="Fleet">@Fleet</option><option value="">普通群消息</option></select></label>
      <div className="chat-composer-controls" ><label>@机器人<select aria-label="@机器人" aria-describedby="chat-target-status" value={target} disabled={locked} onChange={(e) => setTarget(e.target.value)}>{Object.keys(robots).map((rid) => <option key={rid} value={rid}>@{rid}</option>)}</select></label><label>操作<select aria-label="群内操作" value={operation} disabled={locked} onChange={(e) => setOperation(e.target.value)}><option value="TEXT">交流记录</option><option value="QUERY_STATUS">查询状态</option><option value="QUERY_TASK">查询任务</option><option value="DISPATCH">指派替代任务</option></select></label></div>
      <p id="chat-target-status" className="hint">{robots[target] ? `@${target} · ${robots[target].fsm === 'IDLE' ? '空闲' : robots[target].fsm} · 电量 ${Math.round(robots[target].battery)}%` : '请选择机器人'}</p>
<button className="btn" disabled={locked} onClick={send}>{operation === 'DISPATCH' ? '生成指派卡' : '执行查询'}</button></>}
    </section>}
  </section>;
}
