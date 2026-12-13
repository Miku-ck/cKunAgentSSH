<template>
  <div ref="stageRef" class="kgr">
    <svg
      ref="svgRef"
      class="kgr-svg"
      :class="{ 'is-panning': dragging }"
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
  </div>
</template>

<script setup lang="ts">
/**
 * 知识图谱径向树视图（第三种展示方式，与平面/球面并列）。
 *
 * 语义：虚根「知识库」居中 → 文件夹内环 → 笔记外环。角度按叶子数比例分配
 * （几何在 utils/knowledge-radial-core.ts，纯函数 + 单测，组件不自己算力）。
 * 骨架阶段与球面同级：不含面板与右键菜单；点节点 = 选中并高亮「根 → 该节点」
 * 的整条分支，导航定位 = 分支居中 + 选中。筛选复用 composable 的 matchedIds，
 * 与平面/星图同一份口径，不在这里重写匹配判据。
 *
 * 数据契约与 KnowledgeGraphView / KnowledgeStarGraph 平级：同一份
 * useKnowledgeGraph 实例状态（per-instance），expose 同名同型
 * （nodeDirectory / graphCounts / matchCount / reload / resetView / focusNode），
 * 页头的图谱节点导航与计数对三种视图无差别可用。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useKnowledgeGraph } from '../../composables/useKnowledgeGraph'
import { KG_EMPTY_LOADING, KG_EMPTY_SUB, KG_EMPTY_TITLE } from '../../composables/knowledge-graph/empty-copy'
import { useKnowledgeGraphSettingsStore } from '@/stores/knowledge-graph-settings'
import { layoutRadialTree } from '@/utils/knowledge-radial-core'

const RADIAL_R = 320
/** 节点超过它只给 hover / 选中 / 命中项贴标签，否则整屏文字互相压住 */
const DENSE_LABELS = 120
const ZOOM_MIN = 0.25
const ZOOM_MAX = 4
const DRAG_THRESHOLD = 4

const {
  folderById, docById,
  loading, error,
  nameOf, matchedIds, matchCount, graphCounts, nodeDirectory,
  load,
} = useKnowledgeGraph()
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

const activeId = ref('')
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

// ---- 视口：缩放 / 平移 / 复位（组件本地状态，与 composable 的 viewBox 无关） ----

const stageRef = ref<HTMLElement | null>(null)
const svgRef = ref<SVGSVGElement | null>(null)
const stageW = ref(0)
const stageH = ref(0)
const zoom = ref(1)
const pan = ref({ x: 0, y: 0 })
const dragging = ref(false)

/** 全图收进舞台的初始缩放：外环半径 + 标签余量 */
const fitZoom = computed(() => {
  const m = Math.min(stageW.value, stageH.value)
  if (!(m > 0)) return 1
  return Math.min(1.5, Math.max(ZOOM_MIN, m / (2 * (RADIAL_R + 56))))
})

const cx = computed(() => stageW.value / 2)
const cy = computed(() => stageH.value / 2)

function onWheel(e: WheelEvent): void {
  const rect = svgRef.value?.getBoundingClientRect()
  if (!rect) return
  const mx = e.clientX - rect.left - cx.value
  const my = e.clientY - rect.top - cy.value
  const k = e.deltaY > 0 ? 1 / 1.12 : 1.12
  const next = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, zoom.value * k))
  // 指针下的设计坐标不动：mx = pan.x + v*zoom → pan' = mx - v*zoom'
  const vx = (mx - pan.value.x) / zoom.value
  const vy = (my - pan.value.y) / zoom.value
  zoom.value = next
  pan.value = { x: mx - vx * next, y: my - vy * next }
}

let downX = 0
let downY = 0
let lastX = 0
let lastY = 0
let moved = false

function onPointerDown(e: PointerEvent): void {
  if (e.button !== 0) return
  dragging.value = true
  moved = false
  downX = lastX = e.clientX
  downY = lastY = e.clientY
}

function onPointerMove(e: PointerEvent): void {
  if (!dragging.value) return
  if (!moved && Math.hypot(e.clientX - downX, e.clientY - downY) >= DRAG_THRESHOLD) moved = true
  if (moved) {
    pan.value = { x: pan.value.x + (e.clientX - lastX), y: pan.value.y + (e.clientY - lastY) }
    dirtyPan()
  }
  lastX = e.clientX
  lastY = e.clientY
}

function onPointerUp(): void {
  if (!dragging.value) return
  dragging.value = false
  // 没拖过 = 点空白：清选中（点节点走 onNodeDown 的 .stop，不会到这里）
  if (!moved) activeId.value = ''
}

function onPointerLeave(): void {
  dragging.value = false
  hoverId.value = ''
}

function onNodeDown(id: string): void {
  activeId.value = activeId.value === id ? '' : id
}

/** 拖拽平移改 pan 值本身就会触发重渲，这里留个语义锚点防止未来换成 canvas 后漏画 */
function dirtyPan(): void {}

// ---- 页头契约：导航定位 / 复位 / 重载，与另两个视图同名同型 ----

/** 图谱节点导航的径向树定位：选中该节点（点亮整条分支）并把节点平移到舞台中心 */
function focusNode(id: string): void {
  const n = posById.value.get(id)
  if (!n) return
  activeId.value = id
  pan.value = { x: -n.x, y: -n.y }
}

function resetView(): void {
  zoom.value = fitZoom.value
  pan.value = { x: 0, y: 0 }
}

defineExpose({
  reload: () => void load(),
  resetView,
  nodeDirectory, graphCounts, matchCount, focusNode,
})

// ---- 装台与清理 ----

let observer: ResizeObserver | null = null

function onKeydown(e: KeyboardEvent): void {
  if (e.key === 'Escape') activeId.value = ''
}

onMounted(() => {
  const stage = stageRef.value
  if (stage) {
    stageW.value = stage.clientWidth
    stageH.value = stage.clientHeight
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(() => {
        const el = stageRef.value
        if (!el) return
        stageW.value = el.clientWidth
        stageH.value = el.clientHeight
      })
      observer.observe(stage)
    }
  }
  resetView()
  void load()
  window.addEventListener('keydown', onKeydown)
})

onUnmounted(() => {
  observer?.disconnect()
  observer = null
  window.removeEventListener('keydown', onKeydown)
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
  font-size: calc(0.7692rem * var(--kg-zoom, 1));
  paint-order: stroke fill;
  stroke: color-mix(in srgb, var(--bg-elevated) 85%, transparent);
  stroke-width: calc(4px * var(--kg-zoom, 1));
  stroke-linejoin: round;
  pointer-events: none;
}
</style>
