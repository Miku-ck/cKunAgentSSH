/**
 * 用户消息检查器纯逻辑层。
 *
 * 真实性原则（拒绝作假）：
 * - 原始 message 只从 LLM Span 的 input.messages[msg_index] 原位置读取，并核对 role 与正文一致；
 * - 核对不过 / 未加载 / 下标缺失时如实返回对应状态，绝不重造对象冒充「原始内容」；
 * - 来源页只写可直接核实的字段与文本比对结果，不把位置推测包装成确定来源。
 */
import type { TraceStreamItem, TraceSpan } from '@/api/trace'
import { logWarn } from '@/utils/logger'

export type UserRawStatus = 'verified' | 'loading' | 'missing' | 'mismatch'

/** 概述页核对状态徽章语义（与 twBadgeKind 的 success / running / failed 同口径） */
export function userRawStatusKind(status: UserRawStatus): 'success' | 'running' | 'failed' {
  if (status === 'verified') return 'success'
  if (status === 'loading') return 'running'
  return 'failed'
}

export interface UserRawResolution {
  status: UserRawStatus
  msgIndex: number | null
  rawMessage: Record<string, unknown> | null
  /** 原始对象提取出的正文（仅 verified 时保证已核对；未核实时为空串，调用方自行决定回退展示） */
  rawText: string
  /** raw.role 实测字符串（未取到对象时为 ''） */
  rawRole: string
  /** 面向用户展示的事实原因说明 */
  reason: string
  /** messages 数组真实长度（未取到数组时为 null） */
  messagesLength: number | null
}

/** 与后端 stream._msg_text 完全同口径的文本提取 */
export function extractUserMessageText(m: Record<string, unknown>): string {
  const c = m.content
  if (typeof c === 'string') return c
  if (Array.isArray(c)) {
    const parts: string[] = []
    for (const p of c) {
      if (!p || typeof p !== 'object') continue
      const rec = p as Record<string, unknown>
      if (rec.type === undefined || rec.type === null || rec.type === 'text') {
        const t = rec.text === undefined || rec.text === null ? '' : String(rec.text)
        if (t) parts.push(t)
      }
    }
    return parts.join('\n')
  }
  if (c === undefined || c === null) return ''
  return String(c)
}

/** content 数组中非纯文本块（如 image_url 等）的真实数量，防止多模态内容被静默忽略 */
export function countNonTextBlocks(m: Record<string, unknown> | null): number {
  if (!m || !Array.isArray(m.content)) return 0
  let n = 0
  for (const p of m.content) {
    if (!p || typeof p !== 'object') {
      n++
      continue
    }
    const t = (p as Record<string, unknown>).type
    if (t !== undefined && t !== null && t !== 'text') n++
  }
  return n
}

export function isUserStreamItem(it: TraceStreamItem | null | undefined): boolean {
  return Boolean(it && it.kind === 'user')
}

export function normalizeMsgIndex(it: TraceStreamItem | null | undefined): number | null {
  const v = it?.msg_index
  return typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : null
}

function extractMessagesArray(input: unknown): unknown[] | null {
  if (Array.isArray(input)) return input
  if (input && typeof input === 'object') {
    const msgs = (input as { messages?: unknown }).messages
    if (Array.isArray(msgs)) return msgs
  }
  return null
}

export function resolveUserRawMessage(
  item: TraceStreamItem | null | undefined,
  span: TraceSpan | null | undefined,
  ioLoading: boolean,
): UserRawResolution {
  const msgIndex = normalizeMsgIndex(item)
  const base = { msgIndex, rawMessage: null, rawText: '', rawRole: '' }

  if (!item) {
    return { ...base, status: 'missing', reason: '未选中用户消息行', messagesLength: null }
  }
  if (msgIndex === null) {
    return {
      ...base, status: 'missing', messagesLength: null,
      reason: '消息流行未携带有效的 msg_index（可能是尚未刷新的旧页面缓存投影）',
    }
  }

  const arr = extractMessagesArray(span?.input)
  if (!arr) {
    if (ioLoading) {
      return {
        ...base, status: 'loading', messagesLength: null,
        reason: '正在按需加载该 LLM Span 的完整 input…',
      }
    }
    const hasBlob = Boolean(span?.input_blob_hash)
    return {
      ...base, status: 'missing', messagesLength: null,
      reason: hasBlob
        ? '该 LLM Span 的完整 input 位于外置存储，当前尚未加载成功'
        : (span?.input === null || span?.input === undefined)
          ? '该 LLM Span 未返回完整 input'
          : '该 Span 的 input 中不存在 messages 数组',
    }
  }

  if (msgIndex >= arr.length) {
    return {
      ...base, status: 'missing', messagesLength: arr.length,
      reason: `input.messages 实际共 ${arr.length} 条，下标 ${msgIndex} 超出范围`,
    }
  }
  const cand = arr[msgIndex]
  if (!cand || typeof cand !== 'object' || Array.isArray(cand)) {
    return {
      ...base, status: 'missing', messagesLength: arr.length,
      reason: `input.messages[${msgIndex}] 不是消息对象`,
    }
  }

  const rec = cand as Record<string, unknown>
  const rawText = extractUserMessageText(rec)
  const rawRole = typeof rec.role === 'string' ? rec.role : ''
  // 后端 stream.py 下发 text 前做了 .strip()；rawText.trim() 与流文本相等才算核对一致
  if (rawRole !== 'user') {
    return {
      status: 'mismatch', msgIndex, rawMessage: rec, rawText, rawRole, messagesLength: arr.length,
      reason: `input.messages[${msgIndex}] 的 role 实测为 ${JSON.stringify(rawRole)}（非 "user"），与投影归类不一致`,
    }
  }
  if (rawText.trim() !== (item.text || '')) {
    return {
      status: 'mismatch', msgIndex, rawMessage: rec, rawText, rawRole, messagesLength: arr.length,
      reason: `input.messages[${msgIndex}] 的正文与消息流行文本不一致（Span 内容可能已变化或下标失配）`,
    }
  }

  return {
    status: 'verified', msgIndex, rawMessage: rec, rawText, rawRole, messagesLength: arr.length,
    reason: `已核对 ${span?.span_id || ''} 的 input.messages[${msgIndex}]：role="user" 且正文一致`,
  }
}

export interface UserGoalRelation {
  matched: boolean | null
  label: string
  goalText: string
}

/** 只陈述文本比对事实，不把文本差异脑补成某种来源类型 */
export function compareWithTraceGoal(text: string, goal: string | null | undefined): UserGoalRelation {
  const g = (goal || '').trim()
  if (!g) {
    return { matched: null, label: 'trace.goal 未记录或为空，无法做文本对照', goalText: '' }
  }
  if (text.trim() === g) {
    return { matched: true, label: '与本 run 的 trace.goal 去首尾空白后文本完全一致', goalText: goal || '' }
  }
  return { matched: false, label: '与本 run 的 trace.goal 文本不一致（差异原因不作推测）', goalText: goal || '' }
}

export function stringifyRawJson(value: unknown): string {
  try {
    const s = JSON.stringify(value, null, 2)
    return s === undefined ? String(value) : s
  } catch (e) {
    logWarn('tw-user', '原始消息 JSON 序列化失败', e)
    return String(value)
  }
}

export interface UserOverviewStats {
  charCount: number
  lineCount: number
  firstLine: string
  firstLineTruncated: boolean
  /** 非文本 content 块实测数；未取到原始 message 对象时为 null（不伪装成 0） */
  nonTextBlocks: number | null
}

/** 概述页统计：全部从真实文本 / 真实原始对象计算，绝不估算 token 或猜测来源 */
export function buildUserOverview(
  text: string,
  rawMessage: Record<string, unknown> | null,
  firstLineLimit = 96,
): UserOverviewStats {
  const lineCount = text === '' ? 0 : text.split(/\r?\n/).length
  const firstLine = text.split(/\r?\n/, 1)[0] || ''
  const firstLineTruncated = firstLine.length > firstLineLimit
  return {
    charCount: text.length,
    lineCount,
    firstLine: firstLineTruncated ? firstLine.slice(0, firstLineLimit) : firstLine,
    firstLineTruncated,
    nonTextBlocks: rawMessage ? countNonTextBlocks(rawMessage) : null,
  }
}
