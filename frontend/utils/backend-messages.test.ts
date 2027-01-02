/**
 * 后端消息归一与对齐纯逻辑回归。
 */
import { describe, expect, it } from 'vitest'
import { mapBackendRows, mergeBackendMessages } from '@/utils/backend-messages'
import type { ModeMessage } from '@/types/chat'

function msg(role: 'user' | 'assistant', content: string, id = ''): ModeMessage {
  return { id: id || `${role}-${content}`, role, content, created_at: '' }
}

describe('mapBackendRows', () => {
  it('agent_trace 归一为 agentTrace 且不再保留 snake_case 键', () => {
    const row = {
      ...msg('assistant', '后台回答', 'ba2'),
      agent_trace: { status: 'completed' } as never,
    }
    const [mapped] = mapBackendRows([row])
    expect(mapped.agentTrace).toEqual({ status: 'completed' })
    expect('agent_trace' in mapped).toBe(false)
  })

  it('agent_trace.plan_intent 透传为用户消息 planIntent 标记（历史 Plan badge）', () => {
    const row = {
      ...msg('user', '按步骤来', 'bu1'),
      agent_trace: { plan_intent: true } as never,
    }
    const [mapped] = mapBackendRows([row])
    expect(mapped.planIntent).toBe(true)
  })
})

describe('mergeBackendMessages', () => {
  it('本地尾消息命中锚点：只追加新增的消息', () => {
    const local = [msg('user', '帮我巡检', 'u1'), msg('assistant', '先看磁盘', 'a1')]
    const server = [
      msg('user', '帮我巡检', 'bu1'), msg('assistant', '先看磁盘', 'ba1'),
      msg('user', '再看内存', 'bu2'),
      msg('assistant', '内存正常', 'ba2'),
    ]
    const merged = mergeBackendMessages(local, server)
    expect(merged).not.toBe(local)
    expect(merged.map((m) => m.content)).toEqual([
      '帮我巡检', '先看磁盘', '再看内存', '内存正常',
    ])
    expect(merged[0]).toBe(local[0])  // 旧消息对象保持不动
  })

  it('服务端没有新消息 → 返回原数组引用（不写回）', () => {
    const local = [msg('user', '你好', 'u1'), msg('assistant', '你好呀', 'a1')]
    const server = [msg('user', '你好', 'bu1'), msg('assistant', '你好呀', 'ba1')]
    expect(mergeBackendMessages(local, server)).toBe(local)
  })

  it('服务端落后于本地（刚发完尚未落库）→ 绝不回滚本地', () => {
    const local = [msg('user', '你好', 'u1'), msg('assistant', '刚生成的回复', 'temp')]
    const server = [msg('user', '你好', 'bu1')]
    expect(mergeBackendMessages(local, server)).toBe(local)
  })

  it('服务端窗口更长但对不齐锚点 → 采用服务端窗口', () => {
    const local = [msg('user', '旧内容', 'u1')]
    const server = [
      msg('user', '更早的历史', 'b0'),
      msg('user', '帮我巡检', 'bu1'), msg('assistant', '后台回答', 'ba1'),
    ]
    expect(mergeBackendMessages(local, server)).toEqual(server)
  })

  it('本地为空直接采用服务端；服务端为空保持本地', () => {
    const server = [msg('user', 'x', 'b1')]
    expect(mergeBackendMessages([], server)).toEqual(server)
    const local = [msg('user', 'x', 'u1')]
    expect(mergeBackendMessages(local, [])).toBe(local)
  })

  it('同文重复消息按前一条一起校验锚点，避免锚错位置', () => {
    const local = [
      msg('user', '继续', 'u1'), msg('assistant', '好', 'a1'),
      msg('user', '继续', 'u2'),
    ]
    const server = [
      msg('user', '继续', 'b0'), msg('assistant', '好', 'b1'),
      msg('user', '继续', 'bu2'), msg('assistant', '第二轮完成', 'ba2'),
    ]
    const merged = mergeBackendMessages(local, server)
    expect(merged.map((m) => m.content)).toEqual(['继续', '好', '继续', '第二轮完成'])
  })
})
