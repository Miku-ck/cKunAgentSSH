/**
 * 工具消息行检查器纯逻辑层。
 * 真实性边界：
 * - meta.skipped=true 的工具从未真正执行，即使 span.status='failed' 也不显示「失败」，状态统一为「未执行」；
 * - 跳过原因码只映射源码核实过的 3 个 code，未知 code 原样展示，不编造业务解释；
 * - orphan_result（迟到结果补建 Span）的 input={} 是占位，不展示为「（无参数）」；
 * - 跨 LLM 的 role=tool 核对结论只读后端 tool_meta，不在前端用未加载的 blob 猜测。
 */
import type { TraceSpan, TraceStreamItem, TraceToolSchema } from '@/api/trace'
import { twLookupToolSchema } from './tw-model'

export interface ToolExecState {
  statusKey: 'skipped' | 'running' | 'success' | 'failed' | 'interrupted' | 'other'
  label: string
  chipClass: string
  streamIcon: string
  streamIconClass: string
  detail: string
}

const SKIP_REASON_LABELS: Record<string, string> = {
  clarification_replan: '澄清后重新规划，本次调用作废',
  clarification_skipped: '用户跳过澄清，原操作未执行',
  clarification_timeout: '等待澄清超时，原操作未执行',
}

export function isToolStreamItem(it: TraceStreamItem | null | undefined): boolean {
  return Boolean(it && it.kind === 'tool')
}

export function skipReasonLabel(code: string | undefined): string {
  const c = (code || '').trim()
  if (!c) return '未记录跳过原因码（具体原因见下方未执行返回文本）'
  return SKIP_REASON_LABELS[c] ? `${SKIP_REASON_LABELS[c]}（${c}）` : c
}

export function toolExecState(span: TraceSpan | null | undefined, fallbackSkipped?: boolean): ToolExecState {
  if (!span) {
    return {
      statusKey: 'other', label: '未找到 Span', chipClass: 'muted',
      streamIcon: '·', streamIconClass: '', detail: '',
    }
  }
  const skipped = Boolean(span.meta?.skipped) || Boolean(fallbackSkipped)
  const code = typeof span.meta?.skip_reason === 'string' ? span.meta.skip_reason : ''
  if (skipped) {
    return {
      statusKey: 'skipped', label: '未执行', chipClass: 'muted',
      streamIcon: '⊘', streamIconClass: 'skip-txt',
      detail: skipReasonLabel(code),
    }
  }
  const st = span.status
  if (st === 'running') {
    return {
      statusKey: 'running', label: '运行中', chipClass: 'running',
      streamIcon: '●', streamIconClass: 'run-txt', detail: '',
    }
  }
  if (st === 'success') {
    return {
      statusKey: 'success', label: '成功', chipClass: 'success',
      streamIcon: '✓', streamIconClass: 'ok-txt', detail: '',
    }
  }
  if (st === 'interrupted') {
    return {
      statusKey: 'interrupted', label: '已中断', chipClass: 'failed',
      streamIcon: '✕', streamIconClass: 'err-txt', detail: '',
    }
  }
  if (st === 'failed') {
    return {
      statusKey: 'failed', label: '失败', chipClass: 'failed',
      streamIcon: '✕', streamIconClass: 'err-txt', detail: '',
    }
  }
  return {
    statusKey: 'other', label: st || '未知', chipClass: 'muted',
    streamIcon: '·', streamIconClass: '', detail: '',
  }
}

/** 工具参数完整性：区分真实参数对象 / 无参调用 / 孤儿补建占位 / 外置未加载 */
export function toolInputInfo(span: TraceSpan, metaOrOrphan: boolean, ioLoading: boolean): {
  recorded: boolean
  value: unknown
  label: string
} {
  if (metaOrOrphan) {
    return { recorded: false, value: null, label: '未记录调用参数（迟到结果补建的 Span，input={} 仅为占位）' }
  }
  if (span.input !== undefined && span.input !== null) {
    const keys = typeof span.input === 'object' && !Array.isArray(span.input)
      ? Object.keys(span.input as Record<string, unknown>)
      : []
    const label = typeof span.input === 'object' && !Array.isArray(span.input)
      ? (keys.length ? `${keys.length} 个参数键：${keys.join('、')}` : '空参数对象 {}（本次调用未传参数键）')
      : '非对象类型参数（原样记录）'
    return { recorded: true, value: span.input, label }
  }
  return {
    recorded: false,
    value: null,
    label: ioLoading ? '正在加载完整参数…' : '完整 input 未内联，尚未加载成功（不用 140 字 input_preview 冒充完整参数）',
  }
}

export function toolOutputInfo(span: TraceSpan, ioLoading: boolean): {
  recorded: boolean
  text: string
  charCount: number
  hasTruncateMarker: boolean
  label: string
} {
  if (span.output !== undefined && span.output !== null) {
    const text = typeof span.output === 'string' ? span.output : JSON.stringify(span.output, null, 2)
    const hasTruncate = text.includes('[已截断') || text.includes('...[truncated]') || text.includes('…(共 ')
    return {
      recorded: true,
      text,
      charCount: text.length,
      hasTruncateMarker: hasTruncate,
      label: hasTruncate ? '完整记录值（其中含运行时产生的截断标记）' : '完整记录值（Tool Span output）',
    }
  }
  return {
    recorded: false, text: '', charCount: 0, hasTruncateMarker: false,
    label: ioLoading ? '正在加载完整结果…' : (span.status === 'running' ? '工具运行中，尚未产出结果' : '完整 output 未内联或未记录（不用 140 字 output_preview 冒充完整结果）'),
  }
}

export interface ToolSchemaResolution {
  schema: TraceToolSchema | null
  sourceLabel: string
  /** 是否来自发起本次调用的那次 LLM 请求的 input.tools */
  exactCall: boolean
}

function readToolsFromLlmInput(inp: unknown, toolName: string): TraceToolSchema | null {
  if (!inp || typeof inp !== 'object') return null
  const tools = (inp as { tools?: unknown }).tools
  if (!Array.isArray(tools)) return null
  for (const raw of tools) {
    if (!raw || typeof raw !== 'object') continue
    const r = raw as Record<string, unknown>
    const fn = r.function && typeof r.function === 'object' ? (r.function as Record<string, unknown>) : r
    if (fn.name !== toolName) continue
    return {
      name: toolName,
      description: typeof fn.description === 'string' ? fn.description : '',
      parameters: fn.parameters && typeof fn.parameters === 'object'
        ? (fn.parameters as TraceToolSchema['parameters'])
        : {},
    }
  }
  return null
}

/** Schema 溯源优先级：发起该调用的 LLM Span 的 input.tools > bundle 汇总表 > 最近 LLM input.tools（兜底并明示） */
export function resolveToolSchemaWithSource(
  span: TraceSpan,
  requestSpanId: string | null | undefined,
  schemas: Record<string, TraceToolSchema>,
  allSpans: TraceSpan[],
): ToolSchemaResolution {
  const targetLlmId = requestSpanId || span.parent_id
  if (targetLlmId) {
    const llm = allSpans.find(s => s.span_id === targetLlmId)
    const hit = llm ? readToolsFromLlmInput(llm.input, span.name) : null
    if (hit) {
      return {
        schema: hit,
        sourceLabel: `发起该调用的 LLM 请求 input.tools（${targetLlmId}）`,
        exactCall: true,
      }
    }
  }
  const bundleHit = schemas?.[span.name]
  if (bundleHit) {
    return {
      schema: bundleHit,
      sourceLabel: '轨迹汇总 Schema（各轮 LLM tools 按名去重后的最新定义，非当轮精确快照）',
      exactCall: false,
    }
  }
  const fallback = twLookupToolSchema(span.name, {}, allSpans)
  return {
    schema: fallback,
    sourceLabel: fallback ? '兜底：最近一次含该工具定义的 LLM 请求 input.tools（非当轮精确快照）' : '',
    exactCall: false,
  }
}

export function toolResultStatusInfo(status: string | undefined, msg: { content_chars: number; output_chars: number } | null | undefined): {
  label: string
  chipClass: string
  detail: string
} {
  switch (status) {
    case 'verified_in_input':
      return {
        label: '逐字一致',
        chipClass: 'success',
        detail: `模型在后续 LLM input.messages 中收到的 role=tool content 与 Tool Span output 逐字一致（${msg?.content_chars ?? 0} 字符）`,
      }
    case 'modified_in_input':
      return {
        label: '模型侧已被改写/截断',
        chipClass: 'running',
        detail: `模型后续收到的 role=tool content 为 ${msg?.content_chars ?? 0} 字符，Tool Span output 为 ${msg?.output_chars ?? 0} 字符（头尾截断/压缩/归档等原因）`,
      }
    case 'no_later_llm':
      return {
        label: '未再发给模型',
        chipClass: 'muted',
        detail: '该工具之后没有新的 LLM 调用，模型未再读到这条工具结果',
      }
    case 'not_found_in_later_llm':
      return {
        label: '后续输入未找到',
        chipClass: 'muted',
        detail: '后续有 LLM 调用，但其 input.messages 中未找到该 tool_call_id 的 role=tool 消息（可能已被上下文压缩移除）',
      }
    default:
      return { label: '未下发核对', chipClass: 'muted', detail: '重启后端重新投影后可生成模型侧结果核对' }
  }
}
