import { Html } from "@react-three/drei";
import { useCollaboration, type ChatMessage } from "../../state/collaboration";
import { useStore } from "../../state/store";

export function visibleBubbles(messages: ChatMessage[], squadId: string | null, selectedRobot: string | null) {
  const latest = new Map<string, ChatMessage>();
  for (const m of messages) if (m.robot_id && (!latest.has(m.robot_id) || latest.get(m.robot_id)!.sequence < m.sequence)) latest.set(m.robot_id, m);
  const priority = (m: ChatMessage) => (m.robot_id === selectedRobot ? 2 : 0) + (m.squad_id === squadId ? 1 : 0);
  return [...latest.values()].sort((a, b) => priority(b) - priority(a) || b.sequence - a.sequence).slice(0, 3);
}

export function RobotBubble({ robotId }: { robotId: string }) {
  const bubbles = useCollaboration((s) => s.bubbles);
  const squad = useCollaboration((s) => s.openedSquad);
  const selected = useStore((s) => s.selectedRobot);
  const online = useStore((s) => s.source === 'online');
  const message = visibleBubbles(bubbles, squad, selected).find((m) => m.robot_id === robotId);
  if (!online || !message) return null;
  return <Html position={[0, 2.8, 0]} center zIndexRange={[35, 25]}>
    <button className={`robot-chat-bubble ${message.payload.event_type === 'ROBOT_OFFLINE' ? 'fault' : ''}`} aria-label={`${robotId} 设备消息：${message.text}`} onClick={(e) => { e.stopPropagation(); useCollaboration.getState().open(message.squad_id, message.id); useStore.getState().select(robotId); }}>
      <strong>{robotId} · 设备代理 <span>↗</span></strong><span>{message.text}</span>
    </button>
  </Html>;
}
