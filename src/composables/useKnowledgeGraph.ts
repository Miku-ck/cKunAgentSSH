/**
 * 知识图谱渲染层的状态与迭代循环。
 *
 * 几何决策全部留在 shared/knowledge-graph-layout（纯函数、已被单测钉死）：这里只管
 * 「什么时候迭代 / 迭代谁 / 视口怎么动」，不算任何坐标与半径。
 * SVG 节点一多就掉帧，所以循环用 rAF 驱动、收敛即停，重新注入数据时再重启。
 */
import { computed, onUnmounted, ref, shallowRef } from 'vue'
import {
  cullToViewport,
  expandNeighbors,
  initLayout,
  isSettled,
  layerByRole,
  pinNode,
  stepLayout,
  type KgEdge,
  type KgLayout,
  type KgNode,
  type Rect,
} from '../../shared/knowledge-graph-layout'
import { toFriendlyMessage } from '@/api/base'
import { knowledgeGraphApi, type KgEntity, type KgRelation, type KgRole } from '@/api/knowledge-graph'
import { logWarn } from '@/utils/logger'

/** 渲染规模上限：超限时先按视口裁剪，并在 UI 提示用户筛选。
 *
 * 这个值会原样作为 `limit` 传给 `/knowledge/graph`，所以必须 ≤ 后端路由的上限
 * （`routes/knowledge_graph.py` 的 `le=1000`）—— 后端参数校验在路由层，越界直接 422，
 * 与库里有无数据无关，图谱页会整页加载失败。改大前先改后端。
 */
export const KG_MAX_NODES = 600
export const KG_MAX_EDGES = 1200
/** 一次点击最多补这么多邻居 —— hub 一次展开几百个既看不清也拖慢 SVG */
const MAX_NEIGHBORS = 24
const MAX_HOPS = 3
const MIN_VIEW = 120
const MAX_VIEW = 24000
const VIEW_PAD = 48

export function useKnowledgeGraph() {
  const layout = shallowRef<KgLayout>({ nodes: [], edges: [], width: 0, height: 0 })
  const entityById = shallowRef(new Map<string, KgEntity>())
  const relationById = shallowRef(new Map<string, KgRelation>())
  const roles = ref<KgRole[]>([])
  const selectedRoleIds = ref<string[]>([])
  const viewBox = ref<Rect>({ x: 0, y: 0, width: 960, height: 720 })
  const aspect = ref(4 / 3)
  const loading = ref(false)
  const error = ref('')
  const settling = ref(false)
  const expanding = ref(false)
  const hops = ref(1)
  const selectedId = ref<string | null>(null)
  const neighbors = shallowRef<{ nodes: Set<string>; edges: Set<string> }>({
    nodes: new Set<string>(),
    edges: new Set<string>(),
  })
  /** 实体 → 角色 id（节点 group 的取值）；跨角色可见的实体归首个拉到的角色 */
  const roleOfEntity = new Map<string, string>()

  let rafId = 0
  let disposed = false

  function schedule() {
    if (disposed || rafId !== 0) return
    settling.value = true
    rafId = requestAnimationFrame(step)
  }

  function step() {
    rafId = 0
    if (disposed) return
    const next = stepLayout(layout.value)
    layout.value = next
    if (isSettled(next)) settling.value = false
    else schedule()
  }

  onUnmounted(() => {
    disposed = true
    if (rafId !== 0) cancelAnimationFrame(rafId)
    rafId = 0
  })

  function toNode(e: KgEntity): KgNode {
    const mentions = Number.isFinite(e.mention_count) ? Math.max(1, e.mention_count) : 1
    return { id: e.id, label: e.name, weight: mentions, group: roleOfEntity.get(e.id) ?? '' }
  }

  const toEdge = (r: KgRelation): KgEdge => ({ id: r.id, source: r.src_id, target: r.dst_id, weight: r.weight })

  /** 按角色各拉一份再合并：图谱端点只给「某角色可见的实体」，实体本身不带角色字段 */
  async function fetchRoles(wantHops: number): Promise<{ entities: KgEntity[]; relations: KgRelation[] }> {
    const ids = roles.value.map(r => r.id)
    const call = (roleId?: string) =>
      knowledgeGraphApi.graph({ role_id: roleId, hops: wantHops, limit: KG_MAX_NODES })
    if (!ids.length) return call()

    const settled = await Promise.allSettled(ids.map(id => call(id)))
    const entities: KgEntity[] = []
    const relations: KgRelation[] = []
    let ok = 0
    settled.forEach((res, i) => {
      if (res.status !== 'fulfilled') {
        logWarn('knowledge-graph', `角色 ${ids[i]} 的图谱拉取失败`, res.reason)
        return
      }
      ok++
      for (const e of res.value.entities) {
        if (roleOfEntity.has(e.id)) continue
        roleOfEntity.set(e.id, ids[i])
        entities.push(e)
      }
      relations.push(...res.value.relations)
    })
    if (!ok) throw new Error('所有角色的图谱都拉取失败')
    return { entities, relations }
  }

  function resetGraph(entities: KgEntity[], relations: KgRelation[]) {
    const ents = new Map<string, KgEntity>()
    const nodes: KgNode[] = []
    for (const e of entities) {
      if (e.status === 'merged') continue
      ents.set(e.id, e)
      nodes.push(toNode(e))
    }
    const rels = new Map<string, KgRelation>()
    const edges: KgEdge[] = []
    for (const r of relations) {
      if (r.status === 'merged' || rels.has(r.id)) continue
      if (!ents.has(r.src_id) || !ents.has(r.dst_id)) continue
      rels.set(r.id, r)
      edges.push(toEdge(r))
    }
    entityById.value = ents
    relationById.value = rels
    layout.value = initLayout(nodes, edges)
    hops.value = 1
    clearSelection()
    fitView()
    schedule()
  }

  /** 增量追加：新节点用共享件确定性落位后整体平移到被点的节点旁，不重排已有坐标 */
  function appendGraph(entities: KgEntity[], relations: KgRelation[], anchorId: string) {
    const cur = layout.value
    const known = new Set(cur.nodes.map(n => n.id))
    const ents = new Map(entityById.value)
    const addNodes: KgNode[] = []
    for (const e of entities) {
      if (e.status === 'merged' || known.has(e.id)) continue
      if (cur.nodes.length + addNodes.length >= KG_MAX_NODES) break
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
      if (cur.edges.length + addEdges.length >= KG_MAX_EDGES) break
      rels.set(r.id, r)
      addEdges.push(toEdge(r))
    }

    const sub = initLayout(addNodes, addEdges)
    const anchor = cur.nodes.find(n => n.id === anchorId)
    const dx = (anchor ? anchor.x : cur.width / 2) - sub.width / 2
    const dy = (anchor ? anchor.y : cur.height / 2) - sub.height / 2
    layout.value = {
      nodes: [...cur.nodes, ...sub.nodes.map(n => ({ ...n, x: n.x + dx, y: n.y + dy }))],
      edges: [...cur.edges, ...addEdges],
      width: cur.width,
      height: cur.height,
    }
    entityById.value = ents
    relationById.value = rels
    schedule()
  }

  const roleOrder = computed(() => roles.value.map(r => r.id))

  /** 角色分层：colorIndex 取自「全角色固定顺序」那一次调用，过滤结果变了配色也不漂 */
  const projected = computed(() => {
    const full = layout.value
    const all = roleOrder.value
    const layerAll = all.length
      ? layerByRole(full, all)
      : { ...full, colorIndex: {} as Record<string, number> }
    const sel = selectedRoleIds.value
    const base = !all.length || sel.length === all.length ? layerAll : layerByRole(layerAll, sel)
    return { ...base, colorIndex: layerAll.colorIndex }
  })

  const overLimit = computed(
    () => projected.value.nodes.length > KG_MAX_NODES || projected.value.edges.length > KG_MAX_EDGES,
  )

  const render = computed(() => {
    const p = projected.value
    if (!overLimit.value) return p
    const v = viewBox.value
    const px = v.width * 0.1
    const py = v.height * 0.1
    return {
      ...cullToViewport(p, { x: v.x - px, y: v.y - py, width: v.width + px * 2, height: v.height + py * 2 }),
      colorIndex: p.colorIndex,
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
    layout.value = pinNode(layout.value, id, x, y)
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
    layout.value = {
      ...cur,
      nodes: cur.nodes.map(n => (n.id === next.id ? { ...n, label: next.name } : n)),
    }
  }

  function toggleRole(id: string) {
    const cur = selectedRoleIds.value
    selectedRoleIds.value = cur.includes(id) ? cur.filter(x => x !== id) : [...cur, id]
  }

  function clearSelection() {
    selectedId.value = null
    neighbors.value = { nodes: new Set<string>(), edges: new Set<string>() }
  }

  /** 点击节点：先按共享件高亮 1 跳邻居，再向要一跳数据补齐并追加进布局继续迭代 */
  async function selectNode(id: string) {
    const near = expandNeighbors(layout.value, id, MAX_NEIGHBORS)
    const same = selectedId.value === id
    selectedId.value = id
    neighbors.value = { nodes: new Set(near.nodes), edges: new Set(near.edges) }
    if (same || expanding.value || hops.value >= MAX_HOPS) return

    expanding.value = true
    try {
      const next = hops.value + 1
      const part = await fetchRoles(next)
      appendGraph(part.entities, part.relations, id)
      hops.value = next
    } catch (e) {
      // 补齐失败只损失「多一跳」，已加载的图还在，不打断用户看当前内容
      logWarn('knowledge-graph', '邻居补齐失败', e)
    } finally {
      expanding.value = false
    }
  }

  /** 跨页聚焦（笺纸正文 chip）：实体不在当前子图时先补数据，再按正常点击路径选中 */
  async function focusEntity(id: string) {
    if (!entityById.value.has(id)) {
      try {
        const part = await fetchRoles(hops.value)
        appendGraph(part.entities, part.relations, id)
      } catch (e) {
        logWarn('knowledge-graph', '跨页聚焦的实体拉取失败', e)
        return
      }
    }
    if (entityById.value.has(id)) await selectNode(id)
  }

  async function load() {
    loading.value = true
    error.value = ''
    roleOfEntity.clear()
    try {
      if (!roles.value.length) {
        const res = await knowledgeGraphApi.roles()
        roles.value = res.roles
        selectedRoleIds.value = res.roles.map(r => r.id)
      }
      const part = await fetchRoles(1)
      resetGraph(part.entities, part.relations)
    } catch (e) {
      error.value = toFriendlyMessage(e, '知识图谱加载失败')
    } finally {
      loading.value = false
    }
  }

  return {
    layout,
    render,
    entityById,
    relationById,
    roles,
    selectedRoleIds,
    viewBox,
    loading,
    error,
    settling,
    expanding,
    overLimit,
    selectedId,
    neighbors,
    load,
    toggleRole,
    applyEntity,
    selectNode,
    focusEntity,
    clearSelection,
    pin,
    zoomAt,
    panBy,
    fitView,
    setViewportSize,
  }
}
