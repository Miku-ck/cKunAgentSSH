/**
 * 知识图谱星河视图的纯几何核心 —— 零 DOM 依赖的布局 / 投影 / 数据适配。
 *
 * 与 knowledge-star-core.ts 同一分工：算在这里、画在组件与 renderer 里、单测钉在这里。
 * 语义：每篇笔记（或每个实体）是一颗恒星，同一文件夹（或同一实体类型）聚成一个
 * 「星座」，星座锚点散布在倾斜银盘上互不相碰；共现 / 语义关系是星座连线，跨座的是
 * 星际桥梁。GPU 已解禁，WebGL 渲染在 knowledge-galaxy-renderer.ts，本模块不碰任何
 * 上下文 —— 确定性是硬要求：不用 Math.random()，同一份输入永远产出同一组坐标。
 *
 * 坐标系：世界原点在场景中心、y 向下、z 朝向相机（z 越大离相机越近）。
 */
import { fnv1a } from '../../../shared/knowledge-graph-layout'
import { KG_MAX_EDGES } from '@/composables/knowledge-graph/limits'
import {
  KG_ENTITY_TYPES,
  KG_TYPE_LABEL,
  type KgDocLink,
  type KgDocNode,
  type KgEntity,
  type KgRelation,
} from '@/api/knowledge-graph'

/** 星座锚点椭圆的半轴与景深幅度（世界单位） */
const ELLIPSE_A = 320
const ELLIPSE_B = 230
const ANCHOR_DEPTH = 130
/** 散落星野（无文件夹 / 无类型归属）的环半径：漂浮在星座间隙 */
const ORPHAN_RING = 155
/** 星座锚点之间的最小空隙（世界单位）：互斥松弛按此收口 */
const ANCHOR_GAP = 34
/** 成员初始散布半径相对锚点半径的比例 */
const MEMBER_SPREAD = 0.72
/** 斥力截止距离（同座 / 跨座，世界单位）与锚点松弛迭代数 */
const REP_CUTOFF_SAME = 190
const REP_CUTOFF_CROSS = 95
const ANCHOR_RELAX_ITERS = 90
/** 布局上限：连线超过该数按权重保留最强的一批（与 KG_MAX_EDGES 同一口径，不另写一份） */
export const GALAXY_MAX_LINKS = KG_MAX_EDGES

const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5))
const TAU = Math.PI * 2

/** 星河视图数据形态：docs = 笔记星座，entities = 实体星云 */
export type GalaxyMode = 'docs' | 'entities'
/** 星河连线模式：constellation = 同座骨架常亮，all = 全星网，minimal = 极简星野 */
export type GalaxyEdgeMode = 'constellation' | 'all' | 'minimal'

export interface GalaxyNodeInput {
  id: string
  label: string
  /** 星座键：docs 模式 = folder_id（空串 = 散落星野），entities 模式 = 实体类型 */
  clusterKey: string
  /** 星座显示名 */
  clusterName: string
  /** 亮度权重（笔记 = 实体数，实体 = 提及数） */
  weight: number
  kind: 'doc' | 'folder' | 'entity'
  /** 调色板档位（见 knowledge-galaxy-theme.ts 的 COLOR_TOKENS 顺序） */
  colorIndex: number
}

export interface GalaxyLinkInput {
  src: string
  dst: string
  weight: number
  /** 悬停时连线中点胶囊显示的短语（共现实体名 / 关系类型） */
  label: string
}

interface GalaxyConstellation {
  key: string
  name: string
  colorIndex: number
  x: number
  y: number
  z: number
  /** 星座成员的外接半径（世界单位，由末态位置回算） */
  radius: number
  count: number
}

export interface GalaxyNode {
  id: string
  label: string
  kind: GalaxyNodeInput['kind']
  clusterKey: string
  colorIndex: number
  weight: number
  x: number
  y: number
  z: number
  vx: number
  vy: number
  vz: number
  degree: number
  /** 邻居 id 集：悬停聚焦与 1 跳高亮按它取 */
  neighbors: Set<string>
  /** 星等：0 = 主星 … 3 = 微星（半径与星芒强度按它分层） */
  magnitude: number
  baseRadius: number
  twinkleSpeed: number
  twinklePhase: number
  orbitPhase: number
  orbitRadius: number
}

export interface GalaxyLink {
  src: GalaxyNode
  dst: GalaxyNode
  weight: number
  label: string
  sameConstellation: boolean
  curveSign: number
  curveAmount: number
  pulseOffset: number
  pulseSpeed: number
}

export interface GalaxyUniverse {
  nodes: GalaxyNode[]
  links: GalaxyLink[]
  constellations: GalaxyConstellation[]
  nodeById: Map<string, GalaxyNode>
}

export interface GalaxyCamera {
  camX: number
  camY: number
  zoom: number
  yaw: number
  pitch: number
  width: number
  height: number
}

interface GalaxyProjection {
  sx: number
  sy: number
  scale: number
  /** 旋转后的 z（世界单位）：z 越小越靠前，<= 0 为正面 */
  depth: number
}

/** 背景星尘的一颗：远景层，只参与视差投影不参与交互 */
export interface StarfieldStar {
  x: number
  y: number
  z: number
  size: number
  alpha: number
  /** 光谱下标（天文黑体色序，渲染层据此取固定色） */
  spectrum: number
  twinkleSpeed: number
  twinklePhase: number
  /** 是否带十字衍射星芒的「碎钻」档 */
  jewel: boolean
}

/** 背景星尘光谱表（天文黑体色序，非主题色：O/B 蓝 → A 白 → F/G 暖白 → K 琥珀 → 星云紫） */
export const STAR_SPECTRUM: ReadonlyArray<readonly [number, number, number]> = [
  [0.64, 0.84, 1.0],
  [0.96, 0.98, 1.0],
  [1.0, 0.92, 0.74],
  [1.0, 0.74, 0.52],
  [0.86, 0.72, 1.0],
]

/** FNV-1a 哈希 → [0, 1)：取高 24 位除以 2^24（除数写错会整体放大几万倍，坐标全飞出屏幕） */
function hash01(key: string, salt: string): number {
  return (fnv1a(key + ':' + salt) >>> 8) / 0xffffff
}

function hashSigned(key: string, salt: string): number {
  return hash01(key, salt) - 0.5
}

/** 星座内成员的力导向迭代数随规模收档：大图少迭代，一次布局控制在百毫秒级 */
function forceIterations(nodeCount: number): number {
  if (nodeCount <= 120) return 150
  if (nodeCount <= 300) return 110
  return 80
}

/**
 * 布局整片星河：① 按簇键分星座（大小降序 = 确定性）→ ② 锚点铺上倾斜银盘并松弛
 * 互斥 → ③ 成员在锚点邻域确定性初始化 → ④ 空间网格加速的力导向（斥力 / 弹簧 /
 * 锚点引力，游离星推向外环）→ ⑤ 回算星座重心与外接半径 → ⑥ 星等分层。
 */
export function layoutGalaxy(nodeInputs: GalaxyNodeInput[], linkInputs: GalaxyLinkInput[]): GalaxyUniverse {
  // ① 分星座
  const groups = new Map<string, { name: string; colorIndex: number; members: GalaxyNodeInput[] }>()
  for (const n of nodeInputs) {
    let g = groups.get(n.clusterKey)
    if (!g) {
      g = { name: n.clusterName, colorIndex: n.colorIndex, members: [] }
      groups.set(n.clusterKey, g)
    }
    g.members.push(n)
  }
  const ordered = [...groups.entries()].sort((a, b) => b[1].members.length - a[1].members.length
    || (a[0] < b[0] ? -1 : 1))

  // ② 锚点：黄金角铺椭圆 + 哈希抖动，成对松弛互斥
  interface Anchor { key: string; name: string; colorIndex: number; x: number; y: number; z: number; radius: number }
  const anchors: Anchor[] = ordered.map(([key, g], i) => {
    const ang = i * GOLDEN_ANGLE + hash01(key, 'ang') * 0.9
    const spread = 0.62 + hash01(key, 'dist') * 0.38
    return {
      key,
      name: g.name,
      colorIndex: g.colorIndex,
      x: Math.cos(ang) * ELLIPSE_A * spread,
      y: Math.sin(ang) * ELLIPSE_B * spread,
      z: hashSigned(key, 'z') * ANCHOR_DEPTH * 2,
      radius: 90 + Math.sqrt(g.members.length) * 26,
    }
  })
  for (let iter = 0; iter < ANCHOR_RELAX_ITERS; iter++) {
    for (let i = 0; i < anchors.length; i++) {
      for (let j = i + 1; j < anchors.length; j++) {
        const a = anchors[i]
        const b = anchors[j]
        const dx = b.x - a.x
        const dy = b.y - a.y
        const dist = Math.hypot(dx, dy) || 1
        const minD = a.radius + b.radius + ANCHOR_GAP
        if (dist < minD) {
          const push = (minD - dist) * 0.18
          a.x -= (dx / dist) * push
          a.y -= (dy / dist) * push
          b.x += (dx / dist) * push
          b.y += (dy / dist) * push
        }
      }
    }
  }
  const anchorByKey = new Map(anchors.map((a) => [a.key, a]))

  // ③ 成员节点：确定性散布在锚点邻域
  const nodes: GalaxyNode[] = nodeInputs.map((input) => {
    const a = anchorByKey.get(input.clusterKey)
    const ang = hash01(input.id, 'ang') * TAU
    const rad = (0.22 + hash01(input.id, 'rad') * 0.78) * (a ? a.radius * MEMBER_SPREAD : ORPHAN_RING)
    return {
      id: input.id,
      label: input.label,
      kind: input.kind,
      clusterKey: input.clusterKey,
      colorIndex: input.colorIndex,
      weight: input.weight,
      x: (a ? a.x : 0) + Math.cos(ang) * rad,
      y: (a ? a.y : 0) + Math.sin(ang) * rad,
      z: (a ? a.z : 0) + hashSigned(input.id, 'z') * 90,
      vx: 0,
      vy: 0,
      vz: 0,
      degree: 0,
      neighbors: new Set<string>(),
      magnitude: 3,
      baseRadius: 6,
      twinkleSpeed: 0.7 + hash01(input.id, 'tw') * 1.5,
      twinklePhase: hash01(input.id, 'ph') * TAU,
      orbitPhase: hash01(input.id, 'op') * TAU,
      orbitRadius: 1.5 + hash01(input.id, 'or') * 4.5,
    }
  })
  const nodeById = new Map(nodes.map((n) => [n.id, n]))

  // ④ 连线：按权重保留最强的一批（超上限时），再建弹簧
  const sortedLinks = [...linkInputs].sort((a, b) => b.weight - a.weight
    || (a.src < b.src ? -1 : a.src > b.src ? 1 : a.dst < b.dst ? -1 : 1))
  const seenPair = new Set<string>()
  const links: GalaxyLink[] = []
  for (const l of sortedLinks) {
    if (links.length >= GALAXY_MAX_LINKS) break
    const s = nodeById.get(l.src)
    const t = nodeById.get(l.dst)
    if (!s || !t || s.id === t.id) continue
    const pairKey = s.id < t.id ? `${s.id}\u0000${t.id}` : `${t.id}\u0000${s.id}`
    if (seenPair.has(pairKey)) continue
    seenPair.add(pairKey)
    const same = s.clusterKey === t.clusterKey
    const curveKey = pairKey.replace(/\u0000/g, '::')
    links.push({
      src: s,
      dst: t,
      weight: Math.max(1, l.weight),
      label: l.label,
      sameConstellation: same,
      curveSign: (fnv1a(curveKey) & 1) === 1 ? 1 : -1,
      curveAmount: same ? 10 + (fnv1a(curveKey + 'c') % 16) : 24 + (fnv1a(curveKey + 'c') % 30),
      pulseOffset: (fnv1a(curveKey + 'p') % 1000) / 1000,
      pulseSpeed: 0.16 + ((fnv1a(curveKey + 's') % 100) / 100) * 0.22,
    })
    s.degree += 1
    t.degree += 1
    s.neighbors.add(t.id)
    t.neighbors.add(s.id)
  }

  // ④b 力导向：均匀网格只查 3×3 邻格的斥力 + 边弹簧 + 锚点引力 / 游离星外环
  const iters = forceIterations(nodes.length)
  const cell = REP_CUTOFF_SAME
  for (let iter = 0; iter < iters; iter++) {
    const cool = 1 - iter / (iters + 20)
    const grid = new Map<number, GalaxyNode[]>()
    for (const n of nodes) {
      const gx = Math.floor(n.x / cell)
      const gy = Math.floor(n.y / cell)
      const cellKey = gx * 8192 + gy
      const bucket = grid.get(cellKey)
      if (bucket) bucket.push(n)
      else grid.set(cellKey, [n])
    }
    for (const n of nodes) {
      const gx = Math.floor(n.x / cell)
      const gy = Math.floor(n.y / cell)
      for (let ox = -1; ox <= 1; ox++) {
        for (let oy = -1; oy <= 1; oy++) {
          const bucket = grid.get((gx + ox) * 8192 + (gy + oy))
          if (!bucket) continue
          for (const m of bucket) {
            if (m.id <= n.id) continue
            const dx = m.x - n.x
            const dy = m.y - n.y
            const dz = m.z - n.z
            const d2 = dx * dx + dy * dy + dz * dz + 24
            const d = Math.sqrt(d2)
            const same = n.clusterKey === m.clusterKey
            if (d > (same ? REP_CUTOFF_SAME : REP_CUTOFF_CROSS)) continue
            const rep = (same ? 5200 : 800) / d2
            const fx = (dx / d) * rep * 0.15
            const fy = (dy / d) * rep * 0.15
            const fz = (dz / d) * rep * 0.08
            n.vx -= fx
            n.vy -= fy
            n.vz -= fz
            m.vx += fx
            m.vy += fy
            m.vz += fz
          }
        }
      }
    }
    for (const l of links) {
      const a = l.src
      const b = l.dst
      const dx = b.x - a.x
      const dy = b.y - a.y
      const dz = b.z - a.z
      const d = Math.hypot(dx, dy, dz) || 1
      // 星等在力导向之后才定，这里 baseRadius 恒为初值：同座间距按常量给，
      // 要容得下主星点精灵的直径（否则亮星粘成一团过曝白块）
      const ideal = l.sameConstellation
        ? 104 + Math.min(30, l.weight * 6)
        : Math.min(200, 125 + d * 0.16)
      const f = (d - ideal) * (l.sameConstellation ? 0.028 : 0.0038)
      const fx = (dx / d) * f
      const fy = (dy / d) * f
      const fz = (dz / d) * f * 0.5
      a.vx += fx
      a.vy += fy
      a.vz += fz
      b.vx -= fx
      b.vy -= fy
      b.vz -= fz
    }
    for (const n of nodes) {
      if (!n.clusterKey) {
        const d = Math.hypot(n.x, n.y) || 1
        n.vx += ((n.x / d) * ORPHAN_RING - n.x) * 0.015
        n.vy += ((n.y / d) * ORPHAN_RING - n.y) * 0.015
      } else {
        const a = anchorByKey.get(n.clusterKey)
        if (a) {
          n.vx += (a.x - n.x) * 0.036
          n.vy += (a.y - n.y) * 0.036
          n.vz += (a.z - n.z) * 0.04
        }
      }
      n.vx *= 0.72
      n.vy *= 0.72
      n.vz *= 0.72
      n.x += n.vx * cool
      n.y += n.vy * cool
      n.z += n.vz * cool
    }
  }

  // ⑤ 星座重心与外接半径按末态回算（锚点只当初值）
  const constellations: GalaxyConstellation[] = anchors.map((a) => {
    const members = nodes.filter((n) => n.clusterKey === a.key)
    let cx = a.x
    let cy = a.y
    let cz = a.z
    if (members.length) {
      cx = 0
      cy = 0
      cz = 0
      for (const m of members) {
        cx += m.x
        cy += m.y
        cz += m.z
      }
      cx /= members.length
      cy /= members.length
      cz /= members.length
    }
    let maxR = 45
    for (const m of members) {
      const d = Math.hypot(m.x - cx, m.y - cy)
      if (d > maxR) maxR = d
    }
    return { key: a.key, name: a.name, colorIndex: a.colorIndex, x: cx, y: cy, z: cz, radius: maxR + 26, count: members.length }
  })

  // ⑥ 星等分层：度数 + 权重综合排序，前 11% 主星、前 32% 亮星、前 65% 星辰
  const scored = nodes.map((n) => ({ n, score: n.degree * 2.4 + n.weight * 0.45 }))
  scored.sort((a, b) => b.score - a.score)
  scored.forEach((item, rank) => {
    const n = item.n
    const ratio = rank / Math.max(1, scored.length - 1)
    if (rank < Math.max(5, Math.round(nodes.length * 0.11))) {
      n.magnitude = 0
      n.baseRadius = 14.5 + Math.min(6, n.degree * 0.7)
    } else if (ratio < 0.32) {
      n.magnitude = 1
      n.baseRadius = 10.5 + Math.min(4, n.degree * 0.45)
    } else if (ratio < 0.65) {
      n.magnitude = 2
      n.baseRadius = 8.2 + Math.min(3, n.degree * 0.3)
    } else {
      n.magnitude = 3
      n.baseRadius = 6.2 + Math.min(2.5, n.degree * 0.25)
    }
  })

  return { nodes, links, constellations, nodeById }
}

/** 透视焦距（世界单位）：JS 投影与顶点着色器共用同一个数，改一处必须同步另一处 */
export const GALAXY_FOCAL = 1280
/** 星等 → 精灵直径倍率（下标 = magnitude） */
export const GALAXY_MAG_SCALE: readonly number[] = [1.55, 1.32, 1.14, 1.02]
/** 精灵直径相对 baseRadius 的倍数 */
export const GALAXY_SPRITE_GAIN = 3.1
/** 精灵直径上限（设备像素）：再大只会在加法混合里把整屏洗白 */
export const GALAXY_SPRITE_MAX_PX = 220

/** 预算好旋转三角函数的相机：每帧建一次，投影时零分配、零三角函数 */
export interface GalaxyProjector {
  camX: number
  camY: number
  zoom: number
  width: number
  height: number
  cosYaw: number
  sinYaw: number
  cosPitch: number
  sinPitch: number
}

export function createGalaxyProjector(cam: GalaxyCamera): GalaxyProjector {
  return {
    camX: cam.camX,
    camY: cam.camY,
    zoom: cam.zoom,
    width: cam.width,
    height: cam.height,
    cosYaw: Math.cos(cam.yaw),
    sinYaw: Math.sin(cam.yaw),
    cosPitch: Math.cos(cam.pitch),
    sinPitch: Math.sin(cam.pitch),
  }
}

/**
 * 零分配投影：结果写进 out[o..o+3] = 屏幕 x、屏幕 y、缩放、旋转后 z。
 * 与顶点着色器里的 galaxyProject 是同一套公式（同一份 GALAXY_FOCAL）。
 */
export function projectGalaxyInto(
  p: GalaxyProjector,
  wx: number,
  wy: number,
  wz: number,
  parallaxX: number,
  parallaxY: number,
  out: Float32Array,
  o: number,
): void {
  const tx = wx + parallaxX - p.camX
  const ty = wy + parallaxY - p.camY
  const x1 = tx * p.cosYaw - wz * p.sinYaw
  const z1 = tx * p.sinYaw + wz * p.cosYaw
  const y2 = ty * p.cosPitch - z1 * p.sinPitch
  const z2 = ty * p.sinPitch + z1 * p.cosPitch
  const depth = GALAXY_FOCAL - z2
  const scale = (depth > 180 ? GALAXY_FOCAL / depth : 2.2) * p.zoom
  out[o] = p.width * 0.5 + x1 * scale
  out[o + 1] = p.height * 0.5 + y2 * scale
  out[o + 2] = scale
  out[o + 3] = z2
}

const scratch = new Float32Array(4)

/** 3D 投影：绕 Y 轴（yaw）与 X 轴（pitch）旋转后透视投影到屏幕像素。 */
export function projectGalaxy(
  wx: number,
  wy: number,
  wz: number,
  cam: GalaxyCamera,
  parallaxX = 0,
  parallaxY = 0,
): GalaxyProjection {
  projectGalaxyInto(createGalaxyProjector(cam), wx, wy, wz, parallaxX, parallaxY, scratch, 0)
  return { sx: scratch[0], sy: scratch[1], scale: scratch[2], depth: scratch[3] }
}

/**
 * 上屏顺序：主星优先，其次按度数 —— 超过绘制上限时留下的是最亮的一批。
 * 确定性：同分按下标收口，同一份输入永远得到同一个顺序。
 */
export function galaxyDrawOrder(u: GalaxyUniverse, cap: number): number[] {
  const order = u.nodes.map((_, i) => i)
  order.sort((a, b) => u.nodes[a].magnitude - u.nodes[b].magnitude
    || u.nodes[b].degree - u.nodes[a].degree
    || a - b)
  return order.length > cap ? order.slice(0, cap) : order
}

/** 视口收拢：节点包围盒居中，缩放按剩余空间（顶栏 / 底坞的安全垫）取档 */
export function fitGalaxyCamera(
  nodes: readonly GalaxyNode[],
  width: number,
  height: number,
  padTop = 72,
  padBottom = 96,
): { camX: number; camY: number; zoom: number } {
  if (!nodes.length || width <= 0 || height <= 0) return { camX: 0, camY: 0, zoom: 0.88 }
  let minX = Infinity
  let maxX = -Infinity
  let minY = Infinity
  let maxY = -Infinity
  for (const n of nodes) {
    if (n.x < minX) minX = n.x
    if (n.x > maxX) maxX = n.x
    if (n.y < minY) minY = n.y
    if (n.y > maxY) maxY = n.y
  }
  const spanX = Math.max(320, maxX - minX + 220)
  const spanY = Math.max(260, maxY - minY + 220)
  const availW = Math.max(320, width - 110)
  const availH = Math.max(240, height - padTop - padBottom)
  const zoom = Math.max(0.5, Math.min(1.15, Math.min(availW / spanX, availH / spanY)))
  return { camX: (minX + maxX) * 0.5, camY: (minY + maxY) * 0.5 + 12, zoom }
}

/** 连线控制点：按曲线参数取法向偏移的微弧中点（屏幕系；着色器里的 linkFrame 是同一公式） */
export function curveMidpoint(
  ax: number,
  ay: number,
  bx: number,
  by: number,
  curveAmount: number,
  curveSign: number,
): { cx: number; cy: number } {
  const dx = bx - ax
  const dy = by - ay
  const len = Math.hypot(dx, dy) || 1
  const bend = curveAmount * curveSign * Math.min(1.3, len / 260)
  return { cx: (ax + bx) * 0.5 - (dy / len) * bend, cy: (ay + by) * 0.5 + (dx / len) * bend }
}

/** 远景星尘：58% 聚在倾斜银河带附近，6% 碎钻档带星芒；全部确定性 */
export function createStarfield(count: number, seed: number): StarfieldStar[] {
  const stars: StarfieldStar[] = []
  const rand = (): number => {
    seed = (seed + 0x6d2b79f5) | 0
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
  const tilt = -0.42
  const cosT = Math.cos(tilt)
  const sinT = Math.sin(tilt)
  for (let i = 0; i < count; i++) {
    const inBand = rand() < 0.58
    let x: number
    let y: number
    if (inBand) {
      const u = (rand() - 0.5) * 2600
      const band = (rand() + rand() + rand() - 1.5) * 260
      x = u * cosT - band * sinT
      y = u * sinT + band * cosT
    } else {
      x = (rand() - 0.5) * 2400
      y = (rand() - 0.5) * 1800
    }
    const jewel = rand() > 0.94
    const specRoll = rand()
    stars.push({
      x,
      y,
      z: (rand() - 0.5) * 900 - 240,
      size: jewel ? 8 + rand() * 8 : inBand ? 2.2 + Math.pow(rand(), 2.2) * 5.6 : 2 + Math.pow(rand(), 2) * 6,
      alpha: jewel ? 0.72 + rand() * 0.28 : 0.28 + Math.pow(rand(), 1.4) * 0.65,
      spectrum: specRoll < 0.26 ? 0 : specRoll < 0.55 ? 1 : specRoll < 0.77 ? 2 : specRoll < 0.89 ? 3 : 4,
      twinkleSpeed: 0.7 + rand() * 2.6,
      twinklePhase: rand() * TAU,
      jewel,
    })
  }
  return stars
}

/** docs 模式适配：KgDocGraphResult → 星河输入。星座 = 文件夹，颜色按星座大小轮转调色板 */
export function buildDocsInputs(
  documents: readonly KgDocNode[],
  links: readonly KgDocLink[],
): { nodeInputs: GalaxyNodeInput[]; linkInputs: GalaxyLinkInput[] } {
  const byFolder = new Map<string, number>()
  for (const d of documents) {
    const key = d.folder_id || ''
    byFolder.set(key, (byFolder.get(key) ?? 0) + 1)
  }
  const orderedFolders = [...byFolder.entries()].sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1))
  const PALETTE_SLOTS = 9
  const slotOf = new Map<string, number>()
  orderedFolders.forEach(([key], i) => slotOf.set(key, i % PALETTE_SLOTS))
  const nodeInputs: GalaxyNodeInput[] = documents.map((d) => ({
    id: d.id,
    label: d.title || '未命名笔记',
    clusterKey: d.folder_id || '',
    clusterName: d.folder_name || '散落星野',
    weight: Math.max(1, d.entity_count || 1),
    kind: 'doc',
    colorIndex: slotOf.get(d.folder_id || '') ?? 8,
  }))
  const idSet = new Set(nodeInputs.map((n) => n.id))
  const linkInputs: GalaxyLinkInput[] = links
    .filter((l) => idSet.has(l.src) && idSet.has(l.dst))
    .map((l) => ({
      src: l.src,
      dst: l.dst,
      weight: Math.max(1, l.shared_entities),
      label: l.shared_names.length ? l.shared_names[0] : '共现',
    }))
  return { nodeInputs, linkInputs }
}

/** entities 模式适配：KgGraphResult → 星河输入。星座 = 实体类型，merged/rejected 不上屏 */
export function buildEntityInputs(
  entities: readonly KgEntity[],
  relations: readonly KgRelation[],
): { nodeInputs: GalaxyNodeInput[]; linkInputs: GalaxyLinkInput[] } {
  const nodeInputs: GalaxyNodeInput[] = entities
    .filter((e) => e.status !== 'merged' && e.status !== 'rejected')
    .map((e) => {
      const idx = KG_ENTITY_TYPES.indexOf(e.type as (typeof KG_ENTITY_TYPES)[number])
      return {
        id: e.id,
        label: e.name,
        clusterKey: e.type || 'concept',
        clusterName: KG_TYPE_LABEL[e.type] || e.type || '概念',
        weight: Math.max(1, e.mention_count || 1),
        kind: 'entity' as const,
        colorIndex: idx >= 0 ? idx : 8,
      }
    })
  const idSet = new Set(nodeInputs.map((n) => n.id))
  const linkInputs: GalaxyLinkInput[] = relations
    .filter((r) => r.status !== 'rejected' && idSet.has(r.src_id) && idSet.has(r.dst_id))
    .map((r) => ({
      src: r.src_id,
      dst: r.dst_id,
      weight: Math.max(1, r.weight || 1),
      label: r.rel_type || '关联',
    }))
  return { nodeInputs, linkInputs }
}
