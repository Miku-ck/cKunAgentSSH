/**
 * 知识图谱渲染层的状态与迭代循环（统一图）。
 *
 * 交互模型（2026-12-08 第二版，按用户口径「默认按文件夹和文档名成图」）：
 * - 默认画**文件夹节点 + 文档节点**（文件夹 → 文档从属边），文档间仍以共现实体数
 *   连统计边（虚线「共现 n」）；文件夹节点由文档行自带的 folder_id/folder_name 推导，
 *   后端只回「至少有一篇可见文档」的文件夹，天然不泄露不可见文档所在的文件夹；
 * - 点文档节点 → 弹文档信息面板（列出它提到的实体），面板里可「展开到图」；
 * - 点实体节点 → 把提及它的笔记长进图里（实体→文档导航）；
 * - 实体面板的邻居跳转走 focusEntity：只补该实体的 1 跳邻域，不整图灌入。
 *
 * 几何决策全部留在 shared/knowledge-graph-layout（纯函数、已被单测钉死）：这里只管
 * 「什么时候迭代 / 迭代谁 / 视口怎么动」，不算任何坐标与半径。
 * SVG 节点一多就掉帧，所以循环用 rAF 驱动、收敛即停，重新注入数据时再重启。
 */
import { computed, onUnmounted, ref, shallowRef, watch } from 'vue'
import {
  cullToViewport,
  colorIndexByGroup,
  expandNeighbors,
  initLayout,
  isSettled,
  KG_LAYOUT_DEFAULTS,
  pinNode,
  stepLayout,
  type KgEdge,
  type KgLayout,
  type KgNode,
  type LayoutOptions,
  type Rect,
} from '../../shared/knowledge-graph-layout'
import { collectByRole, unionById } from '../../shared/knowledge-graph-roles'
import { toFriendlyMessage } from '@/api/base'
import {
  knowledgeGraphApi,
  KG_ENTITY_TYPES,
  type KgDocEntity,
  type KgDocLink,
  type KgDocNode,
  type KgEntity,
  type KgRelation,
  type KgRole,
} from '@/api/knowledge-graph'
import { useKnowledgeGraphSettingsStore } from '@/stores/knowledge-graph-settings'
import { logWarn } from '@/utils/logger'

import { fetchDocGraph, fetchEntityDocs, fetchEntityGraph } from './knowledge-graph/fetchers'
import {
  KG_MAX_EDGES,
  KG_MAX_NODES,
  MAX_DOC_ENTITIES,
  MAX_NEIGHBORS,
} from './knowledge-graph/limits'

const MIN_VIEW = 120
const MAX_VIEW = 24000
const VIEW_PAD = 48

/** 页头命中列表 / 节点导航的行数据（nodeDirectory 的元素）：composable 组装、页头消费 */
export interface KgNodeDirItem {
  id: string
  label: string
  kind: 'doc' | 'folder' | 'entity'
  /** doc 节点所属文件夹 id（`folder:<id>` 筛选格式的过滤键）；folder 是自己，entity 为空串 */
  folderId: string
  /** doc 节点所属文件夹名（列表行的次要信息） */
  folderName: string
}

export interface KnowledgeGraphOptions {
  /** 关掉力导向迭代（默认开）。星图视图用自己的簇布局，物理循环的结果一帧也用不上，
   *  却会让 layout 每帧换新数组、把整张图拖进重渲 —— 所以它传 false。 */
  physics?: boolean
}

export function useKnowledgeGraph(options: KnowledgeGraphOptions = {}) {
  const physics = options.physics !== false
  const layout = shallowRef<KgLayout>({ nodes: [], edges: [], width: 0, height: 0 })
  const entityById = shallowRef(new Map<string, KgEntity>())
  const relationById = shallowRef(new Map<string, KgRelation>())
  /** 文档节点（默认视图的底座；点实体追加进来的笔记也挂这里） */
  const docById = shallowRef(new Map<string, KgDocNode>())
  /** 文档间的共现边（统计相似度，虚线 + 「共现 n」） */
  const linkById = shallowRef(new Map<string, KgDocLink>())
  /** 文件夹节点（默认视图的分组底座）：由文档行自带的 folder_id/folder_name 推导 */
  const folderById = shallowRef(new Map<string, { id: string; name: string; docCount: number }>())
  /** 文件夹 → 文档从属边：键 = containEdgeId，值 = 两端 id */
  const containById = shallowRef(new Map<string, { folderId: string; docId: string }>())
  /** 「提及」边（文档 → 实体）：键 = mentionEdgeId，值 = 边两端的 id */
  const mentionById = shallowRef(new Map<string, { docId: string; entityId: string }>())
  const roles = ref<KgRole[]>([])
  const viewBox = ref<Rect>({ x: 0, y: 0, width: 960, height: 720 })
  const aspect = ref(4 / 3)
  const loading = ref(false)
  const error = ref('')
  const settling = ref(false)
  const expanding = ref(false)
  const selectedId = ref<string | null>(null)
  const neighbors = shallowRef<{ nodes: Set<string>; edges: Set<string> }>({
    nodes: new Set<string>(),
    edges: new Set<string>(),
  })
  /** 追加时撞到规模闸（后面的候选被整批丢弃）：提示层据此告诉用户「只画了视口内的部分」。
   * 闸在追加循环里是 `break` / 跳过，不留标记的话「点了没反应」在界面上无从排查。 */
  const capped = ref(false)

  let rafId = 0
  let disposed = false

  /** 挂着边的节点 id：只随边集变化。物理迭代逐帧换新 layout，但边集在这一轮里不变 ——
   * 按 edges 数组的身份记住上次的结果，迭代期不必每帧重扫一遍（600 节点 / 1200 边）。 */
  const connectedIds = shallowRef(new Set<string>())
  let connectedEdges: KgLayout['edges'] | null = null

  /** 换布局的唯一入口：顺带把「谁挂着边」同步到边集变化为止。 */
  function setLayout(next: KgLayout) {
    layout.value = next
    if (connectedEdges === next.edges) return
    connectedEdges = next.edges
    const ids = new Set<string>()
    for (const e of next.edges) {
      ids.add(e.source)
      ids.add(e.target)
    }
    connectedIds.value = ids
  }

  /** 追加额度闸：还有额度返回 true；撞闸留标记（提示层据此提醒「只画了视口内的部分」），
   * 调用方据此 break / 跳过。闸本身在追加循环里是静默的，没有标记的话
   * 「点了没反应」在界面上无从排查。 */
  function nodeRoom(cur: KgLayout, pending: number): boolean {
    if (cur.nodes.length + pending < KG_MAX_NODES) return true
    capped.value = true
    return false
  }

  function edgeRoom(cur: KgLayout, pending: number): boolean {
    if (cur.edges.length + pending < KG_MAX_EDGES) return true
    capped.value = true
    return false
  }

  function schedule() {
    if (!physics || disposed || rafId !== 0) return
    settling.value = true
    rafId = requestAnimationFrame(step)
  }

  function step() {
    rafId = 0
    if (disposed) return
    // 物理参数随设置倍率走；100% 时 layoutOpts 为 undefined，与旧版逐位一致
    const next = stepLayout(layout.value, layoutOpts.value)
    setLayout(next)
    if (isSettled(next)) settling.value = false
    else schedule()
  }

  onUnmounted(() => {
    disposed = true
    if (rafId !== 0) cancelAnimationFrame(rafId)
    rafId = 0
  })

  /** 分组 = 实体类型：着色档位按类型表固定顺序取，不随本次图里有哪些类型漂移 */
  function toNode(e: KgEntity): KgNode {
    const mentions = Number.isFinite(e.mention_count) ? Math.max(1, e.mention_count) : 1
    return { id: e.id, label: e.name, weight: mentions, group: e.type || 'concept' }
  }

  /** 笺纸 chip 的实体形状（无 mention_count）→ 图节点实体：权重取 1 兜底 */
  const toGraphEntity = (e: KgDocEntity): KgEntity => ({
    id: e.id, name: e.name, type: e.type, status: e.status,
    mention_count: 1, confidence: 1, aliases: [],
  })

  const toEdge = (r: KgRelation): KgEdge => ({ id: r.id, source: r.src_id, target: r.dst_id, weight: r.weight })

  /** 文档节点：权重取本文实体数，分组恒 'doc'（青色描边环，不进类型着色表） */
  const toDocNode = (d: KgDocNode): KgNode => ({
    id: d.id, label: d.title || '未命名笔记', group: 'doc',
    weight: Math.max(1, Number.isFinite(d.entity_count) ? d.entity_count : 1),
  })

  /** 文件夹节点：权重取其中可见文档数，分组恒 'folder'（朱红实线环） */
  const toFolderNode = (f: { id: string; name: string; docCount: number }): KgNode => ({
    id: f.id, label: f.name || '未命名文件夹', group: 'folder', weight: Math.max(1, f.docCount),
  })

  /** 「提及」边 id：文档 → 实体（文档提及实体） */
  const mentionEdgeId = (docId: string, entityId: string) => `mention:${docId}->${entityId}`

  /** 「从属」边 id：文件夹 → 文档（文档落在文件夹里） */
  const containEdgeId = (folderId: string, docId: string) => `contain:${folderId}->${docId}`

  const linkId = (l: KgDocLink) => `link:${l.src}->${l.dst}`
  const toLinkEdge = (l: KgDocLink): KgEdge => ({
    id: linkId(l), source: l.src, target: l.dst, weight: l.shared_entities,
  })

  /** 统一图加载：角色列表 + 文档共现图。实体与关系按点击逐文档 / 逐实体追加。 */
  async function load() {
    loading.value = true
    error.value = ''
    try {
      if (!roles.value.length) {
        const res = await knowledgeGraphApi.roles()
        roles.value = res.roles
      }
      const part = await fetchDocGraph(roles.value.map(r => r.id))
      resetDocGraph(part.documents, part.links)
    } catch (e) {
      error.value = toFriendlyMessage(e, '知识图谱加载失败')
    } finally {
      loading.value = false
    }
  }

  /** 重置为「文件夹 + 文档」共现图：文件夹节点由文档行推导（后端只回含可见文档的
   * 文件夹，推导即安全），边 = 从属（文件夹→文档）+ 共现（文档↔文档）。 */
  function resetDocGraph(docs: KgDocNode[], links: KgDocLink[]) {
    // 底座图同样受规模闸约束：多角色 union 的文档数是「每角色 KG_MAX_DOCS」之和，
    // 不设闸等于把 O(n²) 的斥力计算推给上千个节点。截断留标记，由 overLimit 提示。
    let truncated = docs.length > KG_MAX_NODES
    const kept = truncated ? docs.slice(0, KG_MAX_NODES) : docs
    const map = new Map<string, KgDocNode>()
    const nodes: KgNode[] = []
    const folders = new Map<string, { id: string; name: string; docCount: number }>()
    for (const d of kept) {
      map.set(d.id, d)
      nodes.push(toDocNode(d))
      if (d.folder_id && d.folder_name) {
        const f = folders.get(d.folder_id) ?? { id: d.folder_id, name: d.folder_name, docCount: 0 }
        f.docCount++
        folders.set(d.folder_id, f)
      }
    }
    // 文件夹节点排在文档之后，可能被闸截掉：没进图的文件夹不能留在目录里，
    // 否则页头导航会列出画布上不存在的节点
    const folderNodes = new Set<string>()
    for (const f of folders.values()) {
      if (nodes.length >= KG_MAX_NODES) {
        truncated = true
        break
      }
      folderNodes.add(f.id)
      nodes.push(toFolderNode(f))
    }
    for (const id of [...folders.keys()]) if (!folderNodes.has(id)) folders.delete(id)

    const cmap = new Map<string, { folderId: string; docId: string }>()
    const containEdges: KgEdge[] = []
    for (const d of kept) {
      if (!d.folder_id || !folderNodes.has(d.folder_id)) continue
      const id = containEdgeId(d.folder_id, d.id)
      if (cmap.has(id)) continue
      cmap.set(id, { folderId: d.folder_id, docId: d.id })
      containEdges.push({ id, source: d.folder_id, target: d.id, weight: 1 })
    }

    const lmap = new Map<string, KgDocLink>()
    const edges: KgEdge[] = [...containEdges]
    for (const l of links) {
      if (edges.length >= KG_MAX_EDGES) {
        truncated = true
        break
      }
      const id = linkId(l)
      if (lmap.has(id) || !map.has(l.src) || !map.has(l.dst)) continue
      lmap.set(id, l)
      edges.push(toLinkEdge(l))
    }
    docById.value = map
    linkById.value = lmap
    folderById.value = folders
    containById.value = cmap
    entityById.value = new Map()
    relationById.value = new Map()
    mentionById.value = new Map()
    // 底座图重建：上轮追加留下的「撞闸」标记到此清零，本轮截断重新置位
    capped.value = truncated
    setLayout(initLayout(nodes, edges))
    clearSelection()
    fitView()
    schedule()
  }

  /** 增量追加实体子图：新节点用共享件确定性落位后整体平移到锚点旁，不重排已有坐标 */
  function appendGraph(entities: KgEntity[], relations: KgRelation[], anchorId: string) {
    const cur = layout.value
    const known = new Set(cur.nodes.map(n => n.id))
    const ents = new Map(entityById.value)
    const addNodes: KgNode[] = []
    for (const e of entities) {
      if (e.status === 'merged' || known.has(e.id)) continue
      if (!nodeRoom(cur, addNodes.length)) break
      known.add(e.id)
      ents.set(e.id, e)
      addNodes.push(toNode(e))
    }
    if (!addNodes.length) return

    const rels = new Map(relationById.value)
    const addEdges: KgEdge[] = []
    for (const r of relations) {
      if (r.status === 'merged' || rels.has(r.id)) continue
      if (!known.has(r.src_id) || !known.has(r.dst_id)) continue
      if (!edgeRoom(cur, addEdges.length)) break
      rels.set(r.id, r)
      addEdges.push(toEdge(r))
    }

    const sub = initLayout(addNodes, [])
    const anchor = cur.nodes.find(n => n.id === anchorId)
    const dx = (anchor ? anchor.x : cur.width / 2) - sub.width / 2
    const dy = (anchor ? anchor.y : cur.height / 2) - sub.height / 2
    setLayout({
      nodes: [...cur.nodes, ...sub.nodes.map(n => ({ ...n, x: n.x + dx, y: n.y + dy }))],
      edges: [...cur.edges, ...addEdges],
      width: cur.width,
      height: cur.height,
    })
    entityById.value = ents
    relationById.value = rels
    schedule()
  }

  /** 增量追加实体子图（expandDoc 的落图实现）：新实体用共享件确定性落位后整体平移到锚点旁，
   * 不重排已有坐标；文档已有的提及边一并补上 */
  function appendDocGraph(docId: string, entities: KgDocEntity[], relations: KgRelation[]) {
    const cur = layout.value
    const known = new Set(cur.nodes.map(n => n.id))
    const ents = new Map(entityById.value)
    const rels = new Map(relationById.value)
    const mentionMap = new Map(mentionById.value)
    const addNodes: KgNode[] = []
    const addEdges: KgEdge[] = []
    for (const e of entities) {
      if (e.status === 'merged' || known.has(e.id)) continue
      if (!nodeRoom(cur, addNodes.length)) break
      const graphEntity = toGraphEntity(e)
      known.add(e.id)
      ents.set(e.id, graphEntity)
      addNodes.push(toNode(graphEntity))
    }
    for (const r of relations) {
      if (r.status === 'merged' || rels.has(r.id)) continue
      if (!known.has(r.src_id) || !known.has(r.dst_id)) continue
      if (!edgeRoom(cur, addEdges.length)) break
      rels.set(r.id, r)
      addEdges.push(toEdge(r))
    }
    for (const e of entities) {
      // 已在图里的实体（从别的文档长进来的）也要补这条文档的提及边
      if (!known.has(e.id)) continue
      const id = mentionEdgeId(docId, e.id)
      if (mentionMap.has(id)) continue
      if (!edgeRoom(cur, addEdges.length)) continue
      mentionMap.set(id, { docId, entityId: e.id })
      addEdges.push({ id, source: docId, target: e.id, weight: 1 })
    }
    if (!addNodes.length && !addEdges.length) return

    const sub = initLayout(addNodes, [])
    const anchor = cur.nodes.find(n => n.id === docId)
    const dx = (anchor ? anchor.x : cur.width / 2) - sub.width / 2
    const dy = (anchor ? anchor.y : cur.height / 2) - sub.height / 2
    setLayout({
      nodes: [...cur.nodes, ...sub.nodes.map(n => ({ ...n, x: n.x + dx, y: n.y + dy }))],
      edges: [...cur.edges, ...addEdges],
      width: cur.width,
      height: cur.height,
    })
    entityById.value = ents
    relationById.value = rels
    mentionById.value = mentionMap
    schedule()
  }

  /** 点实体节点：把提及它的笔记追加进当前图（文档节点确定性落位到实体旁）。
   * 文档自带的文件夹若还没进图，一并补文件夹节点与从属边，保持「文件夹+文档」口径。 */
  function appendEntityDocs(entityId: string, docs: KgDocNode[]) {
    const cur = layout.value
    const known = new Set(cur.nodes.map(n => n.id))
    const docMap = new Map(docById.value)
    const folderMap = new Map(folderById.value)
    const containMap = new Map(containById.value)
    const mentionMap = new Map(mentionById.value)
    const addNodes: KgNode[] = []
    const addEdges: KgEdge[] = []
    for (const d of docs) {
      if (!nodeRoom(cur, addNodes.length)) break
      if (!known.has(d.id)) {
        known.add(d.id)
        docMap.set(d.id, d)
        addNodes.push(toDocNode(d))
      }
      if (d.folder_id && d.folder_name && !folderMap.has(d.folder_id)) {
        if (nodeRoom(cur, addNodes.length)) {
          const f = { id: d.folder_id, name: d.folder_name, docCount: 1 }
          folderMap.set(f.id, f)
          known.add(f.id)
          addNodes.push(toFolderNode(f))
        }
      }
      if (d.folder_id && folderMap.has(d.folder_id)) {
        const cid = containEdgeId(d.folder_id, d.id)
        if (!containMap.has(cid) && edgeRoom(cur, addEdges.length)) {
          containMap.set(cid, { folderId: d.folder_id, docId: d.id })
          addEdges.push({ id: cid, source: d.folder_id, target: d.id, weight: 1 })
        }
      }
      // 已在图里的文档也要补边（可能是先前从别的实体追加进来的）
      if (!edgeRoom(cur, addEdges.length)) break
      const id = mentionEdgeId(d.id, entityId)
      if (mentionMap.has(id)) continue
      mentionMap.set(id, { docId: d.id, entityId })
      addEdges.push({ id, source: d.id, target: entityId, weight: 1 })
    }
    if (!addNodes.length && !addEdges.length) return

    const sub = initLayout(addNodes, [])
    const anchor = cur.nodes.find(n => n.id === entityId)
    const dx = (anchor ? anchor.x : cur.width / 2) - sub.width / 2
    const dy = (anchor ? anchor.y : cur.height / 2) - sub.height / 2
    setLayout({
      nodes: [...cur.nodes, ...sub.nodes.map(n => ({ ...n, x: n.x + dx, y: n.y + dy }))],
      edges: [...cur.edges, ...addEdges],
      width: cur.width,
      height: cur.height,
    })
    docById.value = docMap
    folderById.value = folderMap
    containById.value = containMap
    mentionById.value = mentionMap
    schedule()
  }

  /** 着色档位：实体按类型表固定顺序；文档节点走 'doc' 的青色专档 */
  const colorIndex = computed(() => colorIndexByGroup(KG_ENTITY_TYPES))

  /** 超限有两个来源：底座图本身超了（后端给的比闸多），或追加时被闸截断（`capped`）。
   * 只看长度的话，追加路径的闸恰好卡在上限上、超限判定恒假，用户永远看不到提示。 */
  const overLimit = computed(() => capped.value
    || layout.value.nodes.length > KG_MAX_NODES
    || layout.value.edges.length > KG_MAX_EDGES)

  const settings = useKnowledgeGraphSettingsStore()

  /** P2 布局物理参数：连线长度/向心力按设置倍率缩放共享件默认值（100 = 现状）。
   * 向心力上限 200% 是 store 侧刻意压的：只动 centerPull 不做 repulsion/springLength
   * 补偿时，倍率过高会形成极限环、布局永转不收敛（见 KG_LAYOUT_DEFAULTS 注释）。
   * 100% 时传 undefined —— 与传默认值行为等价，还省一次 resolveOptions 的逐项 clamp。 */
  const layoutOpts = computed<LayoutOptions | undefined>(() => (
    settings.edgeLength === 100 && settings.gravity === 100 ? undefined : {
      springLength: KG_LAYOUT_DEFAULTS.springLength * (settings.edgeLength / 100),
      centerPull: KG_LAYOUT_DEFAULTS.centerPull * (settings.gravity / 100),
    }
  ))
  // 滑杆拖动改变物理参数后重启迭代：收敛即停的 rAF 循环不会自己醒来
  watch([() => settings.edgeLength, () => settings.gravity], () => schedule())

  /** 孤立节点过滤只作用在渲染层：layout 不动 —— 开关来回切不触发重排，只改显隐 */
  const visibleLayout = computed(() => {
    if (settings.showIsolated) return layout.value
    const connected = connectedIds.value
    const nodes = layout.value.nodes.filter(n => connected.has(n.id))
    if (nodes.length === layout.value.nodes.length) return layout.value
    return { ...layout.value, nodes }
  })

  /** 被孤立开关隐藏的节点数（设置面板底部「已隐藏 n」） */
  const hiddenIsolated = computed(() => {
    if (settings.showIsolated) return 0
    const connected = connectedIds.value
    let count = 0
    for (const n of layout.value.nodes) if (!connected.has(n.id)) count++
    return count
  })

  /** 节点显示名：文件夹 > 笔记 > 实体（同 id 三张表互斥，取先命中的） */
  const nameOf = (id: string) =>
    folderById.value.get(id)?.name || docById.value.get(id)?.title || entityById.value.get(id)?.name || id

  /** 筛选命中集：null = 无筛选。`folder:<id>` 按从属筛（右键菜单写入的机器格式），
   * 其余按节点名包含匹配（大小写不敏感）。
   *
   * 走三张 id 表而不是 layout.nodes：命中集只关心「有哪些节点、叫什么」，与坐标无关。
   * 布局迭代每帧换新 nodes 数组，读它会让命中集在收敛前每帧重建一次（600 个字符串 +
   * 页头命中列表整份重算）；三张表只在 load / 追加时变，迭代期命中集是稳的。
   * 成员口径与 layout.nodes 一致：追加路径都是先入表再入图，撞闸时两边一起停。 */
  const matchedIds = computed<Set<string> | null>(() => {
    const raw = settings.filterText.trim()
    if (!raw) return null
    const set = new Set<string>()
    const folderPrefix = 'folder:'
    if (raw.startsWith(folderPrefix)) {
      const fid = raw.slice(folderPrefix.length)
      if (folderById.value.has(fid)) set.add(fid)
      for (const d of docById.value.values()) if (d.folder_id === fid) set.add(d.id)
      return set
    }
    const q = raw.toLowerCase()
    const test = (id: string) => { if (nameOf(id).toLowerCase().includes(q)) set.add(id) }
    for (const id of folderById.value.keys()) test(id)
    for (const id of docById.value.keys()) test(id)
    for (const id of entityById.value.keys()) test(id)
    return set
  })

  /** 页头筛选中的匹配计数（`匹配 n / 笔记 m` 的 n） */
  const matchCount = computed(() => matchedIds.value?.size ?? 0)

  /** 页头计数（`文件夹 n · 笔记 m`）；hidden 另给设置面板底部「已隐藏 n」 */
  const graphCounts = computed(() => ({
    folders: folderById.value.size,
    docs: docById.value.size,
    hidden: hiddenIsolated.value,
  }))

  /** 页头命中列表 / 节点导航的行数据。
   *
   * 与命中集同一条理由走三张 id 表：目录只关心「有哪些节点、属于哪个文件夹」，与坐标
   * 无关；读 layout.nodes 的话，命中列表开着的时候每帧都要重建一整份（600 个对象）。
   * 孤立开关照旧作用在这里（`connected` 为 null = 不筛）。 */
  const nodeDirectory = computed<KgNodeDirItem[]>(() => {
    const out: KgNodeDirItem[] = []
    const connected = settings.showIsolated ? null : connectedIds.value
    const keep = (id: string) => connected === null || connected.has(id)
    for (const f of folderById.value.values()) {
      if (keep(f.id)) out.push({ id: f.id, label: nameOf(f.id), kind: 'folder', folderId: f.id, folderName: '' })
    }
    for (const d of docById.value.values()) {
      if (keep(d.id)) {
        out.push({
          id: d.id,
          label: nameOf(d.id),
          kind: 'doc',
          folderId: d.folder_id || '',
          folderName: d.folder_name || '',
        })
      }
    }
    for (const e of entityById.value.values()) {
      if (keep(e.id)) out.push({ id: e.id, label: nameOf(e.id), kind: 'entity', folderId: '', folderName: '' })
    }
    return out
  })

  const render = computed(() => {
    const full = visibleLayout.value
    if (!overLimit.value) return { ...full, colorIndex: colorIndex.value }
    const v = viewBox.value
    const px = v.width * 0.1
    const py = v.height * 0.1
    return {
      ...cullToViewport(full, { x: v.x - px, y: v.y - py, width: v.width + px * 2, height: v.height + py * 2 }),
      colorIndex: colorIndex.value,
    }
  })

  function fitView() {
    const ns = layout.value.nodes
    if (!ns.length) {
      viewBox.value = { x: 0, y: 0, width: 960, height: 960 / aspect.value }
      return
    }
    let minX = Infinity
    let minY = Infinity
    let maxX = -Infinity
    let maxY = -Infinity
    for (const n of ns) {
      if (!Number.isFinite(n.x) || !Number.isFinite(n.y)) continue
      if (n.x < minX) minX = n.x
      if (n.y < minY) minY = n.y
      if (n.x > maxX) maxX = n.x
      if (n.y > maxY) maxY = n.y
    }
    if (!Number.isFinite(minX)) {
      viewBox.value = { x: 0, y: 0, width: 960, height: 960 / aspect.value }
      return
    }
    let w = Math.max(maxX - minX + VIEW_PAD * 2, MIN_VIEW)
    let h = Math.max(maxY - minY + VIEW_PAD * 2, MIN_VIEW)
    // viewBox 的宽高比必须与舞台一致，否则缩放/拖拽换算出来的世界坐标会偏
    if (w / h > aspect.value) h = w / aspect.value
    else w = h * aspect.value
    viewBox.value = {
      x: (minX + maxX) / 2 - w / 2,
      y: (minY + maxY) / 2 - h / 2,
      width: w,
      height: h,
    }
  }

  /** 滚轮缩放：只改 viewBox（节点坐标不动），rx/ry 是光标在舞台里的 0..1 比例 */
  function zoomAt(factor: number, rx: number, ry: number) {
    const v = viewBox.value
    const w = Math.min(Math.max(v.width * factor, MIN_VIEW), MAX_VIEW)
    const h = w / aspect.value
    const wx = v.x + rx * v.width
    const wy = v.y + ry * v.height
    viewBox.value = { x: wx - rx * w, y: wy - ry * h, width: w, height: h }
  }

  function panBy(rx: number, ry: number) {
    const v = viewBox.value
    viewBox.value = { x: v.x - rx * v.width, y: v.y - ry * v.height, width: v.width, height: v.height }
  }

  function setViewportSize(w: number, h: number) {
    if (!(w > 0 && h > 0)) return
    const next = w / h
    if (Math.abs(next - aspect.value) < 1e-3) return
    aspect.value = next
    const v = viewBox.value
    const cx = v.x + v.width / 2
    const cy = v.y + v.height / 2
    viewBox.value = { x: cx - v.width / 2, y: cy - v.width / next / 2, width: v.width, height: v.width / next }
  }

  function pin(id: string, x: number, y: number) {
    setLayout(pinNode(layout.value, id, x, y))
    schedule()
  }

  /** 改名后原地换标签与业务字段，不重新拉图 —— 全量重载会把已经收敛的布局打散重来 */
  function applyEntity(next: KgEntity) {
    const cur = layout.value
    const old = entityById.value.get(next.id)
    if (!old) return
    const ents = new Map(entityById.value)
    ents.set(next.id, { ...old, ...next })
    entityById.value = ents
    setLayout({
      ...cur,
      nodes: cur.nodes.map(n => (n.id === next.id ? { ...n, label: next.name } : n)),
    })
  }

  function clearSelection() {
    selectedId.value = null
    neighbors.value = { nodes: new Set<string>(), edges: new Set<string>() }
  }

  /** 命中列表 / 面板行导航：视口居中该节点（保持当前缩放）。
   * 与 fitView 不同：只动视口不动布局，也不收拢到全图 —— 连续跳转时视野稳定。
   * select 默认 true（面板行导航走选中路径）；页头「图谱节点导航」传 false ——
   * 那里只负责「告诉用户节点在图哪里」，选中会触发面板卡与邻居拉取，不是导航的本意。 */
  function locateNode(id: string, select = true) {
    const n = layout.value.nodes.find(m => m.id === id)
    if (!n) return
    const v = viewBox.value
    viewBox.value = { x: n.x - v.width / 2, y: n.y - v.height / 2, width: v.width, height: v.height }
    if (select) void selectNode(id)
  }

  /** 文档信息面板的「展开到图」：把这篇笔记提到的实体与实体间关系长进图
   * （提及边连文档，语义边连实体）。点选文档节点不再自动展开，展开是显式动作。 */
  async function expandDoc(docId: string) {
    if (!docById.value.has(docId) || expanding.value) return
    expanding.value = true
    try {
      const ids = roles.value.map(r => r.id)
      const [entities, relations] = await Promise.all([
        collectByRole(ids, async roleId =>
          (await knowledgeGraphApi.docEntities(docId, { role_id: roleId, limit: MAX_DOC_ENTITIES })).entities),
        collectByRole(ids, async roleId =>
          (await knowledgeGraphApi.docRelations(docId, roleId)).relations),
      ])
      appendDocGraph(docId, unionById(entities), unionById(relations))
    } catch (e) {
      // 静默失败会让「点了没反应」无从排查；已加载的图还在，不打断用户
      logWarn('knowledge-graph', '文档实体/关系拉取失败', e)
    } finally {
      expanding.value = false
    }
  }

  /** 点击节点：先按共享件高亮 1 跳邻居，再按节点类型补数据并追加进布局继续迭代。
   * 文档/文件夹节点只高亮 —— 文档的实体信息由信息面板承接，展开是面板里的显式动作；
   * 实体节点 → 补提及它的笔记。 */
  async function selectNode(id: string) {
    const near = expandNeighbors(layout.value, id, MAX_NEIGHBORS)
    const same = selectedId.value === id
    selectedId.value = id
    neighbors.value = { nodes: new Set(near.nodes), edges: new Set(near.edges) }
    if (same || expanding.value) return

    // 文档与文件夹节点不在 entityById 里：选中态与高亮已就位，其余交给面板
    if (!entityById.value.has(id)) return
    expanding.value = true
    try {
      const docs = await fetchEntityDocs(id, roles.value.map(r => r.id))
      appendEntityDocs(id, docs)
    } catch (e) {
      // 补齐失败只损失「多长一层」，已加载的图还在
      logWarn('knowledge-graph', '邻居补齐失败', e)
    } finally {
      expanding.value = false
    }
  }

  /** 跨页聚焦（笺纸正文 chip / 实体面板邻居跳转）：实体不在图里时先补它的 1 跳邻域，
   * 再按正常点击路径选中。只追加邻域不整图灌入 —— 统一图默认画文档，
   * 灌入几百个实体会把文档图整个淹掉。 */
  async function focusEntity(id: string) {
    if (!entityById.value.has(id)) {
      try {
        const part = await fetchEntityGraph(roles.value.map(r => r.id))
        const keep = new Set<string>([id])
        for (const r of part.relations) {
          if (r.status === 'merged') continue
          if (r.src_id === id) keep.add(r.dst_id)
          if (r.dst_id === id) keep.add(r.src_id)
        }
        const entities = part.entities.filter(e => keep.has(e.id) && e.status !== 'merged')
        const relations = part.relations.filter(r => keep.has(r.src_id) && keep.has(r.dst_id))
        appendGraph(entities, relations, id)
      } catch (e) {
        logWarn('knowledge-graph', '跨页聚焦的实体拉取失败', e)
        return
      }
    }
    if (entityById.value.has(id)) await selectNode(id)
  }

  return {
    layout,
    render,
    visibleLayout,
    entityById,
    relationById,
    docById,
    linkById,
    folderById,
    containById,
    mentionById,
    roles,
    viewBox,
    loading,
    error,
    settling,
    expanding,
    overLimit,
    selectedId,
    neighbors,
    hiddenIsolated,
    nameOf,
    matchedIds,
    matchCount,
    graphCounts,
    nodeDirectory,
    load,
    applyEntity,
    selectNode,
    expandDoc,
    locateNode,
    focusEntity,
    clearSelection,
    pin,
    zoomAt,
    panBy,
    fitView,
    setViewportSize,
  }
}
