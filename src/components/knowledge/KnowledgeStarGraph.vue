<template>
  <div class="kgs">
    <div ref="stageRef" class="kgs-stage">
      <svg
        v-if="showGraph"
        ref="svgRef"
        class="kgs-svg"
        :class="{ 'is-dragging': dragging }"
        :viewBox="viewBoxAttr"
        :style="{
          '--kg-zoom': zoomRatio,
          '--kg-text-opacity': settings.textFactor,
        }"
        preserveAspectRatio="xMidYMid meet"
        role="img"
        aria-label="知识图谱 星图视图"
        @wheel.prevent="onWheel"
        @pointerdown="onStageDown"
        @pointerenter="pointerInside = true"
        @pointerleave="pointerInside = false"
      >
        <!-- 星球本体：轮廓圆 + 只画正面半球的经纬参照线，负责「这是一颗球」 -->
        <circle class="kgs-globe" :r="silhouette" />
        <path v-for="g in rings" :key="g.id" class="kgs-ring" :d="g.d" />
        <line
          v-for="e in edgeMarks"
          :key="e.id"
          class="kgs-edge"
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
          class="kgs-edge-label"
          :x="e.mx"
          :y="e.my"
          text-anchor="middle"
        >{{ e.label }}</text>
        <g
          v-for="n in nodeMarks"
          :key="n.id"
          class="kgs-node"
          :class="n.cls"
          :transform="`translate(${n.x} ${n.y})`"
          @pointerdown.stop="onNodeDown($event, n)"
          @pointerenter="hoverId = n.id"
          @pointerleave="hoverId = ''"
          @contextmenu.prevent.stop="onNodeContextMenu($event, n)"
        >
          <circle class="kgs-body" :r="n.r" />
          <circle class="kgs-core" :r="n.r * 0.42" />
          <rect
            v-if="n.pill"
            class="kgs-pill"
            :x="-n.pillW / 2"
            :y="n.labelY - n.pillH * 0.74"
            :width="n.pillW"
            :height="n.pillH"
            :rx="n.pillH / 2"
          />
          <text
            v-if="n.label"
            :y="n.labelY"
            :class="{ 'is-pill': n.pill }"
            text-anchor="middle"
          >{{ n.label }}</text>
        </g>
      </svg>
      <div v-else class="kgs-empty">
        <p class="kgs-empty-title">{{ emptyTitle }}</p>
      <p v-if="emptySub" class="kgs-empty-sub">{{ emptySub }}</p>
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
/**
 * 知识图谱星图视图：自动旋转的 SVG 手写星球，按文件夹分「大陆」。
 *
 * GPU 全禁（electron/main.ts 追加 --disable-gpu 系列开关，守卫钉死），WebGL 不可用，
 * canvas 也已随旧球面档退役 —— 「3D」由本组件用纯 SVG 实现：布局与旋转投影全在
 * utils/knowledge-star-core.ts（纯函数、单测钉死），这里每帧绕 Y/X 轴自转、按深度
 * 画家算法重排节点，并承接指针交互（拖拽即转、悬停暂停、滚轮缩放）。
 *
 * 「业务字段 → 形状与样式」的映射和面板与右键菜单走 composables/useKnowledgeGraphPanels，
 * 与平面视图同一分工同一接线，语义不会漂。与平面视图的差别只有两处：坐标来自球面
 * 布局（所以 useKnowledgeGraph 传 physics: false，不跑用不上的物理循环）；标签只贴
 * 正面半球，转到背面自动隐去。
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useKnowledgeGraph } from '../../composables/useKnowledgeGraph'
import { KG_EMPTY_LOADING, KG_EMPTY_SUB, KG_EMPTY_TITLE } from '../../composables/knowledge-graph/empty-copy'
import { useKnowledgeGraphPanels } from '../../composables/useKnowledgeGraphPanels'
import { useKnowledgeGraphSettingsStore } from '@/stores/knowledge-graph-settings'
import { KG_ENTITY_TYPES } from '@/api/knowledge-graph'
import KnowledgeEntityPanel from './KnowledgeEntityPanel.vue'
import KnowledgeDocPanel from './KnowledgeDocPanel.vue'
import KgNodeContextMenu from './KgNodeContextMenu.vue'
import {
  depthFactor,
  globeSilhouetteRadius,
  labelWidthUnits,
  layoutStarGlobe,
  projectPoint,
  PITCH_LIMIT,
  rotatePoint,
  starEdgeWidth,
  starNodeRadius,
  yawPitchToFace,
  type ProjectedPoint,
  type Vec3,
} from '@/utils/knowledge-star-core'

/** 布局的静态部分：球面落点与样式档位，旋转与投影每帧另算 */
interface NodeBase {
  id: string
  /** 单位球面坐标 */
  u: Vec3
  /** 权重半径（未乘深度系数与显示系数） */
  r: number
  label: string
  cls: string
  /** 关键节点（簇心 / 选中 / 邻居 / hover）的标签垫一枚描边胶囊 */
  pill: boolean
}

interface NodeMark {
  id: string
  x: number
  y: number
  /** 深度（大 = 远）：画家算法按它降序绘制 */
  depth: number
  r: number
  label: string
  cls: string
  pill: boolean
  pillW: number
  pillH: number
  labelY: number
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
  /** 拖拽起点的节点 id（空白处为空串）：球面上没有钉点，节点拖拽也是转球 */
  id: string
  startX: number
  startY: number
  lastX: number
  lastY: number
  moved: boolean
}

/** 着色档位数：与 KG_ENTITY_TYPES 等长，样式里 .kg-c0..kg-c6 一一对应 */
const PALETTE = KG_ENTITY_TYPES.length
/** 节点超过这个数就只给选中项与邻居贴标签，否则整屏文字互相压住 */
const DENSE_LABELS = 120
const DRAG_THRESHOLD = 4
const MIN_VIEW = 120
/** 标签字号（rem）与平面视图同档；胶囊尺寸按它派生，所以要知道根字号实际是几 px */
const LABEL_REM = 0.8462
const PILL_HEIGHT = 20
const PILL_PAD_X = 7
/** 球的世界半径：节点半径、标签字号与视口尺寸都相对它取档 */
const GLOBE_RADIUS = 400
/** 视口收拢时在轮廓圆外留的余量（世界单位），给标签留地 */
const GLOBE_PAD = 72
/** 自转角速度（rad/s）：慢到不晕，能看出球在转 */
const AUTO_SPEED = 0.08
/** 拖拽旋转灵敏度（rad/px）与初始视角 */
const DRAG_SENS = 0.006
const YAW0 = 0.6
const PITCH0 = -0.25
const TAU = Math.PI * 2
/** 轮廓圆半径（常量）：星球外圈 */
const silhouette = globeSilhouetteRadius(GLOBE_RADIUS)

// ---- 球面参照线：赤道 + 两条正交经线 + 南北回归线，随球一起转 ----

const RING_N = 72
/** 可见半球的 z 判据（单位球）：切点在 z = R²/D ≈ 0.238，取略靠内的值留出轮廓边 */
const RING_LIMB_Z = 0.22
/** 回归线的纬度：±30°，别贴着赤道挤成三线 */
const RING_TILT = Math.PI / 6

interface RingDef {
  id: string
  pts: Vec3[]
}

function sampleRing(gen: (t: number) => Vec3): Vec3[] {
  const pts: Vec3[] = []
  for (let i = 0; i < RING_N; i++) pts.push(gen((i / RING_N) * TAU))
  return pts
}

const RING_DEFS: RingDef[] = [
  { id: 'eq', pts: sampleRing(t => ({ x: Math.cos(t), y: 0, z: Math.sin(t) })) },
  { id: 'mx', pts: sampleRing(t => ({ x: Math.cos(t), y: Math.sin(t), z: 0 })) },
  { id: 'my', pts: sampleRing(t => ({ x: 0, y: Math.cos(t), z: Math.sin(t) })) },
  {
    id: 'n23',
    pts: sampleRing(t => ({
      x: Math.cos(t) * Math.cos(RING_TILT),
      y: Math.sin(RING_TILT),
      z: Math.sin(t) * Math.cos(RING_TILT),
    })),
  },
  {
    id: 's23',
    pts: sampleRing(t => ({
      x: Math.cos(t) * Math.cos(RING_TILT),
      y: -Math.sin(RING_TILT),
      z: Math.sin(t) * Math.cos(RING_TILT),
    })),
  },
]

const graph = useKnowledgeGraph({ physics: false })
const {
  visibleLayout, render,
  entityById, relationById, docById, linkById, folderById, containById, mentionById,
  viewBox, loading, error, selectedId, neighbors,
  nameOf, matchedIds, matchCount, graphCounts, nodeDirectory,
  selectNode, zoomAt, setViewportSize,
} = graph
const {
  selectedDoc, selectedEntity, selectedFolder,
  menuTarget, openNodeMenu,
  onMenuOpenDoc, onMenuExpandDoc, onMenuFilterFolder, onMenuFilterName,
  onMenuOpenEntity, onMenuClearFilter,
  onNavigate, onPanelNavigate, expandSelectedDoc,
  reload: reloadGraph, load, applyEntity, clearSelection,
} = useKnowledgeGraphPanels(graph)
const settings = useKnowledgeGraphSettingsStore()

const stageRef = ref<HTMLElement | null>(null)
const svgRef = ref<SVGSVGElement | null>(null)
const stageWidth = ref(0)
const hoverId = ref('')
const dragging = ref(false)
/** 指针在画布上：自转暂停，方便点选与读标签；移开即恢复 */
const pointerInside = ref(false)
const yaw = ref(YAW0)
const pitch = ref(PITCH0)
/** 根字号实际像素：外观设置会改它，胶囊与标签的换算都吃这一枚 */
const rootFontPx = ref(13)
let observer: ResizeObserver | null = null
let drag: DragState | null = null
let rafId = 0
let lastTs = 0
/** 系统减少动态 / 全局动效开关关掉时自转不启动（拖拽仍可手动转球） */
let autoRotate = true

function readRootFontPx(): void {
  const px = parseFloat(getComputedStyle(document.documentElement).fontSize)
  if (Number.isFinite(px) && px > 0) rootFontPx.value = px
}

// ---- 簇键：文件夹节点归自己，笔记归所属文件夹，实体跟第一个提及它的笔记走 ----

const clusterKeys = computed(() => {
  const map = new Map<string, string>()
  for (const id of folderById.value.keys()) map.set(id, id)
  for (const d of docById.value.values()) map.set(d.id, d.folder_id || '')
  for (const m of mentionById.value.values()) {
    if (map.has(m.entityId)) continue
    map.set(m.entityId, docById.value.get(m.docId)?.folder_id || '')
  }
  return map
})

/** 球面布局：每个文件夹一块「大陆」，成员铺在簇冠里。只在节点集变化时重算，
 *  自转的每一帧只做旋转 + 投影，不碰布局。 */
const globe = computed(() => layoutStarGlobe(
  visibleLayout.value.nodes.map(n => ({ id: n.id, weight: n.weight, hub: folderById.value.has(n.id) })),
  clusterKeys.value,
))

// ---- 形状映射（静态部分） ----

const colorIndex = computed(() => render.value.colorIndex)
/** 未登记的脏类型走中性档，不跟 person 抢同一个颜色；笔记/文件夹节点走各自的专档 */
const typeClass = (type: string) => {
  if (type === 'doc') return 'kg-doc'
  if (type === 'folder') return 'kg-folder'
  return type in colorIndex.value ? `kg-c${colorIndex.value[type] % PALETTE}` : 'kg-cx'
}

const labelSet = computed(() => {
  const set = new Set<string>()
  if (selectedId.value) set.add(selectedId.value)
  for (const id of neighbors.value.nodes) set.add(id)
  if (hoverId.value) set.add(hoverId.value)
  // 文件夹节点是「大陆」的簇心，簇名永远要看得见 —— 节点多了也不撤
  for (const id of folderById.value.keys()) set.add(id)
  if (visibleLayout.value.nodes.length <= DENSE_LABELS) for (const n of visibleLayout.value.nodes) set.add(n.id)
  return set
})

const viewBoxAttr = computed(() => {
  const v = viewBox.value
  return `${v.x} ${v.y} ${v.width} ${v.height}`
})

/** 文字按当前缩放反算世界单位，让标签在屏幕上恒定字号（viewBox 会把一切按比例缩放） */
const zoomRatio = computed(() => (stageWidth.value > 0 ? viewBox.value.width / stageWidth.value : 1))

/** 标签字号的世界单位值：胶囊宽度估算的基准 */
const fontUnits = computed(() => LABEL_REM * rootFontPx.value * zoomRatio.value)

const baseNodes = computed<NodeBase[]>(() => {
  const sel = selectedId.value
  const near = neighbors.value.nodes
  const labels = labelSet.value
  const ents = entityById.value
  const docs = docById.value
  const folders = folderById.value
  const matched = matchedIds.value
  const sizeFactor = settings.sizeFactor
  const hover = hoverId.value
  const out: NodeBase[] = []
  for (const n of visibleLayout.value.nodes) {
    const u = globe.value.points.get(n.id)
    if (!u) continue
    const e = ents.get(n.id)
    const isHub = folders.has(n.id)
    const hl = n.id === sel || near.has(n.id)
    const cls = [
      typeClass(n.group),
      isHub ? 'is-foldernode' : '',
      docs.has(n.id) ? 'is-docnode' : '',
      e && e.confidence < 0.5 ? 'is-weak' : '',
      e?.status === 'rejected' ? 'is-gone' : '',
      n.id === sel ? 'is-selected' : '',
      sel && !hl ? 'is-dim' : '',
      matched !== null && !matched.has(n.id) ? 'is-filtered' : '',
    ].filter(Boolean).join(' ')
    // 半径只乘显示系数（100 = 现状）；深度系数在每帧投影时另乘
    out.push({
      id: n.id,
      u,
      r: starNodeRadius(n.weight, sizeFactor),
      label: labels.has(n.id) ? n.label : '',
      cls,
      pill: isHub || n.id === sel || near.has(n.id) || n.id === hover,
    })
  }
  return out
})

// ---- 每帧的旋转与投影 ----

const projected = computed(() => {
  const y = yaw.value
  const p = pitch.value
  const out = new Map<string, ProjectedPoint>()
  for (const b of baseNodes.value) out.set(b.id, projectPoint(rotatePoint(b.u, y, p), GLOBE_RADIUS))
  return out
})

const nodeMarks = computed<NodeMark[]>(() => {
  const proj = projected.value
  const font = fontUnits.value
  const zoom = zoomRatio.value
  const out: NodeMark[] = []
  for (const b of baseNodes.value) {
    const p = proj.get(b.id)
    if (!p) continue
    // 近大远小：深度系数只调显示尺寸（0.72–1.0），命中判定跟最终半径走
    const r = b.r * (0.72 + 0.28 * depthFactor(p.scale))
    // 标签只贴正面半球：背面的转到眼前自然就有了
    const front = p.z <= 0
    const label = front ? b.label : ''
    out.push({
      id: b.id,
      x: p.x,
      y: p.y,
      depth: p.depth,
      r,
      label,
      cls: front ? b.cls : `${b.cls} is-back`,
      pill: b.pill && !!label,
      pillW: labelWidthUnits(label, font) + PILL_PAD_X * 2 * zoom,
      pillH: PILL_HEIGHT * zoom,
      labelY: r + 12,
    })
  }
  // 画家算法：远的（depth 大）先画，近的盖在上面
  out.sort((a, b) => b.depth - a.depth)
  return out
})

const edgeMarks = computed<EdgeMark[]>(() => {
  const proj = projected.value
  const sel = selectedId.value
  const near = neighbors.value.edges
  const rels = relationById.value
  const links = linkById.value
  const contains = containById.value
  const mentions = mentionById.value
  // 连线粗细倍率（P2 滑杆）：只乘系数，starEdgeWidth 的钳制上下限照旧
  const weightFactor = settings.weightFactor
  // 四种线型必须一眼可分：语义关系实线；从属细实线（弱化，纯结构）；
  // 共现虚线 + 「共现 n」（统计相似度）；提及点线 + 「提及」（导航通路）。少一样都会让人误读。
  const showAllLabels = visibleLayout.value.edges.length <= DENSE_LABELS
  const matched = matchedIds.value
  const out: EdgeMark[] = []
  for (const e of visibleLayout.value.edges) {
    const a = proj.get(e.source)
    const b = proj.get(e.target)
    if (!a || !b) continue
    const r = rels.get(e.id)
    const l = links.get(e.id)
    const c = contains.get(e.id)
    const m = mentions.get(e.id)
    const hl = near.has(e.id)
    // 两端都被筛掉的边跟着淡出去（有一端还命中就保留，给用户留「路标」）
    const filtered = matched !== null && !matched.has(e.source) && !matched.has(e.target)
    // 两端都转到背面才压暗：跨半球的边是「路标」，保留给人找
    const back = a.z > 0 && b.z > 0
    const front = a.z <= 0 && b.z <= 0
    const cls = [
      back ? 'is-back' : '',
      c ? 'is-contain' : '',
      l ? 'is-cooc' : '',
      m ? 'is-mention' : '',
      r && r.confidence < 0.5 ? 'is-weak' : '',
      r?.status === 'rejected' ? 'is-gone' : '',
      hl ? 'is-hl' : '',
      sel && !hl ? 'is-dim' : '',
      filtered ? 'is-filtered' : '',
    ].filter(Boolean).join(' ')
    const label = l && front && (showAllLabels || hl)
      ? `共现 ${l.shared_entities}`
      : (m && front && (showAllLabels || hl) ? '提及' : '')
    const tip = l && l.shared_names.length
      ? `共现实体：${l.shared_names.join('、')}`
      : (c ? `「${nameOf(c.docId)}」属于文件夹「${nameOf(c.folderId)}」`
        : (m ? `${nameOf(m.docId)} 提及 ${nameOf(m.entityId)}` : ''))
    out.push({
      id: e.id, x1: a.x, y1: a.y, x2: b.x, y2: b.y, w: starEdgeWidth(e.weight, weightFactor), cls,
      mx: (a.x + b.x) / 2, my: (a.y + b.y) / 2, label, tip,
    })
  }
  return out
})

/** 参照线每帧重画：只把可见半球的采样点连成折线，转到背面自动消失 */
const rings = computed<{ id: string; d: string }[]>(() => {
  const y = yaw.value
  const p = pitch.value
  const out: { id: string; d: string }[] = []
  for (const ring of RING_DEFS) {
    let d = ''
    let open = false
    // 多走一圈收尾：闭合的圈从背面绕回来时首尾正好接上
    for (let i = 0; i <= RING_N; i++) {
      const rp = rotatePoint(ring.pts[i % RING_N], y, p)
      if (rp.z <= RING_LIMB_Z) {
        const pr = projectPoint(rp, GLOBE_RADIUS)
        d += `${open ? 'L' : 'M'}${pr.x.toFixed(1)} ${pr.y.toFixed(1)}`
        open = true
      } else {
        open = false
      }
    }
    if (d) out.push({ id: ring.id, d })
  }
  return out
})

/** 有没有图看的是「库里有没有节点」，不是「视口里此刻有没有」 */
const showGraph = computed(() => !error.value && visibleLayout.value.nodes.length > 0)

const emptyTitle = computed(() => {
  if (error.value) return error.value
  if (loading.value) return KG_EMPTY_LOADING
  return KG_EMPTY_TITLE
})
/** 副句只在「真空」时给行动指引；加载中 / 报错保持单行，不叠无关文案 */
const emptySub = computed(() => (error.value || loading.value ? '' : KG_EMPTY_SUB))

// ---- 视口：把星球收拢进舞台（球心恒在原点，平移交给旋转） ----

function fitView(): void {
  const half = silhouette + GLOBE_PAD
  const aspect = viewBox.value.width / viewBox.value.height
  let w = Math.max(half * 2, MIN_VIEW)
  let h = w / aspect
  if (h < half * 2) {
    h = half * 2
    w = h * aspect
  }
  viewBox.value = { x: -w / 2, y: -h / 2, width: w, height: h }
}

/** 首次拿到「有节点 + 有舞台尺寸」才收拢一次；追加节点不重排视口（与平面视图同口径） */
let needsFit = true
watch([globe, stageWidth], () => {
  if (!needsFit || stageWidth.value <= 0 || globe.value.points.size === 0) return
  needsFit = false
  fitView()
})

// ---- 交互：拖拽即转球 / 滚轮缩放 ----

function onWheel(e: WheelEvent): void {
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

function listenPointer(): void {
  window.addEventListener('pointermove', onPointerMove)
  window.addEventListener('pointerup', onPointerUp)
  window.addEventListener('pointercancel', onPointerUp)
}

function clearPointer(): void {
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerup', onPointerUp)
  window.removeEventListener('pointercancel', onPointerUp)
  drag = null
  dragging.value = false
}

function onNodeDown(e: PointerEvent, n: NodeMark): void {
  if (e.button !== 0) return
  drag = { id: n.id, startX: e.clientX, startY: e.clientY, lastX: e.clientX, lastY: e.clientY, moved: false }
  dragging.value = true
  listenPointer()
}

function onStageDown(e: PointerEvent): void {
  if (e.button !== 0) return
  drag = { id: '', startX: e.clientX, startY: e.clientY, lastX: e.clientX, lastY: e.clientY, moved: false }
  dragging.value = true
  listenPointer()
}

function onPointerMove(e: PointerEvent): void {
  const d = drag
  if (!d) return
  if (!d.moved && Math.hypot(e.clientX - d.startX, e.clientY - d.startY) < DRAG_THRESHOLD) return
  d.moved = true
  yaw.value = (yaw.value + (e.clientX - d.lastX) * DRAG_SENS) % TAU
  pitch.value = Math.min(PITCH_LIMIT, Math.max(-PITCH_LIMIT, pitch.value + (e.clientY - d.lastY) * DRAG_SENS))
  d.lastX = e.clientX
  d.lastY = e.clientY
}

function onPointerUp(): void {
  const d = drag
  clearPointer()
  // 没拖过 = 点击：选中并补齐邻居；拖过 = 转了球，不再当点击
  if (d && d.id && !d.moved) void selectNode(d.id)
}

function onNodeContextMenu(e: MouseEvent, n: NodeMark): void {
  openNodeMenu(n.id, e.clientX, e.clientY)
}

// ---- 页头契约：导航定位 / 复位 / 重载，与另两个视图同名同型 ----

/** 图谱节点导航的星图定位：把目标节点转到面向相机的一侧 + hover 高亮。
 *  不 selectNode —— 选中会补邻居，节点一变球面布局整体重算，导航反而成了捣乱。 */
function focusNode(id: string): void {
  const u = globe.value.points.get(id)
  if (!u) return
  const f = yawPitchToFace(u)
  yaw.value = f.yaw
  pitch.value = f.pitch
  hoverId.value = id
}

/** 面板行导航：转到节点正面 + 选中（与平面视图的 locateNode 同口径） */
function locateNode(id: string): void {
  const u = globe.value.points.get(id)
  if (!u) return
  const f = yawPitchToFace(u)
  yaw.value = f.yaw
  pitch.value = f.pitch
  void selectNode(id)
}

function resetView(): void {
  yaw.value = YAW0
  pitch.value = PITCH0
  needsFit = false
  fitView()
}

function reload(): void {
  needsFit = true
  reloadGraph()
}

defineExpose({
  reload,
  resetView,
  nodeDirectory, graphCounts, matchCount, focusNode,
})

// ---- 主循环：常速自转，悬停 / 拖拽 / 无节点时停（停了就一帧都不重算） ----

function loop(ts: number): void {
  rafId = requestAnimationFrame(loop)
  const dt = lastTs > 0 ? (ts - lastTs) / 1000 : 0
  lastTs = ts
  if (dt <= 0 || !autoRotate || dragging.value || pointerInside.value || !showGraph.value) return
  yaw.value = (yaw.value + AUTO_SPEED * dt) % TAU
}

onMounted(() => {
  readRootFontPx()
  autoRotate = !window.matchMedia('(prefers-reduced-motion: reduce)').matches
    && document.documentElement.dataset.animation !== 'false'
  const el = stageRef.value
  if (!el || typeof ResizeObserver === 'undefined') return
  observer = new ResizeObserver(entries => {
    const box = entries[0]?.contentRect
    if (!box || box.width <= 0 || box.height <= 0) return
    readRootFontPx()
    stageWidth.value = box.width
    setViewportSize(box.width, box.height)
  })
  observer.observe(el)
  rafId = requestAnimationFrame(loop)
})

onUnmounted(() => {
  cancelAnimationFrame(rafId)
  rafId = 0
  observer?.disconnect()
  observer = null
  clearPointer()
})
</script>

<style scoped src="./knowledge-star-graph.css"></style>
