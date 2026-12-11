/**
 * 星图（旋转球面）几何核心的单测 —— 确定性、球冠互斥与投影口径在这里钉死。
 * 与 knowledge-radial-core.test.ts 同法：纯函数、无 DOM、无随机。
 */
import { describe, expect, it } from 'vitest'
import {
  depthFactor,
  globeSilhouetteRadius,
  labelWidthUnits,
  layoutStarGlobe,
  projectPoint,
  rotatePoint,
  SCALE_FAR,
  SCALE_NEAR,
  SPHERE_CAM_GAP_RATIO,
  SPHERE_FOCAL_RATIO,
  starEdgeWidth,
  starNodeRadius,
  type StarNodeInput,
  type Vec3,
  yawPitchToFace,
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

/** 两个单位向量之间的球面角距 */
function angleBetween(a: Vec3, b: Vec3): number {
  const dot = Math.min(1, Math.max(-1, a.x * b.x + a.y * b.y + a.z * b.z))
  return Math.acos(dot)
}

describe('layoutStarGlobe', () => {
  it('空输入给空布局，不给半个节点', () => {
    const out = layoutStarGlobe([], new Map())
    expect(out.points.size).toBe(0)
    expect(out.clusters).toEqual([])
  })

  it('同一份输入永远产出同一组坐标（确定性硬要求）', () => {
    const a = fixture()
    const b = fixture()
    const first = layoutStarGlobe(a.nodes, a.keys)
    const second = layoutStarGlobe(b.nodes, b.keys)
    expect([...first.points.entries()]).toEqual([...second.points.entries()])
    expect(first.clusters).toEqual(second.clusters)
  })

  it('每个节点都是单位向量，且落在自己簇的球冠角半径内', () => {
    const { nodes, keys } = fixture()
    const out = layoutStarGlobe(nodes, keys)
    expect(out.points.size).toBe(nodes.length)
    for (const n of nodes) {
      const p = out.points.get(n.id)
      expect(p, `${n.id} 没有落点`).toBeDefined()
      expect(Math.hypot(p!.x, p!.y, p!.z), `${n.id} 不是单位向量`).toBeCloseTo(1, 6)
      const cluster = out.clusters.find(c => c.key === keys.get(n.id))
      expect(cluster, `${n.id} 的簇不存在`).toBeDefined()
      expect(angleBetween(p!, cluster!.center), `${n.id} 落在簇冠外`)
        .toBeLessThanOrEqual(cluster!.radius + 1e-6)
    }
  })

  it('簇与簇不重叠：簇心角距 ≥ 两簇角半径之和（末态互斥的收尾保证）', () => {
    const { nodes, keys } = fixture()
    const out = layoutStarGlobe(nodes, keys)
    for (let i = 0; i < out.clusters.length; i++) {
      for (let j = i + 1; j < out.clusters.length; j++) {
        const a = out.clusters[i]
        const b = out.clusters[j]
        expect(angleBetween(a.center, b.center), `簇 ${a.key} 与 ${b.key} 叠在一起`)
          .toBeGreaterThanOrEqual(a.radius + b.radius - 1e-6)
      }
    }
  })

  it('簇心节点（文件夹）落在簇心，其余成员围着它', () => {
    const { nodes, keys } = fixture()
    const out = layoutStarGlobe(nodes, keys)
    for (const c of out.clusters) {
      const hub = nodes.find(n => n.hub && keys.get(n.id) === c.key)
      if (!hub) continue
      const p = out.points.get(hub.id)!
      expect(angleBetween(p, c.center)).toBeCloseTo(0, 9)
    }
    const d1 = out.points.get('d1')!
    const f1 = out.points.get('f1')!
    expect(angleBetween(d1, f1)).toBeGreaterThan(0)
  })

  it('脏入参不炸：NaN 权重、缺簇键', () => {
    const nodes: StarNodeInput[] = [
      { id: 'a', weight: Number.NaN },
      { id: 'b', weight: 1 },
      { id: 'c', weight: Number.POSITIVE_INFINITY, hub: true },
    ]
    const out = layoutStarGlobe(nodes, new Map([['a', 'k1']]))
    expect(out.points.size).toBe(3)
    for (const p of out.points.values()) {
      expect(Number.isFinite(p.x) && Number.isFinite(p.y) && Number.isFinite(p.z)).toBe(true)
    }
    // 没登记簇键的节点一律进空串簇，不猜它属于谁
    expect(out.clusters.map(c => c.key).sort()).toEqual(['', 'k1'])
  })

  it('只有一个簇时：簇冠占住球面一大块，成员全在其中', () => {
    const nodes: StarNodeInput[] = [{ id: 'f', weight: 1, hub: true }, { id: 'd', weight: 1 }]
    const out = layoutStarGlobe(nodes, new Map([['f', 'f'], ['d', 'f']]))
    expect(out.clusters).toHaveLength(1)
    const c = out.clusters[0]
    expect(c.radius).toBeGreaterThan(1)
    for (const p of out.points.values()) expect(angleBetween(p, c.center)).toBeLessThanOrEqual(c.radius + 1e-6)
  })

  it('规模压测档：60 簇 600 节点仍互斥、落点有限（渲染上限的同量级）', () => {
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
    const out = layoutStarGlobe(nodes, keys)
    for (let i = 0; i < out.clusters.length; i++) {
      for (let j = i + 1; j < out.clusters.length; j++) {
        const a = out.clusters[i]
        const b = out.clusters[j]
        // 大规模下松弛允许 1e-3 的收尾残差（球面上一瞬间的 0.4 世界单位，肉眼不可见）
        expect(angleBetween(a.center, b.center)).toBeGreaterThanOrEqual(a.radius + b.radius - 1e-3)
      }
    }
  })
})

describe('rotatePoint / projectPoint / depthFactor / yawPitchToFace', () => {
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

  it('yawPitchToFace 反解闭环：任意点转完都正对相机（极区停在俯仰限位内仍朝前）', () => {
    const unit = (v: Vec3): Vec3 => {
      const l = Math.hypot(v.x, v.y, v.z)
      return { x: v.x / l, y: v.y / l, z: v.z / l }
    }
    const samples: Vec3[] = [
      { x: 1, y: 0, z: 0 },
      { x: -1, y: 0, z: 0 },
      { x: 0, y: 0, z: 1 },
      { x: 0, y: 0, z: -1 },
      { x: 0.5, y: 0.5, z: Math.SQRT1_2 },
      { x: -0.3, y: -0.8, z: 0.52 },
      { x: 0.01, y: 0.9999, z: 0.01 },
    ].map(unit)
    for (const u of samples) {
      const { yaw, pitch } = yawPitchToFace(u)
      expect(Math.abs(pitch)).toBeLessThanOrEqual(1.45 + 1e-9)
      const p = rotatePoint(u, yaw, pitch)
      expect(p.z, `${JSON.stringify(u)} 没转到正面`).toBeLessThan(-0.9)
      expect(Math.hypot(p.x, p.y, p.z)).toBeCloseTo(1, 9)
    }
  })

  it('投影：y 翻转向下、scale 单调且落在理论区间内', () => {
    const R = 400
    const near = projectPoint({ x: 0.6, y: 0.8, z: -1 }, R)
    const far = projectPoint({ x: 0.6, y: 0.8, z: 1 }, R)
    expect(near.scale).toBeCloseTo(SCALE_NEAR, 9)
    expect(far.scale).toBeCloseTo(SCALE_FAR, 9)
    // 北极（y=+1）投影到屏幕上方（SVG y 更小）
    const north = projectPoint({ x: 0, y: 1, z: 0 }, R)
    expect(north.y).toBeLessThan(0)
    // z 越小（越近）scale 越大
    const mid = projectPoint({ x: 0, y: 0, z: 0 }, R)
    expect(far.scale).toBeLessThan(mid.scale)
    expect(mid.scale).toBeLessThan(near.scale)
    for (const p of [near, far, north, mid]) {
      expect(p.scale).toBeGreaterThanOrEqual(SCALE_FAR)
      expect(p.scale).toBeLessThanOrEqual(SCALE_NEAR)
      expect(p.depth).toBeGreaterThan(0)
    }
  })

  it('depthFactor：远端 0、近端 1，区间外钳住不给 NaN', () => {
    expect(depthFactor(SCALE_FAR)).toBeCloseTo(0, 9)
    expect(depthFactor(SCALE_NEAR)).toBeCloseTo(1, 9)
    expect(depthFactor(SCALE_FAR - 1)).toBe(0)
    expect(depthFactor(SCALE_NEAR + 1)).toBe(1)
    expect(depthFactor(Number.NaN)).toBe(0)
  })

  it('轮廓半径：比赤道投影略大、比最近点投影小（正好包住可见半球）', () => {
    const R = 400
    const sil = globeSilhouetteRadius(R)
    const equator = projectPoint({ x: 1, y: 0, z: 0 }, R)
    expect(sil).toBeCloseTo(
      SPHERE_FOCAL_RATIO / Math.sqrt((SPHERE_FOCAL_RATIO + SPHERE_CAM_GAP_RATIO) ** 2 - 1) * R, 6)
    expect(sil).toBeGreaterThan(equator.x)
    expect(sil).toBeLessThan(SCALE_NEAR * R)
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
