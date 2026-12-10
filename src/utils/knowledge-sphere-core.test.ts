import { describe, expect, it } from 'vitest'
import {
  depthFactor,
  fibonacciSphere,
  parseColor,
  projectPoint,
  rotatePoint,
  SCALE_FAR,
  SCALE_NEAR,
  sphereEdgeWidth,
  sphereNodeRadius,
} from './knowledge-sphere-core'

const len = (p: { x: number; y: number; z: number }) => Math.hypot(p.x, p.y, p.z)

describe('fibonacciSphere', () => {
  it('所有点落在球面上（模长恒等于半径）', () => {
    const pts = fibonacciSphere(600, 42)
    expect(pts.length).toBe(600)
    for (const p of pts) expect(len(p)).toBeCloseTo(42, 9)
  })

  it('确定性：同一份入参两次调用逐位相同（不用随机数）', () => {
    expect(fibonacciSphere(50, 10)).toEqual(fibonacciSphere(50, 10))
  })

  it('单点落在北极，脏入参返回空数组', () => {
    const one = fibonacciSphere(1, 5)
    expect(one).toEqual([{ x: 0, y: 5, z: 0 }])
    expect(fibonacciSphere(0, 5)).toEqual([])
    expect(fibonacciSphere(10, -1)).toEqual([])
    expect(fibonacciSphere(10, Number.NaN)).toEqual([])
  })
})

describe('rotatePoint', () => {
  it('绕 Y 轴 90°：右手系 (1,0,0) → (0,0,-1)', () => {
    const r = rotatePoint({ x: 1, y: 0, z: 0 }, Math.PI / 2, 0)
    expect(r.x).toBeCloseTo(0, 9)
    expect(r.y).toBeCloseTo(0, 9)
    expect(r.z).toBeCloseTo(-1, 9)
  })

  it('旋转保长：任意角度不改变模长', () => {
    const p = { x: 3, y: -4, z: 12 }
    for (const yaw of [0.3, 2.1, -4.9]) {
      for (const pitch of [-1.2, 0, 0.87]) {
        expect(len(rotatePoint(p, yaw, pitch))).toBeCloseTo(len(p), 9)
      }
    }
  })
})

describe('projectPoint', () => {
  it('近大远小：z 小的点 scale 更大、depth 更小', () => {
    const R = 100
    const near = projectPoint({ x: 0, y: 0, z: -R }, R, 0, 0)
    const far = projectPoint({ x: 0, y: 0, z: R }, R, 0, 0)
    expect(near.scale).toBeGreaterThan(far.scale)
    expect(near.depth).toBeLessThan(far.depth)
    expect(near.scale).toBeCloseTo(SCALE_NEAR, 9)
    expect(far.scale).toBeCloseTo(SCALE_FAR, 9)
  })

  it('y 翻转、中心对齐：x/y 按 scale 缩放后映到 (cx, cy)', () => {
    const R = 100
    const p = projectPoint({ x: R, y: R, z: 0 }, R, 200, 100)
    const s = p.scale
    expect(p.sx).toBeCloseTo(200 + R * s, 9)
    expect(p.sy).toBeCloseTo(100 - R * s, 9)
  })
})

describe('depthFactor', () => {
  it('理论区间两端归一为 0 / 1，区间外钳回', () => {
    expect(depthFactor(SCALE_FAR)).toBeCloseTo(0, 9)
    expect(depthFactor(SCALE_NEAR)).toBeCloseTo(1, 9)
    expect(depthFactor(SCALE_NEAR * 2)).toBe(1)
    expect(depthFactor(SCALE_FAR / 2)).toBe(0)
  })
})

describe('sphereNodeRadius / sphereEdgeWidth', () => {
  it('权重越大半径/边宽单调不减', () => {
    const radii = [1, 5, 20, 200].map(w => sphereNodeRadius(w))
    const widths = [0, 0.5, 3, 10].map(w => sphereEdgeWidth(w))
    expect([...radii].sort((a, b) => a - b)).toEqual(radii)
    expect([...widths].sort((a, b) => a - b)).toEqual(widths)
  })

  it('钳制上下限并乘显示系数', () => {
    expect(sphereNodeRadius(1, 1)).toBeCloseTo(6 + Math.log2(2) * 2.4, 9)
    expect(sphereNodeRadius(1e9, 1)).toBe(22)
    expect(sphereNodeRadius(Number.NaN, 1)).toBeCloseTo(sphereNodeRadius(1, 1), 9)
    expect(sphereNodeRadius(4, 2)).toBeCloseTo(sphereNodeRadius(4) * 2, 9)
    expect(sphereEdgeWidth(-3, 1)).toBeCloseTo(0.6, 9)
    expect(sphereEdgeWidth(1e9, 1)).toBe(2)
  })
})

describe('parseColor', () => {
  it('hex / rgb() 都能解析成同一组通道值', () => {
    expect(parseColor('#0078d4')).toEqual([0, 120, 212])
    expect(parseColor('rgb(0, 120, 212)')).toEqual([0, 120, 212])
    expect(parseColor('rgba(1, 2, 3, 0.5)')).toEqual([1, 2, 3])
  })

  it('无法解析的串返回 null，不猜', () => {
    expect(parseColor('')).toBeNull()
    expect(parseColor('var(--accent-primary)')).toBeNull()
    expect(parseColor('#12345')).toBeNull()
    expect(parseColor('rgb(300, 0, 0)')).toBeNull()
  })
})
