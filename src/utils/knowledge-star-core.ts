/**
 * 知识图谱星图（旋转球面）视图的纯几何核心 —— 零依赖叶子模块（不 import store / composable）。
 *
 * 与 knowledge-radial-core.ts 同一分工：算在这里、画在组件里、单测钉在这里。
 * 星图的语义：每个文件夹在球面上占一块「大陆」（簇），簇心是簇里最重的节点
 * （文件夹节点优先），成员以向日葵螺旋铺满簇的球冠；视图层每帧绕 Y/X 轴旋转后
 * 透视投影到手写 SVG 上（GPU 全禁，canvas 已随旧球面档退役，SVG 是守卫钉死的
 * 唯一渲染面）。
 *
 * 坐标系：球心在原点、y 向上、z 轴朝向相机（z 越小离相机越近，正面半球 z ≤ 0）；
 * projectPoint 输出已是 SVG 世界坐标（y 翻转向下）。
 *
 * 确定性是硬要求：不用 Math.random()，同一份输入永远产出同一组坐标。
 */
import { fnv1a } from '../../shared/knowledge-graph-layout'

export interface StarNodeInput {
  id: string
  weight: number
  /** 簇心候选（文件夹节点）：排序时优先，落在簇心 */
  hub?: boolean
}

export interface Vec3 {
  x: number
  y: number
  z: number
}

export interface StarCluster {
  key: string
  /** 簇心方向（单位向量） */
  center: Vec3
  /** 簇冠角半径（rad）：成员落点与簇心的球面角距全在此圆内 */
  radius: number
  size: number
}

export interface StarGlobe {
  /** 节点 id → 单位球面坐标 */
  points: Map<string, Vec3>
  clusters: StarCluster[]
}

export interface StarGlobeOptions {
  /** 簇冠总面积占全球面积的比例（0.2–1）：小于 1 给簇间留出「海洋」空隙 */
  fill?: number
  /** 簇心松弛步数（固定值，不随机） */
  iterations?: number
}

export interface ProjectedPoint {
  /** SVG 世界坐标（球心在原点，y 已翻转向下） */
  x: number
  y: number
  /** 透视缩放：近大远小，理论区间 [SCALE_FAR, SCALE_NEAR] */
  scale: number
  /** 深度：大 = 离相机远。画家算法按 depth 降序绘制（远先近后） */
  depth: number
  /** 旋转后的 z（单位球）：z ≤ 0 为正面半球 */
  z: number
}

/** 焦点距离 / 相机离球面最近点的间距，按球半径取比例：最近点 scale≈0.94、最远≈0.58，
 *  透视感明显但不畸变。调参只改这两个常量，语义由 test 钉住。 */
export const SPHERE_FOCAL_RATIO = 3
export const SPHERE_CAM_GAP_RATIO = 1.2

/** 最近 / 最远点的 scale 理论值（z = ∓1 代入投影式） */
export const SCALE_NEAR =
  SPHERE_FOCAL_RATIO / (SPHERE_FOCAL_RATIO + SPHERE_CAM_GAP_RATIO - 1)
export const SCALE_FAR =
  SPHERE_FOCAL_RATIO / (SPHERE_FOCAL_RATIO + SPHERE_CAM_GAP_RATIO + 1)

/** 簇冠总面积占全球面积的比例：剩下近四成留给簇间「海洋」（连线与标签穿行）。
 *  上限是数学约束 —— 簇心间距要求是「角半径和 + 空隙」，折算成等圆堆积占比约
 *  fill×1.2，超过球面等圆堆积极限（≈0.91）时松弛无解，簇永远分不开。 */
export const STAR_GLOBE_FILL = 0.62
/** 簇心松弛步数（固定值，无随机，同一份输入的收敛轨迹逐位可复现） */
export const STAR_ITERATIONS = 200
/** 俯仰限位（rad）：转到 ±83° 为止，极区节点停在近前偏上/偏下，仍可见 */
export const PITCH_LIMIT = 1.45
const STAR_CLUSTER_GAP_ANGLE = 0.04
const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5))

interface StarDraft {
  key: string
  size: number
  radius: number
  members: StarNodeInput[]
  center: Vec3
}

function clampNum(v: number | undefined, fallback: number, min: number, max: number): number {
  if (v === undefined || !Number.isFinite(v)) return fallback
  return Math.min(Math.max(v, min), max)
}

/** 球面上 c 处指向 q 的单位切向（把 q 投到 c 的切平面再归一）；away = 反向（离开 q） */
function tangentTo(c: Vec3, q: Vec3, away: boolean): Vec3 {
  const dot = c.x * q.x + c.y * q.y + c.z * q.z
  let x = q.x - dot * c.x
  let y = q.y - dot * c.y
  let z = q.z - dot * c.z
  let len = Math.sqrt(x * x + y * y + z * z)
  if (len < 1e-9) {
    // q 与 c 共线（重合或对跖）：取一个与 c 垂直的固定方向，仍然是确定性的
    x = -c.y
    y = c.x
    z = 0
    len = Math.sqrt(x * x + y * y)
    if (len < 1e-9) {
      x = 1
      y = 0
      z = 0
      len = 1
    }
  }
  const s = (away ? -1 : 1) / len
  return { x: x * s, y: y * s, z: z * s }
}

/** 把 c 沿切向 dir（单位向量、⊥c）旋转 delta 弧度 */
function slideOnSphere(c: Vec3, dir: Vec3, delta: number): void {
  const cos = Math.cos(delta)
  const sin = Math.sin(delta)
  c.x = c.x * cos + dir.x * sin
  c.y = c.y * cos + dir.y * sin
  c.z = c.z * cos + dir.z * sin
}

function normalizeInPlace(c: Vec3): void {
  const len = Math.sqrt(c.x * c.x + c.y * c.y + c.z * c.z)
  if (len < 1e-9) return
  c.x /= len
  c.y /= len
  c.z /= len
}

/** 簇心的局部切平面基底（u、v 与 c 构成正交右手系）：成员螺旋在这张切面上展开 */
function tangentBasis(c: Vec3): { u: Vec3; v: Vec3 } {
  const ref = Math.abs(c.y) < 0.9 ? { x: 0, y: 1, z: 0 } : { x: 1, y: 0, z: 0 }
  // u = ref × c 归一（天然 ⊥ c）；v = c × u 补全正交系
  const cx = ref.y * c.z - ref.z * c.y
  const cy = ref.z * c.x - ref.x * c.z
  const cz = ref.x * c.y - ref.y * c.x
  const ul = Math.sqrt(cx * cx + cy * cy + cz * cz) || 1
  const u = { x: cx / ul, y: cy / ul, z: cz / ul }
  const v = {
    x: c.y * u.z - c.z * u.y,
    y: c.z * u.x - c.x * u.z,
    z: c.x * u.y - c.y * u.x,
  }
  return { u, v }
}

/**
 * 布星球：nodes 由组件从 composable 的节点表展平而来（保持本模块零依赖），
 * clusterKeyOf 给出「节点 → 簇键」的映射（组件按文件夹推导，未归档与游离节点给空串）。
 * 簇键缺失的节点一律进空串簇，不猜它该属于谁。
 *
 * 步骤：① 分簇 → ② 按成员数分球面面积得簇冠角半径 → ③ 簇心 Fibonacci 初始落位 →
 * ④ 簇心沿球面松弛互斥（只排斥、无吸引，末态不重叠）→ ⑤ 成员以向日葵螺旋铺进簇冠。
 */
export function layoutStarGlobe(
  nodes: readonly StarNodeInput[],
  clusterKeyOf: ReadonlyMap<string, string>,
  opts?: StarGlobeOptions,
): StarGlobe {
  const fill = clampNum(opts?.fill, STAR_GLOBE_FILL, 0.2, 1)
  const iterations = Math.round(clampNum(opts?.iterations, STAR_ITERATIONS, 1, 2000))
  if (!nodes.length) return { points: new Map(), clusters: [] }

  // ① 分簇
  const groups = new Map<string, StarNodeInput[]>()
  for (const n of nodes) {
    const key = clusterKeyOf.get(n.id) ?? ''
    const list = groups.get(key)
    if (list) list.push(n)
    else groups.set(key, [n])
  }

  // ② 簇冠角半径：cap 面积 2π(1−cosφ) = 成员数 × 人均面积（人均 = 4π·fill/总数）
  const total = nodes.length
  const drafts: StarDraft[] = []
  for (const [key, list] of groups) {
    const sorted = [...list].sort((a, b) => {
      const ha = a.hub ? 1 : 0
      const hb = b.hub ? 1 : 0
      if (ha !== hb) return hb - ha
      const wa = Number.isFinite(a.weight) ? a.weight : 0
      const wb = Number.isFinite(b.weight) ? b.weight : 0
      if (wa !== wb) return wb - wa
      return a.id < b.id ? -1 : a.id > b.id ? 1 : 0
    })
    const cosPhi = Math.min(1, Math.max(-1, 1 - (2 * fill * sorted.length) / total))
    drafts.push({
      key,
      size: sorted.length,
      radius: Math.acos(cosPhi),
      members: sorted,
      center: { x: 0, y: 1, z: 0 },
    })
  }

  // ③ 簇心初始落位：Fibonacci 球面均匀采样，大的簇排在螺旋前段（先占好位置）
  const ordered = [...drafts].sort((a, b) => (
    (b.size - a.size) || (a.key < b.key ? -1 : a.key > b.key ? 1 : 0)
  ))
  const clusterCount = ordered.length
  ordered.forEach((d, i) => {
    const y = 1 - ((i + 0.5) / clusterCount) * 2
    const ring = Math.sqrt(Math.max(0, 1 - y * y))
    const a = i * GOLDEN_ANGLE
    d.center = { x: Math.cos(a) * ring, y, z: Math.sin(a) * ring }
  })

  // ④ 簇心松弛：球冠角距不足（radius_a + radius_b + 空隙）就把两个簇心沿球面
  //    各推开一半缺口。只排斥不吸引，步数固定，收尾状态不重叠。
  for (let it = 0; it < iterations; it++) {
    for (let i = 0; i < ordered.length; i++) {
      for (let j = i + 1; j < ordered.length; j++) {
        const A = ordered[i]
        const B = ordered[j]
        const a = A.center
        const b = B.center
        let dx = b.x - a.x
        let dy = b.y - a.y
        let dz = b.z - a.z
        let d = Math.sqrt(dx * dx + dy * dy + dz * dz)
        if (d < 1e-9) {
          dx = 1
          dy = 0
          dz = 0
          d = 1
        }
        const ang = 2 * Math.asin(Math.min(1, d / 2))
        const min = A.radius + B.radius + STAR_CLUSTER_GAP_ANGLE
        if (ang >= min) continue
        const push = (min - ang) / 2
        slideOnSphere(a, tangentTo(a, b, true), push)
        slideOnSphere(b, tangentTo(b, a, true), push)
      }
    }
    for (const d of ordered) normalizeInPlace(d.center)
  }

  // ⑤ 成员落位：向日葵螺旋铺满簇冠（r ∝ √k），叠一层由 id 哈希决定的抖动
  //    （半径 ±10%、角度 ±0.2rad）去掉机械感。第 0 位（簇心）不动。
  const points = new Map<string, Vec3>()
  for (const d of ordered) {
    const m = d.members.length
    const { u, v } = tangentBasis(d.center)
    d.members.forEach((n, k) => {
      if (k === 0) {
        points.set(n.id, { ...d.center })
        return
      }
      const h = fnv1a(n.id)
      const jr = ((h & 0xff) / 255 - 0.5) * 0.2
      const ja = (((h >>> 8) & 0xff) / 255 - 0.5) * 0.4
      const phi = Math.min(d.radius, d.radius * Math.sqrt(k / m) * (1 + jr))
      const theta = k * GOLDEN_ANGLE + ja
      const wu = Math.cos(theta) * u.x + Math.sin(theta) * v.x
      const wv = Math.cos(theta) * u.y + Math.sin(theta) * v.y
      const ww = Math.cos(theta) * u.z + Math.sin(theta) * v.z
      const cp = Math.cos(phi)
      const sp = Math.sin(phi)
      points.set(n.id, {
        x: d.center.x * cp + wu * sp,
        y: d.center.y * cp + wv * sp,
        z: d.center.z * cp + ww * sp,
      })
    })
  }
  return {
    points,
    clusters: ordered.map(d => ({
      key: d.key,
      center: { ...d.center },
      radius: d.radius,
      size: d.size,
    })),
  }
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

/** 透视投影：单位球面上的点（已旋转）映到以球心为原点的 SVG 世界坐标。
 *  depth 恒正（gap > radius），scale 随 z 单调递增（z 小 = 近 = 大）。 */
export function projectPoint(p: Vec3, radius: number): ProjectedPoint {
  const focal = radius * SPHERE_FOCAL_RATIO
  const depth = radius * SPHERE_CAM_GAP_RATIO + p.z * radius
  const scale = focal / (focal + depth)
  return { x: p.x * radius * scale, y: -p.y * radius * scale, scale, depth, z: p.z }
}

/** 深度系数 0..1（0 = 最远，1 = 最近）：节点大小 / 前后景衰减都吃它。
 *  scale 落在理论区间外（浮点误差）时钳回区间；非有限值按最远档处理，不给 NaN。 */
export function depthFactor(scale: number): number {
  if (!Number.isFinite(scale)) return 0
  const t = (scale - SCALE_FAR) / (SCALE_NEAR - SCALE_FAR)
  return Math.min(1, Math.max(0, t))
}

/** 球体在投影面上的轮廓半径：透视下比赤道投影略大，画「星球」外圈用 */
export function globeSilhouetteRadius(radius: number): number {
  const focal = radius * SPHERE_FOCAL_RATIO
  const cam = focal + radius * SPHERE_CAM_GAP_RATIO
  return (focal * radius) / Math.sqrt(cam * cam - radius * radius)
}

/** 反解旋转：把单位球面上的点 u 转到正对相机（rotatePoint(u, yaw, pitch) ≈ (0,0,−1)）。
 *  俯仰钳到 PITCH_LIMIT：极区节点停在近前偏上/偏下，仍可见。 */
export function yawPitchToFace(u: Vec3): { yaw: number; pitch: number } {
  const h = Math.hypot(u.x, u.z)
  return {
    yaw: Math.atan2(u.x, -u.z),
    pitch: clampNum(Math.atan2(-u.y, h), 0, -PITCH_LIMIT, PITCH_LIMIT),
  }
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
