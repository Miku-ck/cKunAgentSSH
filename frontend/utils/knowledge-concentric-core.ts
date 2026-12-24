/**
 * 同心圆布局核心（纯函数，零依赖，禁随机）。
 *
 * 分工同 star-core / radial-core：组件只负责画 SVG 与视口交互，
 * 几何全部在这里算完。任何「位置怎么来的」问题都不该去组件里找。
 *
 * 与径向树的区别：径向树按**层级**（文件夹→笔记）分环，同心圆按**度数**分环 ——
 * 度数高的 hub（子文档最多的文件夹）落在内圈，叶子落外圈。
 * 「哪个文件夹大」是同心圆的第一读数，所以分环依据必须是度数而不是层级。
 *
 * 分环策略（确定性）：
 * 1. 度数降序 → 同度按 group → 同组按 id 字典序，三键全序，结果唯一；
 * 2. 从内环开始按弧长容量装箱：每环容量 = floor(2πr / MIN_GAP)，装满开下一环；
 * 3. 环半径取 max(设计半径, 该环实际需要的 2π·n/MIN_GAP)，宁可外扩也不让节点重叠；
 * 4. 环内均分整圈（起止留半格），同一 group 连续占一段弧，文件夹的文档聚成一段。
 *
 * 坐标系：中心 (0,0)，x 向右，y 向下（SVG 屏幕系）。角度 0 = 正右，顺时针增大。
 */

/** 环内节点的最小弧长间距（px）：低于这个值标签一定互相压盖 */
export const CONCENTRIC_MIN_GAP = 24
/** 第一环的设计半径下限：给中心虚根与第一圈之间留出呼吸位 */
export const CONCENTRIC_MIN_RING = 96
/** 环间距下限（px）：比 MIN_GAP 大，保证环与环之间不粘连 */
export const CONCENTRIC_RING_GAP = 80

export interface ConcentricFolder {
  id: string
  name: string
}

export interface ConcentricDoc {
  id: string
  /** 所属文件夹 id；空串表示未归档 */
  folderId: string
}

export type ConcentricKind = 'root' | 'folder' | 'doc'

export interface ConcentricNode {
  id: string
  label: string
  kind: ConcentricKind
  /** 所属分组（folder id / 未归档段 / 空）——环内按此聚簇 */
  group: string
  /** 参与分环的度数：文件夹 = 子文档数，文档 = 1 */
  degree: number
  /** 环号，虚根为 -1 */
  ring: number
  /** 弧度，0 = 正右，顺时针 */
  angle: number
  /** 所在环半径 */
  radius: number
  x: number
  y: number
}

export interface ConcentricEdge {
  source: string
  target: string
}

export interface ConcentricLayout {
  nodes: ConcentricNode[]
  /** 从属边（文件夹→文档；未归档文档连虚根） */
  edges: ConcentricEdge[]
  docCount: number
  /** 最外环半径（含虚根的 0），组件据此定 viewBox */
  radius: number
  /** 虚根 id，页头导航/复位都用它当锚 */
  rootId: string
}

export const CONCENTRIC_ROOT_ID = 'concentric:root'
/** 未归档段的 group 键：既不是真实文件夹，也不参与导航定位 */
const UNGROUPED_GROUP = 'concentric:ungrouped'

function clampNum(v: unknown, fallback: number): number {
  return typeof v === 'number' && Number.isFinite(v) ? v : fallback
}

/** 未归档文档统一挂在这个合成文件夹下，导航与筛选口径与径向树一致。
 *  触发条件除「folderId 为空」外还包括「指向不存在的文件夹」——
 *  后者若不归一，文档会带着一个图上不存在的分组落进环里，边也就断了。 */
function resolveGroups(
  folders: readonly ConcentricFolder[],
  docs: readonly ConcentricDoc[],
): { groups: ConcentricFolder[]; docs: ConcentricDoc[] } {
  const known = new Set(folders.map(f => f.id))
  const orphan = (fid: string) => !fid || !known.has(fid)
  const groups = docs.some(d => orphan(d.folderId))
    ? [...folders, { id: UNGROUPED_GROUP, name: '未归档' }]
    : [...folders]
  const norm = docs.map(d =>
    orphan(d.folderId) ? { id: d.id, folderId: UNGROUPED_GROUP } : { id: d.id, folderId: d.folderId },
  )
  return { groups, docs: norm }
}

/**
 * 同心圆布局。
 *
 * @param radius 期望的最外环参考半径：决定环间距与首环半径（按 0.35 / 0.25 折算），
 *               实际半径只会被「节点装不下」外扩，不会被压缩。
 */
export function layoutConcentric(
  folders: readonly ConcentricFolder[],
  docs: readonly ConcentricDoc[],
  nameOf: (id: string) => string,
  radius: number,
): ConcentricLayout {
  const rs = Math.max(0, clampNum(radius, 320))
  const { groups: groupOf, docs: allDocs } = resolveGroups(folders, docs)

  // 度数：文件夹 = 子文档数（含合成未归档段）；文档 = 1
  const degreeOf = new Map<string, number>()
  for (const f of groupOf) degreeOf.set(f.id, 0)
  for (const d of allDocs) degreeOf.set(d.id, 1)
  for (const d of allDocs) {
    degreeOf.set(d.folderId, (degreeOf.get(d.folderId) ?? 0) + 1)
  }

  type Item = { id: string; kind: ConcentricKind; group: string; degree: number }
  const items: Item[] = [
    ...groupOf.map(f => ({
      id: f.id,
      kind: 'folder' as const,
      group: '',
      degree: degreeOf.get(f.id) ?? 0,
    })),
    ...allDocs.map(d => ({
      id: d.id,
      kind: 'doc' as const,
      group: d.folderId,
      degree: 1,
    })),
  ]

  // 三键全序：度数降序 → group 升序 → id 升序。全序才谈得上「每次打开都一样」
  items.sort((a, b) => {
    if (b.degree !== a.degree) return b.degree - a.degree
    if (a.group !== b.group) return a.group < b.group ? -1 : 1
    return a.id < b.id ? -1 : a.id > b.id ? 1 : 0
  })

  const ringGap = Math.max(CONCENTRIC_RING_GAP, rs * 0.25)
  let baseR = Math.max(CONCENTRIC_MIN_RING, rs * 0.35)

  // 装箱：每环容量按当前半径算，装满开下一环
  const rings: Item[][] = []
  let cap = 0
  let ring: Item[] = []
  for (const it of items) {
    if (ring.length >= cap) {
      if (ring.length) rings.push(ring)
      ring = []
      baseR += rings.length === 0 ? 0 : ringGap
      cap = Math.max(1, Math.floor((2 * Math.PI * baseR) / CONCENTRIC_MIN_GAP))
    }
    ring.push(it)
  }
  if (ring.length) rings.push(ring)

  const nodes: ConcentricNode[] = [
    {
      id: CONCENTRIC_ROOT_ID,
      label: '知识库',
      kind: 'root',
      group: '',
      degree: allDocs.length,
      ring: -1,
      angle: 0,
      radius: 0,
      x: 0,
      y: 0,
    },
  ]

  let prevR = 0
  let maxR = 0
  rings.forEach((members, idx) => {
    // 需要半径 = 弧长约束；再与前一个环拉开至少一个环间距，防止外扩后两环贴死
    // 装箱容量按该环设计半径算（n ≤ 2πr/MIN_GAP），所以这里只需保证环间距；
    // 仍取 max 是防御：谁改了 MIN_GAP 或装箱口径，节点也只会外扩、不会重叠
    const need = (members.length * CONCENTRIC_MIN_GAP) / (2 * Math.PI)
    const r = idx === 0
      ? Math.max(baseR, need)
      : Math.max(baseR, need, prevR + CONCENTRIC_RING_GAP)
    prevR = r
    maxR = Math.max(maxR, r)
    members.forEach((m, i) => {
      // 环内均分，首尾各留半格：避免 0° 处两个节点叠在正右方
      const angle = -Math.PI / 2 + (2 * Math.PI * (i + 0.5)) / members.length
      nodes.push({
        id: m.id,
        label: nameOf(m.id),
        kind: m.kind,
        group: m.group,
        degree: m.degree,
        ring: idx,
        angle,
        radius: r,
        x: Math.cos(angle) * r,
        y: Math.sin(angle) * r,
      })
    })
  })

  // 从属边：文件夹 → 文档；未归档段合成出来的边不进导航（target 是真实文档，够用）
  const edges: ConcentricEdge[] = allDocs
    .filter(d => d.folderId !== UNGROUPED_GROUP)
    .map(d => ({ source: d.folderId, target: d.id }))
  // 未归档文档直接连虚根，图上仍能看出「游离在外圈」
  for (const d of allDocs) {
    if (d.folderId === UNGROUPED_GROUP) edges.push({ source: CONCENTRIC_ROOT_ID, target: d.id })
  }

  return { nodes, edges, docCount: allDocs.length, radius: maxR, rootId: CONCENTRIC_ROOT_ID }
}
