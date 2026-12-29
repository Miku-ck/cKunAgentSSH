import { describe, expect, it } from 'vitest'
import type { TraceSpan, TraceStreamItem } from '@/api/trace'
import {
  assistantInputCheckInfo, assistantShapeLabel, isAssistantStreamItem, resolveAssistantOutput,
} from './tw-assistant'

function mkSpan(p: Partial<TraceSpan> = {}): TraceSpan {
  return {
    span_id: 'l1', trace_id: 'tr1', parent_id: null, seq: 1, span_type: 'llm', name: 'llm.chat',
    status: 'success', start_ms: 0, end_ms: 1000, duration_ms: 1000, model: 'm',
    tokens_in: 10, tokens_out: 5, tokens_reasoning: 0, cost_usd: 0, input_preview: '', output_preview: '',
    error: '', state_diff: [], meta: {}, thumb: null, annotation: '', ...p,
  }
}

describe('tw-assistant 助手输出核对', () => {
  it('只认 LLM Span output 原对象，绝不用 output_preview 冒充完整回复', () => {
    const missing = resolveAssistantOutput(mkSpan({ output: undefined, output_preview: '预览截断...' }), false)
    expect(missing.status).toBe('missing')
    expect(missing.content).toBe('')
    expect(missing.reason).not.toContain('预览截断')

    const loading = resolveAssistantOutput(mkSpan({ output: undefined, output_blob_hash: 'b1' }), true)
    expect(loading.status).toBe('loading')

    const ok = resolveAssistantOutput(mkSpan({
      output: { content: '正文', tool_calls: [{ id: 'c1', name: 'ssh_exec', arguments: { cmd: 'ls' } }] },
    }), false)
    expect(ok.status).toBe('verified')
    expect(ok.content).toBe('正文')
    expect(ok.toolCalls).toHaveLength(1)
    expect(ok.toolCalls[0].name).toBe('ssh_exec')
  })

  it('输出形态标签区分纯文本、纯工具调用与组合', () => {
    expect(assistantShapeLabel('你好', 0)).toBe('纯文本回复')
    expect(assistantShapeLabel('', 2)).toBe('无正文 · 2 个工具调用')
    expect(assistantShapeLabel('我先看下', 1)).toBe('文本回复 + 1 个工具调用')
    expect(assistantShapeLabel('', 0)).toBe('空输出（无正文且无工具调用）')
  })

  it('input_check 标签如实区分裁剪与未进入后续输入', () => {
    expect(assistantInputCheckInfo({
      tool_call_count: 2, tool_names: [], finish: 'tool_calls',
      input_check: { status: 'tool_calls_trimmed', llm_span_id: 'l2', msg_index: 3, sent_tool_call_count: 1 },
    }).label).toBe('工具调用被裁剪')
    expect(assistantInputCheckInfo({
      tool_call_count: 0, tool_names: [], finish: 'stop',
      input_check: { status: 'not_found', llm_span_id: null, msg_index: null, sent_tool_call_count: null },
    }).chipClass).toBe('muted')
  })

  it('isAssistantStreamItem 只认 assistant 行', () => {
    expect(isAssistantStreamItem({ kind: 'assistant' } as TraceStreamItem)).toBe(true)
    expect(isAssistantStreamItem({ kind: 'tool' } as TraceStreamItem)).toBe(false)
  })
})

describe('assistantStreamPreview', () => {
  it('只剥离单行预览的标题与加粗标记，不改原字符串', async () => {
    const { assistantStreamPreview } = await import('./tw-assistant')
    const src = '\n\n## 杭州西湖简介\n\n**西湖**位于…'
    expect(assistantStreamPreview(src)).toBe('杭州西湖简介')
    expect(src).toContain('## 杭州西湖简介')
    expect(assistantStreamPreview('**西湖**位于杭州\n第二行')).toBe('西湖位于杭州')
  })
})
