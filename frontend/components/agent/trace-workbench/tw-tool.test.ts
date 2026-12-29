import { describe, expect, it } from 'vitest'
import type { TraceSpan, TraceToolSchema } from '@/api/trace'
import {
  resolveToolSchemaWithSource, skipReasonLabel, toolExecState, toolInputInfo,
  toolOutputInfo, toolResultStatusInfo,
} from './tw-tool'

function mkTool(p: Partial<TraceSpan> = {}): TraceSpan {
  return {
    span_id: 't1', trace_id: 'tr1', parent_id: 'l1', seq: 2, span_type: 'tool', name: 'ssh_exec',
    status: 'failed', start_ms: 1000, end_ms: 1001, duration_ms: 1, model: '',
    tokens_in: 0, tokens_out: 0, tokens_reasoning: 0, cost_usd: 0, input: { cmd: 'ls' },
    input_preview: '{"cmd":"ls"}', output_preview: '', error: '', state_diff: [], meta: {},
    thumb: null, annotation: '', ...p,
  }
}

describe('tw-tool 工具执行真实性与 Schema 溯源', () => {
  it('skipped=true 覆盖 failed 状态，统一显示未执行而非失败', () => {
    const st = toolExecState(mkTool({ status: 'failed', meta: { skipped: true, skip_reason: 'clarification_timeout' } }))
    expect(st.statusKey).toBe('skipped')
    expect(st.label).toBe('未执行')
    expect(st.streamIcon).toBe('⊘')
    expect(st.detail).toContain('等待澄清超时')
    expect(st.detail).toContain('clarification_timeout')
  })

  it('skipReason 只映射已知 3 码，未知 code 原样展示不编造', () => {
    expect(skipReasonLabel('clarification_replan')).toContain('澄清后重新规划')
    expect(skipReasonLabel('clarification_skipped')).toContain('用户跳过澄清')
    expect(skipReasonLabel('some_custom_code')).toBe('some_custom_code')
    expect(skipReasonLabel('')).toContain('未记录跳过原因码')
  })

  it('孤儿结果补建 Span 的 input={} 不显示为无参数', () => {
    const orphan = toolInputInfo(mkTool({ input: {}, meta: { orphan_result: true } }), true, false)
    expect(orphan.recorded).toBe(false)
    expect(orphan.label).toContain('占位')

    const emptyReal = toolInputInfo(mkTool({ input: {} }), false, false)
    expect(emptyReal.recorded).toBe(true)
    expect(emptyReal.label).toContain('空参数对象')
  })

  it('缺完整 output 时不用 140 字 output_preview 冒充结果', () => {
    const out = toolOutputInfo(mkTool({ output: undefined, output_blob_hash: 'h', output_preview: '前140字预览' }), false)
    expect(out.recorded).toBe(false)
    expect(out.text).toBe('')

    const withTrunc = toolOutputInfo(mkTool({ output: '头部\n... [已截断，原始 999 字符]\n尾部' }), false)
    expect(withTrunc.recorded).toBe(true)
    expect(withTrunc.hasTruncateMarker).toBe(true)
  })

  it('Schema 优先取发起调用的 LLM input.tools，缺失回退汇总表时明示非当轮快照', () => {
    const requestLlm = mkTool({
      span_id: 'l1', span_type: 'tool', input: {
        tools: [{ type: 'function', function: { name: 'ssh_exec', description: '当轮工具定义', parameters: { type: 'object', properties: {} } } }],
      },
    })
    requestLlm.span_type = 'llm'
    const tool = mkTool({ parent_id: 'l1' })
    const schemas: Record<string, TraceToolSchema> = {
      ssh_exec: { description: '汇总表最新版', parameters: { type: 'object' } },
    }
    const exact = resolveToolSchemaWithSource(tool, 'l1', schemas, [requestLlm, tool])
    expect(exact.exactCall).toBe(true)
    expect(exact.schema?.description).toBe('当轮工具定义')

    const fallback = resolveToolSchemaWithSource(tool, 'l_missing', schemas, [tool])
    expect(fallback.exactCall).toBe(false)
    expect(fallback.sourceLabel).toContain('非当轮精确快照')
  })

  it('模型侧结果状态文案区分逐字一致、截断改写与未发给模型', () => {
    expect(toolResultStatusInfo('verified_in_input', { content_chars: 10, output_chars: 10 }).chipClass).toBe('success')
    expect(toolResultStatusInfo('modified_in_input', { content_chars: 5, output_chars: 10 }).label).toContain('截断')
    expect(toolResultStatusInfo('no_later_llm', null).label).toBe('未再发给模型')
  })
})
