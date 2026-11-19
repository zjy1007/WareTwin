export type Decision = {
 id:string;run_id:string;kind:string;title:string;description:string;recommendation:string;status:string;priority:string;squad_ids:string[];version:number;planVersion?:number;created_at:number;evidence:unknown;
 history:Array<{at:number;actor:string;action:string;result?:unknown}>;
 riskLevel?:string;approvalMode?:string;approvalStatus?:string;safetyCheckStatus?:string;executionStatus?:string;verificationStatus?:string;physicalVerificationStatus?:string;
 proposal?:{title:string;description:string;expected_effect:string;key_risk:string;reason:string;environment:string;scope:Array<{squad_id:string;robot_id:string;fault_event_id:string}>};
 evidence_items?:Array<{id:string;source:string;summary:string;validity:string;collected_tick?:number;collected_at?:number;measurements?:Array<{name:string;value:number;unit:string}>;data:unknown;event_id:string}>;
 safety_checks?:Array<{name:string;status:string}>;
 related_squads?:Array<{id:string;name:string;robot_id:string;status:string;fault_event_id:string}>;
 execution?:{commands:unknown[];verification:unknown[];executor:string;next_step:string};
 timeline?:Array<{at:number;actor:string;action:string;label:string;version?:number;reason?:string;question?:string;result?:unknown}>;
 completed_at?:number;observed_tick?:number;
};
export type DecisionAction = (action:string, body?:{reason?:string;question?:string;version?:number;client_id?:string})=>Promise<void>;

import { useEffect, useRef, useState } from 'react';
import { useCollaboration } from '../../state/collaboration';
import { squadRequest } from '../../services/squads';


type Squad = {executing:boolean;id:string;robot_id:string;status:string;reason:string|null;latest:string;fault_event_id:string;fault_tick:number};
type Command = {id:string;question:string;status:string;intent:string;squad_ids:string[];analysis?:string[];decision_ids?:string[];error?:string;coordination_task?:{status:string;summary:string};agent_run_id:string};
type Snapshot = {run_id:string;tick:number;updated_at:number;metrics:{intervention:number;decisions:number;executing:number;completed:number};squads:Squad[];decisions:Decision[];commands:Command[]};
const pending = ['PENDING_EVALUATION','PENDING_APPROVAL','DEFERRED'];
const labels:Record<string,string>={PENDING_EVALUATION:'待评估',PENDING_APPROVAL:'待审批',APPROVED:'已批准',REJECTED:'已驳回',DEFERRED:'已暂缓',EXECUTING:'执行中',PENDING_VERIFICATION:'待验证',COMPLETED:'已完成',CANCELLED:'已取消',BLOCKED:'已阻塞',INVESTIGATING:'调查中',WAITING_APPROVAL:'待审批',VERIFYING:'待验证',RESOLVED:'已完成',SUCCEEDED:'分析完成',FAILED:'失败',RUNNING:'执行中',QUEUED:'等待分析',TIMED_OUT:'已超时'};
export function LeaderCommandCenter({online,runId,stale,onSquad,onRobot}:{online:boolean;runId:string|null;stale:boolean;onSquad:(id:string)=>void;onRobot:(id:string)=>void}) {
  const [data,setData]=useState<Snapshot|null>(null);
  const [error,setError]=useState('');
  const [actionError,setActionError]=useState('');
  const [filter,setFilter]=useState('all');
  const [decision,setDecision]=useState<string|null>(null);
  const [question,setQuestion]=useState('');
  const [busy,setBusy]=useState(false);
  const [wide,setWide]=useState(false);
  const [staleFetch,setStaleFetch]=useState(false);
  const generation=useRef(0);
  const requestKey=useRef<{question:string;id:string}|null>(null);
  const ready=online && !stale && !staleFetch && data?.run_id===runId;
  async function refresh(token=generation.current) {
    try { const next=await squadRequest<Snapshot>('command-center'); if(token!==generation.current)return;setData(next);setStaleFetch(false);setError(''); }
    catch(e){if(token===generation.current){setStaleFetch(true);setError((e as Error).message);}}
  }
  useEffect(()=>{const token=++generation.current;setData(null);setDecision(null);setFilter('all');if(!online)return;void refresh(token);const timer=setInterval(()=>void refresh(token),2000);return()=>{generation.current++;clearInterval(timer);};},[online,runId]);
  useEffect(()=>setActionError(''),[decision]);
  const current=data?.decisions.find(d=>d.id===decision);
  async function act(action:string, body: Parameters<DecisionAction>[1] = {}) {
    if(!ready||!current||busy)return;setBusy(true);setActionError('');
    try{await squadRequest(`command-center/decisions/${current.id}`,{...body,action,version:body.version??current.version,client_id:body.client_id??crypto.randomUUID()});await refresh();} 
    catch(e){setActionError((e as Error).message);throw e;}finally{setBusy(false);}
  }
  async function send() {
    if(!ready||!question.trim()||busy)return;setBusy(true);
    const q=question.trim();if(requestKey.current?.question!==q)requestKey.current={question:q,id:crypto.randomUUID()};
    try{await squadRequest('command-center/commands',{question:q,client_id:requestKey.current!.id});setQuestion('');requestKey.current=null;await refresh();}
    catch(e){setError((e as Error).message);}finally{setBusy(false);}
  }
  const queue=data?.decisions.filter(d=>filter==='completed'?d.status==='COMPLETED':filter==='executing'?['EXECUTING','PENDING_VERIFICATION'].includes(d.status):filter==='intervention'?d.kind==='MANUAL' && pending.includes(d.status):pending.includes(d.status))??[];
  const squads=(data?.squads??[]).filter(s=>filter==='intervention'?s.status==='BLOCKED':filter==='executing'?s.executing:filter==='completed'?s.status==='RESOLVED':filter==='decisions'?data?.decisions.some(d=>pending.includes(d.status)&&d.squad_ids.includes(s.id)):s.status!=='CANCELLED').sort((a,b)=>(a.status==='BLOCKED'?-1:a.status==='RESOLVED'?1:0)-(b.status==='BLOCKED'?-1:b.status==='RESOLVED'?1:0));
  return <section className={`leader-command-center ${wide?'command-wide':''}`}>
    <section className="command-section"><header><h2>全局运行态势</h2><span className="command-tag">{data ? data.metrics.intervention+data.metrics.decisions>0?'存在待处理事项':'暂无待处理事项':'同步中'}</span></header>
      <GlobalSituation metrics={data?.metrics} filter={filter} onFilter={f=>setFilter(filter===f?'all':f)} />
      <small>介入、执行、完成按 Squad 计数；待决策按独立事项计数。协作结果不代表设备当前健康状态。</small>
    </section>
    {(!online||stale||staleFetch) && <p role="status" className="leader-warning">{!online?'后端未连接，操作不可用。':'数据更新中断，显示上次快照；连接恢复前不可审批。'}</p>}
    {error && <p role="alert" className="leader-warning">{error}</p>}
    {!data && online && !error && <p>正在获取全局决策与小队…</p>}
    <section className="command-section"><header><h2>队长决策中心</h2><small>{queue.length} 项</small></header><DecisionQueue decisions={queue} onSelect={setDecision} />
      <details><summary>决策历史与执行追踪</summary>{data?.decisions.filter(d=>!pending.includes(d.status)).map(d=><button key={d.id} className="command-history-row" onClick={()=>setDecision(d.id)}>{d.title} · {labels[d.status]??d.status}</button>)}</details>
    </section>
    <section className="command-section"><header><h2>Squad 协作状态</h2><select aria-label="筛选协作状态" value={filter} onChange={e=>setFilter(e.target.value)}><option value="all">全部</option><option value="intervention">待介入</option><option value="decisions">待决策</option><option value="executing">执行中</option><option value="completed">已完成</option></select></header><SquadStatusList squads={squads.filter(s=>s.status!=='RESOLVED'||filter==='completed')} onSquad={onSquad} />{filter!=='completed'&&<details><summary>已完成小队</summary><SquadStatusList squads={squads.filter(s=>s.status==='RESOLVED')} onSquad={onSquad}/></details>}</section>
    <section className="command-input"><header><h2>队长指挥</h2><button className="squad-text-button" onClick={()=>setWide(!wide)}>{wide?'收起':'展开'}</button></header><p>查询全局态势、分析风险或发起跨 Squad 分析任务。</p><div className="leader-prompts">{['总结当前态势','查看风险','协调小队'].map(q=><button className="chip" key={q} onClick={()=>setQuestion(q)}>{q}</button>)}</div><form onSubmit={e=>{e.preventDefault();void send();}}><textarea aria-label="队长指挥输入" value={question} onChange={e=>setQuestion(e.target.value)} placeholder="向队长下达指令或提问…" maxLength={2000}/><button className="btn primary" disabled={!ready||busy||!question.trim()}>{busy?'执行中…':'发送'}</button></form><small>规则分析 · 协调派发调查请求；设备与运输任务需单独审批。</small>
      {data?.commands.slice().reverse().map(c=><LeaderCommandResult key={c.id} command={c} onSquad={onSquad} onDecision={setDecision} />)}
    </section>
    {current&&<DecisionDetail key={current.id} error={actionError} decision={current} ready={!!ready} busy={busy} onAction={act} onClose={()=>setDecision(null)} onSquad={id=>{ useCollaboration.setState({decisionContext:{decisionId:current.id,faultEventId:current.related_squads?.find(s=>s.id===id)?.fault_event_id}}); onSquad(id); }} onRobot={onRobot} />}
  </section>;
}
function GlobalSituation({metrics,filter,onFilter}:{metrics?:Snapshot['metrics'];filter:string;onFilter:(f:string)=>void}) {return <div className="command-metrics">{[['intervention','待介入'],['decisions','待决策'],['executing','执行中'],['completed','已完成']].map(([key,label])=><button key={key} aria-pressed={filter===key} onClick={()=>onFilter(key)}><strong>{metrics?.[key as keyof typeof metrics]??'—'}</strong><span>{label}</span></button>)}</div>;}
function DecisionQueue({decisions,onSelect}:{decisions:Decision[];onSelect:(id:string)=>void}) {return decisions.length?<div>{decisions.map(d=><button className="command-decision" key={d.id} onClick={()=>onSelect(d.id)}><header><strong>{d.title}</strong><span className={`command-tag priority-${d.priority}`}>{({HIGH:'高',MEDIUM:'中',LOW:'低'} as Record<string,string>)[d.priority]}优先级</span></header><p>{d.description}</p><footer><span>关联 {d.squad_ids.length} 个 Squad · {labels[d.status]}</span><span>查看决策 ›</span></footer></button>)}</div>:<p className="command-empty">当前筛选下暂无决策事项。</p>;}
function SquadStatusList({squads,onSquad}:{squads:Squad[];onSquad:(id:string)=>void}) {return <div>{squads.length?squads.map(s=><button key={s.id} className="command-squad-row" onClick={()=>onSquad(s.id)}><span className="command-robot">♙</span><div><strong>{s.robot_id} 故障协作</strong><p>{s.status==='RESOLVED'?'本次处置已完成；设备健康需独立确认':s.reason??s.latest}</p></div><span>{labels[s.status]??s.status} ›</span></button>):<p className="command-empty">暂无对应小队。</p>}</div>;}
function LeaderCommandResult({command:c,onSquad,onDecision}:{command:Command;onSquad:(id:string)=>void;onDecision:(id:string)=>void}) {return <article className="command-result"><header><strong>{c.question}</strong><small>{labels[c.status]??c.status}</small></header>{c.analysis?.map((a,i)=><p key={i}>{a}</p>)}{c.error&&<p role="alert">{c.error}</p>}{c.coordination_task&&<p>协调分析任务：{c.coordination_task.status} · {c.coordination_task.summary}</p>}<div>{c.squad_ids.map(id=><button key={id} className="chip" onClick={()=>onSquad(id)}>Squad {id.slice(0,9)} ↗</button>)}{c.decision_ids?.map(id=><button className="chip" key={id} onClick={()=>onDecision(id)}>查看决策</button>)}</div><small>任务 {c.id.slice(0,12)} · AgentRun {c.agent_run_id.slice(0,12)}</small></article>;}

function DecisionDetail({decision:d,ready,busy,onAction,onClose,onSquad,onRobot}:{decision:Decision;ready:boolean;busy:boolean;onAction:DecisionAction;onClose:()=>void;onSquad:(id:string)=>void;onRobot:(id:string)=>void;error?:string}) {
 return <section className="command-detail" role="dialog" aria-label="决策详情"><header><h2>{d.title}</h2><button className="btn" onClick={onClose}>关闭</button></header><p>{labels[d.status]} · v{d.version}</p><h3>事件背景与分析</h3><p>{d.description}</p><h3>推荐方案</h3><p>{d.recommendation}</p><details><summary>证据依据</summary><pre>{JSON.stringify(d.evidence,null,2)}</pre></details><h3>关联 Squad</h3>{d.squad_ids.map(id=><button className="chip" key={id} onClick={()=>onSquad(id)}>{id.slice(0,12)} ↗</button>)}<button className="btn" onClick={()=>{const rid=/R\d+/.exec(d.title)?.[0];if(rid)onRobot(rid);}}>定位设备</button><div className="command-actions">{[['APPROVE','批准并执行'],['REJECT','驳回'],['DEFER','暂缓'],['ANALYZE','补充分析']].map(([action,label])=><button className="btn" key={action} disabled={!ready||busy||!pending.includes(d.status)} onClick={()=>void onAction(action).catch(()=>{})}>{label}</button>)}</div><details><summary>决策历史与执行结果</summary><pre>{JSON.stringify(d.history,null,2)}</pre></details></section>;
}
