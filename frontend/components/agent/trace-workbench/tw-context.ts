/**
 * 上下文消息检查器纯逻辑层。
 *
 * 真实性原则（拒绝作假）：
 * - 卡片原文只从 LLM Span 的 ctx_delta.items[ctx_id] 原位置读取，并校验与消息流展示文本的口径关系；
 * - 原文位置只通过真实 input.messages 逐条 / 逐段精确匹配证实，匹配不到就如实标注，绝不编造下标；
 * - 上下文本身无独立耗时，状态与耗时只取所属 Span / Run 的真实字段。
 */
import type { TraceCtxMeta, TraceSpan, TraceStreamItem } from '@/api/trace'
import { logWarn } from '@/utils/logger'

export type CtxRawStatus = 'verified' | 'loading' | 'missing' | 'mismatch' | 'unmatched'

/** 核对状态徽章语义（与 twBadgeKind 的 success / running / failed 同口径） */
export function ctxStatusKind(status: CtxRawStatus): 'success' | 'running' | 'failed' {
  if (status === 'verified') return 'success'
  if (status === 'loading') return 'running'
  return 'failed'
}


export interface CtxDeltaItem {
  kind: string
  text: string
  warn?: boolean
  /** 投影卡片所属的真实消息角色（system 或 user），非协议字段 */
  role?: string
}

export interface CtxDelta {
  items: CtxDeltaItem[]
  total_msgs: number
}

export interface CtxDeltaResolution {
  status: CtxRawStatus
  ctxId: number | null
  /** 真实 ctx_delta.items[ctx_id] 对象（核对通过时保证非空） */
  item: CtxDeltaItem | null
  reason: string
  totalItems: number | null
}

export interface CtxLocation {
  status: CtxRawStatus
  msgIndex: number | null
  role: string
  /** 在 input.messages[msgIndex] 按空行切段中的下标；整条消息匹配时为 null */
  segmentIndex: number | null
  /** 在 extractMessageText 文本中的字符偏移区间 [charStart, charEnd)，严格子串切片边界 */
  charStart: number | null
  charEnd: number | null
  matchMode: 'content' | 'segment' | null
  reason: string
}

export interface CtxOverviewStats {
  charCount: number
  lineCount: number
  firstLine: string
  firstLineTruncated: boolean
  isWarn: boolean
}

/** 与后端 stream._BRACKET_RE / _strip_bracket / _classify_context 同口径的展示文本推导 */
export function expectedCtxDisplay(rawText: string): string {
  const t = rawText.trim()
  if (t.startsWith('[相关记忆]') && t.includes('\n')) {
    return t.slice(t.indexOf('\n') + 1).trim() || t
  }
  const m = /^\[([^\]\n]{1,24})\]\s*/.exec(t)
  if (m) return t.slice(m[0].length).trim() || t
  return t
}

export function normalizeCtxId(it: TraceStreamItem | null | undefined): number | null {
  const v = it?.ctx_id
  return typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : null
}

/**
 * 是否为走上下文专属检查器的上下文行。
 * 收紧口径：必须带 ctx_id（来自 LLM input 的上下文段），排除「初始化系统提示词」（走系统视图）
 * 以及无 ctx_id 的审批挂起 / 等待澄清状态行（非上下文增量，回普通 Span 检查器）。
 */
export function isContextStreamItem(it: TraceStreamItem | null | undefined): boolean {
  return Boolean(
    it && it.kind === 'context' && it.why !== '初始化系统提示词' && normalizeCtxId(it) !== null,
  )
}

/** 消息流胶囊文案：上下文行统一标「上下文」，初始化系统提示词标「系统」 */
export function contextPillLabel(it: TraceStreamItem | null | undefined): string {
  if (it && it.why === '初始化系统提示词') return '系统'
  return '上下文'
}

function extractCtxDelta(span: TraceSpan | null | undefined): CtxDelta | null {
  const d = span?.ctx_delta
  if (!d || typeof d !== 'object') return null
  const rec = d as { items?: unknown }
  if (!Array.isArray(rec.items)) return null
  return d as CtxDelta
}

/** 从 ctx_delta.items[ctx_id] 读取真实卡片，并校验与消息流行展示文本的一致性 */
export function resolveCtxDelta(
  item: TraceStreamItem | null | undefined,
  span: TraceSpan | null | undefined,
  ioLoading: boolean,
): CtxDeltaResolution {
  const ctxId = normalizeCtxId(item)
  const base = { ctxId, item: null, totalItems: null }
  if (!item) return { ...base, status: 'missing', reason: '未选中上下文行' }
  if (ctxId === null) {
    return { ...base, status: 'missing', reason: '上下文行未携带有效 ctx_id' }
  }
  const delta = extractCtxDelta(span)
  if (!delta) {
    if (ioLoading) {
      return { ...base, status: 'loading', reason: '正在加载该 Span 的完整数据…' }
    }
    return {
      ...base, status: 'missing', totalItems: null,
      reason: '该 LLM Span 未记录 ctx_delta（旧格式轨迹或投影字段缺失）',
    }
  }
  if (ctxId >= delta.items.length) {
    return {
      ...base, status: 'missing', totalItems: delta.items.length,
      reason: `ctx_delta.items 实际共 ${delta.items.length} 张，下标 ${ctxId} 超出范围`,
    }
  }
  const raw = delta.items[ctxId]
  if (!raw || typeof raw !== 'object' || typeof raw.text !== 'string') {
    return {
      ...base, status: 'missing', totalItems: delta.items.length,
      reason: `ctx_delta.items[${ctxId}] 不是有效的上下文卡片对象`,
    }
  }
  const expectDisplay = expectedCtxDisplay(raw.text)
  const streamDisplay = (item.text || '').trim()
  if (expectDisplay !== streamDisplay) {
    return {
      ...base, status: 'mismatch', item: raw, totalItems: delta.items.length,
      reason: `ctx_delta.items[${ctxId}] 的展示口径与消息流行文本不一致（可能来自不同版本投影）`,
    }
  }
  return {
    ...base, status: 'verified', item: raw, totalItems: delta.items.length,
    reason: `已核对投影卡片 ctx_delta.items[${ctxId}]（去标签后与消息流展示文本一致；卡片本身非模型输入原对象）`,
  }
}

/** 与后端 stream._msg_text 同口径的文本提取 */
function extractMessageText(m: Record<string, unknown>): string {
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
  return c === undefined || c === null ? '' : String(c)
}

interface TextSegmentSpan {
  text: string
  start: number
  end: number
}

/** 按空行切分并保留每段在原文中的精确字符区间，保证 text.slice(start, end) 为原串严格子串 */
function splitSegmentsWithOffsets(text: string): TextSegmentSpan[] {
  const out: TextSegmentSpan[] = []
  const re = /\n\n+/g
  let cursor = 0
  let match: RegExpExecArray | null = re.exec(text)
  while (match !== null) {
    out.push({ text: text.slice(cursor, match.index), start: cursor, end: match.index })
    cursor = match.index + match[0].length
    match = re.exec(text)
  }
  out.push({ text: text.slice(cursor), start: cursor, end: text.length })
  return out
}

/** 在真实 input.messages 中逐条 / 逐段精确匹配卡片原文，定位其真实来源 */
export function verifyCtxInMessages(
  rawText: string,
  span: TraceSpan | null | undefined,
  ioLoading: boolean,
): CtxLocation {
  const fail = (status: CtxRawStatus, reason: string): CtxLocation => ({
    status, msgIndex: null, role: '', segmentIndex: null, charStart: null, charEnd: null, matchMode: null, reason,
  })
  const inp = span?.input
  const arr = Array.isArray(inp) ? inp : (inp && typeof inp === 'object' ? (inp as { messages?: unknown }).messages : null)
  if (!Array.isArray(arr)) {
    if (ioLoading) return fail('loading', '正在按需加载该 LLM Span 的完整 input…')
    return fail('missing', span?.input_blob_hash
      ? '完整 input 位于外置存储，当前尚未加载成功'
      : '该 LLM Span 未返回完整 input.messages')
  }
  const needle = rawText.trim()
  for (let i = 0; i < arr.length; i++) {
    const m = arr[i]
    if (!m || typeof m !== 'object' || Array.isArray(m)) continue
    const rec = m as Record<string, unknown>
    const text = extractMessageText(rec)
    const role = typeof rec.role === 'string' ? rec.role : ''
    if (text.trim() === needle) {
      return {
        status: 'verified', msgIndex: i, role, segmentIndex: null,
        charStart: 0, charEnd: text.length, matchMode: 'content',
        reason: `已核对：与 input.messages[${i}]（role=${role || '未记录'}）整条正文一致`,
      }
    }
    const segs = splitSegmentsWithOffsets(text)
    for (let k = 0; k < segs.length; k++) {
      if (segs[k].text.trim() === needle) {
        return {
          status: 'verified', msgIndex: i, role, segmentIndex: k,
          charStart: segs[k].start, charEnd: segs[k].end, matchMode: 'segment',
          reason: `已核对：位于 input.messages[${i}]（role=${role || '未记录'}）content 字符区间 [${segs[k].start}, ${segs[k].end})`,
        }
      }
    }
  }
  return fail('unmatched', `input.messages 共 ${arr.length} 条，未找到与卡片原文逐字一致的消息或段落`)
}

export interface CtxRawMessageResolution {
  status: CtxRawStatus
  /** input.messages[msgIndex] 处的真实原始消息对象（未增删任何字段） */
  message: Record<string, unknown> | null
  msgIndex: number | null
  role: string
  /** 段匹配时为本条在 content 中的严格子串切片；整条消息匹配时为 null（整条正文请读原对象 content） */
  segmentText: string | null
  segmentIndex: number | null
  segmentTotal: number | null
  charStart: number | null
  charEnd: number | null
  /** 该 message 提取出的完整 content 文本（整条匹配时本条原文即取它） */
  contentText: string | null
  reason: string
}

function readRawMessages(span: TraceSpan | null | undefined): unknown[] | null {
  const inp = span?.input
  const arr = Array.isArray(inp) ? inp : (inp && typeof inp === 'object' ? (inp as { messages?: unknown }).messages : null)
  return Array.isArray(arr) ? arr : null
}

/**
 * 为「原始内容」页解析模型真正收到的原始 message 对象与本条严格子串。
 * 只有定位核对 verified、且按原下标取回的对象仍存在、且切片与期望原文二次核对一致时才返回 verified；
 * 否则绝不返回 message 冒充原文。
 */
export function resolveCtxRawMessage(
  span: TraceSpan | null | undefined,
  loc: CtxLocation,
  expectedText: string,
  ioLoading: boolean,
): CtxRawMessageResolution {
  const fail = (status: CtxRawStatus, reason: string): CtxRawMessageResolution => ({
    status, message: null, msgIndex: loc.msgIndex, role: loc.role,
    segmentText: null, segmentIndex: loc.segmentIndex, segmentTotal: null,
    charStart: loc.charStart, charEnd: loc.charEnd, contentText: null, reason,
  })
  if (loc.status === 'loading') return fail('loading', loc.reason)
  if (loc.status !== 'verified' || loc.msgIndex === null) {
    return fail(loc.status === 'mismatch' ? 'mismatch' : 'unmatched', loc.reason || '未在 input.messages 中核对到本条原文位置')
  }
  const arr = readRawMessages(span)
  if (!arr) {
    return fail('loading', ioLoading ? '正在重新加载完整 input…' : '完整 input.messages 当前未加载，无法读取原始消息对象')
  }
  if (loc.msgIndex < 0 || loc.msgIndex >= arr.length) {
    return fail('missing', `input.messages 实际共 ${arr.length} 条，下标 ${loc.msgIndex} 越界`)
  }
  const raw = arr[loc.msgIndex]
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    return fail('mismatch', `input.messages[${loc.msgIndex}] 不是消息对象，拒绝构造替代 JSON`)
  }
  const rec = raw as Record<string, unknown>
  const role = typeof rec.role === 'string' ? rec.role : ''
  const fullText = extractMessageText(rec)
  const needle = expectedText.trim()
  if (fullText.trim() === needle) {
    return {
      status: 'verified', message: rec, msgIndex: loc.msgIndex, role,
      segmentText: null, segmentIndex: null, segmentTotal: splitSegmentsWithOffsets(fullText).length,
      charStart: 0, charEnd: fullText.length, contentText: fullText,
      reason: `已核对：input.messages[${loc.msgIndex}]（role=${role || '未记录'}）整条正文即为本条上下文`,
    }
  }
  if (loc.segmentIndex !== null) {
    const segs = splitSegmentsWithOffsets(fullText)
    const seg = segs[loc.segmentIndex]
    if (seg !== undefined && seg.start === loc.charStart && seg.end === loc.charEnd && seg.text.trim() === needle) {
      return {
        status: 'verified', message: rec, msgIndex: loc.msgIndex, role,
        segmentText: fullText.slice(seg.start, seg.end), segmentIndex: loc.segmentIndex, segmentTotal: segs.length,
        charStart: seg.start, charEnd: seg.end, contentText: fullText,
        reason: `已核对：本条上下文为 input.messages[${loc.msgIndex}]（role=${role || '未记录'}）content 的连续子串 [${seg.start}, ${seg.end})`,
      }
    }
    return fail('mismatch', `input.messages[${loc.msgIndex}] 偏移区间与期望原文不一致，拒绝展示为已核对`)
  }
  return fail('mismatch', '整消息与段落均未二次核对通过，拒绝展示为已核对')
}

export function buildContextOverview(
  text: string,
  rawItem: CtxDeltaItem | null,
  firstLineLimit = 96,
): CtxOverviewStats {
  const lineCount = text === '' ? 0 : text.split(/\r?\n/).length
  const firstLine = text.split(/\r?\n/, 1)[0] || ''
  const firstLineTruncated = firstLine.length > firstLineLimit
  return {
    charCount: text.length,
    lineCount,
    firstLine: firstLineTruncated ? firstLine.slice(0, firstLineLimit) : firstLine,
    firstLineTruncated,
    isWarn: Boolean(rawItem?.warn),
  }
}

/** 上下文 kind 中文名映射（key 与后端 agent_trace/context_meta.py 同源） */
export const CTX_KIND_LABELS: Record<string, string> = {
  'time-context': '时间上下文',
  'runtime-context': '运行环境上下文',
  memory: '记忆',
  skill: '技能',
  'task-context': '任务上下文',
  instruction: '指令段',
  'guard-policy': '护栏与策略',
  'runtime-guidance': '运行引导',
  'goal-check': '目标自检',
  clarification: '澄清回执',
  recovery: '断点恢复',
  compaction: '压缩与归档',
  unidentified: '未识别上下文',
}

export function ctxKindLabel(kind: string): string {
  return CTX_KIND_LABELS[kind] || kind || '未标注'
}

export function ctxFormLabel(form: string): string {
  if (form === 'snapshot') return '快照 snapshot'
  if (form === 'delta') return '增量 delta'
  return form || '未标注'
}

export function ctxMatchedByLabel(matchedBy: string): string {
  if (matchedBy === 'manifest') return 'system_prompt_manifest 偏移清单精确匹配'
  if (matchedBy === 'prefix') return '已核实的文本前缀规则匹配'
  return '未匹配到已知 manifest 段或前缀规则'
}

function isCtxMetaShape(v: unknown): v is TraceCtxMeta {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return false
  const r = v as Partial<TraceCtxMeta>
  return (
    typeof r.kind === 'string' && typeof r.form === 'string' &&
    typeof r.label === 'string' && typeof r.role === 'string' &&
    Array.isArray(r.sections) && (typeof r.origin === 'string' || r.origin === null) &&
    typeof r.matched_by === 'string' && typeof r.round === 'number'
  )
}

/**
 * 来源页「上下文描述 JSON」视图数据：只读后端下发的 item.ctx_meta 原对象序列化，
 * 前端绝不自行猜测补齐 kind / form / sections；旧投影未下发时 available=false 如实提示。
 */
export function ctxMetaDisplay(item: TraceStreamItem | null | undefined): {
  available: boolean
  meta: TraceCtxMeta | null
  json: string
  kindLabel: string
  formLabel: string
  matchedByLabel: string
} {
  const meta = item?.ctx_meta
  if (!isCtxMetaShape(meta)) {
    return {
      available: false, meta: null, json: '', kindLabel: '', formLabel: '', matchedByLabel: '',
    }
  }
  return {
    available: true,
    meta,
    json: stringifyCtxJson(meta),
    kindLabel: ctxKindLabel(meta.kind),
    formLabel: ctxFormLabel(meta.form),
    matchedByLabel: ctxMatchedByLabel(meta.matched_by),
  }
}

export function stringifyCtxJson(value: unknown): string {
  try {
    const s = JSON.stringify(value, null, 2)
    return s === undefined ? String(value) : s
  } catch (e) {
    logWarn('tw-context', '上下文 JSON 序列化失败', e)
    return String(value)
  }
}
