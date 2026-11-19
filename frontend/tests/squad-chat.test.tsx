import { describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { mergeMessages, useCollaboration, type ChatMessage } from '../src/state/collaboration';
import { visibleBubbles } from '../src/components/scene/RobotBubble';
vi.mock('../src/services/squads', () => ({ squadRequest: vi.fn() }));
vi.mock('../src/simulation/runner', () => ({ simControl: { play: vi.fn() } }));
import { SquadChat } from '../src/components/panels/SquadChat';
import type { SquadDetail } from '../src/services/squads';

const message = (sequence: number, robot_id = 'R07', squad_id = 's1'): ChatMessage => ({
  id: `m${sequence}`, sequence, robot_id, squad_id, run_id: 'run1', sender_type: 'ROBOT', sender_id: robot_id,
  kind: 'EVENT', text: '已接单', tick: 20, created_at: Date.now() / 1000, task_id: 'T2', source_event_id: 'E1', reply_to: null, payload: { bubble: true },
});

describe('collaboration message delivery', () => {
  it('deduplicates replay and preserves sequence order', () => {
    expect(mergeMessages([message(3)], [message(1), message(3), message(2)]).map((m) => m.sequence)).toEqual([1, 2, 3]);
  });
  it('does not replay historical bubbles or leak old-run bubbles', () => {
    useCollaboration.getState().setRun('run1');
    useCollaboration.getState().ingest([message(1)]);
    expect(useCollaboration.getState().bubbles).toHaveLength(0);
    useCollaboration.getState().ingest([message(2)], Date.now() / 1000 - 1);
    expect(useCollaboration.getState().bubbles).toHaveLength(1);
    useCollaboration.getState().ingest([message(2)], Date.now() / 1000 - 1);
    expect(useCollaboration.getState().bubbles).toHaveLength(1);
    useCollaboration.getState().setRun('run2');
    useCollaboration.getState().ingest([message(3)], Date.now() / 1000 - 1);
    expect(useCollaboration.getState().bubbles).toHaveLength(0);
  });
  it('shows a live bubble even when history loaded the same message first', () => {
    useCollaboration.getState().setRun(null);
    useCollaboration.getState().setRun('run1');
    const m = message(99);
    useCollaboration.getState().ingest([m]);
    useCollaboration.getState().ingest([m], m.created_at - 1);
    useCollaboration.getState().ingest([m], m.created_at - 1);
    expect(useCollaboration.getState().bubbles.map((b) => b.id)).toEqual(['m99']);
  });
  it('shows one bubble per robot and prioritizes the selected robot and squad', () => {
    const bubbles = visibleBubbles([message(1), message(2), message(3, 'R02'), message(4, 'R03'), message(5, 'R04'), message(6, 'R05', 's2')], 's2', 'R07');
    expect(bubbles).toHaveLength(3);
    expect(bubbles.map((m) => m.robot_id)).toEqual(['R07', 'R05', 'R04']);
    expect(bubbles[0].id).toBe('m2');
  });
  it('keeps the completing robot visible after the live task is pruned', () => {
    const original = { id: 'T1', status: 'TRANSFERRED', source: 'A', destination: 'B', assigned_robot: 'R07' };
    const d: SquadDetail = { id: 's1', run_id: 'run1', robot_id: 'R07', status: 'RESOLVED', reason: null,
      incident: { robot_id: 'R07', fault_tick: 10, source_event_id: 'E1', evidence: { original_task: original, replacement_task: { ...original, id: 'T2', status: 'WAITING', assigned_robot: null } } },
      tasks: [], comments: [], evidence: [], decisions: [], commands: [],
      verification: { business_applicable: true, device_recovered: true, business_recovered: true, stable_ticks: 10, blocked_kind: null, business_evidence: { tick: 100, event: { robot_id: 'R15' } } },
    };
    const html = renderToStaticMarkup(<SquadChat detail={d} online busy={false} onAct={vi.fn()} onRobot={vi.fn()} />);
    expect(html).toContain('@R15');
    expect(html).toContain('✓ 已完成');
    expect(html).not.toContain('历史或已结束的小队只读');
  });
});
