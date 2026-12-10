/**
 * 知识图谱径向树视图的纯几何核心 —— 零依赖叶子模块（不 import store / composable）。
 *
 * 与 knowledge-sphere-core.ts 同一分工：算在这里、画在组件里、单测钉在这里。
 * 径向树的语义：虚根居中 → 文件夹内环 → 笔记外环；角度按「叶子数」比例分配
 * （一篇笔记占同样的角宽，文件夹再空也给 1 个叶子档，保证空文件夹可见）。
 *
 * 确定性是硬要求：不用 Math.random()，同一份输入永远产出同一组坐标。
 */

export interface RadialTreeNode {
  id: string
  label: string
  kind: 'root' | 'folder' | 'doc'
  /** 层级：root=0，folder=1，doc=2 */
  depth: number
  /** 极角（rad，-π/2 起顺时针）与笛卡尔坐标（虚根在原点） */
  angle: number
  x: number
  y: number
}

export interface RadialTreeEdge {
  source: string
  target: string
}

export interface RadialTree {
  nodes: RadialTreeNode[]
  edges: RadialTreeEdge[]
  /** 笔记总数（0 = 空库，组件据此给空态） */
  docCount: number
}

/** 未归档笔记的虚拟文件夹 id：带前缀避免与真实 folder id 撞车 */
export const RADIAL_UNGROUPED_ID = 'radial:ungrouped'
/** 文件夹环半径占比（外环 = 笔记环 = radius） */
export const RADIAL_INNER_RATIO = 0.45

export interface RadialFolderInput {
  id: string
  name: string
}

export interface RadialDocInput {
  id: string
  /** 所属文件夹 id；空串 / 不在 folders 里 = 未归档 */
  folderId: string
}

/**
 * 布径向树：folders 与 docs 由组件从 composable 的 folderById / docById 映射而来
 * （展平成数组是为了保持本模块零依赖），nameOf 统一取显示名。
 * 文件夹按名称排序、笔记按显示名排序 —— 同序输入产出同向树，切换不会满屏跳。
 */
export function layoutRadialTree(
  folders: RadialFolderInput[],
  docs: RadialDocInput[],
  nameOf: (id: string) => string,
  radius: number,
): RadialTree {
  const nodes: RadialTreeNode[] = []
  const edges: RadialTreeEdge[] = []
  nodes.push({ id: '__root__', label: '知识库', kind: 'root', depth: 0, angle: 0, x: 0, y: 0 })

  // 分组：folderId 有效且在 folders 里 → 挂文件夹；否则进未归档
  const byFolder = new Map<string, string[]>()
  for (const f of folders) byFolder.set(f.id, [])
  const ungrouped: string[] = []
  for (const d of docs) {
    const list = d.folderId ? byFolder.get(d.folderId) : undefined
    if (list) list.push(d.id)
    else ungrouped.push(d.id)
  }

  const foldersAsc = [...folders].sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0))
  const groups = foldersAsc.map(f => ({ id: f.id, label: f.name, docIds: byFolder.get(f.id) ?? [] }))
  if (ungrouped.length) {
    groups.push({ id: RADIAL_UNGROUPED_ID, label: '未归档', docIds: ungrouped })
  }
  for (const g of groups) g.docIds.sort((a, b) => {
    const la = nameOf(a)
    const lb = nameOf(b)
    return la < lb ? -1 : la > lb ? 1 : 0
  })

  const totalLeaves = groups.reduce((n, g) => n + Math.max(1, g.docIds.length), 0)
  if (totalLeaves === 0) return { nodes, edges, docCount: 0 }

  const innerR = radius * RADIAL_INNER_RATIO
  let cursor = -Math.PI / 2
  for (const g of groups) {
    const span = (Math.PI * 2 * Math.max(1, g.docIds.length)) / totalLeaves
    const mid = cursor + span / 2
    nodes.push({
      id: g.id,
      label: g.label || '未命名文件夹',
      kind: 'folder',
      depth: 1,
      angle: mid,
      x: Math.cos(mid) * innerR,
      y: Math.sin(mid) * innerR,
    })
    edges.push({ source: '__root__', target: g.id })
    const n = g.docIds.length
    for (let i = 0; i < n; i++) {
      const angle = cursor + (span * (i + 0.5)) / n
      const doc = g.docIds[i]
      nodes.push({
        id: doc,
        label: nameOf(doc),
        kind: 'doc',
        depth: 2,
        angle,
        x: Math.cos(angle) * radius,
        y: Math.sin(angle) * radius,
      })
      edges.push({ source: g.id, target: doc })
    }
    cursor += span
  }
  return { nodes, edges, docCount: docs.length }
}
