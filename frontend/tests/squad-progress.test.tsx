import { describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import type { SquadDetail } from "../src/services/squads";
vi.mock("../src/simulation/runner", () => ({ simControl: { play: vi.fn() } }));
import { SquadProgress } from "../src/components/panels/SquadProgress";

const task = { id: "T1", source: "A", destination: "B", status: "TRANSFERRED", assigned_robot: "R07" };
function detail(status: string, verification: SquadDetail["verification"] = null): SquadDetail {
  return { id: "S1", run_id: "run1", robot_id: "R07", reason: null, status,
    incident: { robot_id: "R07", fault_tick: 120, source_event_id: "E1", evidence: { original_task: task, replacement_task: { ...task, id: "T2", status: "PENDING", assigned_robot: null } } },
    tasks: [], comments: [], evidence: [], decisions: [{ id: "D1", version: 1, action: "RECOVER", status: "PROPOSED", basis: { summary: "调查完成" } }], commands: [], verification };
}
function render(d: SquadDetail) { return renderToStaticMarkup(<SquadProgress detail={d} busy={false} online onAct={vi.fn()} onRobot={vi.fn()} onTask={vi.fn()} />); }
describe("Squad recovery presentation", () => {
  it("asks for approval without reporting recovery", () => {
    const html = render(detail("WAITING_APPROVAL"));
    expect(html).toContain("批准恢复方案");
    expect(html).toContain("等待关联任务完成");
    expect(html).not.toContain("✓ 稳定验证通过");
  });
  it("retains the completing robot and completion evidence after tasks leave live state", () => {
    const html = render(detail("RESOLVED", { device_recovered: true, business_recovered: true, business_applicable: true, stable_ticks: 10, blocked_kind: null, device_evidence: { tick: 140, stable_ticks: 10 }, business_evidence: { tick: 190, event: { robot_id: "R12" } } }));
    expect(html).toContain("承接机器人 R12");
    expect(html).toContain("✓ 替代任务已完成");
    expect(html).toContain("业务：Tick 190");
  });
  it("does not claim task completion for device-only recovery", () => {
    const d = detail("RESOLVED", { device_recovered: true, business_recovered: true, business_applicable: false, stable_ticks: 10, blocked_kind: null });
    d.incident.evidence = {};
    const html = render(d);
    expect(html).toContain("不适用 · 无关联任务");
    expect(html).not.toContain("✓ 替代任务已完成");
  });
  it("does not offer verification retry for a repeated device fault", () => {
    const html = render(detail("BLOCKED", { device_recovered: false, business_recovered: false, business_applicable: true, stable_ticks: 0, blocked_kind: "REFAULT" }));
    expect(html).toContain("重新调查");
    expect(html).not.toContain("重新验证</button>");
    expect(html).not.toContain('aria-current="step"');
  });
});
