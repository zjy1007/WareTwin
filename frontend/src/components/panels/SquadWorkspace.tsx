import { useState } from "react";
import { SelectedRobotPanel, LiveCameraPanel, EventLogPanel } from "./RightPanels";
import { Copilot } from "../ops/Copilot";
import { useStore } from "../../state/store";
const tabs = ["详情", "Squad", "What-if", "队长"] as const;
export function SquadWorkspace({ collapsed, onToggle }: { collapsed: boolean; onToggle: () => void }) {
  const [tab, setTab] = useState<typeof tabs[number]>("Squad");
  const [section, setSection] = useState("进展");
  const [review, setReview] = useState(false);
  const setDrawer = useStore((s) => s.setDrawer);
  return <aside className="col-right squad-workspace" aria-label="协作工作台">
    <header className="workspace-heading">{!collapsed && <div><small>OPERATIONS WORKSPACE</small><h3>协作工作台</h3></div>}<button onClick={onToggle} aria-label={collapsed ? "展开协作工作台" : "收起协作工作台"} aria-expanded={!collapsed}>{collapsed ? "‹" : "›"}</button></header>
    <nav className={"workspace-tabs" + (collapsed ? " vertical" : "")} aria-label="工作台导航">{tabs.map((t) => <button key={t} className={tab === t ? "active" : ""} aria-pressed={tab === t} onClick={() => { setTab(t); if (collapsed) onToggle(); }}>{t}{t === "Squad" && <sup>1</sup>}</button>)}</nav>
    <div className="workspace-content" hidden={collapsed}>
      <div hidden={tab !== "详情"} className="workspace-details"><SelectedRobotPanel /><LiveCameraPanel /><EventLogPanel /></div>
      <div hidden={tab !== "Squad"}>
        <div className="workspace-demo">布局预览 · 纺纱场景示例数据</div><small>SQ-001 / 设备异常恢复</small><h2>RF-03 细纱机故障</h2><span className="workspace-status">● 等待审批</span><p>目标：恢复生产，降低 WO-102 延期风险。</p>
        <div className="workspace-metrics"><div><b>2</b>受影响批次</div><div><b>3 / 5</b>处理阶段</div><div><b>1</b>待审批方案</div></div>
        <div className="workspace-subtabs">{["进展", "任务", "活动"].map((s) => <button className={section === s ? "active" : ""} key={s} onClick={() => setSection(s)}>{s}</button>)}</div>
        {section === "进展" && <div className="squad-timeline">{[["✓", "确认故障与影响", "Detection · RF-03 已停机，关联批次已识别"], ["✓", "检查设备和物料", "Machine / Material · RF-05 兼容，物料可用"], ["✓", "比较恢复策略", "Scheduler · 两种候选方案已完成推演"], ["4", "人工审批", "等待审核转移未开工批次方案"], ["5", "执行与验证", "审批后转运，核验到货与开工"]].map(([n, title, text], i) => <div className={"squad-step step-" + i} key={title}><span>{n}</span><div><strong>{title}</strong><p>{text}</p></div></div>)}</div>}
        {section === "任务" && ["Machine Agent｜RF-05 兼容性检查 · 已完成", "Material Agent｜LOT-012-B 物料检查 · 已完成", "Scheduler Agent｜恢复策略比较 · 已完成", "Robot Agent｜等待审批后派发运输"].map((s) => <div className="squad-card" key={s}>{s}</div>)}
        {section === "活动" && ["10:32 · 系统检测故障，创建小队。", "10:33 · Leader 派发设备和物料检查。", "10:34 · Scheduler 提交方案，等待审批。"].map((s) => <div className="squad-card" key={s}>{s}</div>)}
        <div className="squad-card recommendation"><small>推荐方案 · 示例</small><h3>将未开工批次转移至 RF-05</h3><p>仅调整 LOT-012-B，通过 AMR 转运后开工。</p><button className="workspace-primary" onClick={() => setTab("What-if")}>查看方案与审批 →</button></div>
      </div>
      <div hidden={tab !== "What-if"}><div className="workspace-demo">指标为示例，不是仿真结果</div><small>SQ-001 / 恢复策略对比</small><h2>选择恢复方案</h2><p>同一故障后快照 · 相同推演周期</p><table className="workspace-comparison"><thead><tr><th>指标</th><th>等待维修</th><th>转移批次</th></tr></thead><tbody><tr><td>预计延期</td><td>40 min</td><td>18 min</td></tr><tr><td>新增运输</td><td>0 次</td><td>1 次</td></tr><tr><td>工艺 / 物料</td><td>通过</td><td>通过</td></tr></tbody></table><div className="squad-card"><h3>拟执行动作</h3><p>1. 预留 RF-05 产能<br />2. 创建 LOT-012-B 转运任务<br />3. 到货后按新排程开工</p></div><button className="workspace-primary" onClick={() => setReview(true)}>模拟审批交互</button>{review && <div className="workspace-demo" role="status">审批交互已验证，未提交生产命令。</div>}<button className="btn-outline" onClick={() => setDrawer("whatif")}>打开现有仓储 What-if 工具 ↗</button></div>
      <div hidden={tab !== "队长"}><div className="workspace-demo">现有仓储 Copilot · 纺纱查询待接入</div><Copilot /></div>
    </div>{!collapsed && <footer className="workspace-footer">● 布局原型 · Squad 为示例，设备详情使用现有状态</footer>}
  </aside>;
}
