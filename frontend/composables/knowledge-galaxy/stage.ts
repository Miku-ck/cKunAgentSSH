/**
 * 星河舞台 —— WebGL 渲染器、相机、每帧循环与 GPU 资源生命周期。
 *
 * 与 KnowledgeGalaxyView.vue 拆分以守住 800 行门禁：组件只管取数、交互接线与面板，
 * 这里管「画」。口径：
 *   - **每帧不上传任何顶点**：静态几何在 setUniverse 时传一次，状态缓冲在交互态变化时传一次，
 *     相机 / 视差 / 漂移 / 闪烁全在顶点着色器里；CPU 每帧只做一次零分配的节点投影，
 *     供 HUD 与命中测试用。
 *   - 时间冻结（减少动态）且画面无变化时整帧跳过，不空转。
 *   - 页面隐藏时停 rAF；上下文丢失走降级说明，恢复后重建渲染器。
 */
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import type { ComputedRef, Ref } from 'vue'
import {
  createGalaxyProjector,
  createStarfield,
  fitGalaxyCamera,
  galaxyDrawOrder,
  type GalaxyCamera,
  type GalaxyEdgeMode,
  type GalaxyMode,
  type GalaxyUniverse,
} from '@/utils/knowledge-galaxy/knowledge-galaxy-core'
import {
  buildGalaxyScene,
  computeGalaxyLook,
  createGalaxyLookBuffers,
  type GalaxyLookBuffers,
  type GalaxyLookState,
  type GalaxySceneBuffers,
} from '@/utils/knowledge-galaxy/knowledge-galaxy-buffers'
import { GalaxyRenderer } from '@/utils/knowledge-galaxy/knowledge-galaxy-renderer'
import { collectGalaxyHud, projectGalaxyNodes, PROJ_FLOATS, type GalaxyHudState } from '@/utils/knowledge-galaxy/knowledge-galaxy-frame'
import { createGalaxyHudFrame, drawGalaxyHud } from '@/utils/knowledge-galaxy/knowledge-galaxy-hud'
import { readGalaxyPalette, type GalaxyRgb } from '@/utils/knowledge-galaxy/knowledge-galaxy-theme'

const BG_STAR_COUNT = 2400
/** 上屏恒星上限：超出时留下最亮的一批 */
export const GALAXY_NODE_CAP = 700
/** 时间冻结时使用的固定时刻（闪烁 / 流光停在某个相位上） */
const STILL_TIME = 12.5

interface GalaxyStageParams {
  universe: Ref<GalaxyUniverse | null>
  mode: Ref<GalaxyMode>
  edgeMode: Ref<GalaxyEdgeMode>
  labelsOn: Ref<boolean>
  /** 舞台是否该停笔（加载中 / 报错 / 空态）：为真时整帧跳过 */
  blocked: ComputedRef<boolean>
  hoverId: Ref<string>
  /** 当前选中（docs 模式取 composable 的选中，entities 模式取本地面板 id） */
  selectedId: ComputedRef<string>
  /** 活动星：悬停 > 导航定位 > 选中 */
  activeId: ComputedRef<string>
  focusSet: Ref<Set<string>>
  focus2Set: Ref<Set<string>>
  matchedIds: ComputedRef<Set<string> | null>
  soloKey: Ref<string | null>
  dragging: Ref<boolean>
  pointerInside: Ref<boolean>
  orbitOn: Ref<boolean>
  palette: Ref<GalaxyRgb[]>
  sizeFactor: ComputedRef<number>
  weightFactor: ComputedRef<number>
  textFactor: ComputedRef<number>
}

export function useGalaxyStage(p: GalaxyStageParams) {
  const stageRef = ref<HTMLElement | null>(null)
  const glRef = ref<HTMLCanvasElement | null>(null)
  const hudRef = ref<HTMLCanvasElement | null>(null)
  const glReady = ref(false)
  const glFailed = ref(false)
  /** 减少动态：时间冻结，闪烁 / 流光 / 脉冲环停住 */
  const still = ref(false)
  /** 星数超过上屏上限：只画最亮的一批 */
  const truncated = ref(false)

  /** 相机：目标值供交互写入，每帧指数缓动逼近；初始由 fitGalaxyCamera 收拢 */
  const cam = reactive({
    camX: 0, camY: 0, zoom: 0.88,
    targetCamX: 0, targetCamY: 0, targetZoom: 0.88,
    yaw: 0.08, targetYaw: 0.08,
    pitch: 0.14, targetPitch: 0.14,
    width: 1, height: 1,
    mouseNx: 0, mouseNy: 0,
  })
  const camView = computed<GalaxyCamera>(() => ({
    camX: cam.camX, camY: cam.camY, zoom: cam.zoom,
    yaw: cam.yaw, pitch: cam.pitch, width: cam.width, height: cam.height,
  }))

  let renderer: GalaxyRenderer | null = null
  let observer: ResizeObserver | null = null
  let themeObserver: MutationObserver | null = null
  let rafId = 0
  let running = false
  let lastTs = 0
  let autoRotate = true
  let hudFont = 'sans-serif'
  let scene: GalaxySceneBuffers | null = null
  let look: GalaxyLookBuffers | null = null
  let drawOrder: number[] = []
  let lookDirty = false
  let frameDirty = true
  let hasFrame = false
  let paletteRaf = 0

  /** 背景星尘：确定性星场，整个视图生命周期只建一次 */
  const bgStars = createStarfield(BG_STAR_COUNT, 20261216)
  /** 每帧投影结果（屏幕 x / y / 缩放 / 深度），按上屏顺序写；HUD 与命中测试共用 */
  const proj = new Float32Array(GALAXY_NODE_CAP * PROJ_FLOATS)
  const hudFrame = createGalaxyHudFrame()
  const hudState: GalaxyHudState = {
    labelsOn: true, hoverId: '', selectedId: '', activeId: '',
    focusSet: new Set<string>(), soloKey: null, palette: [],
  }

  /** 主星核色：按调色板档位向白热色靠拢 */
  const coreColors = computed<GalaxyRgb[]>(() => p.palette.value.map((c) => ({
    r: Math.min(1, c.r * 0.45 + 0.55),
    g: Math.min(1, c.g * 0.45 + 0.55),
    b: Math.min(1, c.b * 0.45 + 0.55),
  })))

  function readRootFont(): void {
    const style = getComputedStyle(document.documentElement)
    if (style.fontFamily) hudFont = style.fontFamily
  }

  function applyPalette(): void {
    renderer?.setPalette({ palette: p.palette.value, core: coreColors.value })
  }

  /** 渲染器就绪（首帧 / 上下文恢复）后把场景与调色板补传给它 */
  function syncRenderer(): void {
    if (!renderer) return
    renderer.resize(cam.width, cam.height)
    if (scene) renderer.setScene(scene)
    applyPalette()
    lookDirty = true
    frameDirty = true
  }

  /** 宇宙重建后：排上屏顺序、装配静态几何与状态缓冲、交给渲染器 */
  function setUniverse(u: GalaxyUniverse): void {
    p.universe.value = u
    drawOrder = galaxyDrawOrder(u, GALAXY_NODE_CAP)
    truncated.value = u.nodes.length > GALAXY_NODE_CAP
    scene = buildGalaxyScene(u, bgStars, drawOrder)
    look = createGalaxyLookBuffers(scene, u.constellations.length)
    renderer?.setScene(scene)
    lookDirty = true
    frameDirty = true
    fitCamera(true)
  }

  function fitCamera(instant: boolean): void {
    const u = p.universe.value
    if (!u || !u.nodes.length || cam.width <= 1) return
    const fit = fitGalaxyCamera(u.nodes, cam.width, cam.height)
    cam.targetCamX = fit.camX
    cam.targetCamY = fit.camY
    cam.targetZoom = fit.zoom
    cam.targetYaw = 0.08
    cam.targetPitch = 0.14
    if (instant) {
      cam.camX = fit.camX
      cam.camY = fit.camY
      cam.zoom = fit.zoom
      cam.yaw = 0.08
      cam.pitch = 0.14
    }
    frameDirty = true
  }

  /** 命中测试：读上一帧的投影结果，取命中半径内最近的一颗 */
  function hitTest(x: number, y: number): string {
    const u = p.universe.value
    if (!u || !hasFrame) return ''
    let best = ''
    let bestD = Infinity
    for (let i = 0; i < drawOrder.length; i++) {
      const o = i * PROJ_FLOATS
      const n = u.nodes[drawOrder[i]]
      const hitR = Math.max(12, n.baseRadius * 1.25 * Math.max(0.7, Math.min(1.85, proj[o + 2])))
      const d = Math.hypot(x - proj[o], y - proj[o + 1])
      if (d <= hitR && d < bestD) {
        best = n.id
        bestD = d
      }
    }
    return best
  }

  function markDirty(): void {
    frameDirty = true
  }

  /** 交互态变了才重算状态缓冲：与帧率无关 */
  watch([p.hoverId, p.selectedId, p.activeId, p.soloKey, p.edgeMode, p.mode,
    p.matchedIds, p.focusSet, p.focus2Set], () => {
    lookDirty = true
    frameDirty = true
  })
  watch([p.sizeFactor, p.weightFactor, p.textFactor], () => {
    frameDirty = true
  })

  function applyLook(): void {
    lookDirty = false
    const u = p.universe.value
    if (!u || !look || !renderer) return
    const st: GalaxyLookState = {
      mode: p.mode.value,
      edgeMode: p.edgeMode.value,
      hoverId: p.hoverId.value,
      selectedId: p.selectedId.value,
      activeId: p.activeId.value,
      focusSet: p.focusSet.value,
      focus2Set: p.focus2Set.value,
      matchedIds: p.matchedIds.value,
      soloKey: p.soloKey.value,
    }
    computeGalaxyLook(u, drawOrder, st, look)
    renderer.setLook(look)
  }

  function renderFrame(time: number): void {
    const u = p.universe.value
    const hudCanvas = hudRef.value
    if (!u || !renderer || !look || !hudCanvas) return
    const t = still.value ? STILL_TIME : time
    const projector = createGalaxyProjector(camView.value)
    projectGalaxyNodes(u, drawOrder, t, projector, proj)
    hudState.labelsOn = p.labelsOn.value
    hudState.hoverId = p.hoverId.value
    hudState.selectedId = p.selectedId.value
    hudState.activeId = p.activeId.value
    hudState.focusSet = p.focusSet.value
    hudState.soloKey = p.soloKey.value
    hudState.palette = p.palette.value
    collectGalaxyHud(u, drawOrder, proj, look, hudState, projector, t, hudFrame)

    renderer.render({
      time: t,
      camX: cam.camX,
      camY: cam.camY,
      zoom: cam.zoom,
      yaw: cam.yaw,
      pitch: cam.pitch,
      mouseNx: cam.mouseNx,
      mouseNy: cam.mouseNy,
      bgDim: p.activeId.value ? 0.45 : 0.7,
      sizeFactor: p.sizeFactor.value,
      weightFactor: p.weightFactor.value,
    })

    const hudCtx = hudCanvas.getContext('2d')
    if (hudCtx) {
      if (hudCanvas.width !== renderer.bufferWidth || hudCanvas.height !== renderer.bufferHeight) {
        hudCanvas.width = renderer.bufferWidth
        hudCanvas.height = renderer.bufferHeight
      }
      hudCtx.setTransform(renderer.dpr, 0, 0, renderer.dpr, 0, 0)
      drawGalaxyHud(hudCtx, hudFrame, {
        width: cam.width,
        height: cam.height,
        font: hudFont,
        time: t,
        labelAlpha: p.textFactor.value,
      })
    }
    hasFrame = true
  }

  /** 相机缓动一步；返回这一步是否真的动了（时间冻结时靠它决定要不要重画） */
  function stepCamera(ease: number): boolean {
    const before = cam.camX + cam.camY + cam.zoom + cam.yaw + cam.pitch
    cam.camX += (cam.targetCamX - cam.camX) * ease
    cam.camY += (cam.targetCamY - cam.camY) * ease
    cam.zoom += (cam.targetZoom - cam.zoom) * ease
    cam.yaw += (cam.targetYaw - cam.yaw) * ease
    cam.pitch += (cam.targetPitch - cam.pitch) * ease
    const after = cam.camX + cam.camY + cam.zoom + cam.yaw + cam.pitch
    return Math.abs(after - before) > 1e-4
  }

  function loop(ts: number): void {
    if (!running) return
    rafId = requestAnimationFrame(loop)
    const dt = lastTs > 0 ? Math.min(0.05, (ts - lastTs) / 1000) : 0
    lastTs = ts
    const u = p.universe.value
    if (dt <= 0 || !u || !renderer || !glReady.value || p.blocked.value) return
    if (!p.dragging.value && p.orbitOn.value && autoRotate && !p.pointerInside.value) {
      cam.targetYaw = Math.sin(ts * 0.00014) * 0.16
      cam.targetPitch = 0.14 + Math.cos(ts * 0.00011) * 0.08
    }
    const moved = stepCamera(1 - Math.exp(-dt * 7.5))
    if (lookDirty) applyLook()
    // 时间冻结且画面没变化时整帧跳过：减少动态下不空转
    if (still.value && !moved && !frameDirty) return
    renderFrame(ts * 0.001)
    frameDirty = false
  }

  function startLoop(): void {
    if (running) return
    running = true
    lastTs = 0
    rafId = requestAnimationFrame(loop)
  }

  function stopLoop(): void {
    running = false
    cancelAnimationFrame(rafId)
    rafId = 0
  }

  /** 主题 / 强调色切换：重读调色板。合并到下一帧，避免内联样式连续变化时每帧读 9 个变量 */
  function schedulePaletteRefresh(): void {
    if (paletteRaf) return
    paletteRaf = requestAnimationFrame(() => {
      paletteRaf = 0
      p.palette.value = readGalaxyPalette()
      applyPalette()
      frameDirty = true
    })
  }

  function onVisibilityChange(): void {
    if (document.hidden) stopLoop()
    else startLoop()
  }

  /** 上下文丢失（GPU 进程重启 / 显卡切换）：资源已随上下文消失，弃掉渲染器并走降级说明 */
  function onContextLost(e: Event): void {
    e.preventDefault()
    renderer = null
    glReady.value = false
    glFailed.value = true
  }

  function onContextRestored(): void {
    const canvas = glRef.value
    if (!canvas) return
    renderer = GalaxyRenderer.create(canvas)
    if (!renderer) {
      glFailed.value = true
      return
    }
    glReady.value = true
    glFailed.value = false
    syncRenderer()
  }

  onMounted(() => {
    readRootFont()
    autoRotate = !window.matchMedia('(prefers-reduced-motion: reduce)').matches
      && document.documentElement.dataset.animation !== 'false'
    still.value = !autoRotate
    const canvas = glRef.value
    if (canvas) {
      renderer = GalaxyRenderer.create(canvas)
      if (renderer) glReady.value = true
      else glFailed.value = true
      canvas.addEventListener('webglcontextlost', onContextLost)
      canvas.addEventListener('webglcontextrestored', onContextRestored)
    } else {
      glFailed.value = true
    }
    const el = stageRef.value
    if (el) {
      const w = el.clientWidth
      const h = el.clientHeight
      if (w > 0 && h > 0) {
        cam.width = w
        cam.height = h
        fitCamera(true)
      }
      if (typeof ResizeObserver !== 'undefined') {
        observer = new ResizeObserver((entries) => {
          const box = entries[0]?.contentRect
          if (!box || box.width <= 0 || box.height <= 0) return
          readRootFont()
          cam.width = box.width
          cam.height = box.height
          renderer?.resize(box.width, box.height)
          fitCamera(false)
        })
        observer.observe(el)
      }
    }
    // 主题 / 强调色切换：重新读调色板，星体颜色随之跟随（accent 走内联 style，一并观察）
    if (typeof MutationObserver !== 'undefined') {
      themeObserver = new MutationObserver(schedulePaletteRefresh)
      themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'style'] })
    }
    document.addEventListener('visibilitychange', onVisibilityChange)
    syncRenderer()
    startLoop()
  })

  onUnmounted(() => {
    stopLoop()
    cancelAnimationFrame(paletteRaf)
    paletteRaf = 0
    observer?.disconnect()
    observer = null
    themeObserver?.disconnect()
    themeObserver = null
    document.removeEventListener('visibilitychange', onVisibilityChange)
    glRef.value?.removeEventListener('webglcontextlost', onContextLost)
    glRef.value?.removeEventListener('webglcontextrestored', onContextRestored)
    renderer?.dispose()
    renderer = null
  })

  return {
    stageRef, glRef, hudRef, glReady, glFailed, still, truncated, cam,
    setUniverse, fitCamera, hitTest, markDirty,
  }
}
