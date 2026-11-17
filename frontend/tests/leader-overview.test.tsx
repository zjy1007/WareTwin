import { describe, expect, it, vi } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import type { SquadSummary } from "../src/services/squads";
import { buildLeaderOverview } from "../src/components/panels/leader-overview-model";
vi.mock("../src/services/squads", () => ({ squadRequest: vi.fn() }));
import { LeaderOverview } from "../src/components/panels/LeaderOverview";

function squad(id: string, status: string, reason: string | null = null, run_id = "current"): SquadSummary {
  return { id, status, reason, run_id, robot_id: "R07", cycle: 1, fault_tick: 10 };
}
function render(squads: SquadSummary[], runId: string | null = "current", online = true, stale = false) {
  return renderToStaticMarkup(<LeaderOverview squads={squads} runId={runId} online={online} stale={stale} onSquad={vi.fn()} onCitation={vi.fn()} onScenarios={vi.fn()} />);
}
describe("leader overview", () => {
  it("excludes historical runs from all current metrics and intervention groups", () => {
    const result = buildLeaderOverview([squad("old", "BLOCKED", "调查失败", "previous"), squad("active", "VERIFYING"), squad("done", "RESOLVED")], "current");
    expect(result.blocked).toHaveLength(0);
    expect(result.current).toHaveLength(2);
    expect(result.ongoing).toHaveLength(1);
    expect(result.resolved).toHaveLength(1);
    expect(result.focus).toBeUndefined();
    expect(buildLeaderOverview([squad("old", "BLOCKED")], null).current).toHaveLength(0);
  });
  it("retains external recovery and repeat faults as blocked rather than recovered", () => {
    const result = buildLeaderOverview([
      squad("external", "BLOCKED", "外部恢复：故障已由小队之外解除，未执行小队恢复命令"),
      squad("repeat", "BLOCKED", "验证期间设备再次故障或故障周期变化，禁止自动重复恢复"),
      squad("unknown", "BLOCKED", null),
      squad("unsafe", "BLOCKED", "设备不满足空载故障恢复条件，请人工检查"),
    ], "current");
    expect(result.blocked).toHaveLength(4);
    expect(result.resolved).toHaveLength(0);
    expect(result.grouped.map((g) => g.key)).toEqual(["conditions", "refault", "external", "other"]);
    expect(result.focus?.id).toBe("unsafe");
    expect(result.grouped.reduce((n, g) => n + g.squads.length, 0)).toBe(4);
  });
  it("keeps pending approvals visible when blocked squads also exist", () => {
    const html = render([squad("blocked", "BLOCKED"), squad("pending", "WAITING_APPROVAL")]);
    expect(html).toContain("另有 1 个方案等待审批");
    expect(html).toContain('aria-label="待审批方案"');
    expect(html).toContain("查看小队与证据");
    expect(html).not.toContain("批准恢复方案</button>");
  });
  it("does not present offline or loading state as a healthy empty run", () => {
    for (const html of [render([], null), render([], null, false)]) {
      expect(html).not.toContain("当前没有待处理的故障小队");
      expect(html).toContain("<dd>—</dd>");
    }
    expect(render([], "current")).toContain("打开故障场景");
  });
  it("collapses completed incidents and distinguishes historical outcomes from current health", () => {
    const html = render([squad("done", "RESOLVED")]);
    expect(html).toContain('<details class="leader-group leader-history">');
    expect(html).toContain("不代表设备当前健康状态");
    const stale = render([squad("pending", "WAITING_APPROVAL")], "current", true, true);
    expect(stale).toContain("数据更新中断");
    expect(stale).toContain('disabled=""');
  });
});
