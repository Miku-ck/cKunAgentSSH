import { beforeEach, describe, expect, it } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useKnowledgeDocFocusStore } from './knowledge-doc-focus'

describe('knowledge-doc-focus', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('focus 记录文档并递增导航序号', () => {
    const s = useKnowledgeDocFocusStore()
    s.focus('kd-1')
    s.focus('kd-2')
    expect(s.focusDocId).toBe('kd-2')
    expect(s.navSeq).toBe(2)
  })

  it('空 id 不产生导航', () => {
    const s = useKnowledgeDocFocusStore()
    s.focus('')
    expect(s.navSeq).toBe(0)
    expect(s.focusDocId).toBe('')
  })

  it('clear 只清文档，不动导航序号', () => {
    const s = useKnowledgeDocFocusStore()
    s.focus('kd-1')
    s.clear()
    expect(s.focusDocId).toBe('')
    expect(s.navSeq).toBe(1)
  })
})
