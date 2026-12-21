/**
 * 知识图谱选中态桥接：五档视图各自持有 useKnowledgeGraph 的独立状态，
 * 页面壳层的「检视」列与左轨星表需要同一份选中结果，所以在这里做单向汇总。
 *
 * 数据由各视图的 useKnowledgeGraphPanels 同步进来；动作回调（选中 / 清空 /
 * 展开 / 重载）由当前挂载的视图注册，页面壳层只调不实现，避免把画布逻辑
 * 复制到页面里。视图卸载即解绑，同一时刻只存在一份接线。
 */
import { ref } from 'vue'
import { defineStore } from 'pinia'
import type { KgDocNode, KgEntity } from '@/api/knowledge-graph'

interface KgFolderSelection {
  id: string
  name: string
  docs: KgDocNode[]
}

/** 实体星云模式没有走 entityById 表，检视列只拿得到 id 与显示名 */
interface KgEntitySummary {
  id: string
  name: string
}

interface KgSelectionSnapshot {
  id: string
  doc: KgDocNode | null
  entity: KgEntity | null
  folder: KgFolderSelection | null
}

interface KgSelectionHandlers {
  select: (id: string) => void
  clear: () => void
  focusEntity: (id: string) => void
  expandSelectedDoc: () => void
  reload: () => void
  nameOf: (id: string) => string
}

export const useKnowledgeGraphSelectionStore = defineStore('knowledge-graph-selection', () => {
  const selectedId = ref('')
  const selectedDoc = ref<KgDocNode | null>(null)
  const selectedEntity = ref<KgEntity | null>(null)
  const selectedFolder = ref<KgFolderSelection | null>(null)
  const entitySummary = ref<KgEntitySummary | null>(null)

  // 回调与命名解析是运行期接线，不进响应式状态，避免 Pinia 包装函数
  let handlers: KgSelectionHandlers | null = null
  let entityNameOf: ((id: string) => string) | null = null

  function setSelection(next: KgSelectionSnapshot): void {
    selectedId.value = next.id
    selectedDoc.value = next.doc
    selectedEntity.value = next.entity
    selectedFolder.value = next.folder
    // 图谱内选中会覆盖实体星云的临时选中
    if (next.id) entitySummary.value = null
  }

  /** 实体星云模式：只给 id 与显示名，详情由实体面板按 id 自取 */
  function setEntitySummary(next: KgEntitySummary | null): void {
    entitySummary.value = next
    if (!next) return
    selectedId.value = ''
    selectedDoc.value = null
    selectedEntity.value = null
    selectedFolder.value = null
  }

  function bindHandlers(next: KgSelectionHandlers): void {
    handlers = next
  }

  /** 只有当前绑定者才能解绑；返回是否真的解绑（切档时新视图可能已先挂上） */
  function unbindHandlers(owner: KgSelectionHandlers): boolean {
    if (handlers !== owner) return false
    handlers = null
    return true
  }

  function setEntityNameOf(fn: ((id: string) => string) | null): void {
    entityNameOf = fn
  }

  function select(id: string): void {
    handlers?.select(id)
  }

  function clear(): void {
    handlers?.clear()
  }

  function focusEntity(id: string): void {
    handlers?.focusEntity(id)
  }

  function expandSelectedDoc(): void {
    handlers?.expandSelectedDoc()
  }

  function reload(): void {
    handlers?.reload()
  }

  function nameOf(id: string): string {
    return entityNameOf?.(id) ?? handlers?.nameOf(id) ?? id
  }

  return {
    selectedId, selectedDoc, selectedEntity, selectedFolder, entitySummary,
    setSelection, setEntitySummary, bindHandlers, unbindHandlers, setEntityNameOf,
    select, clear, focusEntity, expandSelectedDoc, reload, nameOf,
  }
})
