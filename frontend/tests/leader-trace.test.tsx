import { expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { LeaderTrace } from "../src/components/panels/LeaderTrace";
import type { ChatMessage } from "../src/state/collaboration";

it("shows the actual agents and distinguishes a second-ranked selection from a disqualification", () => {
  const request: ChatMessage = {
    id: "1", sequence: 1, run_id: "run", squad_id: "s", sender_type: "AGENT", sender_id: "INCIDENT_LEADER",
    robot_id: "R09", task_id: "A3813", source_event_id: null, reply_to: null, created_at: 1, tick: 1,
    kind: "LEADER_REQUESTED", text: "核实资源冲突",
    payload: { phase: "REQUESTED", round: 1, checks: ["ROBOT.telemetry", "FLEET.conflicts"] },
  };
  const decision: ChatMessage = {
    ...request, id: "2", sequence: 2, robot_id: "R05", kind: "LEADER_DECISION", text: "为急单保留 R09",
    payload: { phase: "DECISION", round: 2, model: "test-model", references: ["FLEET.ranking"],
      evidence: { "FLEET.ranking": { candidates: [{ robot_id: "R09", score: 0.894 }, { robot_id: "R05", score: 0.871 }] } } },
  };
  const html = renderToStaticMarkup(<LeaderTrace steps={[request, decision]} onRobot={() => {}}/>);
  expect(html).toContain("Robot · 设备状态");
  expect(html).toContain("Fleet · 急单冲突");
  expect(html).toContain("第 2/4 轮");
  expect(html).toContain('#1 R09');
  expect(html).toContain('class="chosen">#2 R05');
  expect(html).toContain("为急单保留 R09");
});
