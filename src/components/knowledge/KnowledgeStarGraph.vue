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
        <!-- 体积球渐变：十个角色档各一枚，--kg-stop 指角色令牌，stop 混色规则收敛在 CSS -->
        <defs>
          <radialGradient
            v-for="g in ballGradients"
            :id="g.id"
            :key="g.id"
            cx="0.38"
            cy="0.3"
            r="0.82"
            :style="{ '--kg-stop': g.token }"
          >
            <stop class="kgs-ball-hi" offset="0" />
            <stop class="kgs-ball-mid" offset="0.52" />
            <stop class="kgs-ball-lo" offset="1" />
          </radialGradient>
        </defs>
        <line
          v-for="e in edgeMarks"
          :key="e.id"
          class="kgs-edge"
          :class="e.cls"
          :x1="e.x1"
          :y1="e.y1"
          :x2="e.x2"
          :y2="e.y2"
          :style="{ '--kg-w': e.w }"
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
          :class="[n.cls, n.id === nudgeId ? 'is-nudge' : '']"
          :transform="`translate(${n.x} ${n.y})`"
          @pointerdown.stop="onNodeDown($event, n)"
          @pointerenter="hoverId = n.id"
          @pointerleave="hoverId = ''"
          @contextmenu.prevent.stop="onNodeContextMenu($event, n)"
        >
          <circle class="kgs-body" :r="n.r" />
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
    v-if="!embedded && selectedDoc"
    :doc="selectedDoc"
    placement="side"
    @close="clearSelection"
    @navigate="onPanelNavigate"
    @expand="expandSelectedDoc"
  />

  <!-- 文件夹档：同一面板组件的从属笔记清单形态（数据全在前端 containById，零请求） -->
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
 * 知识图谱星图视图：自动旋转的 SVG 手写「分子群」，按文件夹分「分子」。
 *
 * GPU 已于 2026-12-16 解禁（main.ts 三项渲染开关已移除，WebGL 仅星河档使用），本视图仍为
 * 守卫钉死的手写 SVG，canvas 也已随旧球面档退役 —— 「3D」由本组件用纯 SVG 实现：布局与旋转投影全在
 * utils/knowledge-star-core.ts（纯函数、单测钉死），这里每帧先做簇内自转、再叠加全局
 * 公转，按深度画家算法重排节点，并承接指针交互（拖拽即转、悬停暂停、滚轮缩放）。
 * 节点渲染是分子式「体积球」：defs 里十档径向渐变（焦点偏左上，高光→本色→暗部），
 * 着色档类名各引一枚；连线加粗成圆头「棍」，球棍模型与预览页同一视觉语言。
 *
 * 「业务字段 → 形状与样式」的映射和面板与右键菜单走 composables/useKnowledgeGraphPanels，
 * 与平面视图同一分工同一接线，语义不会漂。与平面视图的差别只有两处：坐标来自分子
 * 布局（所以 useKnowledgeGraph 传 physics: false，不跑用不上的物理循环）；标签只贴
 * 正面，转到背面自动隐去。
 */
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { useKnowledgeGraph } from '../../composables/useKnowledgeGraph'
import { KG_EMPTY_LOADING, KG_EMPTY_SUB, KG_EMPTY_TITLE } from '../../composables/knowledge-graph/empty-copy'
import { useKnowledgeGraphPanels } from '../../composables/useKnowledgeGraphPanels'
import { useKnowledgeGraphSettingsStore } from '@/stores/knowledge-graph-settings'
import { KG_ENTITY_TYPES } from '@/api/knowledge-graph'
import KnowledgeEntityPanel from './KnowledgeEntityPanel.vue'
import KnowledgeDocPanel from './KnowledgeDocPanel.vue'
import KgNodeContextMenu from './KgNodeContextMenu.vue'
import {
  clampNudge,
  depthFactor,
  labelWidthUnits,
  layoutMolecules,
  moleculeExtent,
  projectWorld,
  PITCH_LIMIT,
  rotatePoint,
  starEdgeWidth,
  starNodeRadius,
  type MoleculeCluster,
  type ProjectedPoint,
  type Vec3,
} from '@/utils/knowledge-star-core'
import type { DragState, EdgeMark, NodeBase, NodeMark } from './knowledge-star-marks'

/** 嵌入页面壳层时面板由壳层的检视列统一承载，视图自身不再叠弹窗 */
defineProps<{ embedded?: boolean }>()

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
/** 世界半径：节点半径、标签字号与视口尺寸都相对它取档 */
const WORLD_RADIUS = 400
/** 视口收拢时在分子云外接圆外留的余量（世界单位），给标签留地 */
const WORLD_PAD = 90
/** 全局公转速度（rad/s）：整片分子云绕场景中心的 Y 轴常速转 */
const AUTO_SPEED = 0.08
/** 簇内自转速度（rad/s）：每颗分子绕自己的轴转，相位各不相同 */
const SPIN_SPEED = 0.12
/** 拖拽旋转灵敏度（rad/px）与初始视角 */
const DRAG_SENS = 0.006
const YAW0 = 0.6
const PITCH0 = -0.25
const TAU = Math.PI * 2
/** 松手惯性：指数衰减时间常数（s），小于该角速度视为停稳 */
const INERTIA_DECAY = 2.2
const INERTIA_STOP = 0.02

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
/** 正在拖拽的原子 id：模板给它 is-nudge 态，渲染层照常叠加它的持久偏移 */
const nudgeId = ref('')
/** 单节点拖拽的持久偏移（投影平面系 / viewBox 像素）：每个原子一枚，松手保留，
 *  视图重建即清零（与视角状态同级，不进后端、不落库）。
 *  reactive：Map 的 set/delete 才会触发 projected 重算（ref(new Map) 的 set 不响应）。 */
const nodeOffsets = reactive(new Map<string, Vec3>())
/** 松手惯性（rad/s）：仅场景拖拽产出，loop 里指数衰减到停 */
let inertia: { vx: number; vy: number } | null = null
/** 指针在画布上：自转暂停，方便点选与读标签；移开即恢复 */
const pointerInside = ref(false)
const yaw = ref(YAW0)
const pitch = ref(PITCH0)
/** 视角平移（世界单位）：导航定位时把目标分子居中，resetView 清零 */
const viewOffset = ref({ x: 0, y: 0 })
/** 根字号实际像素：外观设置会改它，胶囊与标签的换算都吃这一枚 */
const rootFontPx = ref(13)
let observer: ResizeObserver | null = null
let drag: DragState | null = null
let rafId = 0
let lastTs = 0
/** 自转时钟（s）：只给簇内自转用，与全局 yaw 同一节流条件 */
let spinClock = 0
/** 系统减少动态 / 全局动效开关关掉时自转不启动（拖拽仍可手动转场景） */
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

/** 分子布局：每个文件夹一颗分子（簇心原子 + 整球点云成员），散布互不相碰。
 *  只在节点集变化时重算；自转的每一帧只做簇内自转 + 全局公转 + 投影，不碰布局。 */
const molecules = computed(() => layoutMolecules(
  visibleLayout.value.nodes.map(n => ({ id: n.id, weight: n.weight, hub: folderById.value.has(n.id) })),
  clusterKeys.value,
))

/** 簇键 → 分子：每帧双轴变换按它取自转参数，避免遍历查找 */
const clusterByKey = computed(() => {
  const map = new Map<string, MoleculeCluster>()
  for (const c of molecules.value.clusters) map.set(c.key, c)
  return map
})

/** 分子云外接半径（归一化）：视口收拢按它定尺寸 */
const extent = computed(() => moleculeExtent(molecules.value))

// ---- 形状映射（静态部分） ----

/** 体积球渐变档位：id 与着色档类名一一对应（见 typeClass），
 *  每枚只在 defs 上绑 --kg-stop 指向角色令牌，三段混色规则收敛在 CSS 一处 */
const ballGradients = [
  { id: 'kgb-c0', token: 'var(--accent-primary)' },
  { id: 'kgb-c1', token: 'var(--accent-purple)' },
  { id: 'kgb-c2', token: 'var(--accent-green)' },
  { id: 'kgb-c3', token: 'var(--accent-orange)' },
  { id: 'kgb-c4', token: 'var(--accent-cyan)' },
  { id: 'kgb-c5', token: 'var(--accent-yellow)' },
  { id: 'kgb-c6', token: 'var(--accent-indigo)' },
  { id: 'kgb-cx', token: 'var(--text-tertiary)' },
  { id: 'kgb-doc', token: 'var(--accent-cyan)' },
  { id: 'kgb-folder', token: 'var(--kb-zhu)' },
]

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
  const folders = folderById.value
  const matched = matchedIds.value
  const sizeFactor = settings.sizeFactor
  const hover = hoverId.value
  const out: NodeBase[] = []
  for (const n of visibleLayout.value.nodes) {
    const key = clusterKeys.value.get(n.id) ?? ''
    const u = molecules.value.members.get(key)?.get(n.id)
    if (!u) continue
    const e = ents.get(n.id)
    const isHub = folders.has(n.id)
    const hl = n.id === sel || near.has(n.id)
    const cls = [
      typeClass(n.group),
      isHub ? 'is-foldernode' : '',
      e && e.confidence < 0.5 ? 'is-weak' : '',
      e?.status === 'rejected' ? 'is-gone' : '',
      n.id === sel ? 'is-selected' : '',
      sel && !hl ? 'is-dim' : '',
      matched !== null && !matched.has(n.id) ? 'is-filtered' : '',
      hover && n.id === hover ? 'is-hover' : '',
    ].filter(Boolean).join(' ')
    // 半径只乘显示系数（100 = 现状）；深度系数在每帧投影时另乘
    out.push({
      id: n.id,
      clusterKey: key,
      u,
      r: starNodeRadius(n.weight, sizeFactor),
      label: labels.has(n.id) ? n.label : '',
      cls,
      pill: isHub || n.id === sel || near.has(n.id) || n.id === hover || n.id === nudgeId.value,
    })
  }
  return out
})

// ---- 每帧的簇内自转 + 全局公转与投影 ----

const projected = computed(() => {
  const y = yaw.value
  const p = pitch.value
  const spin = spinClock * SPIN_SPEED
  const ox = viewOffset.value.x
  const oy = viewOffset.value.y
  const clusters = clusterByKey.value
  const out = new Map<string, ProjectedPoint>()
  for (const b of baseNodes.value) {
    const c = clusters.get(b.clusterKey)
    if (!c) continue
    // 第一轴：簇内自转（绕各自倾角的轴）——局部单位点 → 分子半径像素
    const local = rotatePoint(b.u, spin + c.spinPhase, c.tilt)
    const world = {
      x: (c.center.x + c.radius * local.x) * WORLD_RADIUS,
      y: (c.center.y + c.radius * local.y) * WORLD_RADIUS,
      z: (c.center.z + c.radius * local.z) * WORLD_RADIUS,
    }
    // 第二轴：全局公转（绕场景中心的 Y/X）+ 透视投影 + 导航平移
    const pr = projectWorld(rotatePoint(world, y, p), WORLD_RADIUS)
    // 单节点拖拽的持久偏移：投影平面系（viewBox 像素）里的整体平移，与深度无关，
    // 所以拖拽 1:1 跟手；z 恒 0 —— 偏移不参与前后景判定，原子不会「跑到背面」
    const off = nodeOffsets.get(b.id)
    out.set(b.id, { ...pr, x: pr.x + ox + (off?.x ?? 0), y: pr.y + oy + (off?.y ?? 0) })
  }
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
  // 一律实线（2026-12-14 口径：只画真实的线）：语义关系实线；从属细实线（弱化，
  // 纯结构）；共现降存在感 + 「共现 n」（统计相似度）；提及黄色 + 「提及」（导航通路）。
  // 少一样都会让人误读。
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

/** 有没有图看的是「库里有没有节点」，不是「视口里此刻有没有」 */
const showGraph = computed(() => !error.value && visibleLayout.value.nodes.length > 0)

const emptyTitle = computed(() => {
  if (error.value) return error.value
  if (loading.value) return KG_EMPTY_LOADING
  return KG_EMPTY_TITLE
})
/** 副句只在「真空」时给行动指引；加载中 / 报错保持单行，不叠无关文案 */
const emptySub = computed(() => (error.value || loading.value ? '' : KG_EMPTY_SUB))

// ---- 视口：把分子云收拢进舞台（场景中心恒在原点，导航平移走 viewOffset） ----

function fitView(): void {
  const half = extent.value * WORLD_RADIUS + WORLD_PAD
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
watch([molecules, stageWidth], () => {
  if (!needsFit || stageWidth.value <= 0 || molecules.value.members.size === 0) return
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
  // 只有主动松手才配走 onPointerUp（产惯性 / 当点击）；系统取消与失焦都纯收束
  window.addEventListener('pointerup', onPointerUp)
  window.addEventListener('pointercancel', onPointerCancel)
  // 拖出窗口 / Alt-Tab 切走时 pointerup 可能永远不来，blur 兜底收束，
  // 否则 drag 永挂、dragging 永真，星图会僵住且之后所有拖拽都失效
  window.addEventListener('blur', onPointerCancel)
}

/** 被动收束（系统取消手势 / 失焦）：本次位移保留在 nodeOffsets 里，不留惯性 */
function onPointerCancel(): void {
  clearPointer()
}

function clearPointer(): void {
  window.removeEventListener('pointermove', onPointerMove)
  window.removeEventListener('pointerup', onPointerUp)
  window.removeEventListener('pointercancel', onPointerUp)
  window.removeEventListener('blur', onPointerCancel)
  const d = drag
  if (d && d.target) {
    try {
      if (d.target.hasPointerCapture?.(d.pid)) d.target.releasePointerCapture(d.pid)
    } catch { /* 元素已卸载 / 不支持捕获时忽略 */ }
  }
  drag = null
  dragging.value = false
  nudgeId.value = ''
}

/** 指针捕获到事件当前元素：拖着跑出窗口再松手，pointerup 依然回到这里 */
function captureDrag(e: PointerEvent): void {
  try {
    (e.currentTarget as Element | null)?.setPointerCapture?.(e.pointerId)
  } catch { /* 不支持捕获的环境忽略 */ }
}

function onNodeDown(e: PointerEvent, n: NodeMark): void {
  if (e.button !== 0) return
  drag = {
    id: n.id, startX: e.clientX, startY: e.clientY, lastX: e.clientX, lastY: e.clientY,
    moved: false, vx: 0, vy: 0, lastT: 0,
    pid: e.pointerId, target: e.currentTarget as Element | null,
  }
  dragging.value = true
  nudgeId.value = n.id
  inertia = null
  captureDrag(e)
  listenPointer()
}

function onStageDown(e: PointerEvent): void {
  if (e.button !== 0) return
  drag = {
    id: '', startX: e.clientX, startY: e.clientY, lastX: e.clientX, lastY: e.clientY,
    moved: false, vx: 0, vy: 0, lastT: 0,
    pid: e.pointerId, target: e.currentTarget as Element | null,
  }
  dragging.value = true
  inertia = null
  captureDrag(e)
  listenPointer()
}

/** 拖单个原子：屏幕位移按舞台尺寸折算成 viewBox 像素，叠加进它的持久偏移。
 *  偏移存在投影平面系里 —— 渲染时在最终坐标上平移，深度不变，拖拽因此 1:1 跟手；
 *  限幅 = 半个画面（viewBox 对角线的一半），节点可拖到画布任意位置而不被分子簇拴住。 */
function nudgeNodeByPointer(d: DragState, e: PointerEvent): void {
  const box = svgRef.value?.getBoundingClientRect()
  if (!box || box.width <= 0 || box.height <= 0) return
  const dxVb = ((e.clientX - d.lastX) / box.width) * viewBox.value.width
  const dyVb = ((e.clientY - d.lastY) / box.height) * viewBox.value.height
  const prev = nodeOffsets.get(d.id)
  // 自适应全屏：半径取画布自身尺寸，缩放/视图变化时跟着走，不写死世界单位
  const limit = Math.hypot(viewBox.value.width, viewBox.value.height) / 2
  const limited = clampNudge(
    { x: (prev?.x ?? 0) + dxVb, y: (prev?.y ?? 0) + dyVb, z: 0 },
    limit,
  )
  nodeOffsets.set(d.id, limited)
}

function onPointerMove(e: PointerEvent): void {
  const d = drag
  if (!d) return
  if (!d.moved && Math.hypot(e.clientX - d.startX, e.clientY - d.startY) < DRAG_THRESHOLD) return
  d.moved = true
  if (d.id) {
    nudgeNodeByPointer(d, e)
    d.lastX = e.clientX
    d.lastY = e.clientY
    return
  }
  // 场景拖拽：改 yaw/pitch，同时平滑出角速度给松手惯性用
  const now = performance.now()
  const dtSec = Math.min(0.1, Math.max(0.008, (now - d.lastT) / 1000))
  d.vx = d.vx * 0.7 + ((e.clientX - d.lastX) * DRAG_SENS) / dtSec * 0.3
  d.vy = d.vy * 0.7 + ((e.clientY - d.lastY) * DRAG_SENS) / dtSec * 0.3
  yaw.value = (yaw.value + (e.clientX - d.lastX) * DRAG_SENS) % TAU
  pitch.value = Math.min(PITCH_LIMIT, Math.max(-PITCH_LIMIT, pitch.value + (e.clientY - d.lastY) * DRAG_SENS))
  d.lastX = e.clientX
  d.lastY = e.clientY
  d.lastT = now
}

function onPointerUp(): void {
  const d = drag
  clearPointer()
  if (!d) return
  // 场景拖拽松手且还有速度 → 惯性接管（减少动态模式不产惯性；节点拖拽不产惯性）
  if (!d.id && d.moved && autoRotate) inertia = { vx: d.vx, vy: d.vy }
  // 没拖过 = 点击：选中并补齐邻居；拖过 = 已经动过了，不再当点击
  if (d.id && !d.moved) void selectNode(d.id)
}

function onNodeContextMenu(e: MouseEvent, n: NodeMark): void {
  openNodeMenu(n.id, e.clientX, e.clientY)
}

// ---- 页头契约：导航定位 / 复位 / 重载，与另两个视图同名同型 ----

/** 把目标所在的分子的簇心平移到场景中心（viewOffset），画面聚焦这颗分子。
 *  不转 yaw/pitch：分子各自在转，转到「正对相机」没有稳定解，平移才是确定动作。 */
function centerOn(id: string): void {
  const marks = nodeMarks.value
  // 文件夹簇的键就是 hub 节点 id；空串簇没有 hub，退化为目标节点自身
  const key = clusterKeys.value.get(id)
  const hubId = key && folderById.value.has(key) ? key : id
  const mark = marks.find(m => m.id === hubId) ?? marks.find(m => m.id === id)
  if (!mark) return
  viewOffset.value = { x: -mark.x, y: -mark.y }
}

/** 图谱节点导航的星图定位：居中目标分子 + hover 高亮。
 *  不 selectNode —— 选中会补邻居，节点一变分子布局整体重算，导航反而成了捣乱。 */
function focusNode(id: string): void {
  centerOn(id)
  hoverId.value = id
}

/** 面板行导航：居中目标分子 + 选中（与平面视图的 locateNode 同口径） */
function locateNode(id: string): void {
  centerOn(id)
  void selectNode(id)
}

function resetView(): void {
  yaw.value = YAW0
  pitch.value = PITCH0
  viewOffset.value = { x: 0, y: 0 }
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

// ---- 主循环：常速公转 + 簇内自转，悬停 / 拖拽 / 无节点时停（停了就一帧都不重算） ----

function loop(ts: number): void {
  rafId = requestAnimationFrame(loop)
  const dt = lastTs > 0 ? (ts - lastTs) / 1000 : 0
  lastTs = ts
  if (dt <= 0 || !showGraph.value) return
  // 交互期（拖拽/悬停）自转公转全停；减少动态模式下也不自动转
  if (dragging.value || pointerInside.value || !autoRotate) return
  if (inertia) {
    // 松手惯性：按末速度继续转，指数衰减到停稳
    yaw.value = (yaw.value + inertia.vx * dt) % TAU
    pitch.value = Math.min(PITCH_LIMIT, Math.max(-PITCH_LIMIT, pitch.value + inertia.vy * dt))
    const decay = Math.exp(-INERTIA_DECAY * dt)
    inertia.vx *= decay
    inertia.vy *= decay
    if (Math.hypot(inertia.vx, inertia.vy) < INERTIA_STOP) inertia = null
  } else {
    yaw.value = (yaw.value + AUTO_SPEED * dt) % TAU
  }
  spinClock += dt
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
