import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useKnowledgeGraphFocusStore } from './knowledge-graph-focus'

describe('knowledge-graph-focus', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('focus 记录实体并递增导航序号', () => {
    const s = useKnowledgeGraphFocusStore()
    s.focus('ke-1')
    s.focus('ke-2')
    expect(s.focusEntityId).toBe('ke-2')
    expect(s.navSeq).toBe(2)
  })

  it('空 id 不产生导航', () => {
    const s = useKnowledgeGraphFocusStore()
    s.focus('')
    expect(s.navSeq).toBe(0)
    expect(s.focusEntityId).toBe('')
  })

  it('clear 只清实体，不动导航序号', () => {
    const s = useKnowledgeGraphFocusStore()
    s.focus('ke-1')
    s.clear()
    expect(s.focusEntityId).toBe('')
    expect(s.navSeq).toBe(1)
  })
})
