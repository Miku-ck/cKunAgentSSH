import { describe, expect, it } from 'vitest'
import fullTraceSrc from '@/components/agent/AgentFullTrace.vue?raw'
import workbenchSrc from './TraceWorkbench.vue?raw'
import statsPanelSrc from './TraceStatsPanel.vue?raw'
import {
  buildStatsRows, twStatsCumulativeMap, twStatsCtxValue, twStatsToolSummary, twStatsTotals,
  type TwStatsEventRow, type TwStatsStepRow,
} from './tw-stats'
import type { TraceEventRecord, TraceSpan, TraceStreamItem } from '@/api/trace'

function mkSpan(p: Partial<TraceSpan> & { span_id?: string }): TraceSpan {
  return {
    trace_id: 'tr_1', span_id: 'sp', parent_id: null, seq: 1, span_type: 'llm', name: 'llm.qwen',
    status: 'success', start_ms: 1_000, end_ms: 2_000, duration_ms: 1_000, model: 'qwen/qwen3-8b',
    tokens_in: 1_000, tokens_out: 100, tokens_reasoning: 0, cost_usd: 0.001,
    input_preview: '', output_preview: '', error: '',
    state_diff: [], meta: {}, thumb: null, annotation: '', ...p,
  }
}

function mkEvent(p: Partial<TraceEventRecord> & { id: number }): TraceEventRecord {
  return {
    trace_id: 'tr_1', span_id: '', ts_ms: 1_500, event_type: 'note', text: '事件', payload: {},
    ...p,
  }
}

const stream: TraceStreamItem[] = [
  { id: 'u1', kind: 'user', span_id: 'llm1', iter: 1, step: 0, text: '帮我查慢查询' },
]

describe('buildStatsRows 轮次与步骤', () => {
  const spans = [
    mkSpan({ span_id: 'llm1', seq: 1, meta: { iteration: 0, ttft_ms: 300 }, start_ms: 1_000, end_ms: 2_000, duration_ms: 1_000 }),
    mkSpan({ span_id: 'tool1', parent_id: 'llm1', seq: 2, span_type: 'tool', name: 'query_slow_log', start_ms: 2_000, end_ms: 2_600, duration_ms: 600, input_preview: '拉取慢查询' }),
    mkSpan({ span_id: 'llm2', seq: 3, meta: { iteration: 1, cache_tokens: 800 }, start_ms: 4_000, end_ms: 5_000, duration_ms: 1_000, tokens_in: 1_200, tokens_out: 50 }),
    mkSpan({ span_id: 'orphan', seq: 4, span_type: 'tool', name: 'web_search', start_ms: 5_100, end_ms: 5_300, duration_ms: 200, meta: { iteration: 1 } }),
  ]

  it('按 iteration+1 分轮并产出轮次行 + 步骤行', () => {
    const rows = buildStatsRows(spans, [], stream)
    const kinds = rows.map(r => r.kind)
    expect(kinds[0]).toBe('round')
    expect(rows[0]).toMatchObject({ iter: 1, label: '第 1 轮', trigger: '帮我查慢查询' })
    const step1 = rows.find(r => r.kind === 'step' && r.span.span_id === 'llm1') as TwStatsStepRow
    expect(step1.label).toBe('第 1 步')
    expect(step1.tools.map(t => t.name)).toEqual(['query_slow_log'])
    expect(step1.toolMs).toBe(600)
    expect(step1.ttftMs).toBe(300)
    // 输出速度 = 100 / ((1000-300)/1000) ≈ 142.9
    expect(step1.speed).toBeCloseTo(142.857, 2)
    const step2 = rows.find(r => r.kind === 'step' && r.span.span_id === 'llm2') as TwStatsStepRow
    expect(step2.cacheTok).toBe(800)
    expect(step2.ctxDelta).toBe(200)
    // 轮次行上下文 = 该轮最后一次请求的窗口（第 1 轮只有 llm1：1000；第 2 轮末次 llm2：1200）
    const round1 = rows.filter(r => r.kind === 'round')[0]
    const round2 = rows.filter(r => r.kind === 'round')[1]
    expect(round1.ctxTok).toBe(1_000)
    expect(round2.ctxTok).toBe(1_200)
    // 第二轮轮次行在第 2 步行之后
    expect(round2.iter).toBe(2)
  })

  it('同轮多个 LLM Span（备用模型回退）归同一轮、依次为第 1/2 步，轮次不受消息流序号影响', () => {
    const spans = [
      mkSpan({ span_id: 'p1', seq: 1, meta: { iteration: 0 }, start_ms: 1_000, end_ms: 2_000, duration_ms: 1_000 }),
      mkSpan({ span_id: 'f1', seq: 2, meta: { iteration: 0 }, start_ms: 2_100, end_ms: 3_000, duration_ms: 900 }),
      mkSpan({ span_id: 't1', parent_id: 'f1', seq: 3, span_type: 'tool', name: 'web_fetch', meta: { iteration: 0 }, start_ms: 3_000, end_ms: 3_200, duration_ms: 200 }),
      mkSpan({ span_id: 'l3', seq: 4, meta: { iteration: 1 }, start_ms: 4_000, end_ms: 5_000, duration_ms: 1_000 }),
    ]
    // 消息流按 LLM 调用序号编 iter（p1=1, f1=2, l3=3），统计页轮次仍应以 driver iteration 为准
    const mixedStream: TraceStreamItem[] = [
      { id: 'u1', kind: 'user', span_id: 'p1', iter: 1, step: 0, text: '查天气' },
      { id: 't1', kind: 'tool', span_id: 't1', iter: 2, step: 1 },
      { id: 'c3', kind: 'context', span_id: 'l3', iter: 3, step: 0 },
    ]
    const rows = buildStatsRows(spans, [], mixedStream)
    const rounds = rows.filter(r => r.kind === 'round')
    expect(rounds.map(r => r.iter)).toEqual([1, 2])
    expect(rounds[0]).toMatchObject({ iter: 1, label: '第 1 轮', trigger: '查天气' })
    const steps = rows.filter(r => r.kind === 'step') as TwStatsStepRow[]
    expect(steps.map(s => `${s.iter}:${s.label}`)).toEqual(['1:第 1 步', '1:第 2 步', '2:第 1 步'])
    expect(steps[0].tools).toEqual([])
    expect(steps[1].tools.map(t => t.name)).toEqual(['web_fetch'])
  })

  it('父链之外的孤儿工具单列为轮级补充行，不并进步骤统计', () => {
    const rows = buildStatsRows(spans, [], stream)
    const step2 = rows.find(r => r.kind === 'step' && r.span.span_id === 'llm2') as TwStatsStepRow
    expect(step2.tools).toEqual([])
    expect(step2.toolMs).toBe(0)
    const orphanRow = rows.find(r => r.kind === 'event' && r.id === 'round-tools-2') as TwStatsEventRow
    expect(orphanRow?.text).toContain('web_search')
  })

  it('事件按归属拆分：命中步骤子树进步进，其余落轮尾', () => {
    const events = [
      mkEvent({ id: 1, span_id: 'tool1', text: '工具耗时偏长' }),
      mkEvent({ id: 2, span_id: '', ts_ms: 1_800, text: '首轮系统提示词追加' }),
      mkEvent({ id: 3, span_id: '', ts_ms: 9_000, text: '范围外事件' }),
    ]
    const rows = buildStatsRows(spans, events, stream, { showEvents: true })
    const idxStep1 = rows.findIndex(r => r.kind === 'step' && r.span.span_id === 'llm1')
    expect(rows[idxStep1 + 1]).toMatchObject({ kind: 'event', id: 'ev-1' })
    expect(rows.some(r => r.kind === 'event' && r.id === 'ev-2')).toBe(true)
    expect(rows.some(r => r.kind === 'event' && r.id === 'ev-3')).toBe(false)

    const off = buildStatsRows(spans, events, stream, { showEvents: false })
    expect(off.some(r => r.kind === 'event' && r.id.startsWith('ev-'))).toBe(false)
  })

  it('缓存缺失时如实为 null（不伪装成 0）', () => {
    const rows = buildStatsRows([mkSpan({ span_id: 'a', meta: { iteration: 0 } })], [], [])
    const step = rows.find(r => r.kind === 'step') as TwStatsStepRow
    expect(step.cacheTok).toBeNull()
    expect(step.ttftMs).toBeNull()
    expect(step.speed).toBeNull()
  })
})

describe('twStatsTotals / 口径换算', () => {
  it('合计上下文 = 最后一次请求窗口；总用时 = 各轮墙钟跨度之和（非 Σ 步长）', () => {
    const rows = buildStatsRows([
      mkSpan({ span_id: 'a', seq: 1, meta: { iteration: 0 }, tokens_in: 100, tokens_out: 10, duration_ms: 500, start_ms: 0, end_ms: 500 }),
      mkSpan({ span_id: 'b', seq: 2, meta: { iteration: 0 }, tokens_in: 120, tokens_out: 20, duration_ms: 700, start_ms: 1_000, end_ms: 1_700 }),
    ], [], [])
    const t = twStatsTotals(rows)
    expect(t).not.toBeNull()
    // 历史窗口每步重复计入，合计不再跨步求和（否则 100+120=220 虚高）
    expect(t!.ctxTok).toBe(120)
    expect(t!.outTok).toBe(30)
    expect(t!.cacheTok).toBeNull()
    // 墙钟口径与轮次行一致：该轮首尾跨度 1700（含步间等待），不是 Σ 步长 1200
    expect(t!.wallMs).toBe(1_700)
    expect(twStatsTotals([])).toBeNull()
  })

  it('累计口径 = 截至本次的输入累加；最新口径 = 本次实测', () => {
    const spans = [
      mkSpan({ span_id: 'a', seq: 1, tokens_in: 100 }),
      mkSpan({ span_id: 'b', seq: 2, tokens_in: 120 }),
    ]
    const map = twStatsCumulativeMap(spans)
    expect(map.get('a')).toBe(100)
    expect(map.get('b')).toBe(220)
    const stepB = { ctxTok: 120 } as TwStatsStepRow
    expect(twStatsCtxValue(stepB, 220, 'cumulative')).toBe(220)
    expect(twStatsCtxValue(stepB, 220, 'latest')).toBe(120)
  })

  it('工具摘要超长截断且优先 input_preview', () => {
    const long = 'x'.repeat(200)
    expect(twStatsToolSummary(mkSpan({ input_preview: long, output_preview: 'y' }))).toHaveLength(97)
    expect(twStatsToolSummary(mkSpan({ input_preview: '', output_preview: '结果文本' }))).toBe('结果文本')
  })
})

describe('统计页签接线守卫', () => {
  it('AgentFullTrace 有「统计」页签并挂载 TraceStatsPanel', () => {
    expect(fullTraceSrc).toContain('centerView === \'stats\'')
    expect(fullTraceSrc).toContain('TraceStatsPanel')
  })

  it('TraceWorkbench（终端轨迹页）同样有「统计」页签并挂载面板', () => {
    expect(workbenchSrc).toContain('centerView === \'stats\'')
    expect(workbenchSrc).toContain('import TraceStatsPanel')
  })

  it('TraceWorkbench 统计页签下左栏切换为统计导航（会话列表仅属于消息流/树视图）', () => {
    expect(workbenchSrc).toContain('import TraceStatsNav')
    expect(workbenchSrc).toContain("centerView === 'stats' && traceObj")
  })

  it('轮次行恒显示（折叠只影响子行）', () => {
    expect(statsPanelSrc).toContain("r.kind === 'round' || !collapsedIters.value.has(r.iter)")
  })

  it('统计面板保留五件套开关与表头列', () => {
    for (const label of ['显示合计行', '显示事件行', '显示上下文增量', '上下文口径', '展开全部']) {
      expect(statsPanelSrc).toContain(label)
    }
    for (const col of ['轮次 / 步数', '触发', '执行内容', '上下文', '输出', '缓存命中', '首 token', '模型用时', '输出速度', '工具用时', '总用时', '成本']) {
      expect(statsPanelSrc).toContain(col)
    }
  })
})
