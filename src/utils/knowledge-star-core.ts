/**
 * 知识图谱星图（分子群）视图的纯几何核心 —— 零依赖叶子模块（不 import store / composable）。
 *
 * 与 knowledge-radial-core.ts 同一分工：算在这里、画在组件里、单测钉在这里。
 * 星图的语义：每个文件夹是一颗「分子」——簇心是文件夹节点（最重的原子），成员
 * （笔记/实体）铺满以簇心为球心的整球点云，各自带自转相位与倾角；所有分子散布在
 * 场景里互不相碰，形成一片「分子云」。视图层每帧先做簇内自转、再叠加全局 yaw/pitch
 * 公转，透视投影到手写 SVG 上（GPU 已于 2026-12-16 解禁，本视图仍为守卫钉死的手写 SVG）。
 *
 * 坐标系：世界原点在场景中心、y 向上、z 轴朝向相机（z 越小离相机越近）。
 * layoutMolecules 输出「以世界半径为单位」的归一化坐标（乘 RW 得像素）；成员局部
 * 点是单位向量（乘簇半径像素后加到簇心世界坐标上）。
 *
 * 确定性是硬要求：不用 Math.random()，同一份输入永远产出同一组坐标。
 */
import { fnv1a } from '../../shared/knowledge-graph-layout'

export interface StarNodeInput {
  id: string
  weight: number
  /** 簇心候选（文件夹节点）：排序时优先，落在簇心（局部原点） */
  hub?: boolean
}

export interface Vec3 {
  x: number
  y: number
  z: number
}

/** 一颗分子：簇心（分子中心）+ 半径 + 自转参数 */
export interface MoleculeCluster {
  key: string
  /** 簇心世界坐标（归一化，乘世界半径得像素；z 为景深，∈ [-MOLECULE_DEPTH_SPAN, +…]） */
  center: Vec3
  /** 分子半径（归一化）：成员局部点云的外接球半径 */
  radius: number
  size: number
  /** 自转相位（rad）：只差各分子的初始朝向 */
  spinPhase: number
  /** 自转轴倾角（rad）：各分子自转平面各不相同，群落不机械 */
  tilt: number
}

export interface MoleculesLayout {
  /** 节点 id → 簇键（未登记的一律空串簇） */
  clusterOf: Map<string, string>
  /** 簇键 → (节点 id → 局部单位点)；簇心原子恒在原点 */
  members: Map<string, Map<string, Vec3>>
  clusters: MoleculeCluster[]
}

export interface ProjectedPoint {
  /** SVG 世界坐标（场景中心在原点，y 已翻转向下） */
  x: number
  y: number
  /** 透视缩放：近大远小，理论区间 [SCALE_FAR, SCALE_NEAR]（世界坐标下会被钳制） */
  scale: number
  /** 深度：大 = 离相机远。画家算法按 depth 降序绘制（远先近后） */
  depth: number
  /** 旋转后的 z（世界单位，像素量纲）：z ≤ 0 为正面 */
  z: number
}

/** 焦点距离 / 相机离场景中心的间距，按世界半径取比例：近处 scale≈0.82、远处≈0.63，
 *  透视感明显但不畸变。调参只改这两个常量，语义由 test 钉住。 */
export const SPHERE_FOCAL_RATIO = 3
export const SPHERE_CAM_GAP_RATIO = 1.2

/** 单位球口径下的最近 / 最远 scale 理论值（z = ∓1 代入投影式）：depthFactor 的标尺 */
export const SCALE_NEAR =
  SPHERE_FOCAL_RATIO / (SPHERE_FOCAL_RATIO + SPHERE_CAM_GAP_RATIO - 1)
export const SCALE_FAR =
  SPHERE_FOCAL_RATIO / (SPHERE_FOCAL_RATIO + SPHERE_CAM_GAP_RATIO + 1)

/** 单原子分子（只有簇心）的半径（归一化，×400 ≈ 56px）：让单节点也有「球」的体积感 */
export const MOLECULE_BASE_RADIUS = 0.14
/** 分子半径随 √(成员数−1) 的增长步长：5 个成员 ≈ 0.22、50 个 ≈ 0.42 */
export const MOLECULE_RADIUS_PER_SQRT = 0.04
/** 分子之间的最小空隙（归一化）：互斥松弛按此收口，末态不重叠 */
export const MOLECULE_GAP = 0.012
/** 簇心景深幅度（归一化）：每颗分子在 z 向上错开 ±0.55，前后景拉开 */
export const MOLECULE_DEPTH_SPAN = 0.55
/** 自转轴最大倾角（rad）：±26° 以内，分子各自歪着转 */
export const MOLECULE_TILT_MAX = 0.45
/** 簇心互斥松弛步数（固定值，无随机，同一份输入的收敛轨迹逐位可复现） */
export const CLUSTER_RELAX_ITERATIONS = 200
/** 俯仰限位（rad）：转到 ±83° 为止，拖拽手感与旧版一致 */
export const PITCH_LIMIT = 1.45

const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5))
const TAU = Math.PI * 2

/** 分子半径（归一化）：随成员数平方根缓增，单原子取基础半径 */
function moleculeRadius(size: number): number {
  const s = Number.isFinite(size) && size > 0 ? size : 1
  return MOLECULE_BASE_RADIUS + MOLECULE_RADIUS_PER_SQRT * Math.sqrt(s - 1)
}

/** 簇成员的整球点云：第 0 个（簇心原子）恒在原点，其余均匀铺满整球。
 *  y 分层取 k−0.5 避开极区堆点；黄金角错相 + 每点哈希微抖，去掉 Fibonacci 的机械对称。 */
function moleculeMembers(members: StarNodeInput[]): Map<string, Vec3> {
  const map = new Map<string, Vec3>()
  const m = members.length
  for (let k = 0; k < m; k++) {
    if (k === 0) {
      map.set(members[0].id, { x: 0, y: 0, z: 0 })
      continue
    }
    const h = fnv1a(members[k].id)
    const jitter = (((h >>> 8) & 0xff) / 255 - 0.5) * 0.5
    const y = 1 - ((k - 0.5) / (m - 1)) * 2
    const ring = Math.sqrt(Math.max(0, 1 - y * y))
    const theta = k * GOLDEN_ANGLE + jitter
    map.set(members[k].id, {
      x: Math.cos(theta) * ring,
      y,
      z: Math.sin(theta) * ring,
    })
  }
  return map
}

interface ClusterDraft {
  key: string
  size: number
  radius: number
  members: StarNodeInput[]
  /** 平面落位（x/y）+ 景深（z），全部归一化 */
  center: Vec3
}

/**
 * 布分子云：nodes 由组件从 composable 的节点表展平而来（保持本模块零依赖），
 * clusterKeyOf 给出「节点 → 簇键」的映射（组件按文件夹推导，未归档与游离节点给空串）。
 * 簇键缺失的节点一律进空串簇，不猜它该属于谁。
 *
 * 步骤：① 分簇（簇心候选优先 + 权重降序 + id 字典序，三键全确定性）→
 * ② 簇内整球点云（第 0 个落原点）→ ③ 簇心按面积 Fibonacci 圆盘初始散布 →
 * ④ 簇心两两松弛互斥（只排斥、无吸引，末态不重叠；z 景深不参与）→
 * ⑤ 每簇按哈希取景深 z / 自转相位 / 倾角。
 */
export function layoutMolecules(
  nodes: StarNodeInput[],
  clusterKeyOf: ReadonlyMap<string, string>,
): MoleculesLayout {
  // ① 分簇
  const groups = new Map<string, StarNodeInput[]>()
  for (const n of nodes) {
    const key = clusterKeyOf.get(n.id) ?? ''
    const list = groups.get(key)
    if (list) list.push(n)
    else groups.set(key, [n])
  }

  const drafts: ClusterDraft[] = []
  for (const [key, list] of groups) {
    const sorted = [...list].sort((a, b) => {
      if (!!b.hub !== !!a.hub) return b.hub ? 1 : -1
      const w = (Number.isFinite(b.weight) ? b.weight : 0) - (Number.isFinite(a.weight) ? a.weight : 0)
      if (w !== 0) return w
      return a.id < b.id ? -1 : a.id > b.id ? 1 : 0
    })
    drafts.push({
      key,
      size: sorted.length,
      radius: moleculeRadius(sorted.length),
      members: sorted,
      center: { x: 0, y: 0, z: 0 },
    })
  }
  // 簇序按规模降序（大的先挑好位置）、同规模按 key 字典序：散布确定
  drafts.sort((a, b) => b.size - a.size || (a.key < b.key ? -1 : a.key > b.key ? 1 : 0))

  const n = drafts.length
  // ② 簇内点云
  const members = new Map<string, Map<string, Vec3>>()
  for (const d of drafts) members.set(d.key, moleculeMembers(d.members))

  if (n === 0) {
    return {
      clusterOf: new Map(nodes.map(nd => [nd.id, clusterKeyOf.get(nd.id) ?? ''])),
      members,
      clusters: [],
    }
  }

  // ③ 初始散布：Fibonacci 圆盘（半径按圆堆积面积反推），单簇居中
  const spread = n <= 1 ? 0 : Math.sqrt(drafts.reduce((acc, d) => acc + (d.radius + MOLECULE_GAP) ** 2, 0))
  for (let i = 0; i < n; i++) {
    const ang = i * GOLDEN_ANGLE
    const rr = spread * Math.sqrt((i + 0.5) / n)
    const h = fnv1a(drafts[i].key)
    drafts[i].center.x = Math.cos(ang) * rr
    drafts[i].center.y = Math.sin(ang) * rr
    drafts[i].center.z = ((((h >>> 8) & 0xffff) / 0x10000) * 2 - 1) * MOLECULE_DEPTH_SPAN
  }

  // ④ 平面互斥松弛：过近的簇心互相推开的量减半，迭代固定步数
  for (let iter = 0; iter < CLUSTER_RELAX_ITERATIONS; iter++) {
    let moved = false
    for (let i = 0; i < n; i++) {
      for (let j = i + 1; j < n; j++) {
        const a = drafts[i]
        const b = drafts[j]
        let dx = b.center.x - a.center.x
        let dy = b.center.y - a.center.y
        let dist = Math.hypot(dx, dy)
        const min = a.radius + b.radius + MOLECULE_GAP
        if (dist >= min) continue
        if (dist < 1e-9) {
          // 完全重合：给一对确定的方向，谁也不吃偏差
          const t = (i + j) * GOLDEN_ANGLE
          dx = Math.cos(t)
          dy = Math.sin(t)
          dist = 1
        }
        const push = (min - dist) / 2
        const ux = dx / dist
        const uy = dy / dist
        a.center.x -= ux * push
        a.center.y -= uy * push
        b.center.x += ux * push
        b.center.y += uy * push
        moved = true
      }
    }
    if (!moved) break
  }

  // ⑤ 自转参数：相位与倾角都取自簇键哈希的不同字节段
  const clusters: MoleculeCluster[] = drafts.map(d => {
    const h = fnv1a(d.key)
    return {
      key: d.key,
      center: { ...d.center },
      radius: d.radius,
      size: d.size,
      spinPhase: (((h >>> 16) & 0xffff) / 0x10000) * TAU,
      tilt: (((h >>> 24) & 0xff) / 255 - 0.5) * 2 * MOLECULE_TILT_MAX,
    }
  })

  return {
    clusterOf: new Map(nodes.map(nd => [nd.id, clusterKeyOf.get(nd.id) ?? ''])),
    members,
    clusters,
  }
}

/** 分子云的外接半径（归一化，乘世界半径得像素）：视口收拢按它定尺寸 */
export function moleculeExtent(layout: MoleculesLayout): number {
  let extent = 0
  for (const c of layout.clusters) {
    const r = Math.hypot(c.center.x, c.center.y) + c.radius
    if (r > extent) extent = r
  }
  return extent
}

/** 节点拖拽偏移的限幅：偏移定义在投影平面系（viewBox 像素，z 恒 0），
 *  拖太远会把原子甩进相邻分子 —— 收到 limit 以内并保持方向。返回新对象。 */
export function clampNudge(offset: Vec3, limit: number): Vec3 {
  const len = Math.hypot(offset.x, offset.y)
  if (!(len > limit) || len <= 0) return { x: offset.x, y: offset.y, z: 0 }
  const k = limit / len
  return { x: offset.x * k, y: offset.y * k, z: 0 }
}

/** 绕 Y 轴（yaw，自转）再绕 X 轴（pitch，俯仰）旋转；返回新点不改入参。
 *  yaw=90° 时 (1,0,0) → (0,0,−1)（转到正对相机），test 按此钉死。 */
export function rotatePoint(p: Vec3, yaw: number, pitch: number): Vec3 {
  const cy = Math.cos(yaw)
  const sy = Math.sin(yaw)
  const x = p.x * cy + p.z * sy
  const z1 = -p.x * sy + p.z * cy
  const cp = Math.cos(pitch)
  const sp = Math.sin(pitch)
  return { x, y: p.y * cp - z1 * sp, z: p.y * sp + z1 * cp }
}

/** 透视投影：世界坐标点（像素量纲，场景中心在原点）映到 SVG 世界坐标。
 *  depth 钳在 ≥1px（正常域内恒正：gap·R + z），保证极端 z 也不出负 scale；
 *  scale 随 z 单调递增（z 小 = 近 = 大）。 */
export function projectWorld(p: Vec3, worldRadius: number): ProjectedPoint {
  const focal = worldRadius * SPHERE_FOCAL_RATIO
  const depth = Math.max(worldRadius * SPHERE_CAM_GAP_RATIO + p.z, 1)
  const scale = focal / (focal + depth)
  return { x: p.x * scale, y: -p.y * scale, scale, depth, z: p.z }
}

/** 深度系数 0..1（0 = 最远，1 = 最近）：节点大小 / 前后景衰减都吃它。
 *  scale 落在理论区间外（浮点误差）时钳回区间；非有限值按最远档处理，不给 NaN。 */
export function depthFactor(scale: number): number {
  if (!Number.isFinite(scale)) return 0
  const t = (scale - SCALE_FAR) / (SCALE_NEAR - SCALE_FAR)
  return Math.min(1, Math.max(0, t))
}

/** 权重 → 节点半径（px）：log2 缓增、钳到 [6, 22]，再乘显示设置的尺寸系数。
 *  与 KnowledgeGraphView 的 radiusOf 同公式 —— 那边被形状守卫钉死，收敛时要连守卫一起改。 */
export function starNodeRadius(weight: number, sizeFactor = 1): number {
  const w = Number.isFinite(weight) && weight > 0 ? weight : 1
  return Math.min(22, Math.max(6, 6 + Math.log2(1 + Math.max(1, w)) * 2.4)) * sizeFactor
}

/** 权重 → 边宽（px）：与 KnowledgeGraphView 的 strokeOf 同公式 */
export function starEdgeWidth(weight: number, widthFactor = 1): number {
  const w = Number.isFinite(weight) ? weight : 0
  return Math.min(2, Math.max(0.6, 0.6 + w * 0.8)) * widthFactor
}

/**
 * 标签宽度估算（与 fontUnits 同单位）：中日韩与全角字符按 1em、其余按 0.6em 累加。
 * 用途只有画胶囊底 —— 免 DOM 测量、免布局抖动，代价是估算值。取 0.6 而非实测的
 * 0.55 是刻意放宽：胶囊宽一点看不出毛病，窄一点文字就顶出去了。
 */
export function labelWidthUnits(label: string, fontUnits: number): number {
  const unit = Number.isFinite(fontUnits) && fontUnits > 0 ? fontUnits : 0
  let em = 0
  for (const ch of label) {
    const cp = ch.codePointAt(0) ?? 0
    em += cp >= 0x2e80 ? 1 : 0.6
  }
  return em * unit
}
