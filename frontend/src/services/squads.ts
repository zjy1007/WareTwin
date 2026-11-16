import { useCallback, useEffect, useRef, useState } from "react";
import { API_URL } from "./ws";
import { useStore } from "../state/store";

export type SquadSummary = { id: string; run_id: string; status: string; robot_id: string; reason: string | null };
export type TaskReference = { id: string; source: string; destination: string; status: string; assigned_robot: string | null };
export type SquadDetail = SquadSummary & {
  incident: { robot_id: string; fault_tick: number; source_event_id: string; evidence: { original_task?: TaskReference | null; original_task_after?: TaskReference | null; replacement_task?: TaskReference | null } };
  tasks: Array<{ id: string; role: string; status: string; attempt_count: number; error: string | null; result: { tick: number; summary: string } | null; attempts: Array<{ number: number; status: string; error: string | null }> }>;
  comments: Array<{ id: string; text: string; event_sequence: number }>;
  evidence: Array<{ id: string; tick: number; kind: string; body: unknown }>;
  decisions: Array<{ id: string; version: number; action: string; status: string; basis: { summary: string } }>;
  commands: Array<{ id: string; status: string; applied_tick: number | null }>;
  verification: { device_recovered: boolean; business_recovered: boolean; business_applicable: boolean; stable_ticks: number; blocked_kind: string | null; business_evidence?: { task?: TaskReference; event?: { robot_id?: string } } | null } | null;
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
  const cursor = useRef(0);
  const generation = useRef(0);
  const refresh = useCallback(async () => {
    if (!online) return;
    const id = ++generation.current;
    try {
      const list = await squadRequest<SquadSummary[]>("squads");
      const choice = list.some((s) => s.id === selected) ? selected : list[0]?.id;
      const d = choice ? await squadRequest<SquadDetail>(`squads/${choice}`) : null;
      if (id !== generation.current) return;
      setSquads(list); setDetail(d); setError("");
    } catch (e) { if (id === generation.current) setError((e as Error).message); }
  }, [online, selected]);
  useEffect(() => {
    if (!online) { setSquads([]); setDetail(null); return; }
    let stopped = false;
    let socket: WebSocket | null = null;
    let retry: ReturnType<typeof setTimeout>;
    void refresh();
    const connect = () => {
      if (stopped) return;
      socket = new WebSocket(`${API_URL.replace(/^http/, "ws")}/ws/squads?after_sequence=${cursor.current}`);
      socket.onmessage = async (event) => {
        const message = JSON.parse(event.data);
        if (message.type === "SQUAD_EVENTS") {
          await refresh();
          cursor.current = Math.max(cursor.current, message.sequence);
        }
      };
      socket.onopen = () => { void refresh(); };
      socket.onerror = () => { socket?.close(); };
      socket.onclose = () => { if (!stopped) retry = setTimeout(connect, 1500); };
    };
    connect();
    // REST also updates per-tick verification and compensates failed deliveries.
    const poll = setInterval(() => { void refresh(); }, 1500);
    return () => { stopped = true; generation.current++; clearTimeout(retry); clearInterval(poll); socket?.close(); };
  }, [online, refresh]);
  return { squads, detail, error, selected: detail?.id ?? "", select: setSelected, refresh, online };
}
