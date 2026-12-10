<template>
  <div ref="stageRef" class="kgs">
    <canvas
      ref="canvasRef"
      class="kgs-canvas"
      :style="{ cursor: cursorKind }"
      role="img"
      aria-label="知识图谱 3D 球形视图"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerleave="onPointerLeave"
      @wheel.prevent="onWheel"
    ></canvas>

    <div v-if="!hasNodes" class="kgs-empty">
      <p class="kgs-empty-text">{{ emptyText }}</p>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 知识图谱 3D 球形视图（骨架版）。
 *
 * GPU 全禁（electron/main.ts 的 --disable-gpu 系列开关，回归守卫
 * electron/main-gpu-switches.test.ts 钉死），WebGL 上下文不可用，所以「3D」走
 * Canvas 2D 伪投影：Fibonacci 球面布点 → 每帧绕 Y/X 轴旋转 → 透视投影
 * （近大远小）→ 按深度画家算法绘制。几何全是纯函数，住在
 * utils/knowledge-sphere-core.ts，与 shared/knowledge-graph-layout.ts 同一分工。
 *
 * 数据契约与 KnowledgeGraphView 平级：同一份 useKnowledgeGraph（节点 / 边 /
 * 着色档位 / 选中与高亮），骨架阶段不含文档面板与右键菜单；集成时在
 * KnowledgeGraphPage 里与 KnowledgeGraphView 二选一挂载即可。
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useKnowledgeGraph } from '../../composables/useKnowledgeGraph'
import { useKnowledgeGraphSettingsStore } from '@/stores/knowledge-graph-settings'
import {
  depthFactor,
  fibonacciSphere,
  parseColor,
  projectPoint,
  rotatePoint,
  sphereEdgeWidth,
  sphereNodeRadius,
  type ProjectedPoint,
  type Vec3,
} from '@/utils/knowledge-sphere-core'
import type { KgEdge } from '../../../shared/knowledge-graph-layout'

const {
  visibleLayout, render,
  loading, error,
  selectedId, neighbors,
  nodeDirectory, graphCounts, matchCount,
  load, selectNode,
} = useKnowledgeGraph()
const settings = useKnowledgeGraphSettingsStore()

/** 着色档位 → :root CSS 令牌。与 knowledge-graph-view.css 的 .kg-c0..kg-c6 同序：
 *  canvas 拿不到 scoped 类，这是当前约束下的显式映射，改档位两处要同步。 */
const SLOT_VARS = [
  '--accent-primary', '--accent-purple', '--accent-green', '--accent-orange',
  '--accent-cyan', '--accent-yellow', '--accent-indigo',
] as const

/** 渲染要用的全部 :root 令牌（调色板每 30 帧轮询重读，主题切换自动跟上） */
const PALETTE_VARS = [
  ...SLOT_VARS,
  '--kb-zhu', '--text-tertiary', '--text-secondary', '--text-primary', '--bg-base',
] as const

/** 标签阈值：节点超过它只给选中项 / 邻居 / hover 贴标签，否则整屏文字互相压住 */
const DENSE_LABELS = 120
const TAU = Math.PI * 2
/** 自转角速度（rad/s）：慢到不晕，能看出球在转 */
const AUTO_SPEED = 0.08
const DRAG_SENS = 0.006
const PITCH_LIMIT = 1.45
const ZOOM_MIN = 0.4
const ZOOM_MAX = 3
const DRAG_THRESHOLD = 4
/** 令牌读取失败时的中性兜底（只身处于主题未加载完成的头几帧，正常不会是它） */
const NEUTRAL_COLOR = 'rgb(148, 148, 156)'

/** 球面参照线采样点数：两条大圆（赤道 / 经线）逐点旋转投影，转出「球」的存在感 */
const RING_N = 72
const EQUATOR_PTS: Vec3[] = []
const MERIDIAN_PTS: Vec3[] = []
for (let i = 0; i < RING_N; i++) {
  const a = (i / RING_N) * TAU
  EQUATOR_PTS.push({ x: Math.cos(a), y: 0, z: Math.sin(a) })
  MERIDIAN_PTS.push({ x: 0, y: Math.cos(a), z: Math.sin(a) })
}

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v))

const palette = ref<Record<string, string>>({})

function readPalette(): void {
  const cs = getComputedStyle(document.documentElement)
  const next: Record<string, string> = {}
  for (const name of PALETTE_VARS) next[name] = cs.getPropertyValue(name).trim()
  palette.value = next
}

const varColor = (name: string) => palette.value[name] || NEUTRAL_COLOR

/** 分组 → 角色令牌：doc/folder 走各自专档，实体按着色档位表取档，脏类型走中性档 */
const roleVar = (group: string): string => {
  if (group === 'doc') return '--accent-cyan'
  if (group === 'folder') return '--kb-zhu'
  const idx = render.value.colorIndex[group]
  if (idx === undefined) return '--text-tertiary'
  return SLOT_VARS[idx % SLOT_VARS.length]
}

/** hex / rgb() → rgba()；解析不了就原样返回（宁可不透明也不画错色） */
function withAlpha(color: string, alpha: number): string {
  const rgb = parseColor(color)
  if (!rgb) return color
  return `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${clamp(alpha, 0, 1)})`
}

const hasNodes = computed(() => visibleLayout.value.nodes.length > 0)

const emptyText = computed(() => {
  if (error.value) return error.value
  if (loading.value) return '正在加载知识图谱…'
  return '还没有笔记'
})

/** 单位球落点：nodes 集合变化才重算；同序输入 → 同位落点，切换筛选不会满屏跳 */
const unitPoints = computed(() => {
  const ns = visibleLayout.value.nodes
  const pts = fibonacciSphere(ns.length, 1)
  const map = new Map<string, Vec3>()
  ns.forEach((n, i) => {
    const p = pts[i]
    if (p) map.set(n.id, p)
  })
  return map
})

// ---- 视参与渲染调度 ----

const stageRef = ref<HTMLElement | null>(null)
const canvasRef = ref<HTMLCanvasElement | null>(null)
const yaw = ref(0.6)
const pitch = ref(-0.25)
const viewScale = ref(1)
const autoRotate = ref(true)
const hoverId = ref('')
const dragging = ref(false)
const cursorKind = computed(() => (dragging.value ? 'grabbing' : (hoverId.value ? 'pointer' : 'grab')))

let ctx: CanvasRenderingContext2D | null = null
let dpr = 1
let rafId = 0
let lastTs = 0
let frameNo = 0
let dirty = true
let resizeObserver: ResizeObserver | null = null

interface DrawNode {
  id: string
  group: string
  label: string
  weight: number
  pr: ProjectedPoint
  /** 最终绘制半径（含深度系数与选中放大），命中检测也用它 */
  r: number
}

/** 最近一帧的绘制结果：hover 命中检测读它，不重复做投影计算 */
const lastHits = ref<DrawNode[]>([])

function draw(): void {
  const canvas = canvasRef.value
  const c = ctx
  if (!canvas || !c) return
  const w = canvas.clientWidth
  const h = canvas.clientHeight
  if (w <= 0 || h <= 0) return
  c.save()
  c.scale(dpr, dpr)
  c.clearRect(0, 0, w, h)

  const cx = w / 2
  const cy = h / 2
  const R = Math.max(1, Math.min(w, h) * 0.34 * viewScale.value)
  const sel = selectedId.value
  const near = neighbors.value.nodes
  const sizeFactor = settings.sizeFactor
  const widthFactor = settings.weightFactor

  // 球体底光：极淡的径向渐变把球从背景里托出来（解析失败就跳过，宁可不画也不画错色）
  const glowRgb = parseColor(varColor('--accent-primary'))
  if (glowRgb) {
    const grad = c.createRadialGradient(cx, cy, R * 0.2, cx, cy, R * 1.75)
    grad.addColorStop(0, `rgba(${glowRgb[0]}, ${glowRgb[1]}, ${glowRgb[2]}, 0.07)`)
    grad.addColorStop(0.55, `rgba(${glowRgb[0]}, ${glowRgb[1]}, ${glowRgb[2]}, 0.028)`)
    grad.addColorStop(1, `rgba(${glowRgb[0]}, ${glowRgb[1]}, ${glowRgb[2]}, 0)`)
    c.fillStyle = grad
    c.fillRect(0, 0, w, h)
  }

  // 球面参照：两条大圆的旋转投影（极淡，负责「这是球」而不是漂浮点群）。
  // 外轮廓圆已移除——节点分布 + 底光已暗示边界，再描一圈是冗余。
  const ringColor = varColor('--text-secondary')
  const traceRing = (pts: Vec3[], alpha: number) => {
    c.strokeStyle = withAlpha(ringColor, alpha)
    c.lineWidth = 1
    c.beginPath()
    pts.forEach((u, i) => {
      const rp = rotatePoint(u, yaw.value, pitch.value)
      const pr = projectPoint({ x: rp.x * R, y: rp.y * R, z: rp.z * R }, R, cx, cy)
      if (i === 0) c.moveTo(pr.sx, pr.sy)
      else c.lineTo(pr.sx, pr.sy)
    })
    c.closePath()
    c.stroke()
  }
  traceRing(EQUATOR_PTS, 0.07)
  traceRing(MERIDIAN_PTS, 0.05)

  const nodes: DrawNode[] = []
  const pos = new Map<string, ProjectedPoint>()
  for (const n of visibleLayout.value.nodes) {
    const u = unitPoints.value.get(n.id)
    if (!u) continue
    const rp = rotatePoint(u, yaw.value, pitch.value)
    const pr = projectPoint({ x: rp.x * R, y: rp.y * R, z: rp.z * R }, R, cx, cy)
    pos.set(n.id, pr)
    nodes.push({
      id: n.id,
      group: n.group,
      label: n.label,
      weight: n.weight,
      pr,
      r: sphereNodeRadius(n.weight, sizeFactor),
    })
  }

  const dimOf = (id: string) => !!sel && id !== sel && !near.has(id)

  // 边：按两端平均深度降序（远先近后），粗深衰减仿 SVG 版的透明度口径
  const edges: { e: KgEdge; a: ProjectedPoint; b: ProjectedPoint }[] = []
  for (const e of visibleLayout.value.edges) {
    const a = pos.get(e.source)
    const b = pos.get(e.target)
    if (!a || !b) continue
    edges.push({ e, a, b })
  }
  edges.sort((m, n) => n.a.depth + n.b.depth - (m.a.depth + m.b.depth))

  const edgeColor = varColor('--text-secondary')
  const hlColor = varColor('--accent-primary')
  for (const { e, a, b } of edges) {
    const t = depthFactor((a.scale + b.scale) / 2)
    const hl = near.has(e.id)
    const alpha = (hl ? 0.85 : 0.18 + 0.3 * t) * (sel && !hl ? 0.25 : 1)
    c.strokeStyle = withAlpha(hl ? hlColor : edgeColor, alpha)
    c.lineWidth = sphereEdgeWidth(e.weight, widthFactor) * (0.6 + 0.4 * t)
    c.beginPath()
    c.moveTo(a.sx, a.sy)
    c.lineTo(b.sx, b.sy)
    c.stroke()
  }

  // 节点：远先近后（scale 小的先画），同心圆叠出光感（不用滤镜，GPU 全禁）。
  // 节点量大时光晕退回实心圆：createRadialGradient 每节点每帧一个太贵。
  const softHalo = nodes.length <= DENSE_LABELS
  nodes.sort((a, b) => a.pr.scale - b.pr.scale)
  for (const n of nodes) {
    const color = varColor(roleVar(n.group))
    const t = depthFactor(n.pr.scale)
    const isSel = n.id === sel
    const isHover = n.id === hoverId.value
    const dim = dimOf(n.id)
    const r = n.r * (0.7 + 0.3 * t) * (isSel ? 1.15 : isHover ? 1.08 : 1)
    n.r = r
    c.globalAlpha = dim ? 0.22 : Math.min(1, 0.35 + 0.65 * t + (isHover ? 0.12 : 0))
    if (softHalo) {
      const hg = c.createRadialGradient(n.pr.sx, n.pr.sy, r * 0.35, n.pr.sx, n.pr.sy, r * 2.2)
      hg.addColorStop(0, withAlpha(color, 0.2))
      hg.addColorStop(1, withAlpha(color, 0))
      c.beginPath()
      c.arc(n.pr.sx, n.pr.sy, r * 2.2, 0, TAU)
      c.fillStyle = hg
      c.fill()
    } else {
      c.beginPath()
      c.arc(n.pr.sx, n.pr.sy, r * 2.2, 0, TAU)
      c.fillStyle = withAlpha(color, 0.18)
      c.fill()
    }
    c.beginPath()
    c.arc(n.pr.sx, n.pr.sy, r, 0, TAU)
    c.fillStyle = withAlpha(color, 0.62)
    c.fill()
    c.beginPath()
    c.arc(n.pr.sx, n.pr.sy, r * 0.42, 0, TAU)
    c.fillStyle = withAlpha(color, 1)
    c.fill()
    if (isSel) {
      c.globalAlpha = 1
      c.beginPath()
      c.arc(n.pr.sx, n.pr.sy, r + 3, 0, TAU)
      c.strokeStyle = withAlpha(varColor('--accent-primary'), 0.85)
      c.lineWidth = 1.5
      c.stroke()
    }
    c.globalAlpha = 1
  }

  // 标签最后画（不被节点盖）：节点少全贴，多了只贴选中 / 邻居 / hover。
  // 衬底走 shadowBlur 柔光而不是硬描边——硬边描边在渐变背景上是一块矩形补丁。
  const showAll = nodes.length <= DENSE_LABELS
  const textColor = varColor('--text-primary')
  const bgColor = varColor('--bg-base')
  if (showAll || sel || hoverId.value || near.size) {
    c.textAlign = 'center'
    c.shadowColor = withAlpha(bgColor, 0.9)
    c.shadowBlur = 5
    for (const n of nodes) {
      if (!showAll && n.id !== sel && n.id !== hoverId.value && !near.has(n.id)) continue
      const isKey = n.id === sel || n.id === hoverId.value || near.has(n.id)
      c.font = `${isKey ? '600 ' : ''}11px system-ui, "Microsoft YaHei", sans-serif`
      const y = n.pr.sy + n.r + 12
      c.fillStyle = withAlpha(textColor, dimOf(n.id) ? 0.38 : 1)
      c.fillText(n.label, n.pr.sx, y, 96)
    }
    c.shadowBlur = 0
  }

  lastHits.value = nodes
  c.restore()
}

// ---- 交互：拖拽旋转 / 悬停命中 / 点击选中 / 滚轮缩放 ----

let dragStartX = 0
let dragStartY = 0
let lastX = 0
let lastY = 0
let dragMoved = false
/** 松手瞬间的角速度（rad/s，仅 yaw 方向），供惯性滑行；限幅防甩飞 */
let spinVel = 0
let lastMoveT = 0

function canvasPos(e: PointerEvent): { x: number; y: number } {
  const el = canvasRef.value
  if (!el) return { x: 0, y: 0 }
  const box = el.getBoundingClientRect()
  return { x: e.clientX - box.left, y: e.clientY - box.top }
}

function hitTest(mx: number, my: number): string {
  let best = ''
  let bestD = Infinity
  for (const nd of lastHits.value) {
    const rr = Math.max(8, nd.r)
    const d = Math.hypot(mx - nd.pr.sx, my - nd.pr.sy)
    if (d <= rr && d < bestD) {
      best = nd.id
      bestD = d
    }
  }
  return best
}

function unlistenPointer(): void {
  window.removeEventListener('pointermove', onWindowMove)
  window.removeEventListener('pointerup', onWindowUp)
  window.removeEventListener('pointercancel', onWindowUp)
}

function onPointerDown(e: PointerEvent): void {
  if (e.button !== 0) return
  dragging.value = true
  dragMoved = false
  spinVel = 0
  lastMoveT = 0
  dragStartX = lastX = e.clientX
  dragStartY = lastY = e.clientY
  window.addEventListener('pointermove', onWindowMove)
  window.addEventListener('pointerup', onWindowUp)
  window.addEventListener('pointercancel', onWindowUp)
}

function onPointerMove(e: PointerEvent): void {
  if (dragging.value) return
  const p = canvasPos(e)
  hoverId.value = hitTest(p.x, p.y)
  dirty = true
}

function onPointerLeave(): void {
  hoverId.value = ''
  dirty = true
}

function onWindowMove(e: PointerEvent): void {
  if (!dragging.value) return
  if (!dragMoved && Math.hypot(e.clientX - dragStartX, e.clientY - dragStartY) >= DRAG_THRESHOLD) {
    dragMoved = true
  }
  if (dragMoved) {
    const now = performance.now()
    const dtm = lastMoveT > 0 ? (now - lastMoveT) / 1000 : 0
    lastMoveT = now
    yaw.value += (e.clientX - lastX) * DRAG_SENS
    pitch.value = clamp(pitch.value + (e.clientY - lastY) * DRAG_SENS, -PITCH_LIMIT, PITCH_LIMIT)
    if (dtm > 0) spinVel = clamp(((e.clientX - lastX) * DRAG_SENS) / dtm, -2.5, 2.5)
    dirty = true
  }
  lastX = e.clientX
  lastY = e.clientY
}

function onWindowUp(e: PointerEvent): void {
  if (!dragging.value) return
  dragging.value = false
  unlistenPointer()
  // 没拖过 = 点击：选中并补齐邻居（与 KnowledgeGraphView 的 pointerup 同口径）
  if (!dragMoved) {
    const p = canvasPos(e)
    const id = hitTest(p.x, p.y)
    if (id) void selectNode(id)
  }
}

function onWheel(e: WheelEvent): void {
  viewScale.value = clamp(viewScale.value * (e.deltaY > 0 ? 1 / 1.12 : 1.12), ZOOM_MIN, ZOOM_MAX)
  dirty = true
}

/** 图谱节点导航的球面定位：把目标节点转到面向相机的一侧（z 负半球，近大远小下
 * 最大最亮），并以 hover 高亮 + 贴标签作视觉反馈。不 selectNode —— 选中会补齐
 * 邻居，节点数一变 Fibonacci 落点整体重排，等于把球洗了一遍牌，导航变捣乱。 */
function focusNode(id: string): void {
  const u = unitPoints.value.get(id)
  if (!u) return
  // 两步反解 rotatePoint：yaw 把水平方位转到正前（旋转后 z1 = -√(x²+z²)），
  // pitch 把剩下的 (y, z1) 转到 (0, -1)。俯仰钳到限位：极区节点停在近前偏上/偏下，仍可见。
  yaw.value = Math.atan2(-u.x, u.z) + Math.PI
  const h = Math.hypot(u.x, u.z)
  const p = Math.atan2(u.y, -h) - Math.PI
  pitch.value = clamp(p <= -Math.PI ? p + Math.PI * 2 : p, -PITCH_LIMIT, PITCH_LIMIT)
  spinVel = 0
  hoverId.value = id
  dirty = true
}

// ---- 尺寸与主循环 ----

function resizeCanvas(): void {
  const canvas = canvasRef.value
  const stage = stageRef.value
  if (!canvas || !stage) return
  const w = stage.clientWidth
  const h = stage.clientHeight
  if (w <= 0 || h <= 0) return
  dpr = window.devicePixelRatio || 1
  canvas.width = Math.round(w * dpr)
  canvas.height = Math.round(h * dpr)
  dirty = true
}

function loop(ts: number): void {
  rafId = requestAnimationFrame(loop)
  const dt = lastTs > 0 ? (ts - lastTs) / 1000 : 0
  lastTs = ts
  frameNo++
  // 主题切换是低频事件，逐帧读 computed style 太贵：每 30 帧轮询一次
  if (frameNo % 30 === 1) readPalette()
  if (!dragging.value && dt > 0) {
    if (Math.abs(spinVel) > 0.02) {
      // 惯性滑行：按松手速度指数衰减，停稳后再交还给自转
      yaw.value += spinVel * dt
      spinVel *= Math.exp(-2.8 * dt)
      dirty = true
    } else {
      spinVel = 0
      if (autoRotate.value) {
        yaw.value += AUTO_SPEED * dt
        dirty = true
      }
    }
  }
  if (dirty) {
    dirty = false
    draw()
  }
}

watch(
  [visibleLayout, selectedId, neighbors, () => settings.sizeFactor, () => settings.weightFactor],
  () => { dirty = true },
)

defineExpose({
  reload: () => void load(),
  resetView: () => {
    yaw.value = 0.6
    pitch.value = -0.25
    viewScale.value = 1
    dirty = true
  },
  /** 页头图谱节点导航的数据源与定位（与 KnowledgeGraphView 的 expose 同名同型） */
  nodeDirectory, graphCounts, matchCount, focusNode,
})

onMounted(() => {
  const canvas = canvasRef.value
  if (canvas) ctx = canvas.getContext('2d')
  const root = document.documentElement
  autoRotate.value = !window.matchMedia('(prefers-reduced-motion: reduce)').matches
    && root.dataset.animation !== 'false'
  readPalette()
  resizeCanvas()
  const stage = stageRef.value
  if (stage && typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => resizeCanvas())
    resizeObserver.observe(stage)
  }
  void load()
  rafId = requestAnimationFrame(loop)
})

onUnmounted(() => {
  cancelAnimationFrame(rafId)
  resizeObserver?.disconnect()
  resizeObserver = null
  unlistenPointer()
})
</script>

<style scoped>
.kgs {
  flex: 1;
  min-height: 0;
  display: flex;
  position: relative;
  background: var(--bg-base);
}

.kgs-canvas {
  flex: 1;
  min-width: 0;
  display: block;
  touch-action: none;
}

.kgs-empty {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  pointer-events: none;
}

.kgs-empty-text {
  margin: 0;
  font-size: 0.9231rem;
  color: var(--text-tertiary);
}
</style>
