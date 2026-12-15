import { create } from "zustand";

export type ChatMessage = {
  id: string; sequence: number; run_id: string; squad_id: string;
  sender_type: "USER" | "ROBOT" | "AGENT"; sender_id: string; kind: string;
  text: string; tick: number; created_at: number; robot_id: string | null;
  task_id: string | null; source_event_id: string | null; reply_to: string | null;
  payload: { round?: number; tool?: string; checks?: string[]; model?: string; analysis_id?: string; phase?: string; references?: string[]; path?: [number, number][]; mode?: string; evidence?: Record<string, unknown>; bubble?: boolean; event_type?: string; mentions?: string[]; related_squad_id?: string; proposal_id?: string; version?: number };
};

export function mergeMessages(previous: ChatMessage[], incoming: ChatMessage[]) {
  const map = new Map(previous.map((m) => [m.id, m]));
  incoming.forEach((m) => map.set(m.id, m));
  return [...map.values()].sort((a, b) => a.sequence - b.sequence);
}

type CollaborationState = {
  follow: string | null;
  setFollow: (id: string | null) => void;
  runId: string | null;
  messages: Record<string, ChatMessage[]>;
  bubbles: ChatMessage[];
  announced: string[];
  openedSquad: string | null;
  focusMessage: string | null;
  decisionContext?: { decisionId: string; faultEventId?: string };
  setRun: (id: string | null) => void;
  ingest: (messages: ChatMessage[], liveSince?: number) => void;
  expire: () => void;
  open: (squadId: string, messageId?: string) => void;
};
export const useCollaboration = create<CollaborationState>((set) => ({
  follow: null, setFollow: (follow) => set({follow}),
  runId: null, messages: {}, bubbles: [], announced: [], openedSquad: null, focusMessage: null,
  setRun: (runId) => set((s) => s.runId === runId ? {} : { runId, decisionContext: undefined, bubbles: [], announced: [], openedSquad: null, focusMessage: null, messages: {} }),
  ingest: (incoming, liveSince) => set((s) => {
    const messages = { ...s.messages };
    const bubbles = [...s.bubbles];
    const announced = new Set(s.announced);
    for (const message of incoming) {
      const existing = messages[message.squad_id] ?? [];
      messages[message.squad_id] = mergeMessages(existing, [message]);
      if (!announced.has(message.id) && liveSince != null && message.run_id === s.runId && message.created_at > liveSince && Date.now() / 1000 - message.created_at < 6 && message.payload.bubble && message.robot_id) { bubbles.push(message); announced.add(message.id); }
    }
    return { messages, announced: [...announced].slice(-200), bubbles: bubbles.filter((m) => Date.now() / 1000 - m.created_at < 6).slice(-20) };
  }),
  expire: () => set((s) => ({ bubbles: s.bubbles.filter((m) => Date.now() / 1000 - m.created_at < 6) })),
  open: (openedSquad, focusMessage) => set({ openedSquad, focusMessage: focusMessage ?? null }),
}));
