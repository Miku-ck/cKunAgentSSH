/**
 * 星图（分子群）几何核心的单测 —— 确定性、整球点云与簇心互斥口径在这里钉死。
 * 与 knowledge-radial-core.test.ts 同法：纯函数、无 DOM、无随机。
 */
import { describe, expect, it } from 'vitest'
import {
  depthFactor,
  labelWidthUnits,
  clampNudge,
  layoutMolecules,
  moleculeExtent,
  MOLECULE_BASE_RADIUS,
  projectWorld,
  rotatePoint,
  SCALE_FAR,
  SCALE_NEAR,
  SPHERE_CAM_GAP_RATIO,
  SPHERE_FOCAL_RATIO,
  starEdgeWidth,
  starNodeRadius,
  type StarNodeInput,
} from './knowledge-star-core'

/** 三个文件夹各带几篇笔记，另加未归档与游离节点 */
function fixture(): { nodes: StarNodeInput[]; keys: Map<string, string> } {
  const nodes: StarNodeInput[] = [
    { id: 'f1', weight: 3, hub: true },
    { id: 'f2', weight: 2, hub: true },
    { id: 'f3', weight: 1, hub: true },
    { id: 'd1', weight: 5 },
    { id: 'd2', weight: 2 },
    { id: 'd3', weight: 8 },
    { id: 'd4', weight: 1 },
    { id: 'd5', weight: 4 },
    { id: 'd6', weight: 1 },
    { id: 'd7', weight: 3 },
    { id: 'x1', weight: 1 },
  ]
  const keys = new Map<string, string>([
    ['f1', 'f1'], ['f2', 'f2'], ['f3', 'f3'],
    ['d1', 'f1'], ['d2', 'f1'], ['d3', 'f2'], ['d4', 'f2'], ['d5', 'f3'], ['d6', 'f3'],
    ['d7', ''], ['x1', ''],
  ])
  return { nodes, keys }
}

describe('layoutMolecules', () => {
  it('空输入给空布局，不给半个节点', () => {
    const out = layoutMolecules([], new Map())
    expect(out.clusterOf.size).toBe(0)
    expect(out.members.size).toBe(0)
    expect(out.clusters).toEqual([])
  })

  it('同一份输入永远产出同一组坐标（确定性硬要求）', () => {
    const a = fixture()
    const b = fixture()
    const first = layoutMolecules(a.nodes, a.keys)
    const second = layoutMolecules(b.nodes, b.keys)
    expect(first.clusters).toEqual(second.clusters)
    for (const [key, members] of first.members) {
      expect([...members.entries()]).toEqual([...second.members.get(key)!.entries()])
    }
    expect([...first.clusterOf.entries()].sort()).toEqual([...second.clusterOf.entries()].sort())
  })

  it('clusterOf 覆盖每个节点：登记了的给簇键，没登记的进空串簇', () => {
    const out = layoutMolecules(
      [{ id: 'a', weight: 1 }, { id: 'b', weight: 1 }],
      new Map([['a', 'k1']]),
    )
    expect(out.clusterOf.get('a')).toBe('k1')
    expect(out.clusterOf.get('b')).toBe('')
    expect([...out.members.keys()].sort()).toEqual(['', 'k1'])
  })

  it('成员点守恒：每个节点恰好一个点；簇心原子在原点，其余是单位向量', () => {
    const { nodes, keys } = fixture()
    const out = layoutMolecules(nodes, keys)
    let total = 0
    for (const members of out.members.values()) {
      total += members.size
      for (const p of members.values()) {
        expect(Math.hypot(p.x, p.y, p.z)).toBeLessThanOrEqual(1 + 1e-9)
      }
    }
    expect(total).toBe(nodes.length)
    // hub 排序后必然是簇内第 0 个 → 落局部原点
    for (const c of out.clusters) {
      const hub = nodes.find(n => n.hub && keys.get(n.id) === c.key)
      if (!hub) continue
      expect(out.members.get(c.key)!.get(hub.id), `${c.key} 的簇心没落在原点`)
        .toEqual({ x: 0, y: 0, z: 0 })
    }
    // 非簇心成员严格在单位球面上（整球点云，不是球面帽）
    const d1 = out.members.get('f1')!.get('d1')!
    expect(Math.hypot(d1.x, d1.y, d1.z)).toBeCloseTo(1, 9)
  })

  it('分子半径随成员数缓增：单原子取基础半径，同规模同半径', () => {
    const { nodes, keys } = fixture()
    const out = layoutMolecules(nodes, keys)
    const byKey = new Map(out.clusters.map(c => [c.key, c]))
    // f1/f2/f3 各 3 成员、空串簇 2 成员：半径只随规模走，同规模相等
    expect(byKey.get('f1')!.radius).toBeCloseTo(byKey.get('f2')!.radius, 9)
    expect(byKey.get('')!.radius).toBeLessThan(byKey.get('f2')!.radius)
    const single = layoutMolecules(
      [{ id: 's', weight: 1, hub: true }],
      new Map([['s', 's']]),
    )
    expect(single.clusters[0].radius).toBeCloseTo(MOLECULE_BASE_RADIUS, 9)
  })

  it('分子之间不重叠：簇心平面距 ≥ 两半径之和 + 空隙（末态互斥的收尾保证）', () => {
    const { nodes, keys } = fixture()
    const out = layoutMolecules(nodes, keys)
    for (let i = 0; i < out.clusters.length; i++) {
      for (let j = i + 1; j < out.clusters.length; j++) {
        const a = out.clusters[i]
        const b = out.clusters[j]
        const dist = Math.hypot(b.center.x - a.center.x, b.center.y - a.center.y)
        expect(dist, `分子 ${a.key} 与 ${b.key} 叠在一起`)
          .toBeGreaterThanOrEqual(a.radius + b.radius - 1e-6)
      }
    }
  })

  it('脏入参不炸：NaN/无穷权重、缺簇键，坐标全有限', () => {
    const nodes: StarNodeInput[] = [
      { id: 'a', weight: Number.NaN },
      { id: 'b', weight: 1 },
      { id: 'c', weight: Number.POSITIVE_INFINITY, hub: true },
    ]
    const out = layoutMolecules(nodes, new Map([['a', 'k1']]))
    expect(out.clusterOf.size).toBe(3)
    expect([...out.members.keys()].sort()).toEqual(['', 'k1'])
    for (const members of out.members.values()) {
      for (const p of members.values()) {
        expect(Number.isFinite(p.x) && Number.isFinite(p.y) && Number.isFinite(p.z)).toBe(true)
      }
    }
    for (const c of out.clusters) {
      expect(Number.isFinite(c.center.x) && Number.isFinite(c.center.y) && Number.isFinite(c.center.z)).toBe(true)
      expect(c.spinPhase).toBeGreaterThanOrEqual(0)
      expect(c.spinPhase).toBeLessThanOrEqual(Math.PI * 2 + 1e-9)
      expect(Math.abs(c.tilt)).toBeLessThanOrEqual(0.45 + 1e-9)
    }
  })

  it('只有一个分子时：簇心居中（xy 为 0），extent 就是它的半径', () => {
    const out = layoutMolecules(
      [{ id: 'f', weight: 1, hub: true }, { id: 'd', weight: 1 }],
      new Map([['f', 'f'], ['d', 'f']]),
    )
    expect(out.clusters).toHaveLength(1)
    expect(out.clusters[0].center.x).toBe(0)
    expect(out.clusters[0].center.y).toBe(0)
    expect(moleculeExtent(out)).toBeCloseTo(out.clusters[0].radius, 9)
  })

  it('规模压测档：60 分子 600 节点仍互斥、外接半径有限（渲染上限的同量级）', () => {
    const nodes: StarNodeInput[] = []
    const keys = new Map<string, string>()
    for (let i = 0; i < 600; i++) {
      const f = `f${i % 60}`
      nodes.push({ id: `d${i}`, weight: (i % 7) + 1 })
      keys.set(`d${i}`, f)
    }
    for (let i = 0; i < 60; i++) {
      nodes.push({ id: `f${i}`, weight: 10, hub: true })
      keys.set(`f${i}`, `f${i}`)
    }
    const out = layoutMolecules(nodes, keys)
    expect(out.clusters).toHaveLength(60)
    for (let i = 0; i < out.clusters.length; i++) {
      for (let j = i + 1; j < out.clusters.length; j++) {
        const a = out.clusters[i]
        const b = out.clusters[j]
        const dist = Math.hypot(b.center.x - a.center.x, b.center.y - a.center.y)
        // 大规模下松弛允许 1e-3 的收尾残差（平面上的一瞬间，肉眼不可见）
        expect(dist).toBeGreaterThanOrEqual(a.radius + b.radius - 1e-3)
      }
    }
    expect(Number.isFinite(moleculeExtent(out))).toBe(true)
  })
})

describe('clampNudge', () => {
  it('界内原样返回，零向量不动，z 恒归 0', () => {
    expect(clampNudge({ x: 3, y: -4, z: 9 }, 10)).toEqual({ x: 3, y: -4, z: 0 })
    expect(clampNudge({ x: 0, y: 0, z: 5 }, 2)).toEqual({ x: 0, y: 0, z: 0 })
  })

  it('界外收到 limit 且保持方向（长度恰为 limit）', () => {
    const out = clampNudge({ x: 6, y: 8, z: 0 }, 5)
    expect(Math.hypot(out.x, out.y)).toBeCloseTo(5, 9)
    expect(out.x / out.y).toBeCloseTo(6 / 8, 9)
  })

  it('limit=0 直接把偏移清零，不产生 NaN', () => {
    expect(clampNudge({ x: 2, y: 1, z: 0 }, 0)).toEqual({ x: 0, y: 0, z: 0 })
  })
})

describe('rotatePoint / projectWorld / depthFactor', () => {
  it('yaw=90° 把 (1,0,0) 转到正对相机 (0,0,-1)', () => {
    const p = rotatePoint({ x: 1, y: 0, z: 0 }, Math.PI / 2, 0)
    expect(p.x).toBeCloseTo(0, 9)
    expect(p.z).toBeCloseTo(-1, 9)
  })

  it('pitch=90° 把北极 (0,1,0) 转到背面 (0,0,1)', () => {
    const p = rotatePoint({ x: 0, y: 1, z: 0 }, 0, Math.PI / 2)
    expect(p.y).toBeCloseTo(0, 9)
    expect(p.z).toBeCloseTo(1, 9)
  })

  it('投影：y 翻转向下、scale 随深度单调递减且恒在 (0,1]', () => {
    const R = 400
    const near = projectWorld({ x: 0.6 * R, y: 0.8 * R, z: -0.55 * R }, R)
    const far = projectWorld({ x: 0.6 * R, y: 0.8 * R, z: 0.55 * R }, R)
    expect(far.scale).toBeLessThan(near.scale)
    expect(near.scale).toBeLessThanOrEqual(SCALE_NEAR)
    expect(far.scale).toBeGreaterThanOrEqual(SCALE_FAR)
    // 世界坐标先乘 scale 再翻转 y
    expect(near.x).toBeCloseTo(0.6 * R * near.scale, 6)
    expect(near.y).toBeCloseTo(-0.8 * R * near.scale, 6)
    // 深度恒正：gap > 0 兜底任何 z
    const deep = projectWorld({ x: 0, y: 0, z: -3 * R }, R)
    expect(deep.depth).toBeGreaterThan(0)
    expect(Number.isFinite(deep.scale)).toBe(true)
    // z 越小（越近）scale 越大
    const mid = projectWorld({ x: 0, y: 0, z: 0 }, R)
    expect(mid.scale).toBeGreaterThan(far.scale)
    expect(near.scale).toBeGreaterThan(mid.scale)
    // scale 理论式钉一遍：focal/(focal+gap·R+z)
    expect(mid.scale).toBeCloseTo(R * SPHERE_FOCAL_RATIO / (R * SPHERE_FOCAL_RATIO + R * SPHERE_CAM_GAP_RATIO), 9)
  })

  it('depthFactor：远端 0、近端 1，区间外钳住不给 NaN', () => {
    expect(depthFactor(SCALE_FAR)).toBeCloseTo(0, 9)
    expect(depthFactor(SCALE_NEAR)).toBeCloseTo(1, 9)
    expect(depthFactor(SCALE_FAR - 1)).toBe(0)
    expect(depthFactor(SCALE_NEAR + 1)).toBe(1)
    expect(depthFactor(Number.NaN)).toBe(0)
  })
})

describe('starNodeRadius / starEdgeWidth', () => {
  it('半径与边宽随权重单调不减，且钳在上下限内', () => {
    const radii = [1, 5, 20, 200].map(w => starNodeRadius(w))
    for (let i = 1; i < radii.length; i++) expect(radii[i]).toBeGreaterThanOrEqual(radii[i - 1])
    const widths = [0, 0.5, 3, 10].map(w => starEdgeWidth(w))
    for (let i = 1; i < widths.length; i++) expect(widths[i]).toBeGreaterThanOrEqual(widths[i - 1])
    expect(starNodeRadius(1, 1)).toBeCloseTo(6 + Math.log2(2) * 2.4, 9)
    expect(starNodeRadius(1e9, 1)).toBe(22)
    expect(starNodeRadius(Number.NaN, 1)).toBeCloseTo(starNodeRadius(1, 1), 9)
    expect(starNodeRadius(4, 2)).toBeCloseTo(starNodeRadius(4) * 2, 9)
    expect(starEdgeWidth(-3, 1)).toBeCloseTo(0.6, 9)
    expect(starEdgeWidth(1e9, 1)).toBe(2)
  })
})

describe('labelWidthUnits', () => {
  it('中日韩字符按 1em、其余按 0.6em 累加', () => {
    expect(labelWidthUnits('智能', 10)).toBeCloseTo(20, 9)
    expect(labelWidthUnits('AI', 10)).toBeCloseTo(12, 9)
    expect(labelWidthUnits('AI智能', 10)).toBeCloseTo(32, 9)
  })

  it('空串与脏字号给 0，不给 NaN', () => {
    expect(labelWidthUnits('', 10)).toBe(0)
    expect(labelWidthUnits('智能', Number.NaN)).toBe(0)
    expect(labelWidthUnits('智能', -3)).toBe(0)
  })
})
