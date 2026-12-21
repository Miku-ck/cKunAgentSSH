/**
 * 知识图谱视图共享的「选中 → 面板 / 右键菜单」接线。
 *
 * 平面视图与星图视图的面板语义必须一模一样（同一套 props、同一批动作、同一份
 * 选中→面板映射），分两份抄就会漂 —— 所以这里只留一份，两个视图都从这里取。
 * 坐标与形状仍归各视图自己：平面是力导向坐标，星图是簇布局坐标，本来就不同。
 *
 * 必须由调用方把 useKnowledgeGraph() 的返回值传进来（graph 参数）：composable 每调
 * 一次就是一份独立状态，这里不能再自己 new 一份。
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useKnowledgeGraphFocusStore } from '@/stores/knowledge-graph-focus'
import { useKnowledgeDocFocusStore } from '@/stores/knowledge-doc-focus'
import { useKnowledgeGraphSelectionStore } from '@/stores/knowledge-graph-selection'
import { useKnowledgeGraphSettingsStore } from '@/stores/knowledge-graph-settings'
import type { KgDocNode } from '@/api/knowledge-graph'
import type { KgContextMenuTarget } from '@/components/knowledge/KgNodeContextMenu.vue'
import type { useKnowledgeGraph } from './useKnowledgeGraph'

type KnowledgeGraph = ReturnType<typeof useKnowledgeGraph>

export function useKnowledgeGraphPanels(graph: KnowledgeGraph) {
  const {
    entityById, docById, folderById, containById,
    selectedId, loading, nameOf,
    load, applyEntity, selectNode, expandDoc, focusEntity, clearSelection,
  } = graph
  const kbFocus = useKnowledgeGraphFocusStore()
  const docFocus = useKnowledgeDocFocusStore()
  const settings = useKnowledgeGraphSettingsStore()

  /** 选中的是笔记节点 → 挂文档信息面板（看它提到的实体）；选中的是实体 → 实体详情面板；
   * 选中的是文件夹节点 → 文档面板的文件夹档（从属笔记清单，数据全在前端 containById） */
  const selectedDoc = computed(() => (selectedId.value ? (docById.value.get(selectedId.value) ?? null) : null))
  const selectedEntity = computed(() => (selectedId.value ? (entityById.value.get(selectedId.value) ?? null) : null))
  const selectedFolder = computed<{ id: string; name: string; docs: KgDocNode[] } | null>(() => {
    const id = selectedId.value
    if (!id) return null
    const folder = folderById.value.get(id)
    if (!folder) return null
    const docs: KgDocNode[] = []
    for (const c of containById.value.values()) {
      if (c.folderId !== id) continue
      const d = docById.value.get(c.docId)
      if (d) docs.push(d)
    }
    return { id: folder.id, name: folder.name || '未命名文件夹', docs }
  })

  /** 右键菜单：节点类型分档（文件夹 > 笔记 > 实体），doc 节点顺带带上所属文件夹 id */
  const menuTarget = ref<KgContextMenuTarget | null>(null)

  function openNodeMenu(id: string, clientX: number, clientY: number) {
    const kind: KgContextMenuTarget['kind'] = folderById.value.has(id)
      ? 'folder'
      : (docById.value.has(id) ? 'doc' : 'entity')
    const doc = docById.value.get(id)
    menuTarget.value = {
      id,
      kind,
      label: nameOf(id),
      x: clientX,
      y: clientY,
      folderId: kind === 'folder' ? id : (doc?.folder_id || undefined),
    }
  }

  const onMenuOpenDoc = () => {
    const t = menuTarget.value
    if (!t) return
    menuTarget.value = null
    clearSelection()
    docFocus.focus(t.id)
  }

  const onMenuExpandDoc = () => {
    const t = menuTarget.value
    if (!t) return
    menuTarget.value = null
    clearSelection()
    void expandDoc(t.id)
  }

  const onMenuFilterFolder = (folderId: string) => {
    settings.filterText = `folder:${folderId}`
  }

  const onMenuFilterName = (text: string) => {
    settings.filterText = text
  }

  const onMenuOpenEntity = () => {
    const t = menuTarget.value
    if (!t) return
    menuTarget.value = null
    void selectNode(t.id)
  }

  const onMenuClearFilter = () => {
    settings.filterText = ''
  }

  /** 实体面板的邻居跳转：邻居可能还没长进图里，走 focusEntity 先补 1 跳邻域 */
  const onNavigate = (id: string) => { void focusEntity(id) }

  /** 文档信息面板：点实体行 → 关面板再补 1 跳邻域并挂实体详情；「展开到图」走显式 expandDoc */
  function onPanelNavigate(id: string) {
    clearSelection()
    void focusEntity(id)
  }

  function expandSelectedDoc() {
    const id = selectedId.value
    if (!id || !selectedDoc.value) return
    clearSelection()
    void expandDoc(id)
  }

  /** 页头工具条调用：重新加载（统一图只有一种 load） */
  function reload() {
    void load()
  }

  /** 图谱页已挂载时，笺纸 chip 的聚焦请求直接生效；加载中交给 onMounted 处理 */
  watch(() => kbFocus.focusEntityId, (id) => {
    if (id && !loading.value) void focusEntity(id)
  })

  onMounted(() => {
    void load().then(() => {
      const id = kbFocus.focusEntityId
      if (id) void focusEntity(id)
    })
  })

  // 选中态汇总给页面壳层（检视列 / 左轨星表）；动作回调按当前挂载视图注册
  const selection = useKnowledgeGraphSelectionStore()
  watch([selectedId, selectedDoc, selectedEntity, selectedFolder], () => {
    selection.setSelection({
      id: selectedId.value ?? '',
      doc: selectedDoc.value,
      entity: selectedEntity.value,
      folder: selectedFolder.value,
    })
  }, { immediate: true })
  const selectionHandlers = {
    select: (id: string) => { void selectNode(id) },
    clear: clearSelection,
    focusEntity: (id: string) => { void focusEntity(id) },
    expandSelectedDoc,
    reload,
    nameOf,
  }
  selection.bindHandlers(selectionHandlers)
  onUnmounted(() => {
    if (selection.unbindHandlers(selectionHandlers)) {
      selection.setSelection({ id: '', doc: null, entity: null, folder: null })
    }
  })

  return {
    selectedDoc, selectedEntity, selectedFolder,
    menuTarget, openNodeMenu,
    onMenuOpenDoc, onMenuExpandDoc, onMenuFilterFolder, onMenuFilterName,
    onMenuOpenEntity, onMenuClearFilter,
    onNavigate, onPanelNavigate, expandSelectedDoc,
    reload, load, applyEntity, clearSelection,
  }
}
