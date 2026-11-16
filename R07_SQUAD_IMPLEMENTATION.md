# R07 Squad 实施与验收记录

日期：2026-11-16（Asia/Shanghai）。计划：[R07_SQUAD_PLAN.md](docs/R07_SQUAD_PLAN.md)。

## 当前交付

M1–M5 的首版功能均已实现，R07 固定场景已完成浏览器闭环操作。当前系统采用确定性规则处理器，不依赖 LLM；不属于多个 LLM 自主讨论、动态分工或跨小队调度系统。

| 阶段 | 已实现内容 |
| --- | --- |
| M1 场景基线 | seed=42、新 run_id、合法同层任务、空载 R07、原生转交、故障快照与自动暂停 |
| M2 协作核心 | Incident/Squad、两项独立调查、SQLite 事务、故障周期去重、租约与重试、证据和事件序列 |
| M3 决策执行 | 两份调查完成后提出版本化方案、人工审批/拒绝、唯一命令与回执、旧运行隔离、重新调查 |
| M4 结果验证 | 设备连续 10 Tick 稳定与替代任务完成分别验证、超时阻塞、再故障阻塞、人工重验 |
| M5 工作台与队长 | 真实列表/任务/活动/审批/验证数据、引用详情定位、Factory Leader 查询、独立 WebSocket 和 REST 补偿 |

## 场景与协作角色

固定场景在服务端创建 PACK-01 → OUTBOUND-1 运输任务，显式分配给 R07。准备时检查机器人可用性、电量、空载、楼层、货梯状态、任务位置及路径连通性。准备和故障后均暂停；故障接口在引擎副本上执行原生注入，保存证据成功后才替换当前引擎。原任务与替代任务仍由现有引擎转交，不新增第二份替代任务或指定承接机器人。

- **Robot Agent**：独立检查当前故障、载荷与货梯状态，保存设备快照和源事件引用。
- **Fleet Agent**：独立检查原任务/替代任务关联、状态与承接机器人；无原任务时限定为 DEVICE_ONLY。
- **Incident Leader**：自动派发两项调查、检查已持久化结果并提出版本化 CLEAR_ROBOT_FAILURE 方案。恢复须人工批准。
- **Verifier**：命令应用后分别维护设备、业务结果。只在两者均满足时 RESOLVED。
- **Factory Leader**：只读查询当前运行的仓库概况、小队进展和待审批事项，返回设备、任务、小队及事件引用。

Agent 是服务内的独立任务处理器，输入、输出、尝试、租约及证据可审计；没有独立 LLM 会话或通用自主推理。Factory Leader 当前是规则查询入口，不会直接批准或下发恢复命令。工作台“任务”和“活动”展示后端记录，已移除原纺纱场景示例及其模拟审批。

## 持久化与执行规则

复用 SQLite，通过 `backend/app/squads/schema.sql` 增量建表；保留原有审计、KPI 和决策行。协作实体包括 Incident、Squad、Task/Attempt、Evidence/Comment、Decision、Approval、Command、Verification、源事件收据、故障周期、任务完成事件和带自增 sequence 的业务事件表。

- 引擎事件先转入待处理队列，再清空缓冲；协作消费及审计写入均成功后才移除队首。进程存活期间数据库暂时失败会重试，审计键收据防止提交后丢失回执造成重复行。
- 同一源事件重复投递、同一故障周期的多个 OFFLINE 事件不会重复建小队或调查任务。ONLINE 结束故障周期。
- Worker 使用墙钟轮询，暂停仿真时继续执行。默认租约 30 秒、每轮人工重试预算内最多自动尝试 3 次，失败后至少间隔 250ms。旧 token/过期租约的结果被拒绝。
- 调查结果、完成状态、Evidence 与业务事件在同一事务保存。评论不作为任务完成或命令执行依据。
- 审批绑定方案 ID 和版本。重复批准复用同一命令，重复执行返回已有回执，不重复恢复。
- 执行入口运行在引擎事件循环内，检查与应用之间不 await。重新校验当前 run_id、故障周期、批准记录、动作及设备 OFFLINE/空载/货梯状态；不要求当前 Tick 等于调查 Tick。
- 恢复先在副本准备，命令回执提交成功后才安装副本；回执写入失败不改变当前引擎。恢复通过现有 clear_injection 入口，ONLINE 事件关联 command_id。
- RESET/重启取消旧运行未完成小队和租约。PENDING 命令以及回执存在但对应 ONLINE 尚未持久化的命令标记 UNCERTAIN，保留原回执，不在新引擎重放。
- 外部提前解除故障会显示“外部恢复”并阻塞小队，不伪造小队命令成功。

## 验证规则

设备恢复要求命令已应用、告警解除，并逐 Tick 取得后续连续 10 Tick 非故障证据。同一 Tick 重复轮询不增加稳定计数；稀疏采样不推断中间 Tick 稳定。设备预算默认应用后 100 Tick。

业务恢复要求关联替代任务实际 COMPLETED。完成证据可以在审批前保存；任务被引擎清理后仍可使用持久化完成事件或验证快照。业务预算默认故障后累计 6000 Tick，暂停不消耗预算。无原任务时业务结果标记不适用。

超时进入 BLOCKED，保留两项结果；人工重新验证开启新预算并记录活动。验证期间再次故障或周期变化会阻塞，不自动重复恢复，也不允许以普通超时重验绕过再故障检查。

## 操作说明

1. 按后端 README 启动后端与前端，确认顶部为 BACKEND。
2. 右侧 Squad →“打开 R07 验证场景”→“重置并准备 R07”→确认重置。此操作替换当前仿真。
3. 保持暂停，点击“注入故障并暂停”。关闭 Scenarios 后查看小队两项调查、证据 Tick 和活动。
4. 查看 v1 方案，点击“批准解除 R07 仿真故障”。服务应用唯一命令并恢复 1×。也可拒绝，再重新调查生成新版本。
5. 继续推进，观察设备恢复先通过、任务完成后小队 RESOLVED。演示可通过已有控制切到 10×。
6. 刷新页面，读取同一方案、审批、命令与结果。任务引用打开所选任务详情并定位任务位置，设备引用打开详情并定位机器人。
7. “队长”页查询仓库摘要、小队进展或待审批事项。What-if 页保留原仓储工具，不再展示纺纱示例审批。

## REST 与 WebSocket

| 接口 | 用途 |
| --- | --- |
| POST `/api/v1/scenarios/r07/start` | `{"confirm_reset":true}`，重置并准备 |
| POST `/api/v1/scenarios/r07/fail` | `{"run_id":"..."}`，幂等注入并暂停 |
| GET `/api/v1/scenarios/r07` | 当前运行场景证据 |
| GET `/api/v1/squads?run_id=...` | 列表；省略 run_id 包含历史 |
| GET `/api/v1/squads/{id}` | 任务、尝试、证据、方案、批准、命令、双结果及活动 |
| POST `/api/v1/squad-tasks/{id}/retry` | 人工重试失败调查 |
| POST `/api/v1/squads/{id}/approve` | `{"decision_id":"...","version":1,"approved":true}`；false 拒绝 |
| POST `/api/v1/squad-commands/{id}/execute` | 幂等执行或读取已有回执 |
| POST `/api/v1/squads/{id}/reinvestigate` | 重新调查生成新版本方案 |
| POST `/api/v1/squads/{id}/reverify` | 验证超时后人工重验 |
| POST `/api/v1/factory-leader` | `{"question":"小队进展"}`，只读规则查询与引用 |
| GET `/api/v1/squad-events?after_sequence=...` | sequence 升序事件补偿 |
| WS `/ws/squads?after_sequence=...` | 持久化业务事件推送，重连从游标续读 |

前端使用业务事件触发刷新，REST 定期更新逐 Tick 验证状态并补偿请求失败；活动根据后端记录整体恢复，不在客户端重复追加。原 FULL/PATCH 协议保持兼容。

## 自动化检查与运行环境

环境：macOS、Python 3.12.9、Node 24.12.0。默认 PATH 的旧 Node 无法运行当前 TypeScript，请切到现代 Node。

后端：

```sh
cd backend
python -m pytest -q
python -m pytest tests/test_squad*.py -q
```

本轮完整回归 **92 passed**，耗时 **276.95 秒**。随后补充重启确认边界与 RESET 前未审批方案的隔离测试；最新协作专项 **42 passed**，耗时 **2.93 秒**。当前测试集合共 94 项，其中补充的 2 项已在专项通过，未重复运行全部压力测试。原有引擎、货梯、感知、REST、WebSocket、AI、What-if 和防护回归通过。

前端：

```sh
cd frontend
PATH=/Users/zhangjinyang/.nvm/versions/node/v24.12.0/bin:$PATH npm run build
PATH=/Users/zhangjinyang/.nvm/versions/node/v24.12.0/bin:$PATH npm test -- --maxWorkers=1
```

TypeScript 检查和生产构建通过；**3 个测试文件、32 项测试通过**。测试未放宽引擎断言或超时。仍有已有的大 chunk、Vite 选项及 TestClient/httpx 弃用提示。

## 验收证据

| 编号 | 检查及结果 |
| --- | --- |
| A01–A02 | 固定 seed、空载未取货、合法任务、OFFLINE/零速度、TRANSFERRED 和唯一替代任务均由场景测试覆盖 |
| A03–A04 | 两项独立调查持久化，含 run_id/Tick/对象引用；两项完成后生成 v1 并 WAITING_APPROVAL |
| A05–A06 | 未批准推进 20 Tick 仍 OFFLINE；重复批准/执行仅一条命令和一次 ONLINE，告警解除 |
| A07 | 逐 Tick 验证：前 9 Tick 不通过，第 10 Tick 稳定通过；替代任务 Tick 934 完成后 RESOLVED |
| A08 | 队长 API 与浏览器能引用设备、小队、任务和源事件，说明双结果及待审批状态 |
| R01–R03 | 重复投递、同周期去重、首次失败重试、旧租约拒绝与尝试历史通过 |
| R04–R05 | 重复审批/执行幂等，暂停墙钟重试，同 Tick 轮询不消耗稳定计数通过 |
| R06–R07 | RESET 前未批准、待执行和已应用命令重启隔离；未确认命令 UNCERTAIN、确认回执保留，通过 |
| R08–R09 | 外部恢复单独标识；业务超时、稀疏采样超时、再故障阻塞及重新验证通过 |
| R10 | 事务中断、结果写入失败、队列保留、恢复重投、审计提交后回执丢失去重通过 |
| R11 | 本链路全部使用规则处理器，不调用 LLM；无密钥测试通过，LLM 超时/无效输出不参与状态迁移 |
| R12 | WebSocket 断开再连接按游标补偿测试通过；浏览器刷新恢复同一小队、方案、命令及 12 条活动 |

浏览器完整操作的运行 ID：`880ddc50`；小队 `SQ-18eebf298fd946fca3c7e23b99d37563`。故障 Tick 1，A3812 → A3813，Robot/Fleet 结果 Tick 1，命令应用 Tick 1；设备恢复和任务恢复均通过。队长在查询 Tick 1713 回答 RESOLVED、A3813 COMPLETED，并附对应引用。刷新后结果一致，设备和任务引用详情定位已实际操作。

截图：

- [待人工批准](docs/r07-waiting-approval.jpg)
- [双结果验证通过与命令回执](docs/r07-squad-resolved.jpg)
- [Factory Leader 查询与引用](docs/r07-factory-leader.jpg)
- [M1 初期浏览器场景证据](docs/r07-m1-browser.jpg)

单次 API 实测：故障 HTTP 请求 **9.50ms**；随后查询到两份调查结果并 WAITING_APPROVAL 共 **11.09ms**。这是本机 TestClient 请求链路，不含浏览器绘制。浏览器已验证自动出现小队和调查结果，但没有对“首次像素可见”进行严格端到端计时，因此不将 API 数值等同于界面 2 秒/5 秒性能承诺。

## 已知边界

- 当前为规则式、面向机器人故障的协作闭环，R07 是确定性验收样例；普通无任务故障限定设备恢复。没有多个 LLM 自主商议或跨小队排程能力。
- 只支持单后端进程，仿真引擎不跨进程恢复；历史保留并隔离旧运行，不自动重放不确定命令。
- 数据库暂时失败时保留内存待处理队列；进程崩溃时尚未入库的内存事件不承诺恢复。
- 审批操作者当前默认 local-operator，可传 actor 记录；没有新增多用户认证或企业身份验证。
- 验收限定空载、未取货，不据此承诺载货恢复；不改变原有转交算法，不创建生产工序或接入生产数据库。
- 浏览器核心闭环与刷新已实测；全部可靠性异常主要由临时数据库、规则处理器和直接 Tick 推进的自动化测试验证。
