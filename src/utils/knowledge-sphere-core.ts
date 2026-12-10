/**
 * 知识图谱 3D 球面视图的纯几何核心 —— 零依赖叶子模块（不 import store / composable）。
 *
 * 为什么手写三维投影而不用 three.js / 3d-force-graph：主进程无条件禁用 GPU
 * （electron/main.ts 追加 --disable-gpu / --disable-gpu-compositing /
 * --disable-software-rasterizer，回归守卫 electron/main-gpu-switches.test.ts），
 * WebGL 上下文不可用；Canvas 2D 走 CPU 光栅，是这个约束下唯一可行的「3D」路径。
 * 与 shared/knowledge-graph-layout.ts 同一分工：算在这里、画在组件里、单测钉在这里。
 *
 * 坐标系约定：球心在原点，y 轴向上，z 轴指向相机（z 越小离相机越近）。
 * 投影后 canvas 的 y 轴向下，故 projectPoint 输出时翻转 y。
 */

export interface Vec3 {
  x: number
  y: number
  z: number
}

export interface ProjectedPoint {
  /** 画布内的屏幕坐标（未乘 DPR 的 CSS 像素） */
  sx: number
  sy: number
  /** 透视缩放：近大远小，理论区间 [SCALE_FAR, SCALE_NEAR] */
  scale: number
  /** 深度：小 = 离相机近。画家算法按 depth 降序绘制（远先近后） */
  depth: number
}

/** 焦点距离 / 相机离球面最近点的间距，按球半径取比例：最近点 scale≈0.94、最远≈0.58，
 *  透视感明显但不畸变。调参只改这两个常量，语义由 test 钉住。 */
export const SPHERE_FOCAL_RATIO = 3
export const SPHERE_CAM_GAP_RATIO = 1.2

/** 最近 / 最远点的 scale 理论值：深度系数归一化用（z=∓radius 代入投影式） */
export const SCALE_NEAR =
  SPHERE_FOCAL_RATIO / (SPHERE_FOCAL_RATIO + SPHERE_CAM_GAP_RATIO - 1)
export const SCALE_FAR =
  SPHERE_FOCAL_RATIO / (SPHERE_FOCAL_RATIO + SPHERE_CAM_GAP_RATIO + 1)

const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5))

/**
 * Fibonacci 球面均匀采样（黄金比例螺旋）：N 个点均匀散布在球面上。
 * 确定性是硬要求：不用 Math.random()，同一份输入永远产出同一组坐标。
 * count <= 0 或 radius <= 0 / 非有限时返回空数组，不让脏入参把渲染层带崩。
 */
export function fibonacciSphere(count: number, radius: number): Vec3[] {
  if (!Number.isFinite(count) || count <= 0) return []
  if (!Number.isFinite(radius) || radius <= 0) return []
  const out: Vec3[] = []
  const denom = Math.max(1, count - 1)
  for (let i = 0; i < count; i++) {
    const y = 1 - (i / denom) * 2
    const ring = Math.sqrt(Math.max(0, 1 - y * y))
    const theta = GOLDEN_ANGLE * i
    out.push({
      x: Math.cos(theta) * ring * radius,
      y: y * radius,
      z: Math.sin(theta) * ring * radius,
    })
  }
  return out
}

/** 绕 Y 轴（yaw，自转）再绕 X 轴（pitch，俯仰）旋转；返回新点不改入参。
 *  yaw=90° 时 (1,0,0) → (0,0,-1)，与右手系一致，test 按此钉死。 */
export function rotatePoint(p: Vec3, yaw: number, pitch: number): Vec3 {
  const cy = Math.cos(yaw)
  const sy = Math.sin(yaw)
  const x = p.x * cy + p.z * sy
  const z1 = -p.x * sy + p.z * cy
  const cp = Math.cos(pitch)
  const sp = Math.sin(pitch)
  return { x, y: p.y * cp - z1 * sp, z: p.y * sp + z1 * cp }
}

/** 透视投影：把球坐标映到以 (cx, cy) 为中心的画布。
 *  depth 恒正（gap > radius），scale 随深度单调递减（近大远小）。 */
export function projectPoint(p: Vec3, radius: number, cx: number, cy: number): ProjectedPoint {
  const gap = radius * SPHERE_CAM_GAP_RATIO
  const focal = radius * SPHERE_FOCAL_RATIO
  const depth = gap + p.z
  const scale = focal / (focal + depth)
  return { sx: cx + p.x * scale, sy: cy - p.y * scale, scale, depth }
}

/** 深度系数 0..1（0 = 最远，1 = 最近）：节点大小 / 透明度 / 边色的衰减都吃它。
 *  scale 落在理论区间外（viewScale 缩放不会改 scale，但浮点误差会）时钳回区间。 */
export function depthFactor(scale: number): number {
  const t = (scale - SCALE_FAR) / (SCALE_NEAR - SCALE_FAR)
  return Math.min(1, Math.max(0, t))
}

/** 权重 → 节点半径（px）：log2 缓增、钳到 [6, 22]，再乘显示设置的尺寸系数。
 *  与 KnowledgeGraphView 的 radiusOf 同公式；那边收敛时请改用本函数。 */
export function sphereNodeRadius(weight: number, sizeFactor = 1): number {
  const w = Number.isFinite(weight) && weight > 0 ? weight : 1
  return Math.min(22, Math.max(6, 6 + Math.log2(1 + Math.max(1, w)) * 2.4)) * sizeFactor
}

/** 权重 → 边宽（px）：与 KnowledgeGraphView 的 strokeOf 同公式，收敛时同样并过来 */
export function sphereEdgeWidth(weight: number, widthFactor = 1): number {
  const w = Number.isFinite(weight) ? weight : 0
  return Math.min(2, Math.max(0.6, 0.6 + w * 0.8)) * widthFactor
}

/** 把 #rrggbb / rgb(r,g,b) / rgba(...) 解析成 [r,g,b]；无法解析返回 null。
 *  :root 令牌在不同主题下可能是 hex 也可能是 rgb()，两种都要吃。 */
export function parseColor(color: string): [number, number, number] | null {
  const hex = /^#([0-9a-fA-F]{6})$/.exec(color.trim())
  if (hex) {
    const int = parseInt(hex[1], 16)
    return [(int >> 16) & 255, (int >> 8) & 255, int & 255]
  }
  const fn = /^rgba?\(\s*(\d{1,3})\s*[, ]\s*(\d{1,3})\s*[, ]\s*(\d{1,3})/.exec(color.trim())
  if (!fn) return null
  const r = Number(fn[1])
  const g = Number(fn[2])
  const b = Number(fn[3])
  if (r > 255 || g > 255 || b > 255) return null
  return [r, g, b]
}
