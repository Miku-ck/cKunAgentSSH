# AI Agent 运行时目标架构设计方案（v2）

> 状态：方案（2027-01-01）  
> 范围：单 Agent 运行时——入口分诊 → 规划/执行循环 → 工具与外部系统 → 交付  
> 来源：对《AI Agent 的完整架构》参考图的三轮评审结论收口，并对照本仓库 `backend/agent` 现有实现标注对齐与差距  
> 边界：本方案只定义目标架构与口径；代码改动按第 12 节候选清单逐项确认后另行实施

---

## 1. 背景：参考图评审结论（为什么要重画）

参考图作为能力清单（规划 / 记忆 / 工具 / 反思 / 展示）是合格的科普心智图，但作为可落地的系统架构图有 8 处结构性问题，本方案逐条给出修正口径：

| # | 参考图问题 | 后果 | v2 修正口径 |
|---|---|---|---|
| 1 | 主干顺序倒置：`核心循环 → 6.Reflection → Function 调用/执行结果 → Final Answer`，且 Tool 与"返回工具结果"的框无任何连线 | 先反思后执行；真正返回结果的模块上游是反思而非工具，执行层脱钩 | 唯一主回路：`Reasoning → 闸门 → 工具执行 → Observation/校验 → 判定 → 回到 Reasoning`，反思只是 Observation 之后的可选分支 |
| 2 | 无终止判定、无写操作人审 | 无限循环；邮件/Slack 等外发操作裸奔 | 显式四出口（第 9 节）+ 工具执行前统一闸门（第 7 节） |
| 3 | 所有目标一刀切进 Planner，无前置分诊 | "看一眼磁盘还剩多少"也要拆 5 步计划，多 1–2 次 LLM 调用与数秒延迟 | 用户目标与 Planner 之间加路由分诊四档（第 6 节） |
| 4 | Planner / Reasoning / 反思画成一次性串联，无回边 | 计划不能随观察滚动更新，重试不知道从哪进 | 计划是持久化的结构化状态而非一次性产物；支持有界重规划 |
| 5 | MCP 与 Tool 并列成两层且内容重叠（数据库、Slack 同时出现） | 概念混乱，误以为所有工具必须经 MCP | Tool 是统一抽象，MCP 仅为工具来源之一（第 7 节） |
| 6 | Memory 只连 Planner（提供上下文）与反思尾（更新记忆），核心循环读不到记忆 | 每轮 Thinking 拿不到上下文；步骤状态与工作记忆两套 | 记忆读写挂循环；长期/会话/工作三态分离，工作记忆与计划状态同源（第 8 节） |
| 7 | 横切面整层缺失（观测、预算、持久化、幂等、注入防护） | 不可运维；提示注入可借"网页→发邮件"链路外泄；重试重放重复发送 | 横切面列为架构一等公民（第 10 节） |
| 8 | Action 与 Action Input 拆成两段 | 多一次模型往返；工具与参数错配 | 一次产出 `(tool_name, arguments)` |

---

## 2. 设计目标与非目标

### 2.1 目标

- **G1 单一主回路**：任何工具调用都必须经过同一条循环与闸门，不存在旁路。
- **G2 终止可判定、可审计**：每个 run 结束必落在四出口之一（done / budget / awaiting / failed），并有对应 span。
- **G3 先分诊后投入**：便宜的路由先跑（零/低 LLM 成本），重型规划与深检索由路由结果决定。
- **G4 写操作必过闸门**：权限、人审、预算、幂等按固定顺序在工具执行前检查。
- **G5 记忆挂循环**：检索注入与写回发生在循环内，工作记忆与计划/步骤状态同源。
- **G6 运行上下文参与路由**：有人值守 / 无人值守（定时任务、后台持续引擎）走不同的档位集合。
- **G7 横切面贯穿**：Trace、预算、断点恢复、注入隔离、幂等账本不是"回头再加"的能力。

### 2.2 非目标

- 不做多智能体联邦编排（本仓库为单 Driver 拓扑）。
- 不把 MCP 设为必选接入层；不定义前端交互与展示细节。

---

## 3. 总体架构

分层职责（六层 + 右侧状态面 + 底部横切面）：

```mermaid
flowchart TD
  IN["入口：用户目标 + 会话上下文 + 轻量记忆"] --> RT{"路由分诊（初判）"}
  RT -->|"模糊"| CL["Clarify：先问用户<br/>澄清后重进路由"]
  RT -->|"简单 / 用户已给步骤"| EX["ReAct 执行循环<br/>Reasoning(工具+参数) → 闸门 → 工具 → Observation"]
  RT -->|"复杂 / 多目标"| PL["Planner：结构化计划 + 人审<br/>（无值守不启用本档）"]
  PL --> EX
  EX -.->|"运行期升级重路由（带滞回）"| RT
  EX <--> PS["计划状态 / 工作记忆（同源持久化）"]
  EX <--> MM["长期记忆（检索注入 / 对账写回）"]
  EX --> DJ{"完成判定"}
  DJ -->|"done"| OUT["交付层：流式事件 · 最终回答 · 任务产物"]
  DJ -->|"budget 耗尽"| OUT
  DJ -->|"awaiting 人审 / 待澄清"| WAIT["挂起，待人恢复"]
  DJ -->|"failed"| OUT
  subgraph X["横切面（贯穿全程）"]
    XC["Trace 观测 · Token/步数预算 · 幂等账本 · 注入隔离 · 断点恢复/审计"]
  end
```

要点：

- **Clarify 是路由档位之一**，不是循环里偶发的话术——需求模糊时既不进 Planner 也不裸跑 ReAct，而是先问用户（澄清结果回到路由重新判档）。
- **Planner 是计划状态的维护者**，不是执行链上的第一道闸；循环每步可读写计划状态，触发有界重规划。
- **反思是 Observation 之后的局部动作**：校验失败才触发，带外部信号、重试上限与升级路径（第 5.3 节）。

---

## 4. 核心控制流

### 4.1 简单任务（react_direct）

`路由 → 循环内 Reasoning(选工具+参数) → 闸门 → 工具 → Observation/校验 → 完成判定 → 交付`。不进入规划层，不做深记忆检索。

### 4.2 复杂任务（plan_replan / parallel_fanout）

`路由 → Planner 产出结构化计划（Steps + 验收标准）→ 人审批准（值守场景）→ 循环按步执行（每步落 Observation 回写步骤状态）→ 完成判定`。`parallel_fanout` 把相互独立的子目标/主机直接扇出，而不是硬排进串行步骤。

### 4.3 失败与升级

`Observation 校验失败 → 局部修正/重试（有上限）→ 仍失败 → 运行期重路由（simple→complex 升级敏感；complex→simple 降级保守、计划模式粘性）→ 仍不可解 → 挂起等待用户或兜底交付`。重路由带滞回：只升不降、最大切换次数封顶、切换后锁死交给外层或用户。

---

## 5. 关键设计决策

| 编号 | 决策 | 口径 | 理由 |
|---|---|---|---|
| D1 | 路由分诊四档 | `clarify / react_direct / plan_replan / parallel_fanout` | 简单任务省掉规划往返；模糊任务先问；并行任务不吃串行计划 |
| D2 | 路由输入轻量化 | 会话上下文 + 轻量记忆（画像块/偏好/历史标签）+ 客观特征（工具面、副作用等级、主机数、模糊度、用户是否已给步骤）+ 运行方式 | 为判复杂度先做重检索会本末倒置；深检索深度由路由结果反过来决定 |
| D3 | 初判可错、运行期可改 | 运行期重路由带滞回（阈值见第 6.3 节） | 分类器必有误判，升级要敏感、降级要保守 |
| D4 | 计划是状态不是一次性产物 | 结构化 Plan/Step 持久化；模型只能通过 `goal_propose / plan_propose / step_transition` 改状态；批准只经服务端接口且记录 `approved_by='user'` | 步骤进度、重试、断点恢复都依赖同一份状态 |
| D5 | 工具统一抽象，MCP 仅为来源之一 | 工具契约 = 名称 + 参数 schema + 风险等级 + 副作用声明 + 只读声明 + 幂等键；内置工具/沙箱/远程执行/MCP server 都挂在该抽象下 | 避免"必须走 MCP"的误解；MCP 侧另管 server 生命周期、鉴权、超时 |
| D6 | 闸门在工具执行前且不可绕过 | 顺序：参数校验 → 权限/风险分级 → 人审（写/外发）→ 预算检查 → 幂等查账 → 执行 → 落账 | 重试重放不得重复发送；写操作必须有人兜底 |
| D7 | 反思挂在 Observation 后，必须有外部信号 | 触发信号：工具报错码、schema 校验失败、测试/lint 结果、对照验收标准不达标；带重试上限与升级 | 无信号的自省容易原地打转或越改越偏 |
| D8 | 记忆三态分离，读写挂循环 | 长期（跨会话）/ 会话（窗口与压缩）/ 工作（= 任务状态，与 Plan/Step 同源） | 工作记忆与步骤状态拆两套必然不一致 |
| D9 | 终止判定显式化 | 四出口见第 9 节 | "执行完一次函数就出最终回答"是参考图的原文缺陷 |
| D10 | 横切面一等公民 | Trace、预算、恢复、安全、幂等不寄生于某个层 | 事后补的成本远大于预留 |

---

## 6. 路由分诊

### 6.1 输入（按成本从低到高）

1. 会话上下文：用户是否已给出步骤/约束/目标主机/验收标准（已给步骤 → 直接执行，不再重新"规划"一遍强加自己的顺序）。
2. 轻量记忆：画像块、用户偏好、历史相似任务标签（**只读、限预算**；重检索后置）。
3. 任务客观特征：预估步数、涉及工具种类数、跨系统/跨主机数、副作用等级（只读 vs 写/删除/外发）、需求模糊度。
4. 运行方式：有人值守可走"先计划等人批"；无人值守（定时任务、后台持续引擎）**永不启用需人批的档位**。

### 6.2 四档判定

| 档位 | 触发条件（示例） | 后续动作 |
|---|---|---|
| `clarify` | 目标/对象/范围缺失到无法安全执行 | 先问用户；澄清结果重进路由 |
| `react_direct` | 简单/平凡任务、debug 观察型、用户已给明确步骤、文档直通任务 | 直接进循环，轻记忆 |
| `plan_replan` | 复杂多步、有先后依赖与具名步骤、涉及写操作 | Planner 出结构化计划 + 人审后执行 |
| `parallel_fanout` | ≥3 台主机的只读巡检等独立子目标 | 按机扇出只读 Worker 后综合 |

### 6.3 运行期重路由（带滞回）

- 敏感升级（simple → complex）：连续非参数类失败达阈值；实际迭代数连续超过预估步骤数倍数仍无收敛；接近预算上限。
- 保守降级：仅在明确的"无进展"兜底时考虑，且计划模式粘性——已进入 `plan_replan` 不再中途降回 `react_direct`（失去步骤锚）。
- 硬封顶：单 run 切换次数封顶（防来回横跳）；上限后锁死交外层/用户。
- 降级不可用场景：无人值守（headless）路由只放行扇出档，`plan_replan` 永不启用（卡在待批等于挂死）。

---

## 7. 工具、闸门与外部系统

- **工具契约**：`name / args_schema / risk_level / side_effect / readonly / idempotency_key`。缺声明按"可能写副作用"处理。
- **闸门顺序**（工具执行前，循环内统一）：参数校验 → 权限/风险分级（只读白名单、写操作审批）→ 人审（外发/破坏性操作）→ 预算（token/步数/时间）→ 幂等查账（同键已执行则直接返回账本结果）→ 执行 → 落账。
- **账本**：只读白名单工具不落账；其余工具执行前登记、结果落账，重试按幂等键命中不再重复执行。
- **MCP 定位**：工具来源之一（本地内置、代码沙箱、远程执行、MCP server）。MCP 适配层单管：鉴权、server 生命周期、超时/重试/限流。
- **注入隔离**：外部内容（工具返回、网页、日志、记忆行、画像块）一律视为不可信文本，进入 system 段前清洗（禁止伪造段头、伪造高优先级标签），且不得把外部内容原样拼进系统级指令段。

---

## 8. 记忆与状态

| 态 | 内容 | 读 | 写 |
|---|---|---|---|
| 长期记忆 | 用户偏好、稳定的环境事实、相似任务经验 | 路由阶段只读画像块（轻）；循环内按路由结果决定检索深度（重） | 经对账管线（ADD/UPDATE/DELETE/NOOP 唯一写入口），只写经筛选/已验证的结论，错误失败结论不落库 |
| 会话上下文 | 当前会话消息、工具摘要 | 窗口裁剪/压缩后注入 | 每轮追加，超窗压缩为摘要 |
| 工作记忆 | 计划/步骤进度、已完成步骤结果、待批项、预算余量 | 循环每步读取 | 与计划状态同源持久化，步骤状态只能经状态机迁移 |

规则：
- 检索注入带 token 预算与断层截断；深检索只在复杂档/需要时开启。
- 计划状态与工作记忆是同一份持久化数据，禁止另存一份"已完成步骤"摘要。

---

## 9. 终止判定（四出口）

| 出口 | 触发 | 行为 |
|---|---|---|
| `done` | 目标达成 / 验收标准满足 | 交付最终回答与产物 |
| `budget` | token/步数/时间上限触顶 | 停止继续投入，交付已得结果并说明原因 |
| `awaiting` | 待批计划、待确认写操作、待澄清 | 挂起并持久化现场，等待人工恢复 |
| `failed` | 不可恢复错误（如预算外熔断） | 兜底交付并说明原因 |

---

## 10. 横切面清单

| 能力 | 挂载点 | 最低要求 |
|---|---|---|
| Trace 观测 | 每步一次 span（分类、路由、工具、账本、终止） | run 可回放；路由统计只读 span，不另砌表 |
| 预算 | 循环每步检查 | token、步数、时间三口径；触顶走 `budget` 出口 |
| 幂等与审计 | 闸门末段 + 账本 | 写工具全部落账；同键重试不重复执行 |
| 注入隔离 | 不可信文本进入提示词前 | 清洗段头/控制字符；外部内容不混入系统指令 |
| 断点恢复 | 计划状态与运行现场持久化 | 进程中断后可从最后完成的步骤恢复 |
| 分类/路由降级 | 路由层 | 分类不可用时有确定性兜底（不放大权限） |

---

## 11. 与本仓库现有实现对照

核对时间 2027-01-01，以代码为准；"对齐"指机制已存在且与目标口径一致，"差距-候选"指待确认后实施的候选改进项。

| 架构项 | 目标口径 | 现有实现 | 状态 |
|---|---|---|---|
| 路由三档分叉 | 分诊后强制分叉拓扑 | `agent/intent_router.py` `route_task`（L0 纯规则、零 LLM）产出 `route_decision`；`harness/strategy_engine.py` `StrategyController` 强制分叉（react_direct 直通 / plan_replan 只读裁剪并停批 / fanout 预扇出） | 对齐 |
| 路由输入客观特征 | 工具面、副作用、主机数、步数 | `estimate_host_count`、`_estimate_steps`、意图等级与 `is_change`（副作用信号） | 对齐 |
| 路由输入含上下文信号 | 轻量上下文/记忆参与分诊 | 2027-01-02 已接两个确定性信号：`route_task` 新增 **kw-only** 入参 `environment` / `active_plan`（默认关闭，不传与旧版逐位一致）；`apply_initial_intention` / `build_reclassified_payload` 从 `ctx.environment` 与 `goal_plan_store.get_active_plan`（仅 approved/active，待批不算）采集。prod 变更的 MODERATE 任务 → `plan_replan`（reason `prod_change_plan`）；活跃已批计划会话里的短句承接 → `plan_replan`（reason `active_plan_continuation`）。闲聊/文档/调试/多机只读扇出早退不受影响 | 对齐（画像自由文本记忆暂不接，见 12-P0②） |
| 澄清档位 | clarify 为一等档位 | 核实后：任务级澄清由 `intent_resolver.py` 三级级联承担（规则→低置信 LLM 校准→任务级澄清向导），发生在路由之前、答案回填后再重跑规则/校准并进入路由 = 天然满足"先澄清后重判"；`clarification_policy.py` 另管澄清未答后的权限收紧矩阵。无需新增 `ExecutionStrategy` 枚举档位 | 对齐（机制在意图级联，不在路由枚举） |
| 运行期重路由 | 升级敏感、降级保守、滞回封顶 | `should_reroute`（只升不降、计划模式粘性、失败阈值 3、迭代倍数 3）+ `MAX_ROUTE_SWITCHES=2` + `maybe_runtime_reroute` | 对齐 |
| 无人值守规则 | 无人批计划时禁用待批档 | `headless_readonly_route` 仅放行 `parallel_fanout`、永不启用 `plan_replan` | 对齐 |
| 计划状态 | 结构化持久化 + 批准留痕 | `db/goal_plan_store.py`（SQLite 三表）+ `harness/goal_plan_fsm.py`；批准只经路由、`approved_by='user'` | 对齐 |
| 工具闸门 | 写操作审批 + 只读策略 | `harness/readonly_policy.py`、审批边界契约（`approval-trace-boundary.test.ts` 钉住） | 对齐 |
| 幂等与副作用账本 | 写工具落账、按幂等键去重 | `harness/operation_ledger.py` + `db/operation_ledger`；`READONLY_OPERATION_TOOLS` 白名单外按写副作用处理；多个内置工具含幂等逻辑 | 对齐 |
| 长期记忆 | 检索/写回/预算/对账 | `agent/memory/`（mstore 存储、retriever 混合检索、reconcile 唯一写入口、blocks 画像块、budget） | 对齐 |
| 记忆注入隔离 | 不可信文本不进系统段/不伪造段头 | `agent/prompt_safety.py`：`clean_memory_item`（记忆检索行）/`neutralize_line_tags`（画像块）/`sanitize_prompt_field`（2027-01-02 补：目标·计划字段、收尾自检、摘要材料）；主机画像 `host_profile._clean`；摘要生成输出中和行首标签。工具返回本体以 `role=tool` 结构隔离，不进 system 段 | 对齐（逐条核对见 12-P2⑤） |
| 循环内反思 | Observation 后带外部信号的局部校验-修正 | 2027-01-02 已落地 `harness/observation_check.py`：工具结果进入上下文前做确定性校验（远端退出码/`[exit_code=N]` 哨兵/stderr、`error_kind`、参数校验错），同一工具同类失败给第 1/2、2/2 次带证据的修正提示，耗尽后置 `observation_escalation` 走 `should_reroute` 升级（连败已触发时不重复追加原因）；远端非零退出不再误归 INVALID_ARGS / 不计参数错熔断。同一模块另记重复调用/连续失败/修正次数（`note_tool_call_pattern`），供任务内反思取信号。任务内 L2 即时反思 `harness/in_run_reflection.py`（`InRunReflectionRein`，PRE_ITERATION）：仅 moderate/complex、每 run 最多 2 次、超时 8s、max_tokens 300，异常 fail-open，仅 DRIFT/STUCK 注入 `[即时反思]` 用户消息并记 thought span，可由 `in_run_reflection_enabled` 关闭。运行后轨迹反思见 P3 | 对齐 |
| 成本护栏 | token 预算触顶即停 | `FanoutReconTool` token_cap；run 级成本/token 预算熔断（`reins.cost_budget` warning → `budget_exceeded`） | 对齐 |
| 可观测 | span 化追踪与路由统计 | `agent_trace` span、`agent/route_stats.py`（只读 trace_spans） | 对齐 |
| 后台/持续执行 | 无人值守 + 回显 | 已移除原 `agent/goal_continuation_engine.py` 及前端 continuation/回显；当前无后台自动推进，计划批准后由前端在当前会话发起前台 run（`routes/goal_plan.py` 口径） | 未实现（已移除，前端不暴露入口） |
| 人工介入通道 | 待确认/挂起可恢复 | `agent/pending_delivery.py`（可见终端挂起等前端回传结果）、计划 `awaiting_approval` 停批 | 对齐 |

---

## 12. 落地项与候选（按确认范围推进）

### P0（口径收口，小改动）

1. ~~**clarify 档位显式化**~~ → 2027-01-02 核实后**取消该项**：任务级澄清已在 `intent_resolver.py` 三级级联里（规则 → 低置信 LLM 校准 → 任务级澄清向导），发生在路由前、答案回填后重跑规则/校准再过路由，等价于"先澄清后重判"；新增枚举反而与既有级联重复并牵动前端同源契约。
2. **路由接入轻量上下文信号**（✅ 2027-01-02 已落地）：`route_task` 新增 kw-only 入参 `environment` / `active_plan`（默认关闭；只在上下文明确时为保守升档，不降档、不增 LLM 调用）：
   - `environment=="prod"` 且 `is_change` 的 MODERATE 任务 → `plan_replan`，reason `prod_change_plan`（生产变更先出只读计划等人审；非 prod / 只读 / 单步 SIMPLE 不受影响）。
   - 会话存在用户已批准的活跃计划（`goal_plan_store.get_active_plan` 返回 approved/active；**待批不算**）→ 短句承接（`继续/下一步`）也走 `plan_replan` 执行期，reason `active_plan_continuation`（闲聊/文档/调试/多机只读扇出早退不受影响）。
   - 采集点：`apply_initial_intention` 与 `build_reclassified_payload`；读取失败按无信号降级（debug 日志），不阻断 run。
   - 测试：`backend/tests/test_intent_router_routing.py`（prod 规则矩阵、活跃计划承接与早退保护、首轮/重分类两路信号注入）。
3. **画像块记忆参与路由**（暂缓）：`user-preferences` / `agent-rules` 为自由文本，无可信结构化信号，不做文本解析式弱信号（误判风险大于收益）；待画像块有结构化字段（如显式偏好键）后再评估。

### P1（循环内校验-反思闭环）

4. **Observation 后的局部校验-修正挂钩**（✅ 2027-01-02 已落地）：
   - 新增 `backend/agent/harness/observation_check.py`，挂在 `stirrups.build_tool_result_text` 这一唯一工具结果入口（串行/并行只读两路共用），工具结果进入上下文前做确定性校验，零 LLM 调用，状态存 `ctx.metadata` 按 run 隔离；不新增 SSE 事件类型、不改跨端契约字段。
   - **外部信号**：输出含 `[exit_code=N]` 哨兵或 `error=exit_code=…` 的远端失败（区分退出码非 0 / 退出码 0 但本地判定失败 / 未取得退出码），以及 `error_kind`（参数非法、策略拦截、瞬时、致命）。远端已执行但非零退出此前会被归成 INVALID_ARGS，既误报「参数错误」又计入连续参数错熔断（3 次探针无匹配就禁工具）——现在分流为独立信号、不计参数错、按退出码/stderr 给出真实原因。
   - **有界局部修正**：参数非法与远端失败信号提供带观测证据的修正提示（第 1/2、2/2 次）；同一工具同类失败修正 `MAX_LOCAL_CORRECTIONS=2` 次仍失败 → 置 `observation_escalation`，由 `should_reroute(..., observation_exhausted=True)` 走既有升级通道；与连败计数去重（连败阈值已触发时不追加 `observation_correction_exhausted` 原因），升级后一次性消费标记不重复切换；工具成功后重置该工具计数与挂起标记。策略拦截/瞬时/致命错误仍走既有错误反馈，不产生修正提示。
   - **与事后复盘分工**：`agent/reflection.py` 继续负责运行后对 trace 打分；验收标准由既有 `CompletionGuard` + goal `criteria` 自检判定，不在此重复。
   - 测试：`backend/tests/test_observation_check.py`（远端退出码分流、预算与耗尽、成功重置、策略豁免、升级去重与一次性消费）。

### P2（横切面补强）

5. **注入隔离覆盖面核对**（✅ 2027-01-02 已落地）：逐条核对全部外部内容进入上下文的路径 ——
   - **结构隔离（无需正文清洗）**：工具返回（网页/日志/SSH 输出）经 `bridle.build_tool_result_message` 以 `role=tool` 进上下文；网页抓取只在工具侧（`web_fetch`）封顶截断，不进 system 段。
   - **原本已清洗**：记忆检索行 `clean_memory_item`（压单行+全角方括号）；画像块 `neutralize_line_tags`；主机画像远端字段 `host_profile._clean`；观测校验 stderr 摘录 `clean_memory_item`。
   - **本次补上的三条「二次拼接」缺口**（外部/模型文本被重新拼进受信任段）：
     - 上下文摘要：`bridle._summary_parts` 抽取式材料先压平换行+中和行首标签再截断（截断在前会把标签切半绕过匹配）；`_generate_summary` 对生成摘要做行首标签中和（保留段落结构）；此前恶意工具输出可借摘要尾部伪造 `\n[系统拦截] …` 进入 `[上下文摘要]`。
     - 目标/计划注入（system prompt `[目标]`/`[计划]` 段）：`routes/_goal_plan_setup` 对 statement、criteria text、步骤 title/detail/evidence/blocked_reason 逐字段 `sanitize_prompt_field`（压平换行 + 中和行首伪段头，保留行内方括号如 `[nginx]`）。
     - 收尾自检 `[目标验收]` 注入：`goal_plan_fsm.build_goal_self_check_prompt` 对 statement/criteria 同样清洗。
   - 测试：`backend/tests/test_p2_isolation_and_recovery.py`（字段清洗幂等/不误伤行内方括号、目标计划注入、自检提示、抽取式与生成式摘要）。
6. **断点恢复粒度核对**（✅ 2027-01-02 已落地）：逐项核对崩溃后运行现场 ——
   - **原本已覆盖**：`messages`/`iteration`/`state`/`tool_calls_log`/成本快照/墙钟起点随安全点恢复；计划状态在 SQLite 为唯一真值，`fill_run_metadata` 重新装配 `_gp_*` 指针（故快照跳过 `_` 前缀键不影响计划指针）；待批审批（`phase=waiting_approval`）与可见终端等待（`awaiting_visible_result`）分类为 `human` 由用户处理；澄清挂起走独立 `run_checkpoints`（`waiting_confirmation` 不被自动续跑）；副作用账本按 `run_id` 落 SQLite，恢复时新建实例直读 DB、未闭合操作用 `complete_terminal_tool_calls` 从账本补齐不重放。
   - **本次补上两处缺口**：
     - **undo 栈未回填**：`snapshot_context` 已序列化 `undo_stack`，但 resume 从未消费 → 恢复后的 run 丢失崩溃前写操作的回滚记录（FAILED 自动回滚与 `record_run_undo` 的一键回滚都只覆盖恢复后操作）。新增 `safe_point.restore_undo_stack`（按 kind 重建 ShellUndo/FileContentUndo/NoOpUndo，坏形态跳过告警），`harness` 恢复块回填 `ctx.undo_stack`。
     - **扇出标记丢失导致重复扇出**：`parallel_fanout` 预扇出标记 `_strategy_fanout_done` 是下划线元数据不进快照，恢复后新 `StrategyController` 会再跑一次只读 fanout Worker。`initial_fanout_call` 改为用确定性 `tool_call_id`（`fanout_pre_<run_id[:12]>`）在已恢复的 `tool_calls_log` 里认回。
   - 测试：`backend/tests/test_p2_isolation_and_recovery.py`（undo 栈往返与坏条目跳过、resume 恢复 undo 栈、恢复场景扇出去重）。
   - 已核对无需改：`_current_step_no` 等瞬时展示键恢复后由 `sync_plan_progress` 重新派生（库内步骤状态是真值）；澄清等待项由 `run_checkpoints` 持久化。

### P3（轨迹反思闭环，2027-01-02 已落地）

7. **统一轨迹反思管线**：
   - `backend/agent/trace_digest.py`：把 Trace v2 bundle（或路由层 RunTrace 兜底）压成有界摘要（span 证据 id、工具序列、错误、loop_alert、输出摘录），清洗不可信文本。
   - `backend/agent/trace_reflection.py`：L1 规则必跑（`MetaReflection` 产出带 `evidence_span_ids` 的 findings）；L2 LLM 仅在 failed / max_reached / 人工差评 / 手动触发时运行（`should_run_l2`），输出 JSON 校验：证据 id 只保留摘要内 span（其余进 `dropped_evidence_ids`）、字段清洗截断、置信度 clamp；失败 fail-open 仍返回 L1。置信度 ≥ 0.5 的经验写入 memories（`kind=postmortem`，同 run 去重）；吸收原 `PostmortemRein`（已删除，`postmortem_enabled` 移除，开关改为 `trace_reflection_enabled`）。
   - **注入**：`load_reflection_injection` 取最近高置信经验，经 `prompt_builder` 动态段 `[历史反思]` 注入非对话任务（`clean_memory_item` + `sanitize_prompt_field` 清洗，不替代实时观测）。
   - **演化**：`evolution.py` 消费反思 config 的 findings，近 N 次中 ≥2 次出现 `tool_loop` 证据时收紧 `max_iterations`（受演化边界保护）。
   - **触发与 API/UI**：路由 run 完成/出错后 `_run_reflection_and_evolution` 与 `headless_run` 后台调度；`GET /traces/{id}/reflection`、`POST /traces/{id}/reflect`、`PATCH /traces/{id}` 差评触发；工作台新增「反思」页签（`TraceReflectionPanel.vue`）展示 L1/L2 并支持证据 Span 跳转与手动生成；设置页提供「任务内即时反思」「轨迹反思」开关。
   - 测试：`backend/tests/test_trace_digest.py`、`test_in_run_reflection.py`、`test_trace_reflection.py`、`test_observation_check.py`。

---

## 13. 验收标准（v2 口径）

1. 任一 run 的全部工具调用均可追溯到同一执行循环与闸门（无旁路）。
2. 每个 run 结束都能归入四出口之一，且有对应 span 与可审计原因。
3. 写/外发类工具执行前必经"权限 → 人审 → 预算 → 账本"检查；同幂等键重试不重复执行。
4. 简单任务（如单条查询）不产生规划往返；模糊任务先澄清而非硬规划。
5. 路由初判被运行期证据推翻时，能在有界次数内升级并被审计，不来回横跳。
6. 计划步骤状态与工作记忆同源；断点恢复后可从完成步骤之后继续。
7. 记忆注入文本中的伪造段头/标签被清洗，不能改写系统级指令。
8. 路由统计、成本、终止原因均可从 trace 只读获得，不另建事实源。
