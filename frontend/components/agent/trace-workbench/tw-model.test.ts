import { describe, expect, it } from 'vitest'
import fullTraceSrc from '@/components/agent/AgentFullTrace.vue?raw'
import inspectorSrc from './TraceInspector.vue?raw'
import workbenchSrc from './TraceWorkbench.vue?raw'
import workbenchCss from './trace-workbench.css?raw'
import streamSrc from './TraceStreamPanel.vue?raw'
import sshViewSrc from '@/views/ssh/SshView.vue?raw'
import {
  TW_LLM_TABS, TW_OTHER_TABS, TW_TOOL_TABS, TW_TYPE_ORDER, twBuildMetrics,
  twDefaultTabFor, twExtractInputMessages, twFmtCompactTokens, twFmtDur, twFormatValue,
  twLookupToolSchema, twParamEntries, twSpanRoundOf, twSpanRoundStep, twSpanToolOrdinal, twStreamToolPreview, twTabsFor,
  twTraceSubtitle, twTraceTitle, twVisibleRows, twWaterfallBar,
} from './tw-model'
import { spanNeedsIoFetch } from './use-span-io'
import type { TraceRun, TraceSpan, TraceStreamItem, TraceToolSchema } from '@/api/trace'

function mkTrace(p: Partial<TraceRun> = {}): TraceRun {
  return {
    trace_id: 'tr_1', conversation_id: 'c1', goal: '数据库慢查询诊断', status: 'success',
    model: 'gpt-4o', agent_version: '', permission_mode: '', environment: '', tags: [],
    tokens_in: 6000, tokens_out: 5125, tokens_reasoning: 0, cost_usd: 0.0519,
    duration_ms: 15400, span_count: 4, tool_count: 1, tool_fail_count: 0,
    llm_count: 1, dropped_events: 0, score: null, feedback: '', final_output: '',
    error: '', forked_from: '', fork_span_id: '', start_ms: 10_000, end_ms: 25_400,
    created_at: '', updated_at: '', ...p,
  }
}

function mkSpan(p: Partial<TraceSpan> & { span_id: string }): TraceSpan {
  return {
    trace_id: 'tr_1', parent_id: null, seq: 1, span_type: 'tool', name: 'query_slow_log',
    status: 'success', start_ms: 10_000, end_ms: 10_689, duration_ms: 689, model: '',
    tokens_in: 0, tokens_out: 0, tokens_reasoning: 0, cost_usd: 0,
    input_preview: '拉取最近 20 条慢查询记录', output_preview: 'ok', error: '',
    state_diff: [], meta: {}, thumb: null, annotation: '', ...p,
  }
}

describe('twVisibleRows 原型树行规则', () => {
  const spans = [
    mkSpan({ span_id: 'root', span_type: 'llm', name: 'llm.plan', seq: 1 }),
    mkSpan({ span_id: 't1', parent_id: 'root', span_type: 'tool', name: 'query_slow_log', seq: 2 }),
    mkSpan({ span_id: 't1_child', parent_id: 't1', span_type: 'thought', name: 'think', seq: 3 }),
    mkSpan({ span_id: 'llm2', parent_id: 'root', span_type: 'llm', name: 'llm.report', seq: 4 }),
  ]

  it('默认按父子先序展开并给出正确 depth 与 hasChildren', () => {
    const rows = twVisibleRows(spans, new Set(TW_TYPE_ORDER), new Set())
    expect(rows.map(r => r.span.span_id)).toEqual(['root', 't1', 't1_child', 'llm2'])
    expect(rows.map(r => r.depth)).toEqual([0, 1, 2, 1])
    expect(rows[0].isContainer).toBe(true)
  })

  it('折叠父节点隐藏后代；过滤类型时保留命中项的祖先链且不丢子节点', () => {
    const collapsed = twVisibleRows(spans, new Set(TW_TYPE_ORDER), new Set(['t1']))
    expect(collapsed.map(r => r.span.span_id)).toEqual(['root', 't1', 'llm2'])

    // 只勾选 LLM：root 与 llm2 可见（t1 未勾选被滤掉）
    const onlyLlm = twVisibleRows(spans, new Set(['llm']), new Set(['root']))
    expect(onlyLlm.map(r => r.span.span_id)).toEqual(['root', 'llm2'])

    // 只勾选工具：t1 保留其祖先 root，同时未命中的 thought 子节点被滤掉
    const onlyTool = twVisibleRows(spans, new Set(['tool']), new Set())
    expect(onlyTool.map(r => r.span.span_id)).toEqual(['root', 't1'])
  })
})

describe('原型指标卡与展示格式', () => {
  it('六张指标卡与原型口径一致', () => {
    const spans = [
      mkSpan({ span_id: 'l1', span_type: 'llm', tokens_in: 6000, tokens_out: 5000, cost_usd: 0.05, start_ms: 10_000, duration_ms: 15_000, end_ms: 25_000 }),
      mkSpan({ span_id: 't1', span_type: 'tool', status: 'failed', start_ms: 10_200, duration_ms: 100, end_ms: 10_300 }),
    ]
    const cards = twBuildMetrics(mkTrace(), spans)
    expect(cards).toHaveLength(6)
    expect(cards[0]).toMatchObject({ label: '端到端耗时', value: '15.0s' })
    expect(cards[1].value).toBe('11,000')
    expect(cards[3]).toMatchObject({ value: '2', sub: '/ 1 LLM' })
    expect(cards[4]).toMatchObject({ value: '0/1', tone: 'err' })
    // 原「最长链路终点」与端到端耗时恒等，已换成最慢一步
    expect(cards[5]).toMatchObject({ label: '最慢一步', value: '15.0s', sub: 'query_slow_log' })
  })

  it('标题、副标题、瀑布百分比与值格式化', () => {
    expect(twTraceTitle(mkTrace())).toBe('数据库慢查询诊断')
    expect(twTraceSubtitle(mkTrace({ model: 'gpt-5.2' }))).toBe('模型 gpt-5.2')
    expect(twTraceSubtitle(mkTrace({ final_output: '已定位原因' }))).toBe('已定位原因')
    const bar = twWaterfallBar(mkSpan({ span_id: 'x', start_ms: 10_000, end_ms: 10_000, duration_ms: 0 }), 10_000, 20_000)
    expect(bar.widthPct).toBeGreaterThanOrEqual(0.8)
    expect(twFormatValue('{"a":1}', true)).toContain('\n')
    expect(twFormatValue('plain text', true)).toBe('plain text')
  })
})

describe('按 Span 类型分化的页签与辅助纯函数', () => {
  it('工具 5 页签 / LLM 3 页签 / 其他 2 页签，无标注、Fork 或多余页签', () => {
    const toolTabs = twTabsFor(mkSpan({ span_id: 't', span_type: 'tool' }))
    expect(toolTabs).toEqual(TW_TOOL_TABS)
    expect(toolTabs.map(t => t.label)).toEqual(['概述', '参数与结果', '原始内容', 'Schema', '来源'])

    const llmTabs = twTabsFor(mkSpan({ span_id: 'l', span_type: 'llm' }))
    expect(llmTabs.map(t => t.label)).toEqual(['输入 / 输出', '上下文增量', '性能与成本'])
    expect(llmTabs).toEqual(TW_LLM_TABS)

    const otherTabs = twTabsFor(mkSpan({ span_id: 'h', span_type: 'human' }))
    expect(otherTabs.map(t => t.label)).toEqual(['输入 / 输出', '状态变更'])
    expect(otherTabs).toEqual(TW_OTHER_TABS)
    expect(twTabsFor(null)).toEqual([])
  })

  it('默认页签：压缩重建过的 LLM 落「上下文增量」，其余取首个页签', () => {
    expect(twDefaultTabFor(mkSpan({ span_id: 't', span_type: 'tool' }))).toBe('overview')
    expect(twDefaultTabFor(mkSpan({ span_id: 'l', span_type: 'llm' }))).toBe('io')
    expect(twDefaultTabFor(mkSpan({
      span_id: 'l2', span_type: 'llm', meta: { compression_applied: true },
    }))).toBe('ctx')
  })

  it('第 N 轮 · 第 M 步定位：无归属信息时步号回退 1，不再把工具序号当步号', () => {
    const stream: TraceStreamItem[] = [
      { id: 'c:context:0', kind: 'context', span_id: 'l1', iter: 3, step: 0 },
      { id: 't:tool:0', kind: 'tool', span_id: 't1', iter: 3, step: 2 },
    ]
    expect(twSpanRoundStep(mkSpan({ span_id: 'l1', span_type: 'llm' }), stream)).toEqual({ iter: 3, step: 1 })
    expect(twSpanRoundStep(mkSpan({ span_id: 't1', span_type: 'tool' }), stream)).toEqual({ iter: 3, step: 1 })
  })

  it('步号 = 所属轮内 LLM Span 序号；工具序号单独由 twSpanToolOrdinal 给出', () => {
    const stream: TraceStreamItem[] = [
      { id: 'c:context:0', kind: 'context', span_id: 'p1', iter: 1, step: 0 },
      { id: 't:tool:0', kind: 'tool', span_id: 't2', iter: 2, step: 2 },
    ]
    const spans = [
      mkSpan({ span_id: 'p1', span_type: 'llm', seq: 1, meta: { iteration: 0 } }),
      mkSpan({ span_id: 'f1', span_type: 'llm', seq: 2, meta: { iteration: 0 } }),
      mkSpan({ span_id: 't1', span_type: 'tool', seq: 3, parent_id: 'f1', meta: { iteration: 0 } }),
      mkSpan({ span_id: 't2', span_type: 'tool', seq: 4, parent_id: 'f1', meta: { iteration: 0 } }),
      mkSpan({ span_id: 'th', span_type: 'thought', seq: 5, parent_id: 'f1', meta: { iteration: 0 } }),
    ]
    // 同一轮两次 LLM 调用（备用模型回退）：主/备分别是第 1/2 步，工具与思考挂在所属步下
    expect(twSpanRoundStep(spans[1], stream, spans)).toEqual({ iter: 1, step: 2 })
    expect(twSpanRoundStep(spans[3], stream, spans)).toEqual({ iter: 1, step: 2 })
    expect(twSpanRoundStep(spans[4], stream, spans)).toEqual({ iter: 1, step: 2 })
    expect(twSpanToolOrdinal(spans[3], stream, spans)).toEqual({ index: 2, total: 2 })
    expect(twSpanToolOrdinal(spans[0], stream, spans)).toBeNull()
  })

  it('轮次以 meta.iteration+1 为准，缺失时才退回消息流；无消息流位置时步号回退 1', () => {
    const stream: TraceStreamItem[] = [
      { id: 'c:context:0', kind: 'context', span_id: 'l2', iter: 3, step: 0 },
      { id: 't:tool:0', kind: 'tool', span_id: 't2', iter: 3, step: 2 },
    ]
    // 备用模型回退：同一 driver 轮（iteration=1 → 第 2 轮）在消息流里序号是 3
    expect(twSpanRoundOf(mkSpan({ span_id: 'l2', span_type: 'llm', meta: { iteration: 1 } }), stream)).toBe(2)
    expect(twSpanRoundStep(mkSpan({ span_id: 't2', span_type: 'tool', meta: { iteration: 1 } }), stream)).toEqual({ iter: 2, step: 1 })
    // 思考子 Span 不在消息流：轮次不再 off-by-one，步号不再拿全局 seq 充数
    expect(twSpanRoundStep(mkSpan({ span_id: 'th2', span_type: 'thought', seq: 6, meta: { iteration: 1 } }), stream)).toEqual({ iter: 2, step: 1 })
    // meta 缺失时才退回消息流
    expect(twSpanRoundOf(mkSpan({ span_id: 'l2', span_type: 'llm', meta: {} }), stream)).toBe(3)
  })

  it('工具 Schema 优先取 bundle 汇总表，退回 LLM input.tools（兼容 OpenAI 包装）', () => {
    const schemas: Record<string, TraceToolSchema> = {
      ssh_exec: { description: 'bundle 版', parameters: { required: ['cmd'] } },
    }
    expect(twLookupToolSchema('ssh_exec', schemas, [])?.description).toBe('bundle 版')

    const llms = [mkSpan({
      span_id: 'l1', span_type: 'llm',
      input: { tools: [{ type: 'function', function: { name: 'file_write', description: 'LLM 版', parameters: { type: 'object' } } }] },
    })]
    expect(twLookupToolSchema('file_write', {}, llms)).toMatchObject({ description: 'LLM 版' })
    expect(twLookupToolSchema('missing', {}, llms)).toBeNull()
  })

  it('参数键值、LLM 输入消息（含 tool_calls）、工具预览截断与格式化', () => {
    expect(twParamEntries({ cmd: 'df -h' })).toEqual([{ key: 'cmd', value: 'df -h' }])
    expect(twParamEntries('abc')).toEqual([{ key: 'value', value: 'abc' }])
    expect(twParamEntries(null)).toEqual([])

    const bubbles = twExtractInputMessages({
      messages: [
        { role: 'system', content: '你是助手' },
        { role: 'assistant', content: '', tool_calls: [{ function: { name: 'ssh_exec' } }] },
      ],
      tools: [{ function: { name: 'ssh_exec' } }],
    })
    expect(bubbles).toHaveLength(2)
    expect(bubbles[1].contentText).toContain('[tool_calls]')
    expect(bubbles[1].contentText).toContain('ssh_exec')

    expect(twStreamToolPreview(mkSpan({ span_id: 't', output: 'x'.repeat(300) })).length).toBeLessThanOrEqual(222)
    expect(twFmtDur(1500)).toBe('1.50s')
    expect(twFmtCompactTokens(2300)).toBe('2.3k')
  })

  it('仅外置 blob 且缺内联值时才需要按需拉取 Span 全文', () => {
    expect(spanNeedsIoFetch(null)).toBe(false)
    expect(spanNeedsIoFetch(mkSpan({ span_id: 'a', input: { cmd: 'ls' } }))).toBe(false)
    expect(spanNeedsIoFetch(mkSpan({ span_id: 'b', input: null, input_blob_hash: 'h1' }))).toBe(true)
    expect(spanNeedsIoFetch(mkSpan({ span_id: 'c', output: null, output_blob_hash: 'h2' }))).toBe(true)
  })
})

describe('轨迹工作台与检查器源码契约守卫', () => {
  it('AgentFullTrace 保留 RollbackPanel 挂点与 process.events，ft-meta 内只放 span', () => {
    const mountIdx = fullTraceSrc.indexOf('<RollbackPanel :run-id="runId" />')
    expect(mountIdx).toBeGreaterThan(-1)
    expect(fullTraceSrc).toContain('process.events')
    expect(fullTraceSrc).not.toContain('工具调用明细已隐藏')

    const start = fullTraceSrc.indexOf('<div class="ft-meta">')
    const end = fullTraceSrc.indexOf('</div>', start)
    expect(start).toBeGreaterThan(-1)
    expect(end).toBeGreaterThan(start)
    const inner = fullTraceSrc.slice(start, end)
    expect(inner).not.toContain('<button')
    expect(inner).not.toContain('<RollbackPanel')
    expect(mountIdx).toBeGreaterThan(end)
  })

  it('工作台、检查器与消息流组件不写 console、不含标注 / Fork / 额外切换页签', () => {
    for (const src of [fullTraceSrc, inspectorSrc, workbenchSrc, streamSrc]) {
      expect(src).not.toMatch(/console\.(warn|error|log)\(/)
      expect(src).not.toContain('事件流')
      expect(src).not.toContain('sidebar-top')
    }
    expect(inspectorSrc).not.toContain('人工标注')
    expect(inspectorSrc).not.toContain('Fork')
    expect(workbenchSrc).not.toContain('openFork')
    expect(inspectorSrc).toContain('twTabsFor')
    expect(workbenchSrc).toContain('TraceStreamPanel')
    expect(workbenchSrc).toContain('TraceTreePanel')
    expect(workbenchSrc).toContain('消息流')
    expect(workbenchSrc).toContain('树与瀑布')
    expect(workbenchSrc).toContain('refreshTraceListSilent')
    expect(workbenchSrc).toContain('startInspDrag')
    expect(streamSrc).toContain('prev_iter')
  })

  it('轨迹页整页挂载三栏工作台并透传焦点 run，不混入旧分段切换', () => {
    expect(sshViewSrc).toContain('<TraceWorkbench')
    expect(sshViewSrc).toContain(':focus-run-id="auditEntry?.runId"')
    expect(sshViewSrc).toContain(':focus-seq="auditEntry?.seq"')
    expect(workbenchSrc).toContain('class="tw-root"')
    expect(workbenchSrc).not.toContain('audit-mode-switch')
    expect(workbenchSrc).not.toContain('segment ===')
  })

  it('右栏检查器默认收起：点击消息流/树列表才打开，切换轨迹重新收起，可手动关闭', () => {
    expect(workbenchSrc).toContain('const inspOpen = ref(false)')
    expect(workbenchSrc).toContain('v-if="inspOpen"')
    expect(workbenchSrc).toMatch(/function onTreeSelect\(spanId: string\) \{\s*\n\s*inspOpen\.value = true/)
    expect(workbenchSrc).toMatch(/function onStreamSelect\(payload: StreamSelectPayload\) \{\s*\n\s*inspOpen\.value = true/)
    expect(workbenchSrc).toMatch(/if \(resetSelection\) \{\s*\n\s*inspOpen\.value = false/)
    expect(workbenchSrc).toContain('@click="closeInspector"')
  })

  it('切换中栏页签收起右侧详情：消息流/树/统计互不残留详情，统计表与统计导航点击只定位表格行', () => {
    for (const src of [workbenchSrc, fullTraceSrc]) {
      expect(src).toContain('const inspOpen = ref(false)')
      expect(src).toMatch(/function switchCenterView\(view: 'stream' \| 'tree' \| 'stats'(?: \| 'reflection')?\) \{[\s\S]*?inspOpen\.value = false[\s\S]*?\n\}/)
      expect(src).not.toContain("if (view === 'stats') inspOpen.value = false")
      expect(src).toContain('onStatsRowSelect')
      expect(src).toContain('@select="onStatsRowSelect"')
    }
    expect(workbenchSrc).toContain('@select="onStatsNavSelect"')
    expect(workbenchSrc).toContain(':selected-span-id="statsFocusSpanId"')
    expect(fullTraceSrc).toContain("v-if=\"inspOpen && centerView !== 'stats'\"")
  })

  it('中右栏紧贴只留一条发丝分隔线：手柄同色底，不叠中栏右边框与检查器左边框', () => {
    const rule = (sel: string) => {
      const m = workbenchCss.match(new RegExp(sel.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '\\s*\\{([^}]*)\\}'))
      return m?.[1] || ''
    }
    expect(rule('.tw-center-pane')).not.toContain('border-right')
    expect(rule('.tw-inspector-col')).not.toContain('border-left')
    expect(rule('.tw-inspector-col')).toContain('background: var(--bg-elevated)')
    expect(rule('.tw-resize-handle')).toContain('background: var(--bg-elevated)')
    expect(rule('.tw-resize-handle:hover')).not.toContain('background: transparent')
    expect(workbenchCss).not.toContain('.tw-center-pane:has(')
  })

  it('消息流每行单行省略，完整内容由原生 title 提示承载，不叠自制卡片浮层', () => {
    expect(streamSrc).toMatch(/\.tw-msg-text\s*\{[^}]*white-space:\s*nowrap[^}]*text-overflow:\s*ellipsis/)
    expect(streamSrc).toMatch(/\.tw-trim-box\s*\{[^}]*white-space:\s*nowrap[^}]*text-overflow:\s*ellipsis/)
    expect(streamSrc).toMatch(/\.tw-tool-line\s*\{[^}]*white-space:\s*nowrap[^}]*text-overflow:\s*ellipsis/)
    // 完整正文统一走原生 title 浮层，确保屏幕只出现一个提示
    expect(streamSrc.match(/:title="/g)).toHaveLength(6)
    expect(streamSrc).not.toContain('tw-hover-pop')
    expect(streamSrc).not.toContain('<Teleport')
    // 列表随中栏列宽自适应铺满，不设 760px 固定限宽
    expect(streamSrc).toMatch(/\.tw-stream-inner\s*\{[^}]*width:\s*100%/)
    expect(streamSrc).not.toContain('max-width: 760px')
  })
})

describe('twBuildMetrics 工具调用计数口径', () => {
  it('已知 0 次工具调用显示主值 0 而非未记录破折号', () => {
    const cards = twBuildMetrics(mkTrace({ tool_count: 0, tool_fail_count: 0 }), [mkSpan({ span_id: 'l_only', span_type: 'llm' })])
    expect(cards[4]).toMatchObject({ value: '0', sub: '未调用工具', label: '工具调用健康度' })
  })
})
