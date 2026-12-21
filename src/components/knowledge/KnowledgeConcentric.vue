<template>
  <div ref="stageRef" class="kgc">
    <svg
      ref="svgRef"
      class="kgc-svg"
      :class="{ 'is-panning': dragging }"
      :style="{ '--kg-text-opacity': settings.textFactor }"
      role="img"
      aria-label="知识图谱 同心圆视图"
      @wheel.prevent="onWheel"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="onPointerUp"
      @pointerleave="onPointerLeave"
    >
      <g :transform="`translate(${cx} ${cy}) scale(${zoom}) translate(${pan.x} ${pan.y})`">
        <line
          v-for="e in edgeMarks"
          :key="e.id"
          class="kgc-edge"
          :class="e.cls"
          :x1="e.x1"
          :y1="e.y1"
          :x2="e.x2"
          :y2="e.y2"
        />
        <g
          v-for="n in nodeMarks"
          :key="n.id"
          class="kgc-node"
          :class="n.cls"
          :transform="`translate(${n.x} ${n.y})`"
          @pointerdown.stop="onNodeDown(n.id)"
          @pointerenter="hoverId = n.id"
          @pointerleave="hoverId = ''"
          @contextmenu.prevent.stop="onNodeContextMenu($event, n)"
        >
          <circle class="kgc-halo" :r="n.r * 2.2" />
          <circle class="kgc-body" :r="n.r" />
          <circle class="kgc-core" :r="n.r * 0.42" />
          <text
            v-if="n.labelShown"
            :x="n.lx"
            :y="n.ly"
            :text-anchor="n.anchor"
          >{{ n.label }}</text>
        </g>
      </g>
    </svg>

    <div v-if="!hasNodes" class="kgc-empty">
      <p class="kgc-empty-title">{{ emptyTitle }}</p>
      <p v-if="emptySub" class="kgc-empty-sub">{{ emptySub }}</p>
    </div>

    <!-- 详情面板：与平面 / 星图 / 径向树同一套（useKnowledgeGraphPanels），形态统一贴右竖向 -->
    <KnowledgeDocPanel
      v-if="!embedded && selectedDoc"
      :doc="selectedDoc"
      placement="side"
      @close="clearSelection"
      @navigate="onPanelNavigate"
      @expand="expandSelectedDoc"
    />
    <KnowledgeDocPanel
      v-else-if="!embedded && selectedFolder"
      :folder="selectedFolder"
      placement="side"
      @close="clearSelection"
      @navigate-doc="locateNode"
    />
    <KnowledgeEntityPanel
      v-if="!embedded && !selectedDoc && !selectedFolder && selectedEntity"
      :entity-id="selectedEntity.id"
      :name-of="nameOf"
      placement="side"
      @close="clearSelection"
      @changed="reload"
      @navigate="onNavigate"
      @renamed="applyEntity"
    />

    <KgNodeContextMenu
      v-if="menuTarget"
      :target="menuTarget"
      @close="menuTarget = null"
      @open-doc="onMenuOpenDoc"
      @expand-doc="onMenuExpandDoc"
      @filter-folder="onMenuFilterFolder"
      @filter-name="onMenuFilterName"
      @open-entity="onMenuOpenEntity"
      @clear-filter="onMenuClearFilter"
    />
  </div>
</template>

<script setup lang="ts">
/**
 * 知识图谱同心圆视图（四档之一，与平面 / 星图 / 径向树并列）。
 *
 * 语义：虚根居中，文件夹与笔记按**度数**分环 —— 子文档最多的 hub 落内圈，
 * 叶子落外圈，「哪个文件夹大」是这一档的第一读数（几何在
 * utils/knowledge-concentric-core.ts，纯函数 + 单测，组件不自己算力）。
 * 点节点 = 选中、弹详情面板并高亮它的 1 跳邻居（选中接线复用 useKnowledgeGraphPanels，
 * 与平面 / 星图 / 径向树同一份、形态统一贴右竖向；邻居高亮不是径向树的祖先路径）。
 * 筛选复用 composable 的 matchedIds；数据契约与 expose 与其他视图同名同型。
 */
import { computed, ref } from 'vue'
import { useKnowledgeGraph } from '../../composables/useKnowledgeGraph'
import { useKnowledgeGraphPanels } from '../../composables/useKnowledgeGraphPanels'
import { useOrbitViewport } from '../../composables/useOrbitViewport'
import { KG_EMPTY_LOADING, KG_EMPTY_SUB, KG_EMPTY_TITLE } from '../../composables/knowledge-graph/empty-copy'
import { useKnowledgeGraphSettingsStore } from '@/stores/knowledge-graph-settings'
import { layoutConcentric } from '@/utils/knowledge-concentric-core'
import KnowledgeDocPanel from './KnowledgeDocPanel.vue'
import KnowledgeEntityPanel from './KnowledgeEntityPanel.vue'
import KgNodeContextMenu from './KgNodeContextMenu.vue'

/** 嵌入页面壳层时面板由壳层的检视列统一承载，视图自身不再叠弹窗 */
defineProps<{ embedded?: boolean }>()

/** 期望最外环参考半径：核心据此折算首环半径与环间距，实际只外扩不压缩 */
const CONCENTRIC_R = 340
/** 节点超过它只给 hover / 选中 / 命中项贴标签，否则整屏文字互相压住 */
const DENSE_LABELS = 120

// 视图坐标全由布局纯函数给定，不跑用不上的物理循环
const graph = useKnowledgeGraph({ physics: false })
const {
  folderById, docById,
  loading, error, selectedId,
  nameOf, matchedIds, matchCount, graphCounts, nodeDirectory,
  load, selectNode, clearSelection, applyEntity,
} = graph
/** 详情面板 / 选中接线与平面、星图共用一份（见 composable 头注），四档视图语义不漂 */
const {
  selectedDoc, selectedEntity, selectedFolder,
  menuTarget, openNodeMenu,
  onPanelNavigate, expandSelectedDoc, onNavigate, reload,
  onMenuOpenDoc, onMenuExpandDoc, onMenuFilterFolder, onMenuFilterName,
  onMenuOpenEntity, onMenuClearFilter,
} = useKnowledgeGraphPanels(graph)
const settings = useKnowledgeGraphSettingsStore()

// ---- 布局：纯函数产出节点与边，组件只画 ----

const concentric = computed(() =>
  layoutConcentric(
    [...folderById.value.values()].map(f => ({ id: f.id, name: f.name })),
    [...docById.value.values()].map(d => ({ id: d.id, folderId: d.folder_id })),
    nameOf,
    CONCENTRIC_R,
  ))

const posById = computed(() => new Map(concentric.value.nodes.map(n => [n.id, n])))

const hasNodes = computed(() => concentric.value.docCount > 0 || folderById.value.size > 0)

const emptyTitle = computed(() => {
  if (error.value) return error.value
  if (loading.value) return KG_EMPTY_LOADING
  return KG_EMPTY_TITLE
})
/** 副句只在「真空」时给行动指引；加载中 / 报错保持单行，不叠无关文案 */
const emptySub = computed(() => (error.value || loading.value ? '' : KG_EMPTY_SUB))

// ---- 选中与筛选高亮 ----

/** 选中态唯一来源是 graph.selectedId（面板与四档视图共用），本地不再存第二份 */
const activeId = computed(() => selectedId.value ?? '')
const hoverId = ref('')

/** 1 跳邻居：与平面/星图同口径 —— 选中节点 + 与它相连的边两端 */
const neighborIds = computed<Set<string>>(() => {
  const set = new Set<string>()
  const seed = activeId.value || hoverId.value
  if (!seed) return set
  for (const e of concentric.value.edges) {
    if (e.source === seed) set.add(e.target)
    if (e.target === seed) set.add(e.source)
  }
  return set
})

interface EdgeMark {
  id: string
  x1: number
  y1: number
  x2: number
  y2: number
  cls: string
}

const edgeMarks = computed<EdgeMark[]>(() => {
  const matched = matchedIds.value
  const out: EdgeMark[] = []
  for (const e of concentric.value.edges) {
    const a = posById.value.get(e.source)
    const b = posById.value.get(e.target)
    if (!a || !b) continue
    const hot = neighborIds.value.has(e.source) && neighborIds.value.has(e.target)
    const dim = !!matched && !matched.has(e.source) && !matched.has(e.target)
    out.push({
      id: `${e.source}->${e.target}`,
      x1: a.x, y1: a.y, x2: b.x, y2: b.y,
      cls: [hot ? 'is-path' : '', dim ? 'is-dim' : ''].filter(Boolean).join(' '),
    })
  }
  return out
})

interface NodeMark {
  id: string
  x: number
  y: number
  r: number
  cls: string
  label: string
  labelShown: boolean
  lx: number
  ly: number
  anchor: 'start' | 'middle' | 'end'
}

const nodeMarks = computed<NodeMark[]>(() => {
  const matched = matchedIds.value
  const dense = concentric.value.nodes.length > DENSE_LABELS
  const size = settings.sizeFactor
  const out: NodeMark[] = []
  for (const n of concentric.value.nodes) {
    const isHover = n.id === hoverId.value
    const isActive = n.id === activeId.value
    const near = neighborIds.value.has(n.id)
    const dim = !!matched && !matched.has(n.id) && n.kind !== 'root'
    const labelShown = !dense || isHover || isActive || (!!matched && matched.has(n.id))
    const r = (n.kind === 'root' ? 12 : n.kind === 'folder' ? 8 : 5) * size
    // 标签沿径向外推：右半场左对齐、左半场右对齐；虚根落在正下方
    const ux = n.ring < 0 ? 0 : Math.cos(n.angle)
    const uy = n.ring < 0 ? 1 : Math.sin(n.angle)
    out.push({
      id: n.id,
      x: n.x, y: n.y,
      r,
      cls: [
        `is-${n.kind}`,
        isActive ? 'is-active' : '',
        isHover ? 'is-hover' : '',
        !isActive && near ? 'is-near' : '',
        dim ? 'is-dim' : '',
      ].filter(Boolean).join(' '),
      label: n.label,
      labelShown,
      lx: n.ring < 0 ? 0 : ux * (r + 6),
      ly: n.ring < 0 ? r + 14 : uy * (r + 6) + 4,
      anchor: n.ring < 0 ? 'middle' : (ux >= 0 ? 'start' : 'end'),
    })
  }
  return out
})

// ---- 视口：缩放 / 平移 / 复位（共享 useOrbitViewport，与径向树同一份行为） ----

const {
  stageRef, svgRef, zoom, pan, dragging, cx, cy,
  onWheel, onPointerDown, onPointerMove, onPointerUp, onPointerLeave,
  resetView, centerOn,
} = useOrbitViewport({
  radius: () => concentric.value.radius,
  onBlankClick: clearSelection,
  onEscape: clearSelection,
  onLeave: () => { hoverId.value = '' },
})

function onNodeDown(id: string): void {
  // 选中与详情面板同源：再点同一节点 = 取消选中并关面板，行为对齐平面 / 星图
  if (activeId.value === id) clearSelection()
  else selectNode(id)
}

function onNodeContextMenu(e: MouseEvent, n: NodeMark): void {
  openNodeMenu(n.id, e.clientX, e.clientY)
}

// ---- 页头契约：导航定位 / 复位 / 重载，与其他视图同名同型 ----

/** 面板清单行导航 / 页头定位共用：选中该节点并把它平移到舞台中心 */
function locateNode(id: string): void {
  const n = posById.value.get(id)
  if (!n) return
  selectNode(id)
  centerOn(n.x, n.y)
}

/** 图谱节点导航的同心圆定位：选中该节点并把节点平移到舞台中心 */
function focusNode(id: string): void {
  locateNode(id)
}

defineExpose({
  reload: () => void load(),
  resetView,
  nodeDirectory, graphCounts, matchCount, focusNode,
})
</script>

<style scoped src="./knowledge-concentric.css"></style>
