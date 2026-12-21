import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { KgDocNode, KgEntity } from '@/api/knowledge-graph'
import { useKnowledgeGraphSelectionStore } from './knowledge-graph-selection'

const doc = { id: 'kd-1', title: '启动性能复盘' } as unknown as KgDocNode
const entity = { id: 'ke-1', name: 'Electron' } as unknown as KgEntity
const folder = { id: 'kf-1', name: '架构', docs: [doc] }

function makeHandlers() {
  return {
    select: vi.fn(),
    clear: vi.fn(),
    focusEntity: vi.fn(),
    expandSelectedDoc: vi.fn(),
    reload: vi.fn(),
    nameOf: vi.fn((id: string) => `name:${id}`),
  }
}

describe('knowledge-graph-selection', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('setSelection 同步选中对象；有 id 时清掉实体星云的临时摘要', () => {
    const s = useKnowledgeGraphSelectionStore()
    s.setEntitySummary({ id: 'ke-9', name: '临时实体' })
    s.setSelection({ id: 'kd-1', doc, entity: null, folder: null })
    expect(s.selectedId).toBe('kd-1')
    expect(s.selectedDoc).toEqual(doc)
    expect(s.entitySummary).toBeNull()
  })

  it('setEntitySummary 只保留实体摘要，清空文档 / 实体 / 文件夹选中', () => {
    const s = useKnowledgeGraphSelectionStore()
    s.setSelection({ id: 'kd-1', doc, entity, folder })
    s.setEntitySummary({ id: 'ke-9', name: '临时实体' })
    expect(s.entitySummary).toEqual({ id: 'ke-9', name: '临时实体' })
    expect(s.selectedId).toBe('')
    expect(s.selectedDoc).toBeNull()
    expect(s.selectedEntity).toBeNull()
    expect(s.selectedFolder).toBeNull()
  })

  it('动作回调委托给当前绑定的视图；非当前绑定者解绑不生效', () => {
    const s = useKnowledgeGraphSelectionStore()
    const a = makeHandlers()
    const b = makeHandlers()
    s.bindHandlers(a)
    s.select('kd-1')
    s.focusEntity('ke-1')
    s.expandSelectedDoc()
    s.reload()
    s.clear()
    expect(a.select).toHaveBeenCalledWith('kd-1')
    expect(a.focusEntity).toHaveBeenCalledWith('ke-1')
    expect(a.expandSelectedDoc).toHaveBeenCalledTimes(1)
    expect(a.reload).toHaveBeenCalledTimes(1)
    expect(a.clear).toHaveBeenCalledTimes(1)

    s.bindHandlers(b)
    expect(s.unbindHandlers(a)).toBe(false)
    s.select('kd-2')
    expect(b.select).toHaveBeenCalledWith('kd-2')
    expect(a.select).toHaveBeenCalledTimes(1)
    expect(s.unbindHandlers(b)).toBe(true)
    expect(s.unbindHandlers(b)).toBe(false)
  })

  it('nameOf 优先实体星云的解析，其次视图回调，最后回退原 id', () => {
    const s = useKnowledgeGraphSelectionStore()
    expect(s.nameOf('x')).toBe('x')
    const h = makeHandlers()
    s.bindHandlers(h)
    expect(s.nameOf('x')).toBe('name:x')
    s.setEntityNameOf(id => `entity:${id}`)
    expect(s.nameOf('x')).toBe('entity:x')
    s.setEntityNameOf(null)
    expect(s.nameOf('x')).toBe('name:x')
  })
})
