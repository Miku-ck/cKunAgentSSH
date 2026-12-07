/**
 * 知识图谱布局（shared/knowledge-graph-layout.ts）的行为契约。
 *
 * 钉的三件事：
 *  1. 确定性 —— 同一份输入必须逐位产出同样的坐标，否则渲染层每次打开面板都在跳，
 *     且布局回归无从断言。
 *  2. 不发散 —— 力导向最经典的失败是 NaN / Infinity / 永久振荡，单测必须在真实规模上
 *     跑完整轮迭代，而不是只跑一步看个形状。
 *  3. 不漏节点 —— 视口裁剪漏一个节点，用户看到的就是一条断边连到空气里。
 */
import { describe, expect, it } from 'vitest'
import {
  cullToViewport, expandNeighbors, initLayout, isSettled, layerByRole, pinNode, stepLayout,
  KG_LAYOUT_DEFAULTS,
  type KgEdge, type KgLayout, type KgNode,
} from './knowledge-graph-layout'

const GROUPS = ['ops', 'db', 'net']

function makeNodes(count: number): KgNode[] {
  return Array.from({ length: count }, (_, i) => ({
    id: `n${i}`,
    label: `节点 ${i}`,
    weight: 1 + (i % 5) * 0.5,
    group: GROUPS[i % GROUPS.length],
  }))
}

/** 主链 + 每 5 个一条跨链边：纯链会退化成一条直线，测不出斥力与弹簧的相互制衡 */
function makeEdges(count: number): KgEdge[] {
  const out: KgEdge[] = []
  for (let i = 0; i + 1 < count; i++) {
    out.push({ id: `e${i}`, source: `n${i}`, target: `n${i + 1}`, weight: 1 })
  }
  for (let i = 0; i + 5 < count; i += 5) {
    out.push({ id: `x${i}`, source: `n${i}`, target: `n${i + 5}`, weight: 0.5 })
  }
  return out
}

function maxDisplacement(layout: KgLayout): number {
  return layout.nodes.reduce((m, n) => Math.max(m, Math.hypot(n.vx, n.vy)), 0)
}

function allFinite(layout: KgLayout): boolean {
  return layout.nodes.every(n => [n.x, n.y, n.vx, n.vy].every(Number.isFinite))
}

describe('initLayout', () => {
  it('同一份输入两次调用，布局逐位相同（确定性）', () => {
    const nodes = makeNodes(40)
    const edges = makeEdges(40)
    expect(initLayout(nodes, edges)).toEqual(initLayout(nodes, edges))
  })

  it('不同 id 落到不同坐标（槽位互斥 + 抖动受限，任意两个节点都不重合）', () => {
    const layout = initLayout(makeNodes(120), makeEdges(120))
    const seen = new Set(layout.nodes.map(n => `${n.x},${n.y}`))
    expect(seen.size).toBe(120)
  })

  it('边原样保留，且返回对象与入参不共享引用（纯函数）', () => {
    const edges = makeEdges(10)
    const layout = initLayout(makeNodes(10), edges)
    expect(layout.edges).toEqual(edges)
    expect(layout.edges[0]).not.toBe(edges[0])
  })

  it('节点自带字段透传，初始状态是未钉住', () => {
    const layout = initLayout(makeNodes(3), [])
    expect(layout.nodes[0]).toMatchObject({ id: 'n0', label: '节点 0', weight: 1, group: 'ops' })
    expect(layout.nodes.every(n => n.pinned === false)).toBe(true)
  })

  it('空输入不崩：0 节点给出空布局', () => {
    const layout = initLayout([], [])
    expect(layout.nodes).toEqual([])
    expect(layout.edges).toEqual([])
    expect(layout.width).toBe(0)
    expect(layout.height).toBe(0)
  })
})

describe('stepLayout', () => {
  it('迭代收敛到 isSettled，且全程无 NaN / Infinity', () => {
    let cur = initLayout(makeNodes(60), makeEdges(60))
    expect(isSettled(cur)).toBe(false) // 初速度非 0：未迭代过的布局不能被误判为已收敛
    let settled = false
    for (let i = 0; i < 800 && !settled; i++) {
      cur = stepLayout(cur)
      expect(allFinite(cur)).toBe(true)
      settled = isSettled(cur)
    }
    expect(settled).toBe(true)
    expect(allFinite(cur)).toBe(true)
  })

  it('收敛是单调的：末段位移总和小于首段（没有永久振荡）', () => {
    let cur = initLayout(makeNodes(60), makeEdges(60))
    let head = 0
    let tail = 0
    const total = 400
    for (let i = 0; i < total; i++) {
      cur = stepLayout(cur)
      const sum = cur.nodes.reduce((s, n) => s + Math.hypot(n.vx, n.vy), 0)
      if (i < 20) head += sum
      if (i >= total - 20) tail += sum
    }
    expect(tail).toBeLessThan(head)
  })

  it('单步位移受 maxStep 约束（防炸开）', () => {
    const cur = stepLayout(initLayout(makeNodes(80), makeEdges(80)))
    expect(maxDisplacement(cur)).toBeLessThanOrEqual(KG_LAYOUT_DEFAULTS.maxStep + 1e-9)
  })

  it('不修改入参布局（纯函数）', () => {
    const before = initLayout(makeNodes(20), makeEdges(20))
    const snapshot = JSON.parse(JSON.stringify(before)) as KgLayout
    stepLayout(before)
    expect(before).toEqual(snapshot)
  })

  it('pinned 节点在迭代中不动，未钉住的节点照常移动', () => {
    let cur = initLayout(makeNodes(30), makeEdges(30))
    cur = pinNode(cur, 'n0', 1234, 5678)
    for (let i = 0; i < 50; i++) cur = stepLayout(cur)
    const pinned = cur.nodes.find(n => n.id === 'n0')
    expect(pinned).toMatchObject({ x: 1234, y: 5678, vx: 0, vy: 0, pinned: true })
    expect(maxDisplacement(cur)).toBeGreaterThan(0)
  })

  it('重合的两个节点被推开而不是产生 Infinity', () => {
    const base = initLayout(makeNodes(4), [])
    const nodes = base.nodes.map(n => ({ ...n, x: 10, y: 10 }))
    const cur = stepLayout({ ...base, nodes })
    expect(allFinite(cur)).toBe(true)
    const [a, b] = cur.nodes
    expect(Math.hypot(a.x - b.x, a.y - b.y)).toBeGreaterThan(0)
  })

  it('空布局不崩', () => {
    const cur = stepLayout(initLayout([], []))
    expect(cur.nodes).toEqual([])
    expect(isSettled(cur)).toBe(true)
  })
})

describe('isSettled', () => {
  it('epsilon 收紧后同样的布局变为未收敛', () => {
    let cur = initLayout(makeNodes(30), makeEdges(30))
    cur = stepLayout(cur)
    expect(isSettled(cur, 1e-6)).toBe(false)
  })
})

describe('expandNeighbors', () => {
  const layout = initLayout(makeNodes(10), makeEdges(10))

  it('1 跳 = 直接邻居，跳数记 1，关联边一并给出', () => {
    // n0 的邻居：n1（主链 e0）与 n5（跨链 x0），按权重降序 → n1 在前
    const r = expandNeighbors(layout, 'n0')
    expect(r.nodes).toEqual(['n1', 'n5'])
    expect(r.edges).toEqual(['e0', 'x0'])
    expect(r.hops).toEqual({ n1: 1, n5: 1 })
  })

  it('中间节点同时给出前后两个方向的邻居与跨链边', () => {
    const r = expandNeighbors(layout, 'n5')
    expect(r.nodes.sort()).toEqual(['n0', 'n4', 'n6'])
    expect(r.edges.sort()).toEqual(['e4', 'e5', 'x0'])
    expect(Object.values(r.hops).every(h => h === 1)).toBe(true)
  })

  it('不存在的 nodeId 返回空结果且不抛', () => {
    expect(expandNeighbors(layout, 'nope')).toEqual({ nodes: [], edges: [], hops: {} })
  })

  it('maxNeighbors 按权重降序截断，结果稳定', () => {
    const r = expandNeighbors(layout, 'n5', 1)
    expect(r.nodes).toHaveLength(1)
    expect(r.hops[r.nodes[0]]).toBe(1)
    expect(expandNeighbors(layout, 'n5', 1)).toEqual(r)
  })

  it('指向已裁剪节点的悬空边不产生邻居', () => {
    const dangling: KgLayout = {
      ...initLayout(makeNodes(3), []),
      edges: [{ id: 'd0', source: 'n0', target: 'ghost', weight: 1 }],
    }
    expect(expandNeighbors(dangling, 'n0')).toEqual({ nodes: [], edges: [], hops: {} })
  })
})

describe('cullToViewport', () => {
  it('矩形内的节点一个不少，边只保留两端都在矩形内的', () => {
    const layout = initLayout(makeNodes(200), makeEdges(200))
    const rect = { x: 100, y: 100, width: 300, height: 300 }
    const culled = cullToViewport(layout, rect)
    const expected = layout.nodes.filter(
      n => n.x >= rect.x && n.x <= rect.x + rect.width && n.y >= rect.y && n.y <= rect.y + rect.height,
    )
    expect(culled.nodes.map(n => n.id).sort()).toEqual(expected.map(n => n.id).sort())

    const kept = new Set(culled.nodes.map(n => n.id))
    expect(culled.edges.every(e => kept.has(e.source) && kept.has(e.target))).toBe(true)
    const dropped = layout.edges.filter(e => !(kept.has(e.source) && kept.has(e.target)))
    expect(culled.edges).toHaveLength(layout.edges.length - dropped.length)
  })

  it('边界上的节点算在矩形内（闭区间，宁多勿漏）', () => {
    const layout = initLayout(makeNodes(3), [])
    const pinned = pinNode(pinNode(layout, 'n0', 0, 0), 'n1', 100, 100)
    const culled = cullToViewport(pinned, { x: 0, y: 0, width: 100, height: 100 })
    expect(culled.nodes.map(n => n.id).sort()).toEqual(['n0', 'n1'])
  })

  it('裁剪不改世界坐标系的宽高，坐标也不变', () => {
    const layout = initLayout(makeNodes(50), makeEdges(50))
    const culled = cullToViewport(layout, { x: 0, y: 0, width: layout.width / 2, height: layout.height })
    expect(culled.width).toBe(layout.width)
    expect(culled.height).toBe(layout.height)
    expect(culled.nodes.length).toBeGreaterThan(0)
    expect(culled.nodes.length).toBeLessThan(layout.nodes.length)
    for (const n of culled.nodes) expect(n).toEqual(layout.nodes.find(o => o.id === n.id))
  })

  it('空布局与空矩形都不崩', () => {
    expect(cullToViewport(initLayout([], []), { x: 0, y: 0, width: 10, height: 10 }).nodes).toEqual([])
    expect(cullToViewport(initLayout(makeNodes(5), []), { x: 0, y: 0, width: 0, height: 0 }).nodes).toEqual([])
  })
})

describe('layerByRole', () => {
  const layout = initLayout(makeNodes(12), makeEdges(12))

  it('只留下 group 命中 roleIds 的节点与两端都在的边', () => {
    const r = layerByRole(layout, ['ops'])
    expect(r.nodes.every(n => n.group === 'ops')).toBe(true)
    expect(r.nodes).toHaveLength(4)
    const kept = new Set(r.nodes.map(n => n.id))
    expect(r.edges.every(e => kept.has(e.source) && kept.has(e.target))).toBe(true)
  })

  it('colorIndex 是 roleIds 的下标，同 roleId 多次调用档位不变', () => {
    const a = layerByRole(layout, ['ops', 'db', 'net'])
    const b = layerByRole(layout, ['ops', 'db', 'net'])
    expect(a.colorIndex).toEqual({ ops: 0, db: 1, net: 2 })
    expect(b.colorIndex).toEqual(a.colorIndex)
    // 过滤掉一部分角色后，剩下的角色档位不漂移
    expect(layerByRole(layout, ['ops']).colorIndex).toEqual({ ops: 0 })
  })

  it('空 roleIds 给出空布局与空调色板', () => {
    const r = layerByRole(layout, [])
    expect(r.nodes).toEqual([])
    expect(r.edges).toEqual([])
    expect(r.colorIndex).toEqual({})
  })
})

describe('pinNode', () => {
  it('钉住指定节点并清零速度，其余节点原样返回', () => {
    const layout = initLayout(makeNodes(5), makeEdges(5))
    const pinned = pinNode(layout, 'n2', 42, 43)
    expect(pinned.nodes.find(n => n.id === 'n2')).toMatchObject({ x: 42, y: 43, vx: 0, vy: 0, pinned: true })
    expect(pinned.nodes.filter(n => n.id !== 'n2')).toEqual(layout.nodes.filter(n => n.id !== 'n2'))
    expect(layout.nodes.find(n => n.id === 'n2')?.pinned).toBe(false) // 入参未被改写
  })

  it('节点不存在时原样返回且不抛', () => {
    const layout = initLayout(makeNodes(3), [])
    expect(pinNode(layout, 'nope', 1, 1)).toEqual(layout)
  })
})
