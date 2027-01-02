/** Agent SSE 域：流式运行事件契约与 streamAgentRun/postToolResult（原 client.ts 732-1066 行，ARCH-008 拆分） */

import { PERMISSION_MODE_DEFAULT, type PermissionModeKey } from '@/utils/run-modes'
import type { RunTerminalState } from '@/utils/agent-run-status'
import type { GoalInfo, GoalPlanProgress, PlanInfo, StepInfo } from '@/utils/goal-plan-core'
import { backendErrorDetail, ensureApiToken, getBaseUrl, toFriendlyMessage, withApiToken } from './base'
import { createConnectTimeout } from './connect-timeout'
import { logError } from '@/utils/logger'

// ── Agent SSE 流式运行 ──

/** 澄清向导单步（后端 reins.clarification._step_to_dict 的形状） */
export interface AgentClarificationStep {
  question: string
  options: Array<{ id: string; label: string }>
  allow_custom: boolean
}

export interface AgentSSEEvent {
  // 全集由后端 SSEAdapter._KIND_MAP 决定，两侧一致性由
  // backend/tests/test_trace_projection_keys.py 钉住（新增事件先补后端清单）
  type: 'state' | 'content' | 'reasoning' | 'tool_call_start' | 'tool_call_result' | 'warning' | 'error' | 'human_help_needed' | 'permission_needed' | 'permission_expired' | 'permission_explain' | 'intention' | 'tool_deliver' | 'budget_extended' | 'reflection_request' | 'plan_mode_block' | 'goal_plan_progress' | 'clarification_needed' | 'clarification_done' | 'expert_suggestion' | 'done'
  state?: string
  iteration?: number
  /** done(state=waiting_confirmation) 专用：挂起的待确认点快照，
   *  前端据此恢复卡片渲染（澄清题面/审批信息），非挂起 done 不下发 */
  pending?: Record<string, unknown>
  content?: string
  reasoning?: string
  tool?: string
  args?: Record<string, unknown>
  /** tool_call_start 专用：当前计划步骤号（1 基；0 / 缺省 = 未归入计划步骤） */
  step_no?: number
  result?: string
  success?: boolean
  /** tool_call_result 专用：后端实测的该次调用耗时。SSE 一直在发
   *  （backend/agent/harness/telemetry.py 的 tool_call_result 分支），
   *  这里此前没声明也没读 —— 不是新字段，是接住一个被丢弃的既有读数。 */
  duration_ms?: number
  message?: string
  iterations?: number
  // human_help_needed 事件专用字段
  reason?: string
  /** 后端按失败模式诊断给出的可执行建议（ConfidenceMonitor._diagnose_blocker），
   *  面板在 reason 下方渲染「建议：…」行；无诊断时后端不下发该字段 */
  suggestion?: string
  // permission_needed 事件专用字段
  risk?: string
  reversible?: boolean
  /** 归一化展示命令（问题 2 改进：前端据此展示实际授权键绑定的命令形态） */
  normalized_command?: string
  /** 命令后果的中文说明（审批卡片给非专业用户看，不参与任何授权判定） */
  explain?: string
  /** 后果说明来源：static=静态后果表 fallback=通用兜底 llm=模型生成（仅供参考）
   *  tool=工具级审批，文案取工具自己声明的 description（没有命令可言） */
  explain_source?: 'static' | 'fallback' | 'llm' | 'tool'
  /** 目标环境（test/prod），prod 卡片需额外警示 */
  environment?: string
  /** 环境标签的判定来源（服务端按主机连接配置判定 / 客户端声明未核实） */
  environment_source?: string
  /** 上者的中文说明，直接展示给审批人 */
  environment_source_label?: string
  /** 用户本次任务原话（后端截断 200 字符），供用户核对"这是否我要做的事" */
  task?: string
  /** 目标 SSH 会话 id（前端据此反查连接名/主机展示） */
  ssh_session_id?: string
  /** 显式执行位置标签（local_shell 本机 / ssh_connect 新连接等），非空时优先于反查结果 */
  execution_target?: string
  /** 本次 run 的目标主机（服务端从连接配置反查）。审批卡的「始终允许」只写入
   *  `@host|键` 一行；空/缺失 = 未核实，授权落全局条目。 */
  host?: string
  /** permission_explain 事件专用字段：后到的命令后果解释 */
  explanation?: string
  // P7: done 事件携带的成本快照 + run_id
  cost?: AgentCostSnapshot
  run_id?: string
  // H14: intention 事件携带的意图识别结果
  intention?: AgentIntentionInfo
  /** tool_call_result 携带的交付物元数据（如 document_generate 生成的文档） */
  artifact?: AgentDocumentArtifact
  // budget_extended 事件：动态预算扩展（telemetry.py budget_extended 分支）
  initial?: number
  extended_to?: number
  added?: number
  cap?: number
  files_edited?: number
  files_read?: number
  total_tool_calls?: number
  // reflection_request 事件：完成/失败后触发反思的信号（lifecycle.py）
  final_state?: string
  tool_calls_count?: number
  unique_tools?: string[]
  failed_tools?: string[]
  has_warnings?: boolean
  // plan_mode_block 事件：计划模式下写操作被拦（reins/plan_mode.py）
  block_reason?: string
  // tool_deliver 事件专用字段：可见终端执行模式待交付命令
  tool_id?: string
  command?: string
  session_id?: string
  requires_confirm?: boolean
  /** tool_deliver 专用：整串命令是否被证明只读（prod 自动下发依据） */
  readonly?: boolean
  /** 只读证明命中的新规则 ID；旧白名单证明为空（不冒领） */
  readonly_rule?: string
  /** tool_deliver 专用：复合命令逐段拆解（意图 + 段级风险），单段命令为空数组 */
  segments?: Array<{ command: string; intent: string; level: string; note?: string }>
  /** tool_deliver 专用：逐段退出码插桩脚本（含 __AGENT_MARKER__ 占位符）；
   *  空/缺省 = 不可插桩（&&/|| 链、循环体、heredoc…），按原命令执行 */
  instrumented?: string
  // clarification_needed 事件专用字段
  tool_call_id?: string
  current_step?: number
  total_steps?: number
  question?: string
  options?: Array<{ id: string; label: string }>
  allow_custom?: boolean
  /** 全量步骤（后端一次推送）：前端本地逐步推进时按索引取题 */
  steps?: AgentClarificationStep[]
  /** clarification_done 专用：true = 等待超时 / 题目被回收后关闭向导（不是用户作答），
   *  run 已按未答继续，用户若仍想按原意图操作需要重新发起 */
  expired?: boolean
  /** expert_suggestion 专用：建议切换的专家 slug 与展示名 */
  slug?: string
  name?: string
  // goal_plan_progress 事件专用字段（reins.goal_plan）：mode=snapshot 携带
  // plan_steps 时前端整体替换步骤列表（不带则回源拉 REST）；mode=delta 按 id 归并。
  mode?: string
  goal?: GoalInfo | null
  plan?: PlanInfo | null
  step?: StepInfo
  plan_steps?: StepInfo[]
  progress?: GoalPlanProgress
  // done 事件专用：goal 验收闭环信息（键名 workflow_goal 是跨端契约）
  workflow_goal?: {
    goal_id: string
    version: number
    criteria_met: { met: number; total: number }
    self_checked: boolean
    acknowledged: boolean | null
  }
}

export interface AgentCostSnapshot {
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  cost_usd: number
  tool_call_count: number
  llm_call_count: number
  duration_ms: number
  tool_duration_ms: number
  iterations: number
}

/** 执行策略路由决策（后端 agent/intent_router.py RouteDecision 同源） */
export type AgentExecutionStrategy = 'react_direct' | 'plan_replan' | 'parallel_fanout'
export interface AgentExecutionRoute {
  strategy: AgentExecutionStrategy
  confidence: number
  reason_codes: string[]
  estimated_steps: number
  host_count: number
  is_change: boolean
  /** 策略引擎内部相位（如 planning / executing / awaiting_approval），由 StrategyController 写入 */
  phase?: string
}

/** 文档交付物元数据（后端 agent/document_store.py public_artifact 输出；不含磁盘 path） */
export interface AgentDocumentArtifact {
  id: string
  title: string
  format: string
  filename: string
  size_bytes: number
  /** 相对后端 API 根路径的下载地址（如 /api/documents/{id}/download） */
  download_url: string
  /** 生成时间（Unix 秒） */
  created_at?: number
  /** 版本号（P1：document_update 派生新版本，旧版本保留） */
  version?: number
  /** 派生自哪一份文档（仅更新产物有值） */
  parent_id?: string
}

/** H14: 意图识别结果（后端 intention.py classify() 输出） */
export interface AgentIntentionInfo {
  level: 'trivial' | 'simple' | 'moderate' | 'complex' | 'debug'
  task_type: 'query' | 'implement' | 'modify' | 'refactor' | 'debug' | 'research' | 'conversation'
  reasoning_budget: number | null
  allow_planning_phase: boolean
  confidence: number
  route?: AgentExecutionRoute | null
  /** 文档交付意图（与 task_type 正交） */
  document_intent?: boolean
  document_type?: string | null
  document_title_hint?: string
  /** 文档操作类型：generate（新建）| update（改已有产物）| read（读已有产物） */
  document_op?: string
}

/**
 * Agent 运行过程快照 — 用于固化到 ChatMessage.agentTrace 字段
 * 使历史会话切换后仍能显示该次运行的执行过程摘要
 */
export interface AgentTraceSnapshot {
  /**
   * 终态 —— S9-13：原只声明 completed | failed，而生产者写的是后端原始终态
   * （权威集合 contracts.TERMINAL_RUN_STATES：completed/failed/human_help/max_reached）。
   * 类型窄于能力面时，snapshot() 只能折叠，固化下来的记录就分不清「迭代耗尽」
   * 和「失败」—— 这两种结局用户下一步该做的事完全不同。
   */
  status: RunTerminalState
  /** 当前 Agent 状态机状态：thinking / acting / observing / completed / failed 等 */
  currentState: string
  /** 实际完成的迭代次数 */
  iterations: number
  /** 运行耗时（秒） */
  duration?: number
  /**
   * 用户主动中止。中止没有独立终态串，status 仍记 failed；这里是历史重载后
   * 区分「已中止」与「失败」的唯一依据。旧记录没有该字段时按 status 展示。
   */
  aborted?: boolean
  /** 工具调用记录数组（结构与 agentStore.toolCalls 一致） */
  toolCalls: Array<{
    id: string
    tool: string
    args: Record<string, unknown>
    result?: string
    success?: boolean
    timestamp: number
    iteration?: number
    /** 后端实测耗时；内联过程按批次求和展示。旧记录没有该字段时组头只显示步号 */
    durationMs?: number
    /** 文档交付物元数据（document_generate 生成，供历史消息渲染下载卡片） */
    artifact?: AgentDocumentArtifact
    /** 所属计划步骤号（后端 tool_call_start.step_no；未分步调用无此字段） */
    stepNo?: number
  }>
  /** 思考过程文本（reasoning 累积） */
  reasoning: string
  /** 关联的 agent_run id（用于打开 TraceViewer） */
  lastRunId: string
  /** 用户消息 agent_trace 上的 Plan 意图/计划执行标记（后端写入，历史 badge 用） */
  plan_intent?: boolean
  /** 成本快照 */
  costInfo?: AgentCostSnapshot
  /** 失败时的错误信息 */
  errorMessage?: string
}

export interface StreamAgentOptions {
  task: string
  conversationId: string
  modelId: string
  systemPrompt?: string
  sshSessionId?: string
  /** 显式 false = 本次脱离上轮缓存的 SSH 会话（不影响显式传入的 sshSessionId） */
  inheritSshSession?: boolean
  environment?: 'test' | 'prod'
  enableThinking?: boolean
  enableTools?: boolean
  maxIterations?: number
  enableDynamicBudget?: boolean
  /** E1：意图识别 + 思考预算控制，关闭 = 降级为无规划阶段 / 无引导语注入 */
  enableIntentionGuide?: boolean
  /** 任务内即时反思（L2 轻量自检） */
  inRunReflectionEnabled?: boolean
  /** 轨迹反思（run 结束后 L1 规则 + L2 LLM 深度反思） */
  traceReflectionEnabled?: boolean
  /** 成本熔断上限（USD）。不传 = 后端默认；显式 0 = 后端解释为「不设上限」 */
  maxCostUsd?: number
  /** token 熔断上限。不传 = 后端默认；显式 0 = 不设上限 */
  maxTotalTokens?: number
  skillIds?: string[]
  /**
   * 逐 run 插件收紧（用户 2026-11-16）：本次只装这些插件。
   * undefined = 未表态，字段省略、后端继承全部已授权插件（引入前行为）；
   * 空数组 = 「本次一个插件都不带」的合法表态，必须原样发出。
   * 授权本身仍在设置同意流，这里只做收紧。
   */
  selectedPluginIds?: string[]
  /** 本次 run 使用的专家 id。不传 = 完全沿用现有默认行为（无专家）。 */
  expertId?: string
  /** 是否启用触发词自动技能匹配（设置"自动技能匹配"，默认开启） */
  autoSkillMatch?: boolean
  /** 历史上下文条数（设置"上下文窗口"，1-100） */
  contextWindow?: number
  visibleTerminal?: boolean
  /**
   * 权限模式（normal=手动审批 / auto=模型代判）。plan 只读档已改为服务端推导：
   * 会话存在待批准 / 执行中的结构化 plan 时后端强制 'plan'，前端不再下发该档。
   * 'auto' 仅放宽审批卡的「谁来点头」那一维（fail-closed 在后端裁决器），
   * 不越过 hardline / prod 预授权 / 用户拒绝记忆任何一条边界。缺省 normal。
   */
  permissionMode?: PermissionModeKey
  /**
   * 长任务结构化（spec 2026-10-24-task-structuring）：本次下达是否为已采用的结构稿。
   * 不传 = 未增强（老行为不变）；enhanced 为真时后端把原文留进审计 agent_trace 供对照。
   */
  enhanced?: boolean
  /** 结构化前的原文（仅 enhanced 为真时有意义），后端落进用户消息 agent_trace。 */
  sourceRawText?: string
  /** 结构稿含"新增写步骤"：后端据此把 auto 审批 fail-closed 回落 normal。 */
  enhancedHasAddedWriteSteps?: boolean
  /** 随消息下发的图片附件（本体已由 /chat/upload 落盘，只传引用）。不传 = 纯文本。 */
  images?: { file_id: string; filename: string }[]
  /** 视频附件引用：模型无法直接观看，后端把存储路径与 ffprobe 提示注入任务。 */
  videos?: { file_id: string; filename: string }[]
  /** Plan chip：先出计划经确认门（后端置只读档），确认后前台对话推进。 */
  planIntent?: boolean
  /** Plan chip 手写草稿步骤：后端直接建 active 计划本轮开跑（非空时优先于 planIntent）。 */
  planDraftSteps?: string[]
  /** 按已确认计划在当前对话继续执行：后端校验归属与 active 状态（否则 409）。 */
  executePlanId?: string
  onEvent: (event: AgentSSEEvent) => void
  onError: (error: string) => void
  onDone: () => void
}

/** 连接停滞看门狗超时：后端每 15s 推一行 ': heartbeat' 注释（backend/routes/agent.py
 *  HEARTBEAT_INTERVAL=15），连续 6 个心跳周期（90s）收不到任何字节即判为黑洞连接
 *  （休眠唤醒 / NAT 静默丢流 / 无 RST）—— read 永不返回，run 会永远停在 running、
 *  审批卡挂着、计时无限涨。到点主动 cancel 并报错，把决定权交还给用户（可重试）。 */
const STALL_TIMEOUT_MS = 90_000
/** 看门狗巡检步长：停滞判定粒度 = 90s + 至多一个巡检周期，约 95s 内必报 */
const STALL_CHECK_INTERVAL_MS = 5_000
/**
 * 连接/首字节超时：上面的看门狗在 `await fetch()` 之后才装配，覆盖不到「连不上、
 * headers 迟迟不回」这一段 —— 那时 read 都还没开始，90s 判停根本没机会跑。
 * 只管 fetch 返回 headers 之前，返回后立刻 clearTimeout：绝不能拿它限制整条 SSE
 * 流时长，长回答仍由后端 15s 心跳 + 90s 看门狗按原口径照看。28s 给后端留足首字节
 * 时间，又不让用户无限等；与心跳周期、桥 hello-ack 是彼此独立的口径。
 */
/**
 * goal/plan 进度订阅总线（M2）：`goal_plan_progress` 事件的旁路分发。
 *
 * agent.ts（单次 run 执行态，1121 行超限文件）零改动 —— 该 store 只关心
 * run 级事件；goal/plan 是会话级结构化状态，由 stores/goal-plan.ts 经本
 * 总线订阅。所有 streamAgentRun 流上出现的 goal_plan_progress 事件都会
 * 通知订阅者（handler 异常隔离，不影响主 onEvent 派发）。
 */
type GoalPlanProgressHandler = (event: AgentSSEEvent) => void
const goalPlanProgressHandlers = new Set<GoalPlanProgressHandler>()

export function subscribeGoalPlanProgress(handler: GoalPlanProgressHandler): () => void {
  goalPlanProgressHandlers.add(handler)
  return () => { goalPlanProgressHandlers.delete(handler) }
}

function notifyGoalPlanProgress(event: AgentSSEEvent): void {
  for (const handler of goalPlanProgressHandlers) {
    try {
      handler(event)
    } catch (e) {
      logError('subscribeGoalPlanProgress', 'goal_plan_progress 订阅者异常:', e)
    }
  }
}

export function streamAgentRun(options: StreamAgentOptions): () => void {
  // 连接阶段超时只约束 fetch 返回 headers 之前；响应开始后由调用方拿到的 abort() 控制整条流。
  const connectTimeout = createConnectTimeout()
  const abortController = connectTimeout.controller
  const clearConnectTimer = connectTimeout.clear

  const run = async () => {
    try {
      // 惰性获取 token 后拼入 SSE 请求头；abort 仍可在 fetch 前生效（AbortController 已同步创建）
      await ensureApiToken()
      const url = `${getBaseUrl()}/agent/run`
      const headers: Record<string, string> = { 'Content-Type': 'application/json' }
      const res = await fetch(url, {
        method: 'POST',
        headers: withApiToken(headers),
        body: JSON.stringify({
          task: options.task,
          conversation_id: options.conversationId,
          model_id: options.modelId,
          // 未选专家时省略字段：后端 expert_id=None 走原装配链，逐字节等价
          ...(options.expertId ? { expert_id: options.expertId } : {}),
          system_prompt: options.systemPrompt,
          ssh_session_id: options.sshSessionId,
          ...(options.inheritSshSession === undefined
            ? {}
            : { inherit_ssh_session: options.inheritSshSession }),
          environment: options.environment || 'test',
          // 未表态时省略该字段（后端 None = 允许演化配置接管）；
          // 原实现 ?? false 会把「没设置」压成「显式关闭」，用户无法再关也无法让演化生效
          ...(options.enableThinking === undefined
            ? {}
            : { enable_thinking: options.enableThinking }),
          enable_tools: options.enableTools ?? true,
          max_iterations: options.maxIterations ?? 100,
          enable_dynamic_budget: options.enableDynamicBudget ?? true,
          enable_intention_guide: options.enableIntentionGuide ?? true,
          in_run_reflection_enabled: options.inRunReflectionEnabled ?? true,
          trace_reflection_enabled: options.traceReflectionEnabled ?? true,
          // 显式 0 也要发出去：`options.maxCostUsd ? …` 会把「关闭熔断」这个合法
          // 取值连同 0 一起抹掉，于是后端永远收不到禁用指令（仍按 $2 熔断）。
          ...(options.maxCostUsd !== undefined ? { max_cost_usd: options.maxCostUsd } : {}),
          ...(options.maxTotalTokens !== undefined ? { max_total_tokens: options.maxTotalTokens } : {}),
          skill_ids: options.skillIds || [],
          // 逐 run 插件收紧：字段只在显式选择时发送；空数组原样发出
          // （`? … : {}` 会把空数组当 falsy 抹掉，这里必须显式判 null/undefined）
          ...(options.selectedPluginIds != null
            ? { selected_plugin_ids: options.selectedPluginIds }
            : {}),
          auto_skill_match: options.autoSkillMatch ?? true,
          context_window: options.contextWindow ?? 20,
          visible_terminal: options.visibleTerminal ?? false,
          permission_mode: options.permissionMode ?? PERMISSION_MODE_DEFAULT,
          // 结构化增强：仅在有意义时发（未增强不污染既有请求体）。raw 只在 enhanced 时带。
          ...(options.enhanced ? { enhanced: true } : {}),
          ...(options.enhanced && options.sourceRawText
            ? { source_raw_text: options.sourceRawText } : {}),
          ...(options.enhancedHasAddedWriteSteps
            ? { enhanced_has_added_write_steps: true } : {}),
          // 图片/视频附件：只在有时发字段（后端 None = 纯文本 run，零变化）
          ...(options.images?.length ? { images: options.images } : {}),
          ...(options.videos?.length ? { videos: options.videos } : {}),
          ...(options.planIntent ? { plan_intent: true } : {}),
          ...(options.planDraftSteps?.length ? { plan_draft_steps: options.planDraftSteps } : {}),
          ...(options.executePlanId ? { execute_plan_id: options.executePlanId } : {}),
        }),
        signal: abortController.signal,
      })

      // 连接阶段已结束（headers 到手）：立刻撤掉连接超时。
      // 原实现只在最外层 finally 清，>28s 的长流（含 resume 恢复流）会被
      // 自己的连接超时 abort —— 用户看到的是"连接超时"但 run 还在后端跑。
      clearConnectTimer()

      if (!res.ok) {
        // 审查修复：onError 回调包 try/catch — 原实现回调自身抛异常时
        // 变成 unhandled rejection
        const err = await res.json().catch(() => ({ detail: res.statusText }))
        try {
          options.onError(backendErrorDetail(err) || res.statusText)
        } catch (cbErr) {
          logError('streamAgentRun', 'onError 回调异常:', cbErr)
        }
        return
      }

      if (!res.body) {
        options.onError('Response body is empty')
        return
      }

      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''

      /** 处理一条 'data: ' 行。返回 true = 命中 [DONE]，调用方应立即收尾返回。
       *  读循环与流末尾的 leftover 路径共用同一份解析（两处各抄一份迟早漂移）。 */
      const handleDataLine = (line: string): boolean => {
        if (!line.startsWith('data: ')) return false
        const data = line.slice(6)
        if (data === '[DONE]') {
          // 与 onError/onEvent 同一口径：回调自己抛异常不许冒到外层 catch ——
          // 那样会在一个流已经正常收尾之后再去调 onError，把终态改写成"失败"。
          try {
            options.onDone()
          } catch (cbErr) {
            logError('streamAgentRun', 'onDone 回调异常:', cbErr)
          }
          // 审查修复：显式取消底层读取，避免 [DONE] 后流仍占用连接直到服务端关闭
          reader.cancel().catch(() => { /* already closed */ })
          return true
        }
        try {
          const parsed = JSON.parse(data) as AgentSSEEvent
          // goal/plan 进度旁路（会话级状态，stores/goal-plan 订阅）；异常隔离
          if (parsed.type === 'goal_plan_progress') notifyGoalPlanProgress(parsed)
          // H3 修复：onEvent 异常单独捕获，避免被当作 heartbeat 解析错误吞掉
          try {
            options.onEvent(parsed)
          } catch (e) {
            // 事件对象可能很大（content 片段）：日志按 backend-python-cache 的截断
            // 口径只留前 200 字符，别把整条流倒进控制台
            logError('streamAgentRun', 'onEvent 处理异常:', e, 'event:', JSON.stringify(parsed).slice(0, 200))
          }
        } catch {
          // JSON.parse 失败：心跳或非 JSON 数据，忽略
        }
        return false
      }

      // 连接停滞看门狗：黑洞连接（休眠唤醒 / NAT 静默丢流 / 无 RST）上挂起的 read
      // 永不返回，纯靠循环内判定无法自救 —— 只能由独立定时器巡检 lastActivityAt，
      // 停滞到点后 cancel 把挂起的 read 以 done 解开（WHATWG 流语义），循环才能退出。
      let lastActivityAt = Date.now()
      let stalled = false
      const watchdog = setInterval(() => {
        if (Date.now() - lastActivityAt < STALL_TIMEOUT_MS) return
        clearInterval(watchdog)
        stalled = true
        reader.cancel().catch(() => { /* already closed */ })
      }, STALL_CHECK_INTERVAL_MS)

      try {
        while (true) {
          const { done, value } = await reader.read()
          // 看门狗 cancel 会把挂起的 read 以 done 解开：必须先于 done 判定识别停滞，
          // 否则会落进下方「响应中断」分支，专属报错文案被吞
          if (stalled) {
            try {
              options.onError('连接停滞，请检查网络后重试')
            } catch (cbErr) {
              logError('streamAgentRun', 'onError callback threw:', cbErr)
            }
            return
          }
          if (done) break

          // 任何字节到达都算活动 —— ': heartbeat' 注释行同样走这里刷新，
          // 它是后端唯一保证的存活信号（backend/routes/agent.py 的 event_stream）
          lastActivityAt = Date.now()
          buffer += decoder.decode(value, { stream: true })
          const lines = buffer.split('\n')
          buffer = lines.pop() || ''

          for (const line of lines) {
            if (handleDataLine(line)) return
          }
        }

        // Q-F1 修复：done 退出后残留 buffer 里的末尾事件不再整体丢弃 ——
        // 按行再解析一次：完整到达的末尾事件（含 data: [DONE]）照常派发，
        // [DONE] 命中即正常收尾返回；真正不完整的半行（JSON 解不开）不派发。
        // 未见 [DONE] 的收尾（哪怕残留事件全部完整）仍走下方 B22 的「响应中断」：
        // 后端正常结束必发 [DONE]，缺它就是半截流 —— 但残留事件已先派发，
        // run 的终态先落定，迟到的 onError 由 store 的终态守卫吸收（Q-F2）。
        for (const line of buffer.split('\n')) {
          if (handleDataLine(line)) return
        }
        buffer = ''

        // B22 修复：正常结束但没有 [DONE] = 半截 Agent 流，不能走 onDone —
        // 原实现会把未完成状态当完成，导致结果固化/状态错乱
        try {
          options.onError('响应中断')
        } catch (cbErr) {
          logError('streamAgentRun', 'onError callback threw:', cbErr)
        }
      } finally {
        // M5 修复：显式释放 reader，避免 abort 后底层流仍被占用导致资源泄漏
        try { reader.releaseLock() } catch { /* already released */ }
        // 看门狗只在读取循环存活期间有意义（[DONE] return / done / 停滞 return 都经过这里）
        clearInterval(watchdog)
      }
    } catch (e: unknown) {
      if (e instanceof Error && e.name !== 'AbortError') {
        // H13 修复：用 toFriendlyMessage 转换网络错误，避免直接显示 "Failed to fetch"
        // H15 包裹 onError 回调，防止回调自身抛异常导致 unhandled promise rejection
        // connect 超时是已知的失败姿态，单独给可操作的文案，不混进通用网络错误。
        const message = e.name === 'TimeoutError'
          ? '连接超时，请检查网络后重试'
          : toFriendlyMessage(e, 'AI 运行失败，请稍后重试')
        try {
          options.onError(message)
        } catch (cbErr) {
          logError('streamAgentRun', 'onError callback threw:', cbErr)
        }
      }
    } finally {
      // fetch 成功 / 失败 / 提前 return 都必须清掉连接定时器，否则它会留在事件循环里。
      clearConnectTimer()
    }
  }

  run()
  return () => abortController.abort()
}

/**
 * 可见终端执行模式：回传命令执行结果，恢复后端挂起的 Agent 循环。
 * 成功回传走 /agent/tool-result（后端 resume）；用户拒绝走同一接口但必须带
 * rejected=true（后端 reject）—— 只有该标志能让后端把结果写成
 * "[用户拒绝执行] <cmd>" 而非 "[已写入可见终端] <cmd>"，否则模型会以为命令已执行。
 */
export async function postToolResult(
  toolId: string,
  output: string,
  success: boolean,
  exitCode: number | null,
  rejected = false,
  runId?: string,
  confirmed = false,
): Promise<void> {
  await ensureApiToken()
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const url = `${getBaseUrl()}/agent/tool-result`
  // 非流式回传也不能让 fetch 永久 pending（后端挂起时交付确认会一直转）。
  // 自建 controller + 显式 clearTimeout：拿到响应就撤掉超时，且单测的 fake timers
  // 能驱动这条失败路径（AbortSignal.timeout 的内部定时器不受 fake timers 控制）。
  const connectTimeout = createConnectTimeout()
  const connectController = connectTimeout.controller
  let res: Response
  try {
    res = await fetch(url, {
      method: 'POST',
      headers: withApiToken(headers),
      signal: connectController.signal,
      // S1-03：run_id 让服务端能认出「认领对了但越权」的回传；confirmed 是对
      // requires_confirm 交付的显式主张（后端拒绝未经确认的闭合）
      body: JSON.stringify({
        tool_id: toolId,
        output,
        success,
        exit_code: exitCode,
        rejected,
        run_id: runId ?? null,
        confirmed,
      }),
    })
  } finally {
    connectTimeout.clear()
  }
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }))
    throw new Error(backendErrorDetail(err) || res.statusText)
  }
}

