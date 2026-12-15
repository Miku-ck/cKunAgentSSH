/**
 * 径向树 / 同心圆共用的一档「轨道视图」视口：缩放 / 拖拽平移 / 舞台尺寸观测 / Esc 取消选中。
 *
 * 两个视图的几何核心各自独立（radial-core / concentric-core），但指针与视口行为必须一致，
 * 分两份抄迟早会漂 —— 这里只留一份。组件负责布局与节点标记，视口状态与事件留在这里。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'

const ZOOM_MIN = 0.25
const ZOOM_MAX = 4
const DRAG_THRESHOLD = 4

export interface OrbitViewportOptions {
  /** 最外环几何半径（fitZoom 另加标签余量） */
  radius: () => number
  onBlankClick: () => void
  onEscape: () => void
  onLeave?: () => void
}

export function useOrbitViewport(options: OrbitViewportOptions) {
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
    return Math.min(1.5, Math.max(ZOOM_MIN, m / (2 * (options.radius() + 56))))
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
    if (!moved) options.onBlankClick()
  }

  function onPointerLeave(): void {
    dragging.value = false
    options.onLeave?.()
  }

  function resetView(): void {
    zoom.value = fitZoom.value
    pan.value = { x: 0, y: 0 }
  }

  /** 把设计坐标 (x, y) 平移到舞台中心（保持当前缩放） */
  function centerOn(x: number, y: number): void {
    pan.value = { x: -x, y: -y }
  }

  let observer: ResizeObserver | null = null

  function onKeydown(e: KeyboardEvent): void {
    if (e.key === 'Escape') options.onEscape()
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
    window.addEventListener('keydown', onKeydown)
  })

  onUnmounted(() => {
    observer?.disconnect()
    observer = null
    window.removeEventListener('keydown', onKeydown)
  })

  return {
    stageRef, svgRef, zoom, pan, dragging, cx, cy,
    onWheel, onPointerDown, onPointerMove, onPointerUp, onPointerLeave,
    resetView, centerOn,
  }
}
