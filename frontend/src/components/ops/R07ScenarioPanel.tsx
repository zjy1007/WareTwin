import { useEffect, useState } from "react";
import { API_URL } from "../../services/ws";
import { useStore } from "../../state/store";

type Evidence = {
  run_id: string;
  phase: "PREPARED" | "FAULT_INJECTED";
  original_task_id: string;
  replacement_task_id: string | null;
  fault_tick: number | null;
  failure_event_id: string | null;
};

export function R07ScenarioPanel() {
  const source = useStore((s) => s.source);
  const [evidence, setEvidence] = useState<Evidence | null>(null);
  const [busy, setBusy] = useState(false);
  const [confirmReset, setConfirmReset] = useState(false);
  const [branch, setBranch] = useState("available");
  const [error, setError] = useState("");
  useEffect(() => {
    if (source !== "online") { setEvidence(null); return; }
    const controller = new AbortController();
    fetch(`${API_URL}/api/v1/scenarios/r07`, { signal: controller.signal })
      .then(async (r) => { if (r.ok) setEvidence(await r.json()); })
      .catch(() => {});
    return () => controller.abort();
  }, [source]);

  async function act(action: "start" | "fail" | "refresh") {
    setConfirmReset(false);
    setBusy(true); setError("");
    try {
      const response = await fetch(`${API_URL}/api/v1/scenarios/r07${action === "refresh" ? "" : `/${action}`}`, action === "refresh" ? {} : {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(action === "start" ? { confirm_reset: true, leader_branch: branch } : { run_id: evidence?.run_id }),
      });
      if (!response.ok) {
        if (response.status === 404 || response.status === 409) setEvidence(null);
        const body = await response.json();
        throw new Error(body.detail ?? `HTTP ${response.status}`);
      }
      setEvidence(await response.json());
      useStore.getState().select("R07");
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  return <section className="inj-row" aria-label="R07 Squad 验证场景">
    <div className="inj-head"><b>R07 Squad 验证场景</b></div>
    <p className="inj-desc">准备会重置当前仿真。故障后自动暂停，保留原生任务转交。此处展示场景证据；调查、审批及双结果验证在右侧 Squad 工作台完成。</p>
    <label>Leader 补查演练 <select value={branch} onChange={e => setBranch(e.target.value)}><option value="available">A · 首选仍可用</option><option value="occupied">B · 首选被占用</option><option value="conflict">C · 紧急工单资源冲突</option><option value="unknown">D · 实时状态缺失</option></select></label>
    <div className="inj-ctl">
      <button className="btn danger" disabled={source !== "online" || busy} onClick={() => setConfirmReset(true)}>重置并准备 R07</button>
      <button className="btn warn" disabled={source !== "online" || busy || evidence?.phase !== "PREPARED"} onClick={() => act("fail")}>注入故障并暂停</button>
      <button className="btn" disabled={source !== "online" || busy} onClick={() => act("refresh")}>刷新证据</button>
    </div>
    {confirmReset && <div role="alertdialog" aria-label="确认重置仿真">
      <p>将重置当前仿真，以 seed=42 创建新的运行，并为 R07 分配空载运输任务。</p>
      <button className="btn danger" disabled={busy || source !== "online"} onClick={() => act("start")}>确认重置并准备</button>
      <button className="btn" onClick={() => setConfirmReset(false)}>取消</button>
    </div>}
    {source !== "online" && <p className="hint">请先连接后端（BACKEND）。</p>}
    {error && <p role="alert">{error}</p>}
    {evidence && <div className="hint">
      <p>运行 {evidence.run_id} · {evidence.phase === "PREPARED" ? "空载接单，等待注入" : "故障已注入"}</p>
      <p>任务链：{evidence.original_task_id} → {evidence.replacement_task_id ?? "尚未转交"}</p>
      {evidence.fault_tick !== null && <p>故障 Tick {evidence.fault_tick} · 事件 {evidence.failure_event_id}</p>}
    </div>}
  </section>;
}
