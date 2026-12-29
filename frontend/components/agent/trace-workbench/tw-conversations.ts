/**
 * 轨迹左栏「按历史会话聚合」纯逻辑层（与 Vue 解耦，供单测直接覆盖）。
 *
 * 背景：一次用户提问 = 一次独立 run（独立 trace_id），同一历史会话里多轮对话会产生
 * 多条 trace。直接平铺会让左栏出现「你好」「今天杭州天气」两张卡，而历史对话只有一张。
 * 这里按 conversation_id 聚合：一级条目与历史对话会话列表一一对应（同名 title、按最近
 * 活跃排序），组内保留各轮 run（按开始时间正序编号第 1..N 轮）供展开与中栏轮次切换。
 */

export interface TraceGroupSource {
  trace_id: string
  conversation_id?: string | null
  conversation_title?: string
  goal?: string
  final_output?: string
  status?: string
  start_ms: number
  duration_ms?: number
  tokens_in?: number
  tokens_out?: number
  tokens_reasoning?: number
}

export interface ConversationTraceGroup<T extends TraceGroupSource = TraceGroupSource> {
  /** 分组 key：有会话 id 用会话 id；无会话 id 的独立 run 用 `trace:<id>` 独立成组、绝不互并 */
  key: string
  /** 会话标题：优先现存会话 title，回退该会话第 1 轮目标 */
  title: string
  /** 组内轮次，按 start_ms 正序（第 1 轮在前） */
  runs: T[]
  /** 组内最新一轮（runs 末位），作为组代表状态与默认打开目标 */
  latest: T
  roundCount: number
  totalTokens: number
}

function runTokens(t: TraceGroupSource): number {
  return Number(t.tokens_in || 0) + Number(t.tokens_out || 0) + Number(t.tokens_reasoning || 0)
}

/** 无会话 id 的 trace 不允许并入其它组：统一转成稳定的独立 key */
export function conversationGroupKey(t: TraceGroupSource): string {
  const cid = String(t.conversation_id || '').trim()
  return cid || `trace:${t.trace_id}`
}

/**
 * 将平铺 trace 列表聚合为会话分组列表。
 * 组间按组内最新一轮 start_ms 倒序（与历史对话最近活跃排序一致）；组内按 start_ms 正序。
 */
export function buildConversationGroups<T extends TraceGroupSource>(items: readonly T[]): Array<ConversationTraceGroup<T>> {
  const buckets = new Map<string, T[]>()
  for (const item of items) {
    const key = conversationGroupKey(item)
    const arr = buckets.get(key)
    if (arr) arr.push(item)
    else buckets.set(key, [item])
  }

  const groups: Array<ConversationTraceGroup<T>> = []
  for (const [key, arr] of buckets) {
    const runs = [...arr].sort((a, b) =>
      (Number(a.start_ms || 0) - Number(b.start_ms || 0)) || a.trace_id.localeCompare(b.trace_id),
    )
    const latest = runs[runs.length - 1]
    // 同一组内 conversation_title 应一致；取最新的非空值，兜底首轮 goal
    const serverTitle = [...runs].reverse().map(r => String(r.conversation_title || '').trim()).find(Boolean) || ''
    const firstGoal = String(runs[0]?.goal || '').trim()
    const title = serverTitle || firstGoal || '未命名会话'
    groups.push({
      key,
      title,
      runs,
      latest,
      roundCount: runs.length,
      totalTokens: runs.reduce((acc, r) => acc + runTokens(r), 0),
    })
  }

  return groups.sort((a, b) =>
    (Number(b.latest.start_ms || 0) - Number(a.latest.start_ms || 0)) || a.key.localeCompare(b.key),
  )
}

/** 找到包含指定 trace_id 的分组（找不到时返回 undefined） */
export function findGroupByTraceId<T extends TraceGroupSource>(
  groups: ReadonlyArray<ConversationTraceGroup<T>>,
  traceId: string,
): ConversationTraceGroup<T> | undefined {
  if (!traceId) return undefined
  return groups.find(g => g.runs.some(r => r.trace_id === traceId))
}

/** 某 trace 在所属分组中的轮次序号（0 基；不在组内返回 -1） */
export function roundIndexOfTrace<T extends TraceGroupSource>(
  group: ConversationTraceGroup<T> | undefined,
  traceId: string,
): number {
  if (!group) return -1
  return group.runs.findIndex(r => r.trace_id === traceId)
}

/** 会话副标题：标题与最新目标不同时展示最新一轮提问预览，否则展示首问以来的轮次概览 */
export function conversationGroupSubtitle<T extends TraceGroupSource>(group: ConversationTraceGroup<T>): string {
  const latestGoal = String(group.latest.goal || '').trim()
  if (latestGoal && latestGoal !== group.title) return latestGoal
  const lastAssistant = String(group.latest.final_output || '').trim()
  if (lastAssistant) return lastAssistant.replace(/\s+/g, ' ')
  return group.roundCount > 1 ? `共 ${group.roundCount} 轮对话` : latestGoal || group.title
}
