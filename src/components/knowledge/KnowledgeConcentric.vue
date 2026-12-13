<template>
  <div ref="stageRef" class="kgc">
    <svg
      ref="svgRef"
      class="kgc-svg"
      :class="{ 'is-panning': dragging }"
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
  </div>
</template>

<script setup lang="ts">
/**
 * 知识图谱同心圆视图（第四种展示方式，与平面/球面/径向树并列）。
 *
 * 语义：虚根居中，文件夹与笔记按**度数**分环 —— 子文档最多的 hub 落内圈，
 * 叶子落外圈，「哪个文件夹大」是这一档的第一读数（几何在
 * utils/knowledge-concentric-core.ts，纯函数 + 单测，组件不自己算力）。
 * 点节点 = 选中并高亮它的 1 跳邻居（与平面/星图同口径，不是径向树的祖先路径）。
 * 筛选复用 composable 的 matchedIds；数据契约与 expose 与其他视图同名同型。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useKnowledgeGraph } from '../../composables/useKnowledgeGraph'
import { KG_EMPTY_LOADING, KG_EMPTY_SUB, KG_EMPTY_TITLE } from '../../composables/knowledge-graph/empty-copy'
import { useKnowledgeGraphSettingsStore } from '@/stores/knowledge-graph-settings'
import { layoutConcentric } from '@/utils/knowledge-concentric-core'

/** 期望最外环参考半径：核心据此折算首环半径与环间距，实际只外扩不压缩 */
const CONCENTRIC_R = 340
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

const activeId = ref('')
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

// ---- 视口：缩放 / 平移 / 复位（组件本地状态，与 composable 的 viewBox 无关） ----

const stageRef = ref<HTMLElement | null>(null)
const svgRef = ref<SVGSVGElement | null>(null)
const stageW = ref(0)
const stageH = ref(0)
const zoom = ref(1)
const pan = ref({ x: 0, y: 0 })
const dragging = ref(false)

/** 全图收进舞台的初始缩放：按实际最外环半径 + 标签余量 */
const fitZoom = computed(() => {
  const m = Math.min(stageW.value, stageH.value)
  if (!(m > 0)) return 1
  return Math.min(1.5, Math.max(ZOOM_MIN, m / (2 * (concentric.value.radius + 56))))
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
  if (moved) pan.value = { x: pan.value.x + (e.clientX - lastX), y: pan.value.y + (e.clientY - lastY) }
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

// ---- 页头契约：导航定位 / 复位 / 重载，与其他视图同名同型 ----

/** 图谱节点导航的同心圆定位：选中该节点并把节点平移到舞台中心 */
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

<style scoped src="./knowledge-concentric.css"></style>
