import { useCallback, useEffect, useRef, useState } from "react";
import { API_URL } from "./ws";
import { useCollaboration, type ChatMessage } from "../state/collaboration";
import { useStore } from "../state/store";

export type SquadSummary = { id: string; run_id: string; status: string; robot_id: string; reason: string | null; fault_tick?: number; cycle?: number };
export type TaskReference = { dispatch_policy?: "AUTO" | "SQUAD_CONFIRM"; dispatch_hold?: boolean; dispatch_hold_reason?: string | null; id: string; source: string; destination: string; status: string; assigned_robot: string | null };
export type SquadDetail = SquadSummary & {
  incident: { robot_id: string; fault_tick: number; source_event_id: string; evidence: { original_task?: TaskReference | null; original_task_after?: TaskReference | null; replacement_task?: TaskReference | null } };
  tasks: Array<{ id: string; role: string; status: string; attempt_count: number; error: string | null; result: { tick: number; summary: string } | null; attempts: Array<{ number: number; status: string; error: string | null }> }>;
  comments: Array<{ id: string; text: string; event_sequence: number; created_at?: number }>;
  evidence: Array<{ id: string; tick: number; kind: string; body: unknown }>;
  decisions: Array<{ id: string; version: number; action: string; status: string; basis: { summary: string } }>;
  commands: Array<{ id: string; status: string; applied_tick: number | null }>;
  verification: { device_recovered: boolean; business_recovered: boolean; business_applicable: boolean; stable_ticks: number; blocked_kind: string | null; device_evidence?: { tick: number; stable_ticks: number } | null; business_evidence?: { tick: number; task?: TaskReference; event?: { robot_id?: string } } | null } | null;
};
export async function squadRequest<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch(`${API_URL}/api/v1/${path}`, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.detail ?? `HTTP ${response.status}`);
  }
  return response.json();
}

export function useSquads() {
  const online = useStore((s) => s.source === "online");
  const [squads, setSquads] = useState<SquadSummary[]>([]);
  const [selected, setSelected] = useState("");
  const [detail, setDetail] = useState<SquadDetail | null>(null);
  const [error, setError] = useState("");
  const [runId, setRunId] = useState<string | null>(null);
  const cursor = useRef(0);
  const liveSince = useRef(Date.now() / 1000);
  const generation = useRef(0);
  const refresh = useCallback(async () => {
    if (!online) return;
    const id = ++generation.current;
    try {
      const [list, health] = await Promise.all([
        squadRequest<SquadSummary[]>("squads"),
        fetch(`${API_URL}/api/health`).then(async (response) => {
          if (!response.ok) throw new Error("无法确认当前仿真运行，请稍后刷新。");
          return response.json() as Promise<{ run_id: string }>;
        }),
      ]);
      const choice = list.some((s) => s.id === selected) ? selected : list[0]?.id;
      const d = choice ? await squadRequest<SquadDetail>(`squads/${choice}`) : null;
      if (id !== generation.current) return;
      useCollaboration.getState().setRun(health.run_id);
      setSquads(list); setDetail(d ? { ...d, robot_id: d.incident.robot_id } : null); setRunId(health.run_id); setError("");
    } catch (e) { if (id === generation.current) setError((e as Error).message); }
  }, [online, selected]);
  const refreshRef = useRef(refresh);
  refreshRef.current = refresh;
  useEffect(() => { void refresh(); }, [refresh]);
  useEffect(() => {
    if (!online) { setSquads([]); setDetail(null); setRunId(null); setError(""); useCollaboration.getState().setRun(null); return; }
    let stopped = false;
    let socket: WebSocket | null = null;
    let retry: ReturnType<typeof setTimeout>;
    void refreshRef.current();
    const connect = () => {
      if (stopped) return;
      liveSince.current = Date.now() / 1000;
      socket = new WebSocket(`${API_URL.replace(/^http/, "ws")}/ws/squads?after_sequence=${cursor.current}`);
      socket.onmessage = async (event) => {
        const message = JSON.parse(event.data);
        if (message.type === "SQUAD_EVENTS") {
          await refreshRef.current();
          if (stopped) return;
          const events = message.events as Array<{ payload?: { message?: ChatMessage } }>;
          useCollaboration.getState().ingest(events.flatMap((event) => event.payload?.message ? [event.payload.message] : []), liveSince.current);
          const newest = events.map(e => e.payload?.message).reverse().find(m =>
            m?.run_id === useCollaboration.getState().runId && m.created_at > liveSince.current &&
            m.sequence > cursor.current && ["LEADER_READING","LEADER_REQUESTED","LEADER_CHECKED","LEADER_HOLD","LEADER_COMPARING","LEADER_DECISION"].includes(m.kind) && m.robot_id);
          if (newest?.robot_id) {
            const store = useStore.getState();
            const robot = store.twin.robots[newest.robot_id];
            if (robot) { store.setActiveFloor(robot.floor); store.select(robot.id); }
          }
          cursor.current = Math.max(cursor.current, message.sequence);
        }
      };
      socket.onopen = () => { void refreshRef.current(); };
      socket.onerror = () => { socket?.close(); };
      socket.onclose = () => { if (!stopped) retry = setTimeout(connect, 1500); };
    };
    connect();
    // REST also updates per-tick verification and compensates failed deliveries.
    const poll = setInterval(() => { void refreshRef.current(); useCollaboration.getState().expire(); }, 1500);
    return () => { stopped = true; generation.current++; clearTimeout(retry); clearInterval(poll); socket?.close(); };
  }, [online]);
  return { squads, detail, error, runId, selected: detail?.id ?? "", select: setSelected, refresh, online };
}
