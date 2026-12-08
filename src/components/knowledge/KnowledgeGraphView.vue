<template>
  <div class="kgv">
    <div ref="stageRef" class="kgv-stage">
      <div class="kgv-tools">
        <button type="button" class="btn btn-sm" @click="fitView">适应画布</button>
        <button type="button" class="btn btn-sm" :disabled="loading" @click="load">重新加载</button>
        <span class="kgv-zoom">{{ zoomPercent }}%</span>
      </div>

      <svg
        v-if="showGraph"
        ref="svgRef"
        class="kgv-svg"
        :viewBox="viewBoxAttr"
        :style="{ '--kg-zoom': zoomRatio }"
        preserveAspectRatio="xMidYMid meet"
        role="img"
        aria-label="知识图谱"
        @wheel.prevent="onWheel"
        @pointerdown="onStageDown"
      >
        <line
          v-for="e in edgeMarks"
          :key="e.id"
          class="kgv-edge"
          :class="e.cls"
          :x1="e.x1"
          :y1="e.y1"
          :x2="e.x2"
          :y2="e.y2"
          :stroke-width="e.w"
        />
        <g
          v-for="n in nodeMarks"
          :key="n.id"
          class="kgv-node"
          :class="n.cls"
          :transform="`translate(${n.x} ${n.y})`"
          @pointerdown.stop="onNodeDown($event, n)"
          @pointerenter="hoverId = n.id"
          @pointerleave="hoverId = ''"
        >
          <circle :r="n.r" />
          <text v-if="n.label" :y="n.r + 12" text-anchor="middle">{{ n.label }}</text>
        </g>
      </svg>
      <div v-else class="kgv-empty">
        <p class="kgv-empty-text">{{ emptyText }}</p>
      </div>

      <div class="kgv-hints">
        <p class="kgv-hint">点节点看实体详情；拖动可钉住位置；滚轮缩放。</p>
        <p v-if="selectedId" class="kgv-hint">已选：{{ nameOf(selectedId) }} · 邻居 {{ neighbors.nodes.size }} 个</p>
        <p v-if="overLimit" class="kgv-hint warn">节点或关系超过渲染上限，只画了视口内的部分；可放大查看局部。</p>
        <p v-else-if="expanding" class="kgv-hint">正在补齐邻居…</p>
        <p v-else-if="settling" class="kgv-hint">布局迭代中…</p>
      </div>
    </div>
  </div>

  <KnowledgeEntityPanel
    v-if="selectedId"
    :entity-id="selectedId"
    :name-of="nameOf"
    @close="clearSelection"
    @changed="load"
    @navigate="onNavigate"
    @renamed="applyEntity"
  />
</template>

<script setup lang="ts">
// 知识图谱渲染层：<svg> 手写节点与连线（项目零图可视化依赖，且 GPU 全禁）。
// 坐标/半径/裁剪全在 shared/knowledge-graph-layout 与 useKnowledgeGraph 里，
// 这里只做「业务字段 → 形状与样式」的映射和指针交互。
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useKnowledgeGraph } from '../../composables/useKnowledgeGraph'
import { useKnowledgeGraphFocusStore } from '@/stores/knowledge-graph-focus'
import KnowledgeEntityPanel from './KnowledgeEntityPanel.vue'
import type { KgNodePos } from '../../../shared/knowledge-graph-layout'

interface NodeMark {
  id: string
  x: number
  y: number
  r: number
  label: string
  cls: string
}

interface EdgeMark {
  id: string
  x1: number
  y1: number
  x2: number
  y2: number
  w: number
  cls: string
}

interface DragState {
  kind: 'node' | 'pan'
  id: string
  startX: number
  startY: number
  moved: boolean
  offX: number
  offY: number
}

/** 角色着色档位数：与样式里 .kg-c0..kg-c5 一一对应，多出来的角色循环取档 */
const PALETTE = 6
/** 节点超过这个数就只给选中项与邻居贴标签，否则整屏文字互相压住 */
const DENSE_LABELS = 120
const DRAG_THRESHOLD = 4

const {
  render, entityById, relationById, viewBox,
  loading, error, settling, expanding, overLimit, selectedId, neighbors,
  load, applyEntity, selectNode, focusEntity, clearSelection, pin, zoomAt, panBy, fitView, setViewportSize,
} = useKnowledgeGraph()

const kbFocus = useKnowledgeGraphFocusStore()

const stageRef = ref<HTMLElement | null>(null)
const svgRef = ref<SVGSVGElement | null>(null)
const stageWidth = ref(0)
const hoverId = ref('')
let observer: ResizeObserver | null = null
let drag: DragState | null = null

const colorIndex = computed(() => render.value.colorIndex)
const roleClass = (id: string) => `kg-c${(colorIndex.value[id] ?? 0) % PALETTE}`

const radiusOf = (weight: number) =>
  Math.min(22, Math.max(6, 6 + Math.log2(1 + Math.max(1, weight)) * 2.4))

const strokeOf = (weight: number) =>
  Math.min(4, Math.max(0.6, 0.6 + (Number.isFinite(weight) ? weight : 0) * 0.8))

const posById = computed(() => {
  const map = new Map<string, KgNodePos>()
  for (const n of render.value.nodes) map.set(n.id, n)
  return map
})

const labelSet = computed(() => {
  const set = new Set<string>()
  if (selectedId.value) set.add(selectedId.value)
  for (const id of neighbors.value.nodes) set.add(id)
  if (hoverId.value) set.add(hoverId.value)
  if (render.value.nodes.length <= DENSE_LABELS) for (const n of render.value.nodes) set.add(n.id)
  return set
})

const nodeMarks = computed<NodeMark[]>(() => {
  const sel = selectedId.value
  const near = neighbors.value.nodes
  const labels = labelSet.value
  const ents = entityById.value
  return render.value.nodes.map(n => {
    const e = ents.get(n.id)
    const hl = n.id === sel || near.has(n.id)
    const cls = [
      roleClass(n.group),
      e && e.confidence < 0.5 ? 'is-weak' : '',
      e?.status === 'rejected' ? 'is-gone' : '',
      n.id === sel ? 'is-selected' : '',
      sel && !hl ? 'is-dim' : '',
    ].filter(Boolean).join(' ')
    return { id: n.id, x: n.x, y: n.y, r: radiusOf(n.weight), label: labels.has(n.id) ? n.label : '', cls }
  })
})

const edgeMarks = computed<EdgeMark[]>(() => {
  const pos = posById.value
  const sel = selectedId.value
  const near = neighbors.value.edges
  const rels = relationById.value
  const out: EdgeMark[] = []
  for (const e of render.value.edges) {
    const a = pos.get(e.source)
    const b = pos.get(e.target)
    if (!a || !b) continue
    const r = rels.get(e.id)
    const hl = near.has(e.id)
    const cls = [
      r && r.confidence < 0.5 ? 'is-weak' : '',
      r?.status === 'rejected' ? 'is-gone' : '',
      hl ? 'is-hl' : '',
      sel && !hl ? 'is-dim' : '',
    ].filter(Boolean).join(' ')
    out.push({ id: e.id, x1: a.x, y1: a.y, x2: b.x, y2: b.y, w: strokeOf(e.weight), cls })
  }
  return out
})

const showGraph = computed(() => !error.value && render.value.nodes.length > 0)

const emptyText = computed(() => {
  if (error.value) return error.value
  if (loading.value) return '正在加载知识图谱…'
  return '还没有抽取到实体'
})

const viewBoxAttr = computed(() => {
  const v = viewBox.value
  return `${v.x} ${v.y} ${v.width} ${v.height}`
})

/** 文字按当前缩放反算世界单位，让标签在屏幕上恒定字号（viewBox 会把一切按比例缩放） */
const zoomRatio = computed(() => (stageWidth.value > 0 ? viewBox.value.width / stageWidth.value : 1))

const nameOf = (id: string) => entityById.value.get(id)?.name ?? id

/** 以 1000 世界单位为基准的缩放百分比，给滚轮/适应画布一个可读反馈 */
const zoomPercent = computed(() => Math.round(1000 / Math.max(1, viewBox.value.width) * 100))

const onNavigate = (id: string) => { void selectNode(id) }

function toWorld(clientX: number, clientY: number): { x: number; y: number } {
  const el = svgRef.value
  if (!el) return { x: 0, y: 0 }
  const box = el.getBoundingClientRect()
  const v = viewBox.value
  const rx = box.width > 0 ? (clientX - box.left) / box.width : 0
  const ry = box.height > 0 ? (clientY - box.top) / box.height : 0
  return { x: v.x + rx * v.width, y: v.y + ry * v.height }
}

function onWheel(e: WheelEvent) {
  const el = svgRef.value
  if (!el) return
  const box = el.getBoundingClientRect()
  if (box.width <= 0 || box.height <= 0) return
  zoomAt(
    e.deltaY > 0 ? 1.15 : 1 / 1.15,
    (e.clientX - box.left) / box.width,
    (e.clientY - box.top) / box.height,
  )
}

function listenPointer() {
  window.addEventListener('pointermove', onPointerMove)
  window.addEventListener('pointerup', onPointerUp)
  window.addEventListener('pointercancel', onPointerUp)
}

function clearPointer() {
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerup', onPointerUp)
  window.removeEventListener('pointercancel', onPointerUp)
  drag = null
}

function onNodeDown(e: PointerEvent, n: NodeMark) {
  if (e.button !== 0) return
  const w = toWorld(e.clientX, e.clientY)
  drag = { kind: 'node', id: n.id, startX: e.clientX, startY: e.clientY, moved: false, offX: n.x - w.x, offY: n.y - w.y }
  listenPointer()
}

function onStageDown(e: PointerEvent) {
  if (e.button !== 0) return
  drag = { kind: 'pan', id: '', startX: e.clientX, startY: e.clientY, moved: false, offX: 0, offY: 0 }
  listenPointer()
}

function onPointerMove(e: PointerEvent) {
  const d = drag
  if (!d) return
  const dx = e.clientX - d.startX
  const dy = e.clientY - d.startY
  if (!d.moved && Math.hypot(dx, dy) < DRAG_THRESHOLD) return
  d.moved = true

  if (d.kind === 'node') {
    const w = toWorld(e.clientX, e.clientY)
    pin(d.id, w.x + d.offX, w.y + d.offY)
    return
  }
  const el = svgRef.value
  if (!el) return
  const box = el.getBoundingClientRect()
  if (box.width <= 0 || box.height <= 0) return
  panBy(dx / box.width, dy / box.height)
  d.startX = e.clientX
  d.startY = e.clientY
}

function onPointerUp() {
  const d = drag
  clearPointer()
  // 没拖过 = 点击：选中并补齐邻居；拖过 = 已钉住，不再当点击
  if (d && d.kind === 'node' && !d.moved) void selectNode(d.id)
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
  const el = stageRef.value
  if (!el || typeof ResizeObserver === 'undefined') return
  let fitted = false
  observer = new ResizeObserver(entries => {
    const box = entries[0]?.contentRect
    if (!box || box.width <= 0 || box.height <= 0) return
    stageWidth.value = box.width
    setViewportSize(box.width, box.height)
    // 首次拿到真实尺寸才重排一次：此前 viewBox 的宽高比是猜的
    if (!fitted) {
      fitted = true
      fitView()
    }
  })
  observer.observe(el)
})

onUnmounted(() => {
  observer?.disconnect()
  observer = null
  clearPointer()
})
</script>

<style scoped>
.kgv {
  flex: 1;
  min-height: 0;
  display: flex;
  background: var(--bg-base);
}

/* 画布控件浮在 stage 上而非独立侧栏：删掉角色筛选/图例后侧栏只剩提示文字，
   占着 232px 不划算；按钮跟着画布走，提示沉到左下角，中间整块留给图。 */
.kgv-tools {
  position: absolute;
  top: var(--spacing-12);
  right: var(--spacing-12);
  z-index: 2;
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  padding: var(--spacing-8);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  background: var(--bg-base);
}

.kgv-zoom {
  font-size: 0.7692rem;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

.kgv-hints {
  position: absolute;
  left: var(--spacing-12);
  bottom: var(--spacing-12);
  z-index: 2;
  max-width: 60%;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-4);
  pointer-events: none;
}

.kgv-hint {
  margin: 0;
  font-size: 0.8462rem;
  color: var(--text-tertiary);
}

.kgv-hint.warn {
  color: var(--status-warn-text);
}

.kgv-stage {
  flex: 1;
  min-width: 0;
  display: flex;
  position: relative;
}

.kgv-svg {
  flex: 1;
  min-width: 0;
  display: block;
  touch-action: none;
  cursor: grab;
}

.kgv-empty {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
}

.kgv-empty-text {
  margin: 0;
  font-size: 0.9231rem;
  color: var(--text-tertiary);
}

.kgv-edge {
  stroke: var(--border-default);
  stroke-linecap: round;
  pointer-events: none;
}

.kgv-edge.is-weak {
  stroke-dasharray: 4 3;
}

.kgv-edge.is-hl {
  stroke: var(--accent-primary);
}

.kgv-edge.is-gone {
  stroke: var(--border-subtle);
}

.kgv-edge.is-dim {
  opacity: 0.28;
}

.kgv-node {
  cursor: pointer;
}

.kgv-node circle {
  fill: color-mix(in srgb, var(--kg-role) 18%, transparent);
  stroke: var(--kg-role);
  stroke-width: 1.5;
}

.kgv-node.is-weak circle {
  stroke-dasharray: 3 2;
}

.kgv-node.is-selected circle {
  fill: color-mix(in srgb, var(--kg-role) 55%, transparent);
  stroke-width: 3;
}

.kgv-node.is-gone circle {
  fill: transparent;
  stroke: var(--text-tertiary);
}

.kgv-node.is-dim {
  opacity: 0.32;
}

.kgv-node text {
  fill: var(--text-secondary);
  font-size: calc(0.8462rem * var(--kg-zoom, 1));
  pointer-events: none;
}

/* 角色着色档：只声明局部令牌，节点读 var(--kg-role) */
.kg-c0 { --kg-role: var(--accent-primary); }
.kg-c1 { --kg-role: var(--accent-purple); }
.kg-c2 { --kg-role: var(--accent-green); }
.kg-c3 { --kg-role: var(--accent-orange); }
.kg-c4 { --kg-role: var(--accent-cyan); }
.kg-c5 { --kg-role: var(--accent-yellow); }
</style>
