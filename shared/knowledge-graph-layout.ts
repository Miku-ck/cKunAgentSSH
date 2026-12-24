/**
 * 知识图谱的纯布局逻辑 —— 确定性落位、力导向单步迭代、邻居展开、视口裁剪、
 * 角色分层、拖拽钉点。
 *
 * 为什么独立成 shared/ 的零依赖纯模块：本项目没有任何图可视化依赖（d3 / cytoscape /
 * react-flow 都没有）；GPU 已于 2026-12-16 解禁，四档既有视图（平面/星图/径向树/同心圆）
 * 仍渲染手写 SVG —— 与 git-graph-core.ts → GitLaneGraph.vue 同一条路，WebGL 仅限星河档
 * （utils/knowledge-galaxy/knowledge-galaxy-renderer.ts）。SVG 节点一多就掉帧，所以「算」
 * 必须留在渲染层之外、能被单测钉死的地方；这里零 IO、零可变中间态，渲染层只把结果
 * 映射成 <circle>/<line>，不做任何几何决策。
 *
 * 确定性是硬要求而非偏好：initLayout 不用 Math.random()，同一份输入必须产出完全
 * 相同的坐标 —— 否则布局测试无从断言，用户每开一次面板节点都在跳。
 */

export interface KgNode {
  id: string
  label: string
  /** 权重（度数/重要度）：参与斥力放大，渲染层据此定半径 */
  weight: number
  /** 分组 id（实体类型）：colorIndexByGroup 按它取着色档位 */
  group: string
}

export interface KgEdge {
  id: string
  source: string
  target: string
  weight: number
}

/** 布局中的节点 = 业务字段 + 坐标 + 速度 + 钉住标记。vx/vy 存的是「本步实际位移」 */
export interface KgNodePos extends KgNode {
  x: number
  y: number
  vx: number
  vy: number
  /** 拖拽钉住的节点：后续迭代不再被力移动（但它对别人的力照常生效） */
  pinned: boolean
}

export interface KgLayout {
  nodes: KgNodePos[]
  edges: KgEdge[]
  /** 世界坐标系的宽高：力导向的中心引力指向 (width/2, height/2) */
  width: number
  height: number
}

export interface Rect {
  x: number
  y: number
  width: number
  height: number
}

export interface LayoutOptions {
  /** 斥力系数 */
  repulsion?: number
  /** 弹簧自然长度（像素） */
  springLength?: number
  /** 弹簧刚度 */
  springK?: number
  /** 中心引力（把图拉回画布中心的弹簧系数） */
  centerPull?: number
  /** 速度阻尼 */
  damping?: number
  /** 单步最大位移（防炸开） */
  maxStep?: number
}

/**
 * 默认参数：阻尼 0.6 是收敛的关键 —— 速度按 (v + F)·damping 更新时，单自由度的
 * 状态转移行列式恰为 damping，|damping| < 1 才保证谱半径 < 1（不发散）。
 *
 * 调参的坑记在这里：中心引力调大看着「更紧凑」，但压到节点间距小于弹簧自然长度后，
 * 斥力与中心引力会互相顶着形成极限环 —— 实测 centerPull=0.1 在 600 节点下跑 6000 步
 * 仍不收敛（默认 0.02 约 3000 步收敛）。要更紧凑请同时调小 repulsion / 调大 springLength，
 * 别只动 centerPull。
 */
export const KG_LAYOUT_DEFAULTS: Required<LayoutOptions> = {
  repulsion: 2400,
  springLength: 120,
  springK: 0.03,
  centerPull: 0.02,
  damping: 0.6,
  maxStep: 30,
}

/** 两点距离小于它时方向无定义（1/d² 会炸成 Infinity），统一按这个距离处理 */
const COINCIDENT_EPS = 1
const DEG = Math.PI / 180

function clampNum(v: number | undefined, fallback: number, min: number, max: number): number {
  if (v === undefined || !Number.isFinite(v)) return fallback
  return Math.min(Math.max(v, min), max)
}

/** 脏入参（undefined / NaN / 越界）一律回落到默认值，不让它把整张图推飞 */
function resolveOptions(opts: LayoutOptions | undefined): Required<LayoutOptions> {
  const o = opts ?? {}
  const d = KG_LAYOUT_DEFAULTS
  return {
    repulsion: clampNum(o.repulsion, d.repulsion, 0, 1e6),
    springLength: clampNum(o.springLength, d.springLength, 1, 1e4),
    springK: clampNum(o.springK, d.springK, 0, 1),
    centerPull: clampNum(o.centerPull, d.centerPull, 0, 1),
    damping: clampNum(o.damping, d.damping, 0, 1),
    maxStep: clampNum(o.maxStep, d.maxStep, 0.001, 1e4),
  }
}

/** 权重非有限或非正时按 1 算，并封顶 10 —— 单个脏权重不该把半个画布轰出视野 */
function nodeWeight(w: number): number {
  return Number.isFinite(w) && w > 0 ? Math.min(w, 10) : 1
}

function finitePos(n: KgNodePos): boolean {
  return Number.isFinite(n.x) && Number.isFinite(n.y)
}

/** FNV-1a 32 位：短字符串分布够散、实现两行、跨平台逐位稳定（不用 Math.random 的替代品）。
 *  导出供星图核心（utils/knowledge-star-core.ts）复用 —— 同一个哈希只有一份实现。 */
export function fnv1a(s: string): number {
  let h = 0x811c9dc5
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i)
    h = Math.imul(h, 0x01000193)
  }
  return h >>> 0
}

function copyEdges(edges: readonly KgEdge[]): KgEdge[] {
  return edges.map(e => ({ ...e }))
}

/**
 * 确定性初始布局：按 id 的稳定哈希落进网格槽位，槽位冲突时线性探测取下一个空格。
 *
 * 用网格而不是圆周/随机：槽位互斥 + 抖动幅度小于半个格距 ⇒ 任意两个节点坐标必然
 * 不同（哪怕两个 id 哈希撞了），初始重合是力导向最容易炸成 Infinity 的输入。
 * 探测顺序依赖入参数组顺序，但同一份输入顺序固定，所以输出仍然逐位可复现。
 */
export function initLayout(
  nodes: readonly KgNode[],
  edges: readonly KgEdge[],
  opts?: LayoutOptions,
): KgLayout {
  const o = resolveOptions(opts)
  if (nodes.length === 0) return { nodes: [], edges: copyEdges(edges), width: 0, height: 0 }

  const cols = Math.max(1, Math.ceil(Math.sqrt(nodes.length)))
  const rows = Math.ceil(nodes.length / cols)
  // 初始间距取弹簧自然长度的 1.2 倍：第一帧的弹簧合力接近 0，只剩斥力把图撑开
  const cell = o.springLength * 1.2
  const total = cols * rows
  const taken = new Set<number>()
  const out: KgNodePos[] = []

  for (const node of nodes) {
    const h = fnv1a(node.id)
    let slot = h % total
    while (taken.has(slot)) slot = (slot + 1) % total
    taken.add(slot)
    const col = slot % cols
    const row = Math.floor(slot / cols)
    const jx = (((h >>> 8) & 0xff) / 255 - 0.5) * cell * 0.5
    const jy = (((h >>> 16) & 0xff) / 255 - 0.5) * cell * 0.5
    // 初速度非 0 是刻意的：`while (!isSettled(l)) l = stepLayout(l)` 若在第一步之前
    // 就判定收敛，用户看到的就是一张网格。给一个哈希决定的小初速，保证首帧必然在动。
    const kick = (((h >>> 24) & 0xff) / 255) * Math.PI * 2
    out.push({
      ...node,
      x: (col + 0.5) * cell + jx,
      y: (row + 0.5) * cell + jy,
      vx: Math.cos(kick) * o.maxStep * 0.2,
      vy: Math.sin(kick) * o.maxStep * 0.2,
      pinned: false,
    })
  }

  return { nodes: out, edges: copyEdges(edges), width: cols * cell, height: rows * cell }
}

/**
 * 力导向单步迭代：斥力 + 弹簧 + 中心引力 + 速度阻尼。纯函数，返回新布局。
 * vx/vy 写入的是本步**实际**位移（被 maxStep 截断后的），isSettled 据此判收敛。
 *
 * 边数组**原样透传**（不深拷贝）：迭代只改节点坐标，边集在这一轮里不变，而调用方
 * 每次都是整条换新数组、从不原地改边。深拷贝的话 1200 条边每帧要新分配 1200 个对象，
 * 还会让「边集没变」这个事实被下游 computed 当成变化重算（见 useKnowledgeGraph 的
 * connectedIds）。initLayout / cullToViewport 仍然拷贝 —— 它们拿到的是调用方刚建的数组。
 */
export function stepLayout(layout: KgLayout, opts?: LayoutOptions): KgLayout {
  const o = resolveOptions(opts)
  const src = layout.nodes
  const n = src.length
  const edges = layout.edges
  if (n === 0) return { nodes: [], edges, width: layout.width, height: layout.height }

  const fx = new Float64Array(n)
  const fy = new Float64Array(n)

  // 斥力：O(n²) 两两算。取舍写在这里 —— 目标规模 ≤600 节点即 ≤18 万次乘加，单帧
  // 毫秒级；换 Barnes-Hut 四叉树（O(n log n)）要先维护一棵可变树，而手写 SVG 的
  // 渲染开销本来就比这个循环贵一个量级，瓶颈不在这里。引入树只会给纯函数塞进可变
  // 中间态、破坏「同输入同输出」的可测性。真到万级节点再换，届时只改这一处。
  for (let i = 0; i < n; i++) {
    const a = src[i]
    if (!finitePos(a)) continue // 脏坐标不参与受力，避免 NaN 沿边扩散到整张图
    const wa = nodeWeight(a.weight)
    for (let j = i + 1; j < n; j++) {
      const b = src[j]
      if (!finitePos(b)) continue
      let dx = a.x - b.x
      let dy = a.y - b.y
      let d2 = dx * dx + dy * dy
      if (d2 < COINCIDENT_EPS * COINCIDENT_EPS) {
        // 重合：方向无定义，按下标取一个固定方向推开，绝不落到 1/0
        const ang = ((i * 31 + j * 17) % 360) * DEG
        dx = Math.cos(ang) * COINCIDENT_EPS
        dy = Math.sin(ang) * COINCIDENT_EPS
        d2 = COINCIDENT_EPS * COINCIDENT_EPS
      }
      const mag = (o.repulsion * wa * nodeWeight(b.weight)) / d2
      const inv = 1 / Math.sqrt(d2)
      const ux = dx * inv
      const uy = dy * inv
      fx[i] += ux * mag
      fy[i] += uy * mag
      fx[j] -= ux * mag
      fy[j] -= uy * mag
    }
  }

  // 弹簧：端点缺失（边指向被裁掉的节点）或自环直接跳过 —— 布局是自洽的子图，不该崩
  const index = new Map<string, number>()
  for (let i = 0; i < n; i++) index.set(src[i].id, i)
  for (const e of layout.edges) {
    const ai = index.get(e.source)
    const bi = index.get(e.target)
    if (ai === undefined || bi === undefined || ai === bi) continue
    const a = src[ai]
    const b = src[bi]
    if (!finitePos(a) || !finitePos(b)) continue
    const dx = b.x - a.x
    const dy = b.y - a.y
    const d = Math.hypot(dx, dy)
    if (d < COINCIDENT_EPS) continue // 两端重合：方向无定义，交给斥力下一帧把它们推开
    const mag = o.springK * nodeWeight(e.weight) * (d - o.springLength)
    const ux = dx / d
    const uy = dy / d
    fx[ai] += ux * mag
    fy[ai] += uy * mag
    fx[bi] -= ux * mag
    fy[bi] -= uy * mag
  }

  // 中心引力：没有它，斥力会把图一路推到无穷远，永远不收敛
  const cx = layout.width / 2
  const cy = layout.height / 2
  for (let i = 0; i < n; i++) {
    if (!finitePos(src[i])) continue
    fx[i] += (cx - src[i].x) * o.centerPull
    fy[i] += (cy - src[i].y) * o.centerPull
  }

  const nodes: KgNodePos[] = new Array(n)
  for (let i = 0; i < n; i++) {
    const s = src[i]
    if (s.pinned) {
      nodes[i] = { ...s, vx: 0, vy: 0 } // 位置由拖拽决定；它对别人的力上面已经算过了
      continue
    }
    let vx = (s.vx + fx[i]) * o.damping
    let vy = (s.vy + fy[i]) * o.damping
    if (!Number.isFinite(vx) || !Number.isFinite(vy)) {
      // 力被脏数据污染：这一步原地不动（且清零速度），不让 NaN 写进坐标
      nodes[i] = { ...s, vx: 0, vy: 0 }
      continue
    }
    const sp = Math.hypot(vx, vy)
    if (sp > o.maxStep) {
      const k = o.maxStep / sp
      vx *= k
      vy *= k
    }
    nodes[i] = { ...s, x: s.x + vx, y: s.y + vy, vx, vy }
  }

  return { nodes, edges, width: layout.width, height: layout.height }
}

/**
 * 收敛判据：本步最大位移 < epsilon（vx/vy 即本步实际位移）。
 * 非有限位移按「未收敛」处理 —— 脏布局再迭代一步会被 stepLayout 清零自愈。
 */
export function isSettled(layout: KgLayout, epsilon = 0.5): boolean {
  const eps = Number.isFinite(epsilon) && epsilon > 0 ? epsilon : 0.5
  for (const n of layout.nodes) {
    if (!(Math.hypot(n.vx, n.vy) < eps)) return false
  }
  return true
}

/**
 * 邻居展开（点击节点）：返回 1 跳邻居与关联边，hops 记跳数（直接邻居 = 1）。
 *
 * 自身不在 nodes 里：调用方渲染时保留原节点，只按返回集增量高亮/补边。
 * maxNeighbors 用于给超级节点（hub）封顶 —— 一次点击展开几百个邻居既看不清也拖慢 SVG，
 * 排序按权重降序 + id 升序，截断结果因此稳定可复现。
 */
export function expandNeighbors(
  layout: KgLayout,
  nodeId: string,
  maxNeighbors?: number,
): { nodes: string[]; edges: string[]; hops: Record<string, number> } {
  const empty = { nodes: [] as string[], edges: [] as string[], hops: {} as Record<string, number> }
  const present = new Map<string, number>()
  for (const n of layout.nodes) present.set(n.id, n.weight)
  if (!present.has(nodeId)) return empty // 节点不存在（含已被裁剪掉）：空结果，不抛

  const hits: Array<{ id: string; edgeId: string; weight: number }> = []
  for (const e of layout.edges) {
    const other = e.source === nodeId ? e.target : e.target === nodeId ? e.source : null
    if (other === null || other === nodeId) continue // 自环不产生邻居
    const weight = present.get(other)
    if (weight === undefined) continue // 边指向不在布局里的节点（裁剪后的悬空边）
    hits.push({ id: other, edgeId: e.id, weight })
  }
  hits.sort((a, b) => (b.weight - a.weight) || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))

  const cap = maxNeighbors === undefined || !Number.isFinite(maxNeighbors)
    ? hits.length
    : Math.max(0, Math.floor(maxNeighbors))
  const nodes: string[] = []
  const edges: string[] = []
  const hops: Record<string, number> = {}
  const seenNode = new Set<string>()
  const seenEdge = new Set<string>()
  for (const h of hits.slice(0, cap)) {
    if (!seenNode.has(h.id)) {
      seenNode.add(h.id)
      nodes.push(h.id)
      hops[h.id] = 1
    }
    if (!seenEdge.has(h.edgeId)) {
      seenEdge.add(h.edgeId)
      edges.push(h.edgeId)
    }
  }
  return { nodes, edges, hops }
}

/**
 * 视口裁剪：只保留落在矩形内的节点，边只保留两端都在矩形内的。
 *
 * 边界取闭区间（宁可多画一个，不可漏画一个）。返回的 width/height 保持世界坐标系
 * 原值 —— 裁剪只是可见性投影，节点坐标不变，渲染层自己用 rect 算 viewBox；
 * 若把 rect 的尺寸写进去，后续 stepLayout 的中心引力会被拽到视口中心，把节点推出视口。
 */
export function cullToViewport(layout: KgLayout, rect: Rect): KgLayout {
  const x1 = rect.x + rect.width
  const y1 = rect.y + rect.height
  const keep = new Set<string>()
  const nodes: KgNodePos[] = []
  for (const n of layout.nodes) {
    if (n.x >= rect.x && n.x <= x1 && n.y >= rect.y && n.y <= y1) {
      keep.add(n.id)
      nodes.push({ ...n })
    }
  }
  const edges = layout.edges
    .filter(e => keep.has(e.source) && keep.has(e.target))
    .map(e => ({ ...e }))
  return { nodes, edges, width: layout.width, height: layout.height }
}

/**
 * 分组着色档位：按 `groups` 的固定顺序给每个 group 分配一个档位下标，**不过滤任何节点**。
 *
 * 调用方按固定顺序传 groups（例如实体类型表），同一 group 在多次调用中档位不变 ——
 * 着色不会因为本次图里有没有该类型而漂移。`groups` 之外的 group 不进表，渲染层按
 * 「未登记」处理（落到 0 档），不去猜它该是几档。
 *
 * 早期版本叫 `layerByRole`，兼做「按角色过滤 + 着色」。角色筛选下线后过滤已无入口，
 * 留着只会让人以为图还会按角色少画节点，故拆成只管着色的这一份。
 */
export function colorIndexByGroup(groups: readonly string[]): Record<string, number> {
  const colorIndex: Record<string, number> = {}
  groups.forEach((id, i) => {
    if (!(id in colorIndex)) colorIndex[id] = i // 重复 id 保留首次出现的下标
  })
  return colorIndex
}

/** 拖拽用：把节点钉到指定坐标（pinned=true，之后的迭代不再移动它）。节点不存在时原样返回。
 * 边集不动，原样透传（同 stepLayout：拖拽每帧都调，深拷贝 1200 条边是纯浪费）。 */
export function pinNode(layout: KgLayout, nodeId: string, x: number, y: number): KgLayout {
  const nx = Number.isFinite(x) ? x : 0
  const ny = Number.isFinite(y) ? y : 0
  const nodes = layout.nodes.map(n => (
    n.id === nodeId ? { ...n, x: nx, y: ny, vx: 0, vy: 0, pinned: true } : { ...n }
  ))
  return { nodes, edges: layout.edges, width: layout.width, height: layout.height }
}
