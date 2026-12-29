/**
 * 助手消息行检查器纯逻辑层。
 * 数据唯一来源：所属 LLM Span 的真实 output（{content, tool_calls}）与后端投影下发的 asst_meta。
 * 不用 input_preview / output_preview（140 字截断摘要）冒充完整模型输出。
 */
import type { TraceAssistantMeta, TraceSpan, TraceStreamItem } from '@/api/trace'

export interface NormalizedToolCall {
  id: string
  name: string
  arguments: unknown
}

export interface AssistantOutputResolution {
  status: 'verified' | 'loading' | 'missing'
  content: string
  toolCalls: NormalizedToolCall[]
  hasToolCallsField: boolean
  reason: string
}

export function isAssistantStreamItem(it: TraceStreamItem | null | undefined): boolean {
  return Boolean(it && it.kind === 'assistant')
}

function normalizeToolCall(raw: unknown): NormalizedToolCall | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const r = raw as Record<string, unknown>
  const fn = r.function && typeof r.function === 'object' ? (r.function as Record<string, unknown>) : null
  const name = typeof r.name === 'string' ? r.name : (fn && typeof fn.name === 'string' ? fn.name : '')
  if (!name) return null
  const args = r.arguments !== undefined ? r.arguments : (fn ? fn.arguments : {})
  return { id: typeof r.id === 'string' ? r.id : '', name, arguments: args }
}

export function resolveAssistantOutput(
  span: TraceSpan | null | undefined,
  ioLoading: boolean,
): AssistantOutputResolution {
  const fail = (status: AssistantOutputResolution['status'], reason: string): AssistantOutputResolution => ({
    status, content: '', toolCalls: [], hasToolCallsField: false, reason,
  })
  const out = span?.output
  if (!out || typeof out !== 'object' || Array.isArray(out)) {
    if (ioLoading) return fail('loading', '正在按需加载该次 LLM 的完整输出…')
    if (out === '' && span?.status === 'running') return fail('loading', '该次 LLM 仍在运行中，尚未产生完整输出')
    return fail('missing', span?.error
      ? `该次 LLM 未记录 output（${span.status === 'interrupted' ? '已中断' : '调用未成功结束'}）`
      : '该 LLM Span 未返回完整 output 对象（可能在加载中或运行未产出正文）')
  }
  const rec = out as Record<string, unknown>
  const content = typeof rec.content === 'string' ? rec.content : ''
  const hasTcs = Array.isArray(rec.tool_calls)
  const toolCalls = hasTcs
    ? (rec.tool_calls as unknown[]).map(normalizeToolCall).filter((t): t is NormalizedToolCall => t !== null)
    : []
  return { status: 'verified', content, toolCalls, hasToolCallsField: hasTcs, reason: '取自该次 LLM Span 的真实 output' }
}

export function assistantShapeLabel(content: string, toolCallCount: number): string {
  const hasText = content.trim().length > 0
  if (hasText && toolCallCount > 0) return `文本回复 + ${toolCallCount} 个工具调用`
  if (hasText) return '纯文本回复'
  if (toolCallCount > 0) return `无正文 · ${toolCallCount} 个工具调用`
  return '空输出（无正文且无工具调用）'
}

export function assistantInputCheckInfo(meta: TraceAssistantMeta | undefined): {
  label: string
  chipClass: string
  detail: string
} {
  const chk = meta?.input_check
  if (!chk) {
    return { label: '未下发核对信息', chipClass: 'muted', detail: '重启后端重新投影后可生成 input.messages 核对结果' }
  }
  switch (chk.status) {
    case 'exact':
      return {
        label: '一致',
        chipClass: 'success',
        detail: chk.llm_span_id ? `已核对：与 ${chk.llm_span_id} 的 input.messages[${chk.msg_index}] 中 assistant 消息正文及工具调用完全一致` : '已在后续 LLM 输入中核对一致',
      }
    case 'tool_calls_trimmed':
      return {
        label: '工具调用被裁剪',
        chipClass: 'running',
        detail: `正文一致；后续 input.messages[${chk.msg_index}] 只带 ${chk.sent_tool_call_count ?? 0}/${meta?.tool_call_count ?? 0} 个工具调用（max_tool_calls_per_turn 上限裁剪）`,
      }
    case 'content_only':
      return {
        label: '正文一致·调用不同',
        chipClass: 'running',
        detail: `后续 input.messages[${chk.msg_index}] 正文一致，但 tool_calls 与模型原始输出不一致`,
      }
    default:
      return {
        label: '未进入后续输入',
        chipClass: 'muted',
        detail: '未在后续任何 LLM 的 input.messages 中匹配到该 assistant 正文（若是本 run 最后一次回复即终态答复，或后续历史已被压缩改写）',
      }
  }
}

/**
 * 左侧消息流单行预览：只去行首标题井号与加粗星号等 Markdown 装饰符（原 item.text 与检查器不动）。
 */
export function assistantStreamPreview(text: string | null | undefined): string {
  const first = String(text || '').split('\n').find(l => l.trim()) || ''
  return first.trim().replace(/^#{1,6}\s*/, '').replace(/\*\*/g, '')
}

export function finishLabel(finish: string | null | undefined): string {
  if (finish === 'stop') return 'stop（正文结束）'
  if (finish === 'tool_calls') return 'tool_calls（发起工具调用）'
  return finish || '未记录'
}
