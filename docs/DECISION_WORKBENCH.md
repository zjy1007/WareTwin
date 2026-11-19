# 决策详情增量优化

## 现有结构与差异

原详情内嵌在 `LeaderCommandCenter.tsx`，使用全局快照中的 Decision，两个区域主要展示通用描述及原始 JSON。原审批动作同步执行设备恢复或任务指派；风险、审批、安全检查、执行和验收没有独立字段；缺少批准二次确认、驳回原因与分析问题。

继续复用：全局快照和两秒刷新、决策表及历史、源恢复审批和命令表、替代任务提案与确认、Squad 消息、验证器、已有协作群跳转与返回滚动位置。

## 实施阶段与变更文件

1. `backend/app/squads/decision_detail.py`：服务端策略与详情投影，独立状态、证据有效性、安全条件、关联对象、业务时间线。
2. `backend/app/squads/command_center.py` 和 `backend/app/main.py`：审批与执行分离，原因及分析问题、版本与幂等校验，执行失败记录。
3. `frontend/src/components/panels/DecisionDetail.tsx`：独立详情容器、只读阶段、蓝色方案卡、证据、关联 Squad、执行和验收、折叠历史、状态操作及确认窗口。
4. `LeaderCommandCenter.tsx`、`state/collaboration.ts` 和 `styles.css`：复用父级请求和刷新，携带决策与故障上下文跳转，保留详情状态、样式及响应式布局。
5. 增加和更新决策专项测试，浏览器验收批准、修订、独立执行和群聊往返。

## 服务端契约

快照中的 Decision 新增：

- `riskLevel`、`approvalMode`、`approvalStatus`。
- `safetyCheckStatus`、`executionStatus`、`verificationStatus`。
- `physicalVerificationStatus`：当前始终 UNVERIFIED，仿真成功不能将其修改为通过。
- `planVersion`：方案分析修订版本；`version`：并发控制版本，审批、执行或状态变化时推进。
- `proposal`：标题、描述、效果、风险、理由、环境与范围。
- `evidence_items`、`safety_checks`、`related_squads`、`execution`、`timeline`、`completed_at`。

原审批接口：`POST /api/v1/command-center/decisions/{id}`。

- APPROVE 仅批准方案；设备恢复会创建待执行源命令，但不调用引擎执行。
- REJECT 要求非空 `reason`。
- ANALYZE 要求非空 `question`，派发带上下文的规则分析，记录原历史并增加分析方案版本。对已驳回或执行失败的事项重新分析不会自动重开源控制命令；如需修改实际操作方案，应在 Squad 中重新调查或生成新的运输提案。
- 所有动作携带 `version`、`client_id`。

独立执行接口：`POST /api/v1/command-center/decisions/{id}/execute`，请求体为 `version`、`client_id`。

只接受当前运行、当前版本、已批准的设备恢复／运输接替。仍调用原控制服务重新校验。重复执行返回已有结果；失败记录具体原因，不能直接重复发送失败命令。旧 Squad 审批流程保持原行为，本变更仅拆分全局决策详情的审批与执行。

批准时和执行时均使用服务端确认后的状态。前端确认窗口冻结当时操作版本，轮询发现状态变化后禁止继续提交旧确认。网络失败时保留幂等键和输入，错误提示不会被正常轮询立即清掉。

## 证据与时间线

Robot/Fleet 证据验证使用任务状态、结构化结果、运行和故障周期，不通过结论文本推断。执行前，调查超过 300 仿真 Tick 或故障周期变化标记 STALE；结果缺失为 MISSING；结构化安全条件不满足为 UNSATISFIED。已应用命令的原始调查作为历史证据保留。

完整证据含来源、真实完成时间、采集 Tick、结构化数据及单位、结论、事件引用和有效性。实时安全条件单独展示，并说明当前满足不等于执行授权。

历史使用真实记录生成，包括全局操作、源 Squad 审批、源命令回执和服务端观察到的验收状态。缺少墙钟时间显示“暂无时间数据”，不会根据 Tick 编造时间。

设备恢复决策以设备稳定验收为完成依据；运输接替决策以替代任务完成为依据。两者与整个 Squad 的闭环分开。真实设备恢复始终未验证。

## 当前策略与外部依赖

已安装策略为 `simulation-conservative-v1`：中／高风险全部要求人工审批，不启用低风险自动控制。风险与审批模式分别返回；前端能显示自动授权和专门授权，但当前后端没有配置可自动执行或真实设备专门授权的策略。

仍依赖：企业身份／RBAC、真实设备网关与安全联锁、真实设备验收遥测、自动执行授权策略。现有操作主体为本地操作员。此次未虚构这些能力，也没有接入大模型自由决策。

## 验收

- 前端全量 52 项通过，生产构建通过。
- 后端全量 124 项通过，新增决策专项验证审批不执行、独立执行、修订失效、必填原因／问题、证据过期、执行时候选变化。
- 浏览器隔离数据库验收：补充分析 v1→v2；批准后引擎未执行；独立执行进入待验收；执行后隐藏审批；关联群返回保留详情；详情宽度 678/678，无横向溢出，无脚本错误。

![待审批](images/decision-pending.png)

![已批准待执行](images/decision-approved.png)

![待验收](images/decision-verification.png)

整体应用原有 1024px 最小宽度提示保留；本次不改变桌面工厂应用的手机访问门槛。详情支持既有桌面侧栏和展开宽屏。

![已完成](images/decision-completed.png)
