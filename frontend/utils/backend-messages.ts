/**
 * 后端消息归一与对齐 — 纯逻辑层（无 store / 网络依赖，供 store 与测试共用）。
 *
 * 背景：会话切回空会话或修复被吞回复时，从后端转录回填本地会话；
 * 后端行 agent_trace 为 snake_case，需归一为前端 camelCase 的 agentTrace。
 */
import type { ModeMessage } from '@/types/chat'

/** 后端消息行：agent_trace 仍是 snake_case（与 chat.py 返回形状同源）。 */
export type BackendMessageRow = ModeMessage & { agent_trace?: ModeMessage['agentTrace'] }

/** 后端行 → 前端消息：agent_trace 归一为 camelCase 的 agentTrace（历史回填用）。 */
export function mapBackendRows(rows: readonly BackendMessageRow[]): ModeMessage[] {
  return rows.map(({ agent_trace, ...rest }) =>
    agent_trace
      ? { ...rest, agentTrace: agent_trace, ...(agent_trace.plan_intent ? { planIntent: true } : {}) }
      : rest)
}

function sameMessage(
  a: { role: string; content?: string },
  b: { role: string; content?: string },
): boolean {
  return a.role === b.role && (a.content ?? '') === (b.content ?? '')
}

/**
 * 把后端最新消息窗口与本地消息对齐，返回同一数组引用 = 「无变化」：
 * - 服务端尾部相对本地有新增 → 以本地尾消息为锚点定位，仅追加增量（保留本地对象与滚动位置）；
 * - 服务端窗口比本地长但对不齐锚点（历史上按旧窗口截断 / 内容有归一差异）→ 采用服务端窗口；
 * - 服务端等于或落后于本地（本地刚发完、后端尚未落库）→ 原样保留本地，绝不回滚。
 */
export function mergeBackendMessages(
  local: ModeMessage[],
  server: ModeMessage[],
): ModeMessage[] {
  if (server.length === 0) return local
  if (local.length === 0) return server
  const anchor = local.length - 1
  for (let j = server.length - 1; j >= 0; j--) {
    if (!sameMessage(server[j], local[anchor])) continue
    // 连前一条一起比，降低同文重复消息（如连发「继续」）误锚定的概率；
    // 服务端窗口截断导致 j-1 越界时不强求。
    if (anchor >= 1 && j >= 1 && !sameMessage(server[j - 1], local[anchor - 1])) continue
    if (j === server.length - 1) return local
    return [...local, ...server.slice(j + 1)]
  }
  return server.length > local.length ? server : local
}
