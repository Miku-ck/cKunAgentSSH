/**
 * 智能体轨迹 API（Trace / Span / Event 三层模型，前缀 /traces）。
 *
 * 旧接口 `/agent/runs` 与 `/agent/runs/{id}/trace` 保持原样（见 ./agent.ts 的
 * agentAdminApi.getRunTrace）。本模块服务工作台的消息流 + 树/瀑布 + 按类型检查器：
 * - bundle 接口懒加载大对象（外置 blob 字段为 null 并带 *_blob_hash），消息流投影随包返回；
 * - 选中 Span 需要完整 IO 时经 getSpan 单条拉取。
 */
import { request } from './base'

export type TraceStatus =
  | 'running' | 'success' | 'failed' | 'max_reached' | 'human_help'
  | 'cancelled' | 'waiting_confirmation' | 'interrupted'

export type SpanStatus = 'running' | 'success' | 'failed' | 'interrupted'

export type SpanType =
  | 'llm' | 'tool' | 'thought' | 'retrieval' | 'subagent' | 'human' | 'guardrail' | 'plan'

export interface StateDiffEntry {
  op: 'add' | 'replace' | 'remove' | string
  path: string
  before?: unknown
  after?: unknown
}

export interface TraceRun {
  trace_id: string
  conversation_id: string
  /** 所属会话标题（与 AI 历史对话列表同名；未关联会话或会话已删时为空） */
  conversation_title?: string
  goal: string
  status: TraceStatus | string
  model: string
  agent_version: string
  permission_mode: string
  environment: string
  tags: string[]
  tokens_in: number
  tokens_out: number
  tokens_reasoning: number
  cost_usd: number
  duration_ms: number
  span_count: number
  tool_count: number
  tool_fail_count: number
  llm_count: number
  dropped_events: number
  score: number | null
  feedback: string
  final_output: string
  error: string
  forked_from: string
  fork_span_id: string
  start_ms: number
  end_ms: number | null
  created_at: string
  updated_at: string
  source?: string
}

export type TraceStreamKind = 'user' | 'context' | 'context_dup' | 'assistant' | 'tool' | 'trim'

export interface TracePromptSection {
  key: string
  label: string
  text: string
  dynamic?: boolean
}

/** 上下文来源描述（后端投影推导元数据，非 input.messages 协议原字段） */
export interface TraceCtxMeta {
  /** 语义类别：time-context / runtime-context / memory / skill / task-context / ... */
  kind: string
  /** snapshot=首轮输入快照段；delta=第 2 轮起新增注入 */
  form: 'snapshot' | 'delta' | string
  label: string
  role: string
  sections: Array<{ key: string; label: string }>
  /** 已核实来源模块；未定位到具体注入模板时为 null（绝不编造） */
  origin: string | null
  matched_by: 'manifest' | 'prefix' | 'unmatched' | string
  round: number
}

export type AssistantInputCheckStatus = 'exact' | 'tool_calls_trimmed' | 'content_only' | 'not_found' | string

export interface TraceAssistantMeta {
  tool_call_count: number
  tool_names: string[]
  finish: string | null
  input_check: {
    status: AssistantInputCheckStatus
    llm_span_id: string | null
    msg_index: number | null
    sent_tool_call_count: number | null
  }
}

export type ToolResultStatus =
  | 'verified_in_input' | 'modified_in_input' | 'no_later_llm' | 'not_found_in_later_llm' | string

export interface TraceToolMeta {
  tool_call_id: string
  request_span_id: string | null
  request_tc_index: number | null
  request_name: string | null
  args_match: boolean | null
  orphan_result: boolean
  skipped: boolean
  skip_reason: string
  result_status: ToolResultStatus
  result_msg: {
    llm_span_id: string
    msg_index: number
    content_chars: number
    output_chars: number
  } | null
}

export interface TraceStreamItem {
  id: string
  kind: TraceStreamKind
  span_id: string
  iter: number
  step: number
  text?: string
  why?: string
  highlight?: boolean
  ctx_id?: number | null
  /** 首轮 system 完整快照切段（仅「初始化系统提示词」行下发，供系统提示词页签消费） */
  sys_sections?: TracePromptSection[]
  /** user 行：该消息在所属 LLM Span 原始 input.messages 数组中的真实下标 */
  msg_index?: number
  /** 上下文行：投影层按文本前缀推导的来源 key 与说明（非模型消息原字段） */
  origin?: string
  origin_label?: string
  /** 来源页展示的结构化上下文描述 JSON（kind/form/sections 等，投影推导非协议字段） */
  ctx_meta?: TraceCtxMeta
  /** 助手行：本次 LLM 工具调用事实与后续 input.messages 核对结果（后端投影计算） */
  asst_meta?: TraceAssistantMeta
  /** 工具行：调用请求来源与模型实际收到的 role=tool 结果核对（后端投影计算） */
  tool_meta?: TraceToolMeta
  count?: number
  prev_iter?: number
  texts?: string[]
  whys?: string[]
  trim_type?: 'context_compress' | 'stale_tool_clean' | string
  title?: string
  detail?: string
  loop?: boolean
}

export interface TraceCtxDeltaItem {
  kind: string
  text: string
  warn?: boolean
  /** 投影卡片对应的真实消息角色（system/user），压缩/裁剪事件卡不带此字段 */
  role?: string
}

export interface TraceCtxDelta {
  items: TraceCtxDeltaItem[]
  total_msgs: number
}

export interface TraceToolProp {
  type?: string
  description?: string
}

export interface TraceToolParameters {
  type?: string
  properties?: Record<string, TraceToolProp>
  required?: string[]
  [key: string]: unknown
}

export interface TraceToolSchema {
  name?: string
  description?: string
  parameters?: TraceToolParameters
}

export interface TraceSpan {
  span_id: string
  trace_id: string
  parent_id: string | null
  seq: number
  span_type: SpanType | string
  name: string
  status: SpanStatus | string
  start_ms: number
  end_ms: number | null
  duration_ms: number
  model: string
  tokens_in: number
  tokens_out: number
  tokens_reasoning: number
  cost_usd: number
  input?: unknown
  output?: unknown
  input_preview: string
  output_preview: string
  error: string
  state_diff: StateDiffEntry[]
  meta: Record<string, unknown>
  thumb: 'up' | 'down' | null
  annotation: string
  input_blob_hash?: string
  output_blob_hash?: string
  depth?: number
  has_children?: boolean
  ctx_delta?: TraceCtxDelta | null
}

export interface TraceEventRecord {
  id: number
  trace_id: string
  span_id: string
  ts_ms: number
  event_type: string
  text: string
  payload: Record<string, unknown>
}

export interface LoopAlert {
  span_ids: string[]
  tool: string
  count: number
  similarity: number
  text: string
}

export interface TraceBundle {
  source: 'store' | 'legacy' | string
  trace: TraceRun
  spans: TraceSpan[]
  loop_alert: LoopAlert | null
  events: TraceEventRecord[]
  state_history: Array<{ from?: string; to?: string }>
  stream?: TraceStreamItem[]
  tool_schemas?: Record<string, TraceToolSchema>
}

export interface TraceListResult {
  items: TraceRun[]
  total: number
}

export interface TraceReflectionFinding {
  code: string
  severity?: string
  message?: string
  evidence_span_ids?: string[]
}

export interface TraceReflectionL1 {
  score: number | null
  efficiency: number | null
  robustness: number | null
  safety: number | null
  completion: number | null
  cost: number | null
  insights: string[]
  suggestions: string[]
  summary: string
  findings: TraceReflectionFinding[]
}

export interface TraceReflectionWrongItem {
  root_cause: string
  evidence_span_ids?: string[]
}

export interface TraceReflectionL2 {
  summary: string
  what_went_well: string[]
  what_went_wrong: TraceReflectionWrongItem[]
  lessons: string[]
  suggestions: string[]
  confidence: number
  model?: string
  evidence_span_ids?: string[]
  dropped_evidence_ids?: string[]
}

export interface TraceReflection {
  reflection_id: string
  trace_id: string
  run_id?: string
  created_at?: string
  reflected_at: string
  engine_version: string
  status: string
  score: number | null
  l1: TraceReflectionL1
  l2: TraceReflectionL2 | null
  l2_skipped_reason?: string
  model?: string
  feedback?: string
  memory_written?: boolean
  evidence_span_ids?: string[]
}

export const traceApi = {
  list: (params?: { status?: string; q?: string; limit?: number; offset?: number }) => {
    const qs = new URLSearchParams()
    if (params?.status) qs.set('status', params.status)
    if (params?.q) qs.set('q', params.q)
    if (params?.limit) qs.set('limit', String(params.limit))
    if (params?.offset) qs.set('offset', String(params.offset))
    const suffix = qs.toString() ? `?${qs}` : ''
    return request<TraceListResult>(`/traces${suffix}`)
  },
  getBundle: (traceId: string) =>
    request<TraceBundle>(`/traces/${encodeURIComponent(traceId)}`),
  getSpan: (traceId: string, spanId: string) =>
    request<TraceSpan>(
      `/traces/${encodeURIComponent(traceId)}/spans/${encodeURIComponent(spanId)}`,
    ),
  getReflection: (traceId: string) =>
    request<TraceReflection>(`/traces/${encodeURIComponent(traceId)}/reflection`),
  reflect: (traceId: string, feedback = '') =>
    request<TraceReflection>(`/traces/${encodeURIComponent(traceId)}/reflect`, {
      method: 'POST',
      body: JSON.stringify({ feedback }),
    }),
}
