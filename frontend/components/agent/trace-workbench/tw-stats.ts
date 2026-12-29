/**
 * 「统计」页签纯逻辑层（与 Vue 解耦，供单测直接覆盖）。
 *
 * 口径（如实原则）：
 * - 每一步 = 一个 LLM Span；「上下文 / 输出」取该 Span 实测 tokens_in / tokens_out；
 * - 「缓存命中 / 首 token」只认 span.meta 里实测字段（cache_tokens / ttft_ms），
 *   缺失显示「—」，不估算、不脑补；
 * - 「模型用时」= LLM Span duration；「工具用时」= 挂在该步名下的工具 Span 时长之和；
 * - 「总用时」= 该步起点到其全部子节点终点的墙钟跨度（含工具执行）；
 * - 「输出速度」= 输出 token /（模型用时 − TTFT），无 TTFT 时为 null。
 * - 轮次行「上下文」= 该轮最后一次 LLM 请求的 tokens_in（窗口口径）。不跨步求和：
 *   每步 tokens_in 都已含完整历史窗口，求和会把同一份上下文重复计入而虚高。
 * - 合计行「上下文」= 最后一次请求的窗口大小；「总用时」= 各轮墙钟跨度之和（与轮次行同口径，
 *   不再 Σ 每步时长——那会把步间等待/重叠重复计入，对不上顶部指标卡的真实墙钟）。
 */
import type { TraceEventRecord, TraceSpan, TraceStreamItem } from '@/api/trace'

export interface TwStatsToolCell {
  name: string
  summary: string
  status: string
}

export interface TwStatsRoundRow {
  kind: 'round'
  id: string
  iter: number
  label: string
  timeText: string
  trigger: string
  ctxTok: number
  outTok: number
  cacheTok: number | null
  cost: number
  toolMs: number
  wallMs: number
  /** 该轮首个 LLM Span：空轮时选中行回落到 undefined */
  firstSpanId: string | null
}

export interface TwStatsStepRow {
  kind: 'step'
  id: string
  iter: number
  span: TraceSpan
  label: string
  timeText: string
  tools: TwStatsToolCell[]
  ctxTok: number
  /** 上下文增量：与上一次 LLM 调用的 tokens_in 差值；首轮为 null（无从比较） */
  ctxDelta: number | null
  outTok: number
  cacheTok: number | null
  ttftMs: number | null
  modelMs: number
  toolMs: number
  totalMs: number
  speed: number | null
  cost: number
}

export interface TwStatsEventRow {
  kind: 'event'
  id: string
  iter: number
  text: string
  warn: boolean
}

export type TwStatsRow = TwStatsRoundRow | TwStatsStepRow | TwStatsEventRow

export interface TwStatsOptions {
  /** 是否渲染事件子行 */
  showEvents: boolean
}

const EMPTY_SUMMARY = ''

function spanEnd(s: TraceSpan): number {
  return Number(s.end_ms ?? (s.start_ms + s.duration_ms))
}

function readCacheTok(s: TraceSpan): number | null {
  const m = s.meta || {}
  const v = Number(m.cache_tokens ?? m.cacheTokens ?? 0)
  return v > 0 ? v : null
}

function readTtft(s: TraceSpan): number | null {
  const m = s.meta || {}
  const v = Number(m.ttft_ms ?? m.ttftMs ?? 0)
  return v > 0 ? v : null
}

/** 工具行摘要：优先 input_preview（参数侧），退回 output_preview */
export function twStatsToolSummary(t: TraceSpan): string {
  const raw = String(t.input_preview || t.output_preview || EMPTY_SUMMARY)
  const flat = raw.replace(/\s+/g, ' ').trim()
  return flat.length > 96 ? `${flat.slice(0, 96)}…` : flat
}

/** 轮次时间（MM-DD HH:MM）；步骤时间（MM-DD HH:MM:SS.mmm） */
export function twStatsRoundTime(ms: number): string {
  const d = new Date(ms)
  const p = (n: number, l = 2) => String(n).padStart(l, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

export function twStatsStepTime(ms: number): string {
  const d = new Date(ms)
  const p = (n: number, l = 2) => String(n).padStart(l, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${p(d.getMilliseconds(), 3)}`
}

interface RoundAcc {
  iter: number
  llms: TraceSpan[]
  tools: TraceSpan[]
  others: TraceSpan[]
  start: number
  end: number
}

/**
 * 构建统计行：每轮 = 轮次行 + 各 LLM 步行（步内嵌工具）+ 事件子行。
 * 事件归属：span_id 命中某步自身或其子工具 → 挂该步；否则落轮次尾部。
 */
export function buildStatsRows(
  spans: TraceSpan[], events: TraceEventRecord[], stream: TraceStreamItem[],
  options: TwStatsOptions = { showEvents: true },
): TwStatsRow[] {
  const ordered = [...spans].sort((a, b) => (a.seq - b.seq) || (a.start_ms - b.start_ms))
  const iterOf = (s: TraceSpan): number => {
    const hit = stream.find(it => it.span_id === s.span_id)
    if (hit && Number.isFinite(hit.iter) && hit.iter > 0) return hit.iter
    const raw = Number(s.meta?.iteration)
    return Number.isFinite(raw) && raw >= 0 ? raw + 1 : 1
  }

  const rounds = new Map<number, RoundAcc>()
  for (const s of ordered) {
    const it = iterOf(s)
    const acc = rounds.get(it) || {
      iter: it, llms: [], tools: [], others: [], start: s.start_ms, end: spanEnd(s),
    }
    if (s.span_type === 'llm') acc.llms.push(s)
    else if (s.span_type === 'tool') acc.tools.push(s)
    else acc.others.push(s)
    acc.start = Math.min(acc.start, s.start_ms)
    acc.end = Math.max(acc.end, spanEnd(s))
    rounds.set(it, acc)
  }

  // 触发文本：该轮第一条真实用户消息（stream.user）；缺失留空，不拿 goal 冒充
  const triggerByIter = new Map<number, string>()
  for (const it of stream) {
    if (it.kind !== 'user') continue
    const key = Number(it.iter)
    if (!Number.isFinite(key) || key <= 0) continue
    if (!triggerByIter.has(key) && (it.text || '').trim()) triggerByIter.set(key, (it.text || '').trim())
  }

  // 父链解析：工具 → 所属 LLM 步
  const byId = new Map(ordered.map(s => [s.span_id, s]))
  const ownerLlm = (s: TraceSpan, llms: Set<string>): TraceSpan | null => {
    let cur: TraceSpan | undefined = s
    const guard = new Set<string>()
    while (cur && !guard.has(cur.span_id)) {
      guard.add(cur.span_id)
      if (cur.span_type === 'llm' && llms.has(cur.span_id)) return cur
      cur = cur.parent_id ? byId.get(cur.parent_id) : undefined
    }
    return null
  }

  const rows: TwStatsRow[] = []
  const sortedRounds = [...rounds.values()].sort((a, b) => a.iter - b.iter)

  // 先算累计口径（跨轮按序累加 tokens_in），再统一产出
  let cumulative = 0
  const cumulativeBySpan = new Map<string, number>()
  for (const r of sortedRounds) {
    for (const llm of r.llms) {
      cumulative += Number(llm.tokens_in || 0)
      cumulativeBySpan.set(llm.span_id, cumulative)
    }
  }

  // 上下文增量跨轮连续比较：窗口是延续的，上一轮最后一次调用就是本次的参照
  let prevCtx: number | null = null
  for (const r of sortedRounds) {
    const llmIds = new Set(r.llms.map(s => s.span_id))
    const toolsByLlm = new Map<string, TraceSpan[]>()
    const orphanTools: TraceSpan[] = []
    for (const t of r.tools) {
      const owner = ownerLlm(t, llmIds)
      if (owner) {
        const arr = toolsByLlm.get(owner.span_id) || []
        arr.push(t)
        toolsByLlm.set(owner.span_id, arr)
      } else {
        orphanTools.push(t)
      }
    }

    // 轮次上下文 = 该轮最后一次请求的窗口大小（r.llms 按 seq 有序，末位即末次请求）
    const roundCtx = r.llms.length ? Number(r.llms[r.llms.length - 1].tokens_in || 0) : 0
    const roundOut = r.llms.reduce((m, s) => m + Number(s.tokens_out || 0), 0)
    const caches = r.llms.map(readCacheTok).filter((v): v is number => v !== null)
    const roundCost = [...r.llms, ...r.tools].reduce((m, s) => m + Number(s.cost_usd || 0), 0)
    const roundToolMs = r.tools.reduce((m, s) => m + Number(s.duration_ms || 0), 0)
    const wall = Math.max(0, r.end - r.start)
    rows.push({
      kind: 'round',
      id: `round-${r.iter}`,
      iter: r.iter,
      label: `第 ${r.iter} 轮`,
      timeText: twStatsRoundTime(r.start),
      trigger: triggerByIter.get(r.iter) || '',
      ctxTok: roundCtx,
      outTok: roundOut,
      cacheTok: caches.length ? caches.reduce((a, b) => a + b, 0) : null,
      cost: roundCost,
      toolMs: roundToolMs,
      wallMs: wall,
      firstSpanId: r.llms.length ? r.llms[0].span_id : null,
    })

    r.llms.forEach((llm, idx) => {
      const kids = toolsByLlm.get(llm.span_id) || []
      const toolMs = kids.reduce((m, t) => m + Number(t.duration_ms || 0), 0)
      const end = Math.max(spanEnd(llm), ...kids.map(spanEnd))
      const totalMs = Math.max(0, end - llm.start_ms)
      const ttft = readTtft(llm)
      const modelMs = Number(llm.duration_ms || 0)
      const gen = ttft !== null && modelMs > ttft ? modelMs - ttft : 0
      const out = Number(llm.tokens_out || 0)
      const ctx = Number(llm.tokens_in || 0)
      const delta = prevCtx === null ? null : ctx - prevCtx
      prevCtx = ctx
      rows.push({
        kind: 'step',
        id: `step-${llm.span_id}`,
        iter: r.iter,
        span: llm,
        label: `第 ${idx + 1} 步`,
        timeText: twStatsStepTime(llm.start_ms),
        tools: kids.map(t => ({
          name: t.name,
          summary: twStatsToolSummary(t),
          status: t.status,
        })),
        ctxTok: ctx,
        ctxDelta: delta,
        outTok: out,
        cacheTok: readCacheTok(llm),
        ttftMs: ttft,
        modelMs,
        toolMs,
        totalMs,
        speed: gen > 0 && out > 0 ? out / (gen / 1000) : null,
        cost: Number(llm.cost_usd || 0) + kids.reduce((m, t) => m + Number(t.cost_usd || 0), 0),
      })
      if (options.showEvents) {
        const kidIds = new Set([llm.span_id, ...kids.map(t => t.span_id)])
        for (const ev of events) {
          if (kidIds.has(ev.span_id)) {
            rows.push({
              kind: 'event', id: `ev-${ev.id}`, iter: r.iter, text: ev.text,
              warn: false,
            })
          }
        }
      }
    })

    // 未挂到任何步的工具：作为轮级补充行展示（避免统计漏项）
    if (orphanTools.length) {
      const toolMs = orphanTools.reduce((m, t) => m + Number(t.duration_ms || 0), 0)
      rows.push({
        kind: 'event',
        id: `round-tools-${r.iter}`,
        iter: r.iter,
        text: `未归入步数的工具调用 ×${orphanTools.length}（工具用时 ${toolMs}ms：${orphanTools.map(t => t.name).join('、')}）`,
        warn: false,
      })
    }

    if (options.showEvents) {
      const claimed = new Set<string>()
      for (const row of rows) {
        if (row.kind === 'step') claimed.add(row.span.span_id)
      }
      for (const t of r.tools) {
        if (ownerLlm(t, llmIds)) claimed.add(t.span_id)
      }
      const tail = events.filter(ev => !claimed.has(ev.span_id)
        && ev.ts_ms >= r.start && ev.ts_ms <= r.end)
      for (const ev of tail) {
        rows.push({ kind: 'event', id: `ev-${ev.id}`, iter: r.iter, text: ev.text, warn: false })
      }
    }
  }

  return rows
}

/** 上下文口径换算：最新 = 本次请求 tokens；累计 = 截至本次的累计输入 */
export function twStatsCtxValue(row: TwStatsStepRow, cumulative: number, mode: 'latest' | 'cumulative'): number {
  return mode === 'cumulative' ? cumulative : row.ctxTok
}

/** 底部合计行数据（全轮汇总）；无 LLM 步时返回 null。
 *  口径：上下文 = 最后一次请求的窗口大小（非各步求和）；总用时 = 各轮墙钟跨度之和。 */
export function twStatsTotals(rows: TwStatsRow[]): {
  ctxTok: number; outTok: number; cost: number; toolMs: number; wallMs: number; cacheTok: number | null
} | null {
  const steps = rows.filter((r): r is TwStatsStepRow => r.kind === 'step')
  if (!steps.length) return null
  const rounds = rows.filter((r): r is TwStatsRoundRow => r.kind === 'round')
  const caches = steps.map(s => s.cacheTok).filter((v): v is number => v !== null)
  return {
    ctxTok: steps[steps.length - 1].ctxTok,
    outTok: steps.reduce((m, s) => m + s.outTok, 0),
    cost: steps.reduce((m, s) => m + s.cost, 0),
    toolMs: steps.reduce((m, s) => m + s.toolMs, 0),
    wallMs: rounds.reduce((m, r) => m + r.wallMs, 0),
    cacheTok: caches.length ? caches.reduce((a, b) => a + b, 0) : null,
  }
}

/** 供模板使用：把累计口径表挂到行 id 上（buildStatsRows 内部已算，这里只做映射导出） */
export function twStatsCumulativeMap(spans: TraceSpan[]): Map<string, number> {
  const ordered = [...spans]
    .filter(s => s.span_type === 'llm')
    .sort((a, b) => (a.seq - b.seq) || (a.start_ms - b.start_ms))
  const map = new Map<string, number>()
  let acc = 0
  for (const s of ordered) {
    acc += Number(s.tokens_in || 0)
    map.set(s.span_id, acc)
  }
  return map
}
