<template>
  <div class="kgv">
    <div ref="stageRef" class="kgv-stage">
      <svg
        v-if="showGraph"
        ref="svgRef"
        class="kgv-svg"
        :class="{ 'is-playing': playing }"
        :viewBox="viewBoxAttr"
        :style="{
          '--kg-zoom': zoomRatio,
          '--kg-text-opacity': settings.textFactor,
          '--kg-stagger': `${staggerMs}ms`,
          '--kg-nodes': render.nodes.length,
        }"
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
        >
          <title v-if="e.tip">{{ e.tip }}</title>
        </line>
        <text
          v-for="e in edgeMarks"
          v-show="e.label"
          :key="`l-${e.id}`"
          class="kgv-edge-label"
          :x="e.mx"
          :y="e.my"
          text-anchor="middle"
        >{{ e.label }}</text>
        <g
          v-for="(n, i) in nodeMarks"
          :key="n.id"
          class="kgv-node"
          :class="n.cls"
          :style="{ '--kg-i': i }"
          :transform="`translate(${n.x} ${n.y})`"
          @pointerdown.stop="onNodeDown($event, n)"
          @pointerenter="hoverId = n.id"
          @pointerleave="hoverId = ''"
          @contextmenu.prevent.stop="onNodeContextMenu($event, n)"
        >
          <circle class="kgv-halo" :r="n.r * 2.2" />
          <circle class="kgv-body" :r="n.r" />
          <circle class="kgv-core" :r="n.r * 0.42" />
          <text v-if="n.label" :y="n.r + 12" text-anchor="middle">{{ n.label }}</text>
        </g>
      </svg>
      <div v-else class="kgv-empty">
        <p class="kgv-empty-text">{{ emptyText }}</p>
      </div>
    </div>
  </div>

  <KnowledgeDocPanel
    v-if="selectedDoc"
    :doc="selectedDoc"
    @close="clearSelection"
    @navigate="onPanelNavigate"
    @expand="expandSelectedDoc"
  />

  <!-- 文件夹档：同一面板组件的从属笔记清单形态（数据全在前端 containById，零请求） -->
  <KnowledgeDocPanel
    v-else-if="selectedFolder"
    :folder="selectedFolder"
    @close="clearSelection"
    @navigate-doc="locateNode"
  />

  <KnowledgeEntityPanel
    v-if="!selectedDoc && !selectedFolder && selectedEntity"
    :entity-id="selectedEntity.id"
    :name-of="nameOf"
    @close="clearSelection"
    @changed="load"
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
</template>

<script setup lang="ts">
// 知识图谱渲染层：<svg> 手写节点与连线（项目零图可视化依赖，且 GPU 全禁）。
// 坐标/半径/裁剪全在 shared/knowledge-graph-layout 与 useKnowledgeGraph 里，
// 这里只做「业务字段 → 形状与样式」的映射和指针交互。
// 画布控件（适应画布 / 重新加载 / 缩放）由 KnowledgeGraphPage 的页头承载 —— 工具条
// 曾经浮在画布右上角，与页头叠成两排，2026-12-08 起并入页头一行。
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useKnowledgeGraph } from '../../composables/useKnowledgeGraph'
import { useKnowledgeGraphFocusStore } from '@/stores/knowledge-graph-focus'
import { useKnowledgeDocFocusStore } from '@/stores/knowledge-doc-focus'
import { useKnowledgeGraphSettingsStore } from '@/stores/knowledge-graph-settings'
import { KG_ENTITY_TYPES } from '@/api/knowledge-graph'
import type { KgDocNode } from '@/api/knowledge-graph'
import KnowledgeEntityPanel from './KnowledgeEntityPanel.vue'
import KnowledgeDocPanel from './KnowledgeDocPanel.vue'
import KgNodeContextMenu, { type KgContextMenuTarget } from './KgNodeContextMenu.vue'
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
  /** 中点与文字标签：共现/提及画在线上，语义关系留空 */
  mx: number
  my: number
  label: string
  /** 原生 tooltip：标签只能写「共现 n」/「提及」，具体是谁放这里 */
  tip: string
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

/** 着色档位数：与 KG_ENTITY_TYPES 等长，样式里 .kg-c0..kg-c6 一一对应 */
const PALETTE = KG_ENTITY_TYPES.length
/** 节点超过这个数就只给选中项与邻居贴标签，否则整屏文字互相压住 */
const DENSE_LABELS = 120
const DRAG_THRESHOLD = 4

const {
  render, visibleLayout,
  entityById, relationById, docById, linkById, folderById, containById, mentionById,
  viewBox, loading, error, selectedId, neighbors,
  nameOf, matchedIds, matchCount, graphCounts, nodeDirectory,
  load, applyEntity, selectNode, expandDoc, locateNode, focusEntity, clearSelection,
  pin, zoomAt, panBy, fitView, setViewportSize,
} = useKnowledgeGraph()

const kbFocus = useKnowledgeGraphFocusStore()
const docFocus = useKnowledgeDocFocusStore()
const settings = useKnowledgeGraphSettingsStore()

const stageRef = ref<HTMLElement | null>(null)
const svgRef = ref<SVGSVGElement | null>(null)
const stageWidth = ref(0)
const hoverId = ref('')
let observer: ResizeObserver | null = null
let drag: DragState | null = null

const colorIndex = computed(() => render.value.colorIndex)
/** 未登记的脏类型走中性档，不跟 person 抢同一个颜色；笔记/文件夹节点走各自的专档 */
const typeClass = (type: string) => {
  if (type === 'doc') return 'kg-doc'
  if (type === 'folder') return 'kg-folder'
  return type in colorIndex.value ? `kg-c${colorIndex.value[type] % PALETTE}` : 'kg-cx'
}

const radiusOf = (weight: number) =>
  Math.min(22, Math.max(6, 6 + Math.log2(1 + Math.max(1, weight)) * 2.4))

const strokeOf = (weight: number) =>
  Math.min(2, Math.max(0.6, 0.6 + (Number.isFinite(weight) ? weight : 0) * 0.8))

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
  const docs = docById.value
  const folders = folderById.value
  const matched = matchedIds.value
  const sizeFactor = settings.sizeFactor
  return render.value.nodes.map(n => {
    const e = ents.get(n.id)
    const hl = n.id === sel || near.has(n.id)
    const cls = [
      typeClass(n.group),
      folders.has(n.id) ? 'is-foldernode' : '',
      docs.has(n.id) ? 'is-docnode' : '',
      e && e.confidence < 0.5 ? 'is-weak' : '',
      e?.status === 'rejected' ? 'is-gone' : '',
      n.id === sel ? 'is-selected' : '',
      sel && !hl ? 'is-dim' : '',
      matched !== null && !matched.has(n.id) ? 'is-filtered' : '',
    ].filter(Boolean).join(' ')
    // 半径只乘显示系数（100 = 现状）；布局与命中判定不消费它
    return { id: n.id, x: n.x, y: n.y, r: radiusOf(n.weight) * sizeFactor, label: labels.has(n.id) ? n.label : '', cls }
  })
})

const edgeMarks = computed<EdgeMark[]>(() => {
  const pos = posById.value
  const sel = selectedId.value
  const near = neighbors.value.edges
  const rels = relationById.value
  const links = linkById.value
  const contains = containById.value
  const mentions = mentionById.value
  // 连线粗细倍率（P2 滑杆）：只乘系数，strokeOf 的钳制上下限照旧
  const weightFactor = settings.weightFactor
  // 四种线型必须一眼可分：语义关系实线；从属细实线（弱化，纯结构）；
  // 共现虚线 + 「共现 n」（统计相似度）；提及点线 + 「提及」（导航通路）。少一样都会让人误读。
  const showAllLabels = render.value.edges.length <= DENSE_LABELS
  const matched = matchedIds.value
  const out: EdgeMark[] = []
  for (const e of render.value.edges) {
    const a = pos.get(e.source)
    const b = pos.get(e.target)
    if (!a || !b) continue
    const r = rels.get(e.id)
    const l = links.get(e.id)
    const c = contains.get(e.id)
    const m = mentions.get(e.id)
    const hl = near.has(e.id)
    // 两端都被筛掉的边跟着淡出去（有一端还命中就保留，给用户留「路标」）
    const filtered = matched !== null && !matched.has(e.source) && !matched.has(e.target)
    const cls = [
      c ? 'is-contain' : '',
      l ? 'is-cooc' : '',
      m ? 'is-mention' : '',
      r && r.confidence < 0.5 ? 'is-weak' : '',
      r?.status === 'rejected' ? 'is-gone' : '',
      hl ? 'is-hl' : '',
      sel && !hl ? 'is-dim' : '',
      filtered ? 'is-filtered' : '',
    ].filter(Boolean).join(' ')
    const label = l && (showAllLabels || hl)
      ? `共现 ${l.shared_entities}`
      : (m && (showAllLabels || hl) ? '提及' : '')
    const tip = l && l.shared_names.length
      ? `共现实体：${l.shared_names.join('、')}`
      : (c ? `「${nameOf(c.docId)}」属于文件夹「${nameOf(c.folderId)}」`
        : (m ? `${nameOf(m.docId)} 提及 ${nameOf(m.entityId)}` : ''))
    out.push({
      id: e.id, x1: a.x, y1: a.y, x2: b.x, y2: b.y, w: strokeOf(e.weight) * weightFactor, cls,
      mx: (a.x + b.x) / 2, my: (a.y + b.y) / 2, label, tip,
    })
  }
  return out
})

/** 有没有图看的是「库里有没有节点」，不是「视口里此刻有没有」：超限后 render 会按视口
 * 裁剪，平移到空白处会临时裁成空集 —— 那时把 SVG 换成「还没有笔记」是谎报。 */
const showGraph = computed(() => !error.value && visibleLayout.value.nodes.length > 0)

const emptyText = computed(() => {
  if (error.value) return error.value
  if (loading.value) return '正在加载知识图谱…'
  return '还没有笔记'
})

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

const viewBoxAttr = computed(() => {
  const v = viewBox.value
  return `${v.x} ${v.y} ${v.width} ${v.height}`
})

/** 文字按当前缩放反算世界单位，让标签在屏幕上恒定字号（viewBox 会把一切按比例缩放） */
const zoomRatio = computed(() => (stageWidth.value > 0 ? viewBox.value.width / stageWidth.value : 1))

/** 以 1000 世界单位为基准的缩放百分比，给页头的缩放指示一个可读反馈 */
const zoomPercent = computed(() => Math.round(1000 / Math.max(1, viewBox.value.width) * 100))

/** 页头工具条调用：适应画布 / 重新加载（统一图只有一种 load） */
function reload() {
  void load()
}

/** 入场动画播放态与错峰步长：节点按渲染序逐个浮现，步长随规模压总时长（≤3s 播完） */
const playing = ref(false)
const staggerMs = ref(8)
let playTimer: number | undefined

/** 页头「播放」调用的一次性演出：节点逐个浮现、边随后整体淡入。连点强制从头重播 */
function playEntrance() {
  const n = render.value.nodes.length
  if (!n) return
  staggerMs.value = Math.min(8, Math.max(2, Math.round(2400 / n)))
  playing.value = false
  window.clearTimeout(playTimer)
  // 双 rAF 保证 is-playing 真的经历过一帧「无」，否则连点时 CSS 动画不会重播
  requestAnimationFrame(() => requestAnimationFrame(() => { playing.value = true }))
  playTimer = window.setTimeout(() => { playing.value = false }, n * staggerMs.value + 600)
}

defineExpose({ fitView, reload, zoomPercent, locateNode, graphCounts, matchCount, nodeDirectory, playEntrance })

/** 右键菜单：节点类型分档（文件夹 > 笔记 > 实体），doc 节点顺带带上所属文件夹 id */
const menuTarget = ref<KgContextMenuTarget | null>(null)

function onNodeContextMenu(e: MouseEvent, n: NodeMark) {
  const kind: KgContextMenuTarget['kind'] = folderById.value.has(n.id)
    ? 'folder'
    : (docById.value.has(n.id) ? 'doc' : 'entity')
  const doc = docById.value.get(n.id)
  menuTarget.value = {
    id: n.id,
    kind,
    label: nameOf(n.id),
    x: e.clientX,
    y: e.clientY,
    folderId: kind === 'folder' ? n.id : (doc?.folder_id || undefined),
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
  window.clearTimeout(playTimer)
})
</script>

<style scoped src="./knowledge-graph-view.css"></style>
