/**
 * 星河视图每帧的 CPU 侧工作 —— 只做两件事：把节点投影到屏幕（供 HUD 与命中测试），
 * 收集这一帧要画的 HUD 元素。GPU 顶点不再由这里拼（见 knowledge-galaxy-buffers.ts）。
 *
 * 零分配是硬要求：投影结果写进预分配的 Float32Array，HUD 元素走对象池，
 * 每帧不再 new 任何对象 —— 旧实现每帧约 5 万个短命对象，GC 抖动就是这么来的。
 */
import {
  curveMidpoint,
  projectGalaxyInto,
  type GalaxyProjector,
  type GalaxyUniverse,
} from './knowledge-galaxy-core'
import {
  CONSTELLATION_DIMMED,
  CONSTELLATION_LIT,
  LINK_STATE_FLOATS,
  type GalaxyLookBuffers,
} from './knowledge-galaxy-buffers'
import type { HudConstellation, HudLabelTier, HudLinkTag, HudNode } from './knowledge-galaxy-hud'
import type { GalaxyHudFrame } from './knowledge-galaxy-hud'
import type { GalaxyRgb } from './knowledge-galaxy-theme'

/** 投影缓冲每节点 4 个 float：屏幕 x、屏幕 y、缩放、旋转后深度 */
export const PROJ_FLOATS = 4

/** 决定 HUD 画什么的交互态（与相机、时间无关的部分） */
export interface GalaxyHudState {
  labelsOn: boolean
  hoverId: string
  selectedId: string
  activeId: string
  focusSet: ReadonlySet<string>
  soloKey: string | null
  palette: readonly GalaxyRgb[]
}

/** 活动星直连的「共现胶囊」最多收集这么多枚（HUD 侧另有 6 枚的绘制上限） */
const MAX_LINK_TAGS = 12

/** 星座 / 连线端点的临时投影槽：不占节点投影缓冲，免得容量被这两处悄悄撑大 */
const scratch = new Float32Array(PROJ_FLOATS)

function projectWobbled(p: GalaxyProjector, n: GalaxyUniverse['nodes'][number], t: number): void {
  projectGalaxyInto(p,
    n.x + Math.cos(t * 0.45 + n.orbitPhase) * n.orbitRadius,
    n.y + Math.sin(t * 0.38 + n.orbitPhase) * n.orbitRadius * 0.85,
    n.z + Math.sin(t * 0.32 + n.orbitPhase) * n.orbitRadius * 0.6,
    0, 0, scratch, 0)
}

/**
 * 投影所有上屏节点：漂移（orbit wobble）与相机变换都在这里算一次，
 * 公式与顶点着色器的 galaxyWobble / galaxyProject 逐项对应。
 */
export function projectGalaxyNodes(
  u: GalaxyUniverse,
  order: readonly number[],
  t: number,
  p: GalaxyProjector,
  out: Float32Array,
): void {
  for (let i = 0; i < order.length; i++) {
    const n = u.nodes[order[i]]
    const wx = n.x + Math.cos(t * 0.45 + n.orbitPhase) * n.orbitRadius
    const wy = n.y + Math.sin(t * 0.38 + n.orbitPhase) * n.orbitRadius * 0.85
    const wz = n.z + Math.sin(t * 0.32 + n.orbitPhase) * n.orbitRadius * 0.6
    projectGalaxyInto(p, wx, wy, wz, 0, 0, out, i * PROJ_FLOATS)
  }
}

function constellationAt(frame: GalaxyHudFrame, i: number): HudConstellation {
  const pool = frame.constellations
  let c = pool[i]
  if (!c) {
    c = { key: '', name: '', sx: 0, sy: 0, radius: 0, color: { r: 0, g: 0, b: 0 }, lit: false, dimmed: false }
    pool[i] = c
  }
  return c
}

function nodeAt(frame: GalaxyHudFrame, i: number): HudNode {
  const pool = frame.nodes
  let n = pool[i]
  if (!n) {
    n = { id: '', sx: 0, sy: 0, radius: 0, label: '', tier: 'primary', color: { r: 0, g: 0, b: 0 } }
    pool[i] = n
  }
  return n
}

function tagAt(frame: GalaxyHudFrame, i: number): HudLinkTag {
  const pool = frame.linkTags
  let t = pool[i]
  if (!t) {
    t = { x: 0, y: 0, text: '' }
    pool[i] = t
  }
  return t
}

/** 收集这一帧的 HUD 元素：星座星域、防重叠标签的候选、活动星瞄准环与共现胶囊 */
export function collectGalaxyHud(
  u: GalaxyUniverse,
  order: readonly number[],
  proj: Float32Array,
  look: GalaxyLookBuffers,
  st: GalaxyHudState,
  p: GalaxyProjector,
  t: number,
  frame: GalaxyHudFrame,
): void {
  const palette = st.palette
  const soloKey = st.soloKey
  const hasFocus = st.focusSet.size > 0

  // 星座星域
  let ci = 0
  for (let i = 0; i < u.constellations.length; i++) {
    const c = u.constellations[i]
    projectGalaxyInto(p, c.x, c.y, c.z, 0, 0, scratch, 0)
    const item = constellationAt(frame, ci++)
    item.key = c.key
    item.name = c.name
    item.sx = scratch[0]
    item.sy = scratch[1]
    item.radius = c.radius * scratch[2]
    item.color = palette[c.colorIndex] ?? palette[0]
    const flags = look.constellationFlags[i] ?? 0
    item.lit = (flags & CONSTELLATION_LIT) !== 0
    item.dimmed = (flags & CONSTELLATION_DIMMED) !== 0
  }
  frame.constellationCount = ci

  // 星名候选：按展示档位收，HUD 侧再按优先级贪心避让
  let ni = 0
  const zoom = p.zoom
  for (let i = 0; i < order.length; i++) {
    const n = u.nodes[order[i]]
    const o = i * PROJ_FLOATS
    const sx = proj[o]
    const sy = proj[o + 1]
    if (sx < -40 || sx > p.width + 40 || sy < -40 || sy > p.height + 40) continue
    const isHover = n.id === st.hoverId
    const isSelected = n.id === st.selectedId
    if (!st.labelsOn) {
      if (!isHover && !isSelected) continue
    } else if (!isHover && !isSelected && soloKey !== null && n.clusterKey !== soloKey) {
      continue
    }
    let tier: HudLabelTier | null = null
    if (isHover || isSelected) tier = 'active'
    else if (hasFocus && st.focusSet.has(n.id)) tier = 'focus'
    else if (n.magnitude === 0) tier = 'primary'
    else if (n.magnitude === 1 && zoom >= 0.8) tier = 'bright'
    else if (zoom >= 1.3) tier = 'zoom'
    if (!tier) continue
    const item = nodeAt(frame, ni++)
    item.id = n.id
    item.sx = sx
    item.sy = sy
    item.radius = Math.max(11, n.baseRadius * proj[o + 2])
    item.label = n.label
    item.tier = tier
    item.color = palette[n.colorIndex] ?? palette[0]
  }
  frame.nodeCount = ni

  // 活动星的一跳连线中点胶囊：只对状态缓冲里标了「流光 + 直连」的那几条算屏幕坐标
  let ti = 0
  if (st.activeId) {
    for (let i = 0; i < u.links.length && ti < MAX_LINK_TAGS; i++) {
      const o = i * LINK_STATE_FLOATS
      if (look.linkState[o + 2] < 0.5 || look.linkState[o + 3] < 0.5) continue
      const l = u.links[i]
      projectWobbled(p, l.src, t)
      const ax = scratch[0]
      const ay = scratch[1]
      projectWobbled(p, l.dst, t)
      const mid = curveMidpoint(ax, ay, scratch[0], scratch[1], l.curveAmount, l.curveSign)
      const tag = tagAt(frame, ti++)
      tag.x = mid.cx
      tag.y = mid.cy
      tag.text = l.label
    }
  }
  frame.linkTagCount = ti

  // 活动星瞄准环
  const activeNode = st.activeId ? u.nodeById.get(st.activeId) : undefined
  if (activeNode) {
    projectWobbled(p, activeNode, t)
    if (!frame.active) frame.active = { x: 0, y: 0, radius: 0, color: palette[0] }
    frame.active.x = scratch[0]
    frame.active.y = scratch[1]
    frame.active.radius = Math.max(11, activeNode.baseRadius * scratch[2])
    frame.active.color = palette[activeNode.colorIndex] ?? palette[0]
  } else {
    frame.active = null
  }
}
