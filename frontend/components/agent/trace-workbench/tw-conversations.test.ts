import { describe, expect, it } from 'vitest'
import {
  buildConversationGroups, conversationGroupKey, conversationGroupSubtitle,
  findGroupByTraceId, roundIndexOfTrace,
  type TraceGroupSource,
} from './tw-conversations'

function t(partial: Partial<TraceGroupSource> & { trace_id: string }): TraceGroupSource {
  return {
    conversation_id: '', goal: '', status: 'success',
    start_ms: 0, duration_ms: 100, tokens_in: 10, tokens_out: 5, tokens_reasoning: 0,
    ...partial,
  }
}

describe('tw-conversations 轨迹按历史会话聚合', () => {
  it('同一历史对话的多轮 run 合并为一个会话条目，标题取会话 title、轮次按时间正序', () => {
    // 复刻用户截图：会话 title='你好'，两轮 goal 分别为「你好」「今天杭州天气」，列表按时间倒序传入
    const groups = buildConversationGroups([
      t({ trace_id: 'r2', conversation_id: 'c1', conversation_title: '你好', goal: '今天杭州天气', start_ms: 200, tokens_in: 28000, duration_ms: 19200 }),
      t({ trace_id: 'r1', conversation_id: 'c1', conversation_title: '你好', goal: '你好', start_ms: 100, tokens_in: 300, duration_ms: 2290 }),
    ])
    expect(groups).toHaveLength(1)
    expect(groups[0].title).toBe('你好')
    expect(groups[0].roundCount).toBe(2)
    expect(groups[0].runs.map(r => r.trace_id)).toEqual(['r1', 'r2'])
    expect(groups[0].latest.trace_id).toBe('r2')
    expect(groups[0].totalTokens).toBe((28000 + 5) + (300 + 5))
    expect(conversationGroupSubtitle(groups[0])).toBe('今天杭州天气')
  })

  it('组间按最近一轮活跃时间倒序，不同会话互不合并；无会话 id 的独立 run 各自成组', () => {
    const groups = buildConversationGroups([
      t({ trace_id: 'a1', conversation_id: 'ca', conversation_title: '会话A', goal: 'A1', start_ms: 100 }),
      t({ trace_id: 'b1', conversation_id: 'cb', conversation_title: '会话B', goal: 'B1', start_ms: 150 }),
      t({ trace_id: 'a2', conversation_id: 'ca', conversation_title: '会话A', goal: 'A2', start_ms: 300 }),
      t({ trace_id: 'free1', conversation_id: '', goal: '独立1', start_ms: 400 }),
      t({ trace_id: 'free2', conversation_id: '', goal: '独立2', start_ms: 500 }),
    ])
    expect(groups.map(g => g.key)).toEqual(['trace:free2', 'trace:free1', 'ca', 'cb'])
    const ga = groups.find(g => g.key === 'ca')!
    expect(ga.runs.map(r => r.goal)).toEqual(['A1', 'A2'])
    expect(ga.latest.goal).toBe('A2')
  })

  it('会话 title 为空或会话已删除时回退首轮 goal；同文本第 1 轮标题与最新目标相同则回退回复摘要', () => {
    const orphan = buildConversationGroups([
      t({ trace_id: 'o2', conversation_id: 'gone', conversation_title: '', goal: '第二轮提问', start_ms: 20 }),
      t({ trace_id: 'o1', conversation_id: 'gone', conversation_title: '', goal: '首轮提问', start_ms: 10 }),
    ])
    expect(orphan[0].title).toBe('首轮提问')
    expect(conversationGroupSubtitle(orphan[0])).toBe('第二轮提问')

    const same = buildConversationGroups([
      t({ trace_id: 's2', conversation_id: 'cs', conversation_title: '你好', goal: '你好', final_output: '你好！有什么可以帮你？', start_ms: 20 }),
      t({ trace_id: 's1', conversation_id: 'cs', conversation_title: '你好', goal: '你好', start_ms: 10 }),
    ])
    expect(conversationGroupSubtitle(same[0])).toBe('你好！有什么可以帮你？')
  })

  it('findGroupByTraceId / roundIndexOfTrace 定位选中轮次，未命中安全返回', () => {
    const groups = buildConversationGroups([
      t({ trace_id: 'r1', conversation_id: 'c1', start_ms: 1 }),
      t({ trace_id: 'r2', conversation_id: 'c1', start_ms: 2 }),
    ])
    expect(findGroupByTraceId(groups, 'r2')?.key).toBe('c1')
    expect(roundIndexOfTrace(groups[0], 'r2')).toBe(1)
    expect(roundIndexOfTrace(groups[0], 'nope')).toBe(-1)
    expect(findGroupByTraceId(groups, '')).toBeUndefined()
    expect(conversationGroupKey(t({ trace_id: 'x', conversation_id: '' }))).toBe('trace:x')
  })
})
