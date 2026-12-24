<template>
  <div ref="stageRef" class="kgr">
    <svg
      ref="svgRef"
      class="kgr-svg"
      :class="{ 'is-panning': dragging }"
      :style="{ '--kg-text-opacity': settings.textFactor }"
      role="img"
      aria-label="知识图谱 径向树视图"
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
          class="kgr-edge"
          :class="e.cls"
          :x1="e.x1"
          :y1="e.y1"
          :x2="e.x2"
          :y2="e.y2"
        />
        <g
          v-for="n in nodeMarks"
          :key="n.id"
          class="kgr-node"
          :class="n.cls"
          :transform="`translate(${n.x} ${n.y})`"
          @pointerdown.stop="onNodeDown(n.id)"
          @pointerenter="hoverId = n.id"
          @pointerleave="hoverId = ''"
          @contextmenu.prevent.stop="onNodeContextMenu($event, n)"
        >
          <circle class="kgr-halo" :r="n.r * 2.2" />
          <circle class="kgr-body" :r="n.r" />
          <circle class="kgr-core" :r="n.r * 0.42" />
          <text
            v-if="n.labelShown"
            :x="n.lx"
            :y="n.ly"
            :text-anchor="n.anchor"
          >{{ n.label }}</text>
        </g>
      </g>
    </svg>

    <div v-if="!hasNodes" class="kgr-empty">
      <p class="kgr-empty-title">{{ emptyTitle }}</p>
      <p v-if="emptySub" class="kgr-empty-sub">{{ emptySub }}</p>
    </div>

    <!-- 详情面板：与平面 / 星图 / 同心圆同一套（useKnowledgeGraphPanels），形态统一贴右竖向 -->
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
 * 知识图谱径向树视图（四档之一，与平面 / 星图 / 同心圆并列）。
 *
 * 语义：虚根「知识库」居中 → 文件夹内环 → 笔记外环。角度按叶子数比例分配
 * （几何在 utils/knowledge-radial-core.ts，纯函数 + 单测，组件不自己算力）。
 * 面板接线复用 useKnowledgeGraphPanels（与平面 / 星图 / 同心圆同一份，形态统一贴右
 * 竖向）；点节点 = 选中、弹详情面板并高亮「根 → 该节点」的整条分支，
 * 导航定位 = 分支居中 + 选中。筛选复用 composable 的 matchedIds，
 * 与平面/星图同一份口径，不在这里重写匹配判据。
 *
 * 数据契约与 KnowledgeGraphView / KnowledgeStarGraph 平级：同一份
 * useKnowledgeGraph 实例状态（per-instance），expose 同名同型
 * （nodeDirectory / graphCounts / matchCount / reload / resetView / focusNode），
 * 页头的图谱节点导航与计数对三种视图无差别可用。
 */
import { computed, ref } from 'vue'
import { useKnowledgeGraph } from '../../composables/useKnowledgeGraph'
import { useKnowledgeGraphPanels } from '../../composables/useKnowledgeGraphPanels'
import { useOrbitViewport } from '../../composables/useOrbitViewport'
import { KG_EMPTY_LOADING, KG_EMPTY_SUB, KG_EMPTY_TITLE } from '../../composables/knowledge-graph/empty-copy'
import { useKnowledgeGraphSettingsStore } from '@/stores/knowledge-graph-settings'
import { layoutRadialTree } from '@/utils/knowledge-radial-core'
import KnowledgeDocPanel from './KnowledgeDocPanel.vue'
import KnowledgeEntityPanel from './KnowledgeEntityPanel.vue'
import KgNodeContextMenu from './KgNodeContextMenu.vue'

/** 嵌入页面壳层时面板由壳层的检视列统一承载，视图自身不再叠弹窗 */
defineProps<{ embedded?: boolean }>()

const RADIAL_R = 320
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

const radial = computed(() =>
  layoutRadialTree(
    [...folderById.value.values()].map(f => ({ id: f.id, name: f.name })),
    [...docById.value.values()].map(d => ({ id: d.id, folderId: d.folder_id })),
    nameOf,
    RADIAL_R,
  ))

const posById = computed(() => new Map(radial.value.nodes.map(n => [n.id, n])))
const parentOf = computed(() => {
  const map = new Map<string, string>()
  for (const e of radial.value.edges) map.set(e.target, e.source)
  return map
})

const hasNodes = computed(() => radial.value.docCount > 0 || folderById.value.size > 0)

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

/** 选中节点的祖先链（根 → … → 选中）：高亮整条分支，树的观点里「路径」就是关系 */
const pathIds = computed<Set<string>>(() => {
  const set = new Set<string>()
  if (!activeId.value) return set
  let cur: string | undefined = activeId.value
  while (cur) {
    set.add(cur)
    cur = parentOf.value.get(cur)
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
  for (const e of radial.value.edges) {
    const a = posById.value.get(e.source)
    const b = posById.value.get(e.target)
    if (!a || !b) continue
    const onPath = pathIds.value.has(e.source) && pathIds.value.has(e.target)
    const dim = !!matched && !matched.has(e.source) && !matched.has(e.target)
    out.push({
      id: `${e.source}->${e.target}`,
      x1: a.x, y1: a.y, x2: b.x, y2: b.y,
      cls: [onPath ? 'is-path' : '', dim ? 'is-dim' : ''].filter(Boolean).join(' '),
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
  /** 标签沿径向外推：右半场左对齐、左半场右对齐，可读且不打架 */
  lx: number
  ly: number
  anchor: 'start' | 'middle' | 'end'
}

const nodeMarks = computed<NodeMark[]>(() => {
  const matched = matchedIds.value
  const dense = radial.value.nodes.length > DENSE_LABELS
  const size = settings.sizeFactor
  const out: NodeMark[] = []
  for (const n of radial.value.nodes) {
    const isHover = n.id === hoverId.value
    const isActive = n.id === activeId.value
    const dim = !!matched && !matched.has(n.id) && n.kind !== 'root'
    const labelShown = !dense || isHover || isActive || (!!matched && matched.has(n.id))
    const r = (n.kind === 'root' ? 10 : n.kind === 'folder' ? 7 : 5) * size
    const ux = n.depth === 0 ? 0 : Math.cos(n.angle)
    const uy = n.depth === 0 ? 1 : Math.sin(n.angle)
    out.push({
      id: n.id,
      x: n.x, y: n.y,
      r,
      cls: [
        `is-${n.kind}`,
        isActive ? 'is-active' : '',
        isHover ? 'is-hover' : '',
        dim ? 'is-dim' : '',
      ].filter(Boolean).join(' '),
      label: n.label,
      labelShown,
      lx: n.depth === 0 ? 0 : ux * (r + 6),
      ly: n.depth === 0 ? r + 14 : uy * (r + 6) + 4,
      anchor: n.depth === 0 ? 'middle' : (ux >= 0 ? 'start' : 'end'),
    })
  }
  return out
})

// ---- 视口：缩放 / 平移 / 复位（共享 useOrbitViewport，与同心圆同一份行为） ----

const {
  stageRef, svgRef, zoom, pan, dragging, cx, cy,
  onWheel, onPointerDown, onPointerMove, onPointerUp, onPointerLeave,
  resetView, centerOn,
} = useOrbitViewport({
  radius: () => RADIAL_R,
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

// ---- 页头契约：导航定位 / 复位 / 重载，与另两个视图同名同型 ----

/** 面板清单行导航 / 页头定位共用：选中该节点并把它平移到舞台中心 */
function locateNode(id: string): void {
  const n = posById.value.get(id)
  if (!n) return
  selectNode(id)
  centerOn(n.x, n.y)
}

/** 图谱节点导航的径向树定位：选中该节点（点亮整条分支）并把节点平移到舞台中心 */
function focusNode(id: string): void {
  locateNode(id)
}

defineExpose({
  reload: () => void load(),
  resetView,
  nodeDirectory, graphCounts, matchCount, focusNode,
})
</script>

<style scoped>
.kgr {
  flex: 1;
  min-height: 0;
  display: flex;
  position: relative;
  /* 与平面视图 .kgv 同底：页面背景只读统一画布底令牌（DESIGN.md 背景条） */
  background: var(--canvas-bg);
}

.kgr-svg {
  flex: 1;
  min-width: 0;
  display: block;
  touch-action: none;
  cursor: grab;
}

.kgr-svg.is-panning {
  cursor: grabbing;
}

.kgr-empty {
  position: absolute;
  inset: 0;
  display: flex;
  /* column：空态主句 + 副句竖排 */
  flex-direction: column;
  align-items: center;
  justify-content: center;
  pointer-events: none;
}

/* 空态两级：主句说清状态，副句给出路（文案单点维护在 empty-copy.ts） */
.kgr-empty-title {
  margin: 0 0 var(--spacing-4);
  font-size: 0.9231rem;
  color: var(--text-primary);
}

.kgr-empty-sub {
  margin: 0;
  font-size: 0.7692rem;
  color: var(--text-secondary);
}

.kgr-edge {
  stroke: color-mix(in srgb, var(--text-secondary) 22%, transparent);
  stroke-linecap: round;
  pointer-events: none;
}

/* 选中分支：主色实线，与平面视图的 is-hl 同口径 */
.kgr-edge.is-path {
  stroke: var(--accent-primary);
}

.kgr-edge.is-dim {
  opacity: 0.18;
}

.kgr-node {
  cursor: pointer;
}

/* 角色色走 variables.css 的外提别名（各视图共用一套口径），本组件只保留局部消费名 */
.kgr-node.is-root { --kgr-role: var(--kg-role-root); }
.kgr-node.is-folder { --kgr-role: var(--kg-role-folder); }
.kgr-node.is-doc { --kgr-role: var(--kg-role-doc); }

.kgr-halo {
  fill: color-mix(in srgb, var(--kgr-role) 18%, transparent);
}

.kgr-body {
  fill: color-mix(in srgb, var(--kgr-role) 62%, transparent);
}

.kgr-core {
  fill: var(--kgr-role);
}

.kgr-node.is-active .kgr-halo,
.kgr-node.is-hover .kgr-halo {
  fill: color-mix(in srgb, var(--kgr-role) 34%, transparent);
}

.kgr-node.is-active .kgr-body,
.kgr-node.is-hover .kgr-body {
  fill: var(--kgr-role);
}

.kgr-node.is-active .kgr-core {
  fill: color-mix(in srgb, var(--bg-elevated) 70%, var(--kgr-role));
}

.kgr-node.is-dim {
  opacity: 0.22;
}

.kgr-node text {
  fill: var(--text-primary);
  opacity: var(--kg-text-opacity, 1);
  font-size: calc(0.7692rem * var(--kg-zoom, 1));
  paint-order: stroke fill;
  stroke: color-mix(in srgb, var(--bg-elevated) 85%, transparent);
  stroke-width: calc(4px * var(--kg-zoom, 1));
  stroke-linejoin: round;
  pointer-events: none;
  /* 画布标签不可选中，防拖拽误选染出 ::selection 底色（同星图） */
  user-select: none;
}
</style>
