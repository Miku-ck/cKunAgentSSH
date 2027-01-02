/**
 * 运行轨迹工作台纯逻辑层（与 Vue 解耦，供单测直接覆盖）。
 *
 * 布局与交互口径：
 * 左栏 Trace 卡片列表 + 中间头部 6 指标卡 + 中栏「消息流 ｜ 树与瀑布」双视图 +
 * 右侧按 Span 类型分化的检查器（工具 5 页签 / LLM 3 页签 / 其他 2 页签）；
 * 人工标注、Fork、Diff 面板不在工作台渲染。
 */
import type {
  TraceRun, TraceSpan, TraceStreamItem, TraceToolSchema,
} from '@/api/trace'

export interface TwTypeMeta {
  label: string
  short: string
  /** CSS 变量引用（调色板在组件根类以局部令牌声明），不写死颜色到模板 */
  colorVar: string
}

export const TW_TYPE_ORDER = [
  'llm', 'tool', 'thought', 'retrieval', 'subagent', 'human', 'guardrail', 'plan',
] as const

export const TW_TYPE_META: Record<string, TwTypeMeta> = {
  llm: { label: 'LLM', short: 'L', colorVar: 'var(--tw-c-llm)' },
  tool: { label: '工具', short: 'T', colorVar: 'var(--tw-c-tool)' },
  thought: { label: '思考', short: 'Ψ', colorVar: 'var(--tw-c-thought)' },
  retrieval: { label: '检索', short: 'R', colorVar: 'var(--tw-c-retrieval)' },
  subagent: { label: '子智能体', short: 'S', colorVar: 'var(--tw-c-subagent)' },
  human: { label: '人工介入', short: 'H', colorVar: 'var(--tw-c-human)' },
  guardrail: { label: '护栏', short: 'G', colorVar: 'var(--tw-c-guardrail)' },
  plan: { label: '计划', short: 'P', colorVar: 'var(--tw-c-plan)' },
}

export function twTypeMeta(type: string): TwTypeMeta {
  return TW_TYPE_META[type] || {
    label: type || '其他', short: '·', colorVar: 'var(--tw-c-retrieval)',
  }
}

/** 原型圆点语义：success / failed / running / waiting */
export function twDotKind(status: string): string {
  if (status === 'success' || status === 'completed') return 'success'
  if (status === 'failed') return 'failed'
  if (status === 'running' || status === 'in_progress') return 'running'
  return 'waiting'
}

export function twBadgeKind(status: string): string {
  const k = twDotKind(status)
  return k === 'waiting' ? 'muted' : k
}

export function twStatusText(status: string): string {
  switch (status) {
    case 'success':
    case 'completed': return '成功'
    case 'failed': return '失败'
    case 'running': return '运行中'
    case 'waiting_confirmation': return '待审批'
    case 'max_reached': return '达到迭代上限'
    case 'human_help': return '请求人工介入'
    case 'cancelled': return '已取消'
    case 'interrupted': return '已中断'
    default: return status || '未知'
  }
}

export function twSpanStatusText(status: string): string {
  switch (status) {
    case 'success': return '成功'
    case 'failed': return '失败'
    case 'running': return '运行中'
    case 'interrupted': return '已中断'
    default: return status || '未知'
  }
}

export function twFmtDur(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms < 0) return '-'
  if (ms < 1000) return `${Math.round(ms)}ms`
  if (ms < 10_000) return `${(ms / 1000).toFixed(2)}s`
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)}s`
  const sec = Math.floor(ms / 1000)
  return `${Math.floor(sec / 60)}m${sec % 60}s`
}

export function twFmtTokens(n: number): string {
  return Number(n || 0).toLocaleString('en-US')
}

export function twFmtCompactTokens(n: number): string {
  const v = Number(n || 0)
  if (v >= 1000) return `${(v / 1000).toFixed(1)}k`
  return String(v)
}

/** 计数文案：1 span / 3 spans（英文复数），避免界面出现「1 spans」。 */
export function twPlural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? '' : 's'}`
}

export function twFmtCost(costUsd: number | null | undefined): string {
  const usd = Number(costUsd || 0)
  if (usd <= 0) return '¥0.000'
  return `¥${(usd * 7.2).toFixed(3)}`
}

export function twTraceTitle(t: TraceRun): string {
  return (t.goal || t.final_output || t.trace_id || '').trim()
}

export function twTraceSubtitle(t: TraceRun): string {
  if (t.final_output && t.final_output.trim() && t.final_output.trim() !== twTraceTitle(t)) {
    return t.final_output.trim()
  }
  return t.model ? `模型 ${t.model}` : (t.trace_id || '')
}

export function twTraceTokens(t: TraceRun): number {
  return Number(t.tokens_in || 0) + Number(t.tokens_out || 0)
}

export function twTraceWallMs(trace: TraceRun, spans: TraceSpan[]): number {
  if (spans.length) {
    const minStart = Math.min(...spans.map(s => Number(s.start_ms || 0)))
    const maxEnd = Math.max(...spans.map(s => Number(s.end_ms ?? (s.start_ms + s.duration_ms))))
    if (maxEnd > minStart) return maxEnd - minStart
  }
  return Number(trace.duration_ms || 0)
}

export interface TwMetricCard {
  label: string
  value: string
  sub?: string
  tone?: 'ok' | 'err'
}

/** 最慢 Span：诊断时最先想知道「时间花在哪一步」。 */
export function twSlowestSpan(spans: TraceSpan[]): { name: string; duration_ms: number } | null {
  let best: TraceSpan | null = null
  for (const s of spans) {
    if (!best || Number(s.duration_ms || 0) > Number(best.duration_ms || 0)) best = s
  }
  return best ? { name: best.name, duration_ms: Number(best.duration_ms || 0) } : null
}

export function twBuildMetrics(trace: TraceRun, spans: TraceSpan[]): TwMetricCard[] {
  const wall = twTraceWallMs(trace, spans)
  const inTok = spans.reduce((m, s) => m + Number(s.tokens_in || 0), 0)
  const outTok = spans.reduce((m, s) => m + Number(s.tokens_out || 0), 0)
  const tokTotal = (inTok + outTok) || twTraceTokens(trace)
  const costSum = spans.reduce((m, s) => m + Number(s.cost_usd || 0), 0) || Number(trace.cost_usd || 0)
  /* 「未记录」与「真的是 0」要分开：全零通常意味着后端没埋点，
     显示成 0 / ¥0.000 会被误读成加载失败或免费。 */
  const hasTokens = tokTotal > 0
  const hasCost = costSum > 0
  const llmCount = spans.filter(s => s.span_type === 'llm').length || Number(trace.llm_count || 0)
  const toolSpans = spans.filter(s => s.span_type === 'tool')
  const toolTotal = toolSpans.length || Number(trace.tool_count || 0)
  const toolErr = toolSpans.filter(s => s.status === 'failed').length || Number(trace.tool_fail_count || 0)
  const slowest = twSlowestSpan(spans)
  return [
    { label: '端到端耗时', value: twFmtDur(wall) },
    { label: 'Token 总量 (In+Out)', value: hasTokens ? twFmtTokens(tokTotal) : '—', sub: hasTokens ? 'tokens' : '未记录' },
    { label: '估算成本', value: hasCost ? twFmtCost(costSum) : '—', sub: hasCost ? undefined : '未记录' },
    { label: 'Span / LLM 调用', value: String(spans.length || trace.span_count || 0), sub: `/ ${llmCount} LLM` },
    {
      label: '工具调用健康度',
      value: toolTotal ? `${Math.max(0, toolTotal - toolErr)}/${toolTotal}` : '0',
      sub: toolTotal ? '成功' : '未调用工具',
      tone: toolErr ? 'err' : (toolTotal ? 'ok' : undefined),
    },
    /* 原「最长链路终点」与端到端耗时恒等（max(end)-min(start)），是重复卡；
       换成真正有诊断价值的最慢一步。 */
    slowest
      ? { label: '最慢一步', value: twFmtDur(slowest.duration_ms), sub: slowest.name }
      : { label: '最慢一步', value: '—', sub: '无 Span' },
  ]
}

export interface TwSpanRow {
  span: TraceSpan
  depth: number
  hasChildren: boolean
  collapsed: boolean
  isContainer: boolean
  summary: string
}

/**
 * 按当前启用的类型集合与折叠集合计算可见 Span 行。
 * 类型过滤命中子节点时保留其父链（不缩进错位、不丢子节点）；过滤时忽略折叠以便命中项立即可见。
 */
export function twVisibleRows(
  spans: TraceSpan[], enabledTypes: ReadonlySet<string>, collapsed: ReadonlySet<string>,
): TwSpanRow[] {
  const byParent = new Map<string | null, TraceSpan[]>()
  const ids = new Set(spans.map(s => s.span_id))
  for (const s of spans) {
    const pid = s.parent_id && ids.has(s.parent_id) ? s.parent_id : null
    const arr = byParent.get(pid) || []
    arr.push(s)
    byParent.set(pid, arr)
  }
  for (const arr of byParent.values()) {
    arr.sort((a, b) => (a.seq - b.seq) || (a.start_ms - b.start_ms))
  }
  const filtering = enabledTypes.size !== TW_TYPE_ORDER.length
  const byId = new Map(spans.map(s => [s.span_id, s] as const))
  const allowedIds = new Set<string>()
  if (filtering) {
    for (const s of spans) {
      if (!enabledTypes.has(s.span_type)) continue
      allowedIds.add(s.span_id)
      let pid: string | null | undefined = s.parent_id
      const guard = new Set<string>()
      while (pid && byId.has(pid) && !guard.has(pid) && !allowedIds.has(pid)) {
        guard.add(pid)
        allowedIds.add(pid)
        pid = byId.get(pid)?.parent_id || null
      }
    }
  }

  const out: TwSpanRow[] = []
  const seen = new Set<string>()
  const walk = (pid: string | null, depth: number) => {
    for (const s of byParent.get(pid) || []) {
      if (seen.has(s.span_id)) continue
      if (filtering && !allowedIds.has(s.span_id)) continue
      seen.add(s.span_id)
      const kids = byParent.get(s.span_id) || []
      const hasChildren = kids.length > 0
      const isCollapsed = !filtering && collapsed.has(s.span_id)
      const rawSummary = (s.input_preview || s.output_preview || '').replace(/\s+/g, ' ').trim()
      out.push({
        span: s,
        depth,
        hasChildren,
        collapsed: isCollapsed,
        isContainer: hasChildren,
        summary: rawSummary.length > 48 ? `${rawSummary.slice(0, 48)}…` : rawSummary,
      })
      if (!isCollapsed) walk(s.span_id, depth + 1)
    }
  }
  walk(null, 0)
  // 防御：仅兜底「父链成环」导致未遍历到的节点；因折叠/过滤有意隐藏的节点绝不追加回来
  for (const s of spans) {
    if (seen.has(s.span_id)) continue
    if (filtering && !allowedIds.has(s.span_id)) continue
    let cur: string | null | undefined = s.parent_id
    const local = new Set<string>([s.span_id])
    let reachedOutput = false
    let isCycle = false
    while (cur) {
      if (seen.has(cur)) { reachedOutput = true; break }
      if (local.has(cur) || !byId.has(cur)) { isCycle = true; break }
      local.add(cur)
      cur = byId.get(cur)?.parent_id || null
    }
    if (!reachedOutput && isCycle) {
      out.push({
        span: s, depth: 0, hasChildren: false, collapsed: false, isContainer: false,
        summary: (s.input_preview || '').slice(0, 48),
      })
    }
  }
  return out
}

export function twWaterfallBar(
  span: TraceSpan, startMs: number, totalMs: number,
): { leftPct: number; widthPct: number } {
  const spanLen = Math.max(1, totalMs)
  const leftPct = Math.min(99.4, Math.max(0, ((span.start_ms - startMs) / spanLen) * 100))
  const end = Number(span.end_ms ?? (span.start_ms + span.duration_ms))
  const dur = Math.max(0, end - span.start_ms) || Number(span.duration_ms || 0)
  const widthPct = Math.min(100 - leftPct, Math.max(0.8, (dur / spanLen) * 100))
  return { leftPct, widthPct }
}

export function twFormatValue(val: unknown, pretty: boolean): string {
  if (val === undefined || val === null || val === '') return ''
  if (typeof val === 'string') {
    if (!pretty) return val
    try {
      const parsed = JSON.parse(val)
      return JSON.stringify(parsed, null, 2)
    } catch {
      // 非 JSON 字符串按原文展示
      return val
    }
  }
  try {
    return pretty ? JSON.stringify(val, null, 2) : JSON.stringify(val)
  } catch {
    // 极端情况下不可序列化对象退回 String
    return String(val)
  }
}

// ── 按 Span 类型分化的检查器页签 ─────────────────────────────────────────

export interface TwTabItem {
  id: string
  label: string
}

/* 工具页签：概述只放执行状态与核对结论；参数与结果=完整可读排版；原始内容=Span 原对象 JSON；
   Schema 标明来源口径；来源放 tool_call_id 配对与跨 Span 核对。 */
export const TW_TOOL_TABS: TwTabItem[] = [
  { id: 'overview', label: '概述' },
  { id: 'detail', label: '参数与结果' },
  { id: 'raw', label: '原始内容' },
  { id: 'schema', label: 'Schema' },
  { id: 'source', label: '来源' },
]

export const TW_LLM_TABS: TwTabItem[] = [
  { id: 'io', label: '输入 / 输出' },
  { id: 'ctx', label: '上下文增量' },
  { id: 'perf', label: '性能与成本' },
]

export const TW_OTHER_TABS: TwTabItem[] = [
  { id: 'io', label: '输入 / 输出' },
  { id: 'state', label: '状态变更' },
]

export function twTabsFor(span: TraceSpan | null): TwTabItem[] {
  if (!span) return []
  if (span.span_type === 'tool') return TW_TOOL_TABS
  if (span.span_type === 'llm') return TW_LLM_TABS
  return TW_OTHER_TABS
}

/** 默认页签：压缩重建过的 LLM 默认落在「上下文增量」，其余取该类型首个页签 */
export function twDefaultTabFor(span: TraceSpan | null): string {
  const tabs = twTabsFor(span)
  if (!tabs.length) return 'overview'
  if (span?.span_type === 'llm' && span.meta && span.meta.compression_applied) return 'ctx'
  return tabs[0].id
}

/** Span 所属轮次（1 基 driver 轮次）：优先 meta.iteration（0 基循环索引）+1，缺失再退回消息流 iter */
export function twSpanRoundOf(span: TraceSpan, stream: TraceStreamItem[]): number {
  const raw = span.meta?.iteration
  if (raw !== undefined && raw !== null) {
    const n = Number(raw)
    if (Number.isFinite(n) && n >= 0) return n + 1
  }
  const hit = stream.find(it => it.span_id === span.span_id && Number(it.iter) > 0)
  return hit ? Number(hit.iter) : 1
}

interface TwSpanLocation { iter: number; step: number; llm: TraceSpan | null }

/** 沿父链定位所属 LLM Span，并算出它在所属轮内的 LLM 步号（1 基） */
function twSpanLocation(
  span: TraceSpan, stream: TraceStreamItem[], allSpans: TraceSpan[],
): TwSpanLocation {
  const byId = new Map(allSpans.map(s => [s.span_id, s]))
  let owner: TraceSpan | null = span
  const guard = new Set<string>()
  while (owner && owner.span_type !== 'llm' && !guard.has(owner.span_id)) {
    guard.add(owner.span_id)
    owner = owner.parent_id ? (byId.get(owner.parent_id) ?? null) : null
  }
  if (!owner || owner.span_type !== 'llm') {
    return { iter: twSpanRoundOf(span, stream), step: 1, llm: null }
  }
  const iter = twSpanRoundOf(owner, stream)
  const roundLlms = allSpans
    .filter(s => s.span_type === 'llm' && twSpanRoundOf(s, stream) === iter)
    .sort((a, b) => (a.seq - b.seq) || (a.start_ms - b.start_ms))
  const idx = roundLlms.findIndex(s => s.span_id === owner!.span_id)
  return { iter, step: idx >= 0 ? idx + 1 : 1, llm: owner }
}

/** 计算检查器标题「第 N 轮 · 第 M 步」：轮取 driver 轮次，步 = 所属轮内 LLM Span 序号，缺失回退 1 */
export function twSpanRoundStep(
  span: TraceSpan | null, stream: TraceStreamItem[], allSpans: TraceSpan[] = [],
): { iter: number; step: number } {
  if (!span) return { iter: 1, step: 1 }
  const { iter, step } = twSpanLocation(span, stream, allSpans)
  return { iter, step }
}

/** 工具 Span 在所属 LLM 步内的序号（1 基）；非工具或找不到归属返回 null */
export function twSpanToolOrdinal(
  span: TraceSpan | null, stream: TraceStreamItem[], allSpans: TraceSpan[] = [],
): { index: number; total: number } | null {
  if (!span || span.span_type !== 'tool') return null
  const { llm } = twSpanLocation(span, stream, allSpans)
  if (!llm) return null
  const tools = allSpans
    .filter(s => s.span_type === 'tool' && s.parent_id === llm.span_id)
    .sort((a, b) => (a.seq - b.seq) || (a.start_ms - b.start_ms))
  const idx = tools.findIndex(s => s.span_id === span.span_id)
  return idx >= 0 ? { index: idx + 1, total: tools.length } : null
}

/** 工具 Schema 查询：优先 bundle 汇总表，退回 LLM Span 内联 input.tools 查找 */
export function twLookupToolSchema(
  toolName: string, schemas: Record<string, TraceToolSchema>, allSpans: TraceSpan[],
): TraceToolSchema | null {
  if (!toolName) return null
  if (schemas && schemas[toolName]) return schemas[toolName]
  const llms = allSpans
    .filter(s => s.span_type === 'llm')
    .sort((a, b) => (b.seq - a.seq) || (b.start_ms - a.start_ms))
  for (const s of llms) {
    const inp = s.input as { tools?: unknown } | null | undefined
    if (!inp || !Array.isArray(inp.tools)) continue
    for (const raw of inp.tools as unknown[]) {
      if (!raw || typeof raw !== 'object') continue
      const rec = raw as Record<string, unknown>
      const fn = (rec.function && typeof rec.function === 'object'
        ? rec.function : rec) as Record<string, unknown>
      if (fn.name === toolName) {
        return {
          description: typeof fn.description === 'string' ? fn.description : '',
          parameters: (fn.parameters && typeof fn.parameters === 'object'
            ? fn.parameters : {}) as TraceToolSchema['parameters'],
        }
      }
    }
  }
  return null
}

export interface TwParamEntry {
  key: string
  value: unknown
}

export function twParamEntries(obj: unknown): TwParamEntry[] {
  if (obj === null || obj === undefined) return []
  if (typeof obj === 'object' && !Array.isArray(obj)) {
    return Object.entries(obj as Record<string, unknown>).map(([key, value]) => ({ key, value }))
  }
  return [{ key: 'value', value: obj }]
}

export function twPlainText(v: unknown): string {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'string') return v
  if (typeof v === 'object') {
    try {
      return JSON.stringify(v)
    } catch {
      // 仅作兜底展示
      return String(v)
    }
  }
  return String(v)
}

/** 消息流工具行结果预览（最多 220 字符） */
export function twStreamToolPreview(span: TraceSpan | null | undefined): string {
  if (!span) return ''
  const raw = (span.output !== undefined && span.output !== null)
    ? twPlainText(span.output) : (span.output_preview || '')
  return raw.length > 220 ? `${raw.slice(0, 220)} …` : raw
}

export interface TwMessageBubble {
  role: string
  contentText: string
}

/** 从 LLM Span input 提取消息列表（兼容 {messages:[...]} 与直接数组两种形态） */
export function twExtractInputMessages(input: unknown): TwMessageBubble[] {
  const arr: unknown[] | null = Array.isArray(input)
    ? input
    : (input && typeof input === 'object' && Array.isArray((input as { messages?: unknown }).messages)
      ? (input as { messages: unknown[] }).messages : null)
  if (!arr) return []
  const out: TwMessageBubble[] = []
  for (const m of arr) {
    if (!m || typeof m !== 'object') continue
    const rec = m as Record<string, unknown>
    const role = typeof rec.role === 'string' ? rec.role : 'user'
    let text = typeof rec.content === 'string' ? rec.content : twFormatValue(rec.content, true)
    if (Array.isArray(rec.tool_calls) && rec.tool_calls.length) {
      const tcJson = twFormatValue(rec.tool_calls, true)
      text = text ? `${text}\n\n[tool_calls]\n${tcJson}` : `[tool_calls]\n${tcJson}`
    }
    out.push({ role, contentText: text })
  }
  return out
}
