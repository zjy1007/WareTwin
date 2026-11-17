import type { SquadSummary } from "../../services/squads";

// The summary API exposes the persisted reason, not a machine-readable block code.
// Keep unknown reasons visible instead of guessing an available recovery action.
const groups = [
  { key: "conditions", title: "恢复条件未满足", test: /前置条件|空载故障恢复|设备不满足/, next: "核对设备载荷、货梯占用和故障状态，再判断是否能重新调查。" },
  { key: "refault", title: "验证期间再次故障", test: /再次故障|故障周期变化/, next: "查看新故障与验证证据，不能重复执行旧恢复命令。" },
  { key: "timeout", title: "恢复验证超时", test: /超过.*Tick|未完成|超时/, next: "核对设备与替代任务进度，在小队中检查是否可以重新验证。" },
  { key: "investigation", title: "调查未完成", test: /调查失败/, next: "查看失败的调查任务和尝试记录，确认后重试。" },
  { key: "rejected", title: "方案被拒绝", test: /人工拒绝/, next: "核对原方案与调查证据，必要时重新调查生成新版本。" },
  { key: "external", title: "外部恢复待核实", test: /外部恢复|小队之外/, next: "设备由小队之外恢复，请核对恢复事件；这不计为小队执行成功。" },
  { key: "other", title: "其他阻塞", test: /./, next: "查看阻塞原因与证据，确认下一步处理方式。" },
];

export function buildLeaderOverview(squads: SquadSummary[], runId: string | null) {
  const current = runId ? squads.filter((s) => s.run_id === runId) : [];
  const blocked = current.filter((s) => s.status === "BLOCKED");
  const approvals = current.filter((s) => s.status === "WAITING_APPROVAL");
  const ongoing = current.filter((s) => ["INVESTIGATING", "EXECUTING", "VERIFYING"].includes(s.status));
  const resolved = current.filter((s) => s.status === "RESOLVED");
  const cancelled = current.filter((s) => s.status === "CANCELLED");
  const grouped = groups.map((group) => ({ ...group, squads: blocked.filter((s) =>
    (groups.find((g) => g.test.test(s.reason ?? "")) ?? groups[groups.length - 1]).key === group.key,
  ) })).filter((g) => g.squads.length > 0);
  const focus = grouped[0]?.squads[0] ?? approvals[0];
  const next = grouped[0]?.next ?? "查看两项调查结果和恢复方案，再决定是否批准解除仿真故障。";
  const heading = blocked.length ? `${blocked.length} 个小队受阻，需要核实处理原因。`
    : approvals.length ? `${approvals.length} 个恢复方案等待你审批。`
    : ongoing.length ? `${ongoing.length} 个小队正在推进处置。`
    : resolved.length ? "当前运行的小队处置已完成。"
    : "当前没有待处理的故障小队。";
  const summary = grouped.length ? grouped.map((g) => `${g.squads.length} 个${g.title}`).join("；") + "。"
    : ongoing.length ? "调查、命令执行和恢复验证会持续更新；需要审批时会在这里提示。"
    : approvals.length ? "两项调查已完成；批准后仍需验证设备稳定性与关联任务完成情况。"
    : resolved.length ? "完成结果只对应当次事故，不代表设备当前健康状态。"
    : "注入机器人故障后，这里会汇总小队分工、审批和恢复进展。";
  return { current, blocked, approvals, ongoing, resolved, cancelled, grouped, focus, next, heading, summary };
}
