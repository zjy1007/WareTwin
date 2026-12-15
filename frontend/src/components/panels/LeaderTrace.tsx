import { useState } from "react";
import type { ChatMessage } from "../../state/collaboration";

const tools: Record<string,string> = {
  "FLEET.ranking":"Fleet · 实时资格", "FLEET.conflicts":"Fleet · 急单冲突",
  "FLEET.transfer":"Fleet · 任务链", "ROBOT.telemetry":"Robot · 设备状态", "ROBOT.load":"Robot · 载荷",
};
const titles: Record<string, string> = {
  INITIAL: "Fleet 初选", READING: "核对故障证据", REQUESTED: "Leader → Fleet · 补查请求",
  CHECKED: "Fleet · 复核结果", COMPARING: "比较候选", DECISION: "Leader · 决策依据",
  REJECTED: "校验反馈", SUPERSEDED: "已被替代", HOLD: "等待核实", FAILED: "分析中断",
};

type Observation = {
  role?: string; tick?: number; summary?: string; message?: string; ranking?: string[];
  candidates?: {robot_id: string; score: number}[]; first_task?: string;
};

export function LeaderTrace({ steps, onRobot }: { steps: ChatMessage[]; onRobot: (id: string) => void }) {
  const [expanded, setExpanded] = useState(true);
  const last = steps[steps.length - 1];
  const phase = last.payload.phase!;
  const pending = ["INITIAL", "REJECTED", "READING", "REQUESTED", "CHECKED", "COMPARING"].includes(phase);
  const evidence = last.payload.evidence as Record<string, Observation>;
  const refs = new Set(steps.flatMap(m => m.payload.references ?? []));
  const model = steps.find(m => m.payload.model)?.payload.model;
  const ranking = evidence?.["FLEET.ranking"]?.candidates;
  return <section className="leader-trace" aria-label="Leader 决策过程">
    <button className="trace-title" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
      <strong>{expanded ? "收起决策过程" : "查看决策过程"}</strong>
      <span>{model || last.payload.mode || "Incident Leader"} {expanded ? "⌃" : "⌄"}</span>
    </button>
    <div aria-live="polite">
      {expanded ? steps.map(m => {
        const stage = m.payload.phase!;
        const active = m === last && pending;
        if (!active && ["READING", "COMPARING"].includes(stage)) return null;
        return <div className={'trace-row' + (active ? ' pending' : '')} key={m.id} id={'chat-' + m.id}>
          <strong>{m.payload.round ? `第 ${m.payload.round}/4 轮 · ` : ""}
            {m.payload.checks ? "Leader 派单" : m.payload.tool ? tools[m.payload.tool] + " 回报" : titles[stage] ?? stage}</strong>
          {m.payload.checks?.map(tool => <span key={tool} style={{color:"#64dfca",marginLeft:6}}>↳ {tools[tool]}</span>)}
          {m.robot_id && <button className="squad-text-button" onClick={() => onRobot(m.robot_id!)}>定位 {m.robot_id}</button>}
          {stage === "DECISION" && ranking && <div className="review-ranking">
            {ranking.slice(0, 3).map((c,i) => <span key={c.robot_id} className={c.robot_id === m.robot_id ? "chosen" : ""}>#{i+1} {c.robot_id} · {c.score}</span>)}
          </div>}
          <p>{stage === "INITIAL" && m.robot_id ? `初选 ${m.robot_id} · 等待核验` : m.text}</p>
        </div>;
      }) : <p>{last.text}</p>}
    </div>
    {expanded && refs.size > 0 && <details>
      <summary>查看依据 · {refs.size} 条</summary>
      {Array.from(refs).map(key => {
        const item = evidence?.[key];
        if (!item) return null;
        const label = tools[key] ?? item.role ?? ({initial_candidates:"初选排名", fleet_recheck:"复核排名", competing_assignment:"占用事件"} as Record<string,string>)[key] ?? "故障事件";
        return <details key={key}><summary>{label} · Tick {item.tick} · {item.ranking?.slice(0,3).join(" › ") ??
          item.candidates?.slice(0,3).map(c => c.robot_id + " " + c.score).join(" › ") ?? item.summary ?? item.message}</summary>
          <pre>{key}{"\n"}{JSON.stringify(item, null, 2)}</pre></details>;
      })}
    </details>}
  </section>;
}
