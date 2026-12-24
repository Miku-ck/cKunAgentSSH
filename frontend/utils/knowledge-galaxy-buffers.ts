/**
 * 星河视图的 GPU 缓冲装配 —— 把「宇宙数据 + 交互状态」翻译成实例化顶点数据。
 *
 * 与 knowledge-galaxy-frame.ts 的分工：这里管**长什么样**（静态几何 + 状态缓冲，
 * 只在数据或交互态变化时重算），那边管**这一帧投影到哪**（每帧算，但零分配）。
 * 渲染器（knowledge-galaxy-renderer.ts）只做上传与绘制，不再每帧重灌顶点。
 *
 * 全部是纯函数、零 GL 依赖、零 DOM 依赖，单测钉在这里。
 *
 * 实例布局（float 数）：
 *   星 静态 10：base(3) orbit(2) look(4)=[尺寸基数, 星等, 闪烁速度, 闪烁相位] tint(1)=调色板/光谱下标
 *   星 状态  4：dim, sizeMul, spike, ringMode（ringMode > 0.75 = 选中脉冲环，由着色器按时间展开）
 *   连线 静态 17：src(3) srcOrbit(2) dst(3) dstOrbit(2) curve(2) tint(3)=[色档A, 色档B, 同座] pulse(2)
 *   连线 状态  4：alpha, widthBoost, spark, direct
 *   星云  6：base(3) shape(3)=[半径, 色档, alpha]
 */
import type {
  GalaxyEdgeMode,
  GalaxyMode,
  GalaxyUniverse,
  StarfieldStar,
} from './knowledge-galaxy-core'

export const STAR_STATIC_FLOATS = 10
export const STAR_STATE_FLOATS = 4
export const LINK_STATIC_FLOATS = 17
export const LINK_STATE_FLOATS = 4
export const NEBULA_FLOATS = 6

/** 星座在 HUD 侧的标志位 */
export const CONSTELLATION_LIT = 1
export const CONSTELLATION_DIMMED = 2

export interface GalaxySceneBuffers {
  bgStatic: Float32Array
  bgState: Float32Array
  bgCount: number
  nodeStatic: Float32Array
  nodeCount: number
  linkStatic: Float32Array
  linkCount: number
  /** 叠绘（主星 / 活动星的第二层光晕）容量 */
  overlayCap: number
}

export interface GalaxyLookBuffers {
  /** 节点静态缓冲的引用：叠绘要从活动星 / 主星原样复制一份几何 */
  nodeStatic: Float32Array
  nodeState: Float32Array
  overlayStatic: Float32Array
  overlayState: Float32Array
  overlayCount: number
  linkState: Float32Array
  nebula: Float32Array
  nebulaCount: number
  /** 每个星座一位标志：CONSTELLATION_LIT / CONSTELLATION_DIMMED */
  constellationFlags: Uint8Array
}

/** 决定「长什么样」的交互态：与相机、时间无关，变了才重算状态缓冲 */
export interface GalaxyLookState {
  mode: GalaxyMode
  edgeMode: GalaxyEdgeMode
  hoverId: string
  selectedId: string
  activeId: string
  focusSet: ReadonlySet<string>
  focus2Set: ReadonlySet<string>
  matchedIds: ReadonlySet<string> | null
  soloKey: string | null
}

function writeStarStatic(
  arr: Float32Array,
  idx: number,
  x: number, y: number, z: number,
  orbitPhase: number, orbitRadius: number,
  size: number, magnitude: number,
  twinkleSpeed: number, twinklePhase: number,
  tint: number,
): void {
  const o = idx * STAR_STATIC_FLOATS
  arr[o] = x
  arr[o + 1] = y
  arr[o + 2] = z
  arr[o + 3] = orbitPhase
  arr[o + 4] = orbitRadius
  arr[o + 5] = size
  arr[o + 6] = magnitude
  arr[o + 7] = twinkleSpeed
  arr[o + 8] = twinklePhase
  arr[o + 9] = tint
}

/** 静态几何：背景星尘 + 知识恒星 + 连线。只在宇宙重建时跑一次，之后每帧零上传 */
export function buildGalaxyScene(
  u: GalaxyUniverse,
  bgStars: readonly StarfieldStar[],
  order: readonly number[],
): GalaxySceneBuffers {
  const bgStatic = new Float32Array(bgStars.length * STAR_STATIC_FLOATS)
  const bgState = new Float32Array(bgStars.length * STAR_STATE_FLOATS)
  bgStars.forEach((s, i) => {
    // 背景星不漂移：orbit 半径给 0；碎钻档的尺寸 / 亮度 / 星芒直接烘进静态数据
    writeStarStatic(bgStatic, i, s.x, s.y, s.z, 0, 0,
      s.jewel ? s.size * 1.9 : s.size, 0, s.twinkleSpeed, s.twinklePhase, s.spectrum)
    const o = i * STAR_STATE_FLOATS
    bgState[o] = s.alpha * (s.jewel ? 0.8 : 0.62)
    bgState[o + 1] = 1
    bgState[o + 2] = s.jewel ? 0.26 : 0
    bgState[o + 3] = 0
  })

  const nodeStatic = new Float32Array(order.length * STAR_STATIC_FLOATS)
  let overlayCap = 2
  order.forEach((nodeIndex, i) => {
    const n = u.nodes[nodeIndex]
    writeStarStatic(nodeStatic, i, n.x, n.y, n.z, n.orbitPhase, n.orbitRadius,
      n.baseRadius, n.magnitude, n.twinkleSpeed, n.twinklePhase, n.colorIndex)
    if (n.magnitude === 0) overlayCap += 1
  })

  const linkStatic = new Float32Array(u.links.length * LINK_STATIC_FLOATS)
  u.links.forEach((l, i) => {
    const o = i * LINK_STATIC_FLOATS
    linkStatic[o] = l.src.x
    linkStatic[o + 1] = l.src.y
    linkStatic[o + 2] = l.src.z
    linkStatic[o + 3] = l.src.orbitPhase
    linkStatic[o + 4] = l.src.orbitRadius
    linkStatic[o + 5] = l.dst.x
    linkStatic[o + 6] = l.dst.y
    linkStatic[o + 7] = l.dst.z
    linkStatic[o + 8] = l.dst.orbitPhase
    linkStatic[o + 9] = l.dst.orbitRadius
    linkStatic[o + 10] = l.curveSign
    linkStatic[o + 11] = l.curveAmount
    linkStatic[o + 12] = l.src.colorIndex
    linkStatic[o + 13] = l.dst.colorIndex
    linkStatic[o + 14] = l.sameConstellation ? 1 : 0
    linkStatic[o + 15] = l.pulseOffset
    linkStatic[o + 16] = l.pulseSpeed
  })

  return {
    bgStatic,
    bgState,
    bgCount: bgStars.length,
    nodeStatic,
    nodeCount: order.length,
    linkStatic,
    linkCount: u.links.length,
    overlayCap,
  }
}

/** 状态缓冲：容量跟着场景走，重算时不重新分配 */
export function createGalaxyLookBuffers(scene: GalaxySceneBuffers, constellationCount: number): GalaxyLookBuffers {
  return {
    nodeStatic: scene.nodeStatic,
    nodeState: new Float32Array(scene.nodeCount * STAR_STATE_FLOATS),
    overlayStatic: new Float32Array(scene.overlayCap * STAR_STATIC_FLOATS),
    overlayState: new Float32Array(scene.overlayCap * STAR_STATE_FLOATS),
    overlayCount: 0,
    linkState: new Float32Array(scene.linkCount * LINK_STATE_FLOATS),
    nebula: new Float32Array(constellationCount * NEBULA_FLOATS),
    nebulaCount: constellationCount,
    constellationFlags: new Uint8Array(constellationCount),
  }
}

/**
 * 按当前交互态重算状态缓冲：星体明暗 / 尺寸 / 星芒 / 脉冲环、连线透明度 / 粗细 / 流光、
 * 星座星云亮度。命中集、筛选集、独奏、悬停、选中任一变化时调用一次 —— 与帧率无关。
 */
export function computeGalaxyLook(
  u: GalaxyUniverse,
  order: readonly number[],
  st: GalaxyLookState,
  bufs: GalaxyLookBuffers,
): void {
  const hasFocus = st.focusSet.size > 0
  const activeId = st.activeId
  const matched = st.matchedIds
  const soloKey = st.soloKey
  const soloOn = (clusterKey: string): boolean => soloKey === null || clusterKey === soloKey

  // 星座点亮：一次遍历命中集即可（原来每个星座扫一遍全量节点）
  const litKeys = new Set<string>()
  if (hasFocus) {
    for (const id of st.focusSet) {
      const n = u.nodeById.get(id)
      if (n) litKeys.add(n.clusterKey)
    }
  }
  for (let i = 0; i < u.constellations.length; i++) {
    const c = u.constellations[i]
    const lit = hasFocus ? litKeys.has(c.key) : soloKey === c.key
    const o = i * NEBULA_FLOATS
    bufs.nebula[o] = c.x
    bufs.nebula[o + 1] = c.y
    bufs.nebula[o + 2] = c.z
    bufs.nebula[o + 3] = c.radius
    bufs.nebula[o + 4] = c.colorIndex
    bufs.nebula[o + 5] = soloOn(c.key) ? (lit ? 0.13 : 0.07) : 0.015
    bufs.constellationFlags[i] = (lit ? CONSTELLATION_LIT : 0)
      | ((hasFocus || soloKey !== null) && !lit ? CONSTELLATION_DIMMED : 0)
  }
  bufs.nebulaCount = u.constellations.length

  // 知识恒星 + 叠绘
  const overlayCap = bufs.overlayStatic.length / STAR_STATIC_FLOATS
  let overlayN = 0
  for (let i = 0; i < order.length; i++) {
    const n = u.nodes[order[i]]
    const isHover = n.id === st.hoverId
    const isSelected = n.id === st.selectedId
    const active = isHover || isSelected
    let dim = 1
    if (matched !== null && !matched.has(n.id)) dim = 0.1
    else if (hasFocus) {
      if (active) dim = 1.22
      else if (st.focusSet.has(n.id)) dim = 0.96
      else if (st.focus2Set.has(n.id)) dim = 0.4
      else dim = 0.13
    }
    if (!active && !soloOn(n.clusterKey)) dim *= 0.12
    const sizeMul = isHover ? 1.5 : isSelected ? 1.35 : 1
    const spike = active ? 1.3
      : n.magnitude === 0 ? 0.9
        : n.magnitude === 1 ? 0.55
          : n.magnitude === 2 ? 0.28 : 0.12
    const ringMode = isSelected ? 1 : isHover ? 0.55 : 0
    const o = i * STAR_STATE_FLOATS
    bufs.nodeState[o] = dim
    bufs.nodeState[o + 1] = sizeMul
    bufs.nodeState[o + 2] = spike
    bufs.nodeState[o + 3] = ringMode

    // 叠绘只给主星与活动星，且压低透明度：加法混合下叠两层会把相邻亮星糊成白块
    if ((n.magnitude === 0 || active) && overlayN < overlayCap) {
      const src = i * STAR_STATIC_FLOATS
      const dst = overlayN * STAR_STATIC_FLOATS
      for (let k = 0; k < STAR_STATIC_FLOATS; k++) bufs.overlayStatic[dst + k] = bufs.nodeStatic[src + k]
      const so = overlayN * STAR_STATE_FLOATS
      bufs.overlayState[so] = Math.min(1, dim * 0.5)
      bufs.overlayState[so + 1] = sizeMul * (active ? 1.5 : 1.2)
      bufs.overlayState[so + 2] = spike * 1.2
      bufs.overlayState[so + 3] = ringMode
      overlayN += 1
    }
  }
  bufs.overlayCount = overlayN

  // 连线：透明度 / 粗细 / 流光 / 是否活动星的直连
  const activeNode = activeId ? u.nodeById.get(activeId) : undefined
  for (let i = 0; i < u.links.length; i++) {
    const l = u.links[i]
    const a = l.src
    const b = l.dst
    const isDirect = !!activeNode && (a.id === activeNode.id || b.id === activeNode.id)
    const bothFocus = hasFocus && st.focusSet.has(a.id) && st.focusSet.has(b.id)
    let alpha: number
    let widthBoost = 1
    let spark = false
    if (activeId) {
      if (isDirect) { alpha = 0.9; widthBoost = 1.7; spark = true }
      else if (bothFocus && st.mode === 'docs' && !st.hoverId) alpha = l.sameConstellation ? 0.22 : 0.1
      else alpha = 0.03
    } else if (st.edgeMode === 'minimal') {
      alpha = l.sameConstellation ? 0.06 : 0.02
    } else if (st.edgeMode === 'all') {
      alpha = l.sameConstellation ? 0.62 : 0.3
      spark = l.sameConstellation || l.weight >= 3
    } else {
      alpha = l.sameConstellation ? 0.48 + Math.min(0.28, l.weight * 0.06) : 0.13
      widthBoost = l.sameConstellation ? 1.1 + Math.min(0.5, l.weight * 0.12) : 0.9
      spark = l.sameConstellation && l.weight >= 2
    }
    // 星座独奏：座内星轨提亮并亮起流光，座外星轨退成远景
    const inSolo = soloOn(a.clusterKey) || soloOn(b.clusterKey)
    if (!inSolo) alpha *= 0.06
    else if (soloKey !== null && !activeId) {
      alpha = Math.min(1, alpha * 1.5)
      if (soloOn(a.clusterKey) && soloOn(b.clusterKey)) spark = true
    }
    const o = i * LINK_STATE_FLOATS
    bufs.linkState[o] = alpha
    bufs.linkState[o + 1] = widthBoost
    bufs.linkState[o + 2] = spark && alpha > 0.22 ? 1 : 0
    bufs.linkState[o + 3] = isDirect ? 1 : 0
  }
}
