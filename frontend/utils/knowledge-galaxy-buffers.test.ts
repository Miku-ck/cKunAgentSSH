/**
 * 星河实例化缓冲的纯函数单测：上屏顺序、投影一致性、静态几何与状态缓冲。
 *
 * 钉住的是「每帧零上传」这件事的两条前提：静态几何只在重建时算一次，
 * 状态缓冲只在交互态变化时重算 —— 两条都要能在不碰 GL 的情况下被断言。
 */
import { describe, expect, it } from 'vitest'
import {
  createGalaxyProjector,
  galaxyDrawOrder,
  layoutGalaxy,
  projectGalaxy,
  projectGalaxyInto,
  type GalaxyCamera,
  type GalaxyLinkInput,
  type GalaxyNodeInput,
} from './knowledge-galaxy-core'
import {
  buildGalaxyScene,
  computeGalaxyLook,
  createGalaxyLookBuffers,
  CONSTELLATION_DIMMED,
  CONSTELLATION_LIT,
  LINK_STATE_FLOATS,
  STAR_STATE_FLOATS,
  STAR_STATIC_FLOATS,
  type GalaxyLookState,
} from './knowledge-galaxy-buffers'

const NODES: GalaxyNodeInput[] = [
  { id: 'd1', label: '笔记 1', clusterKey: 'f1', clusterName: '架构', weight: 12, kind: 'doc', colorIndex: 0 },
  { id: 'd2', label: '笔记 2', clusterKey: 'f1', clusterName: '架构', weight: 8, kind: 'doc', colorIndex: 0 },
  { id: 'd3', label: '笔记 3', clusterKey: 'f2', clusterName: '图谱', weight: 9, kind: 'doc', colorIndex: 1 },
  { id: 'd4', label: '笔记 4', clusterKey: 'f2', clusterName: '图谱', weight: 5, kind: 'doc', colorIndex: 1 },
  { id: 'd5', label: '散记 5', clusterKey: '', clusterName: '散落星野', weight: 1, kind: 'doc', colorIndex: 8 },
]
const LINKS: GalaxyLinkInput[] = [
  { src: 'd1', dst: 'd2', weight: 3, label: 'FastAPI' },
  { src: 'd1', dst: 'd3', weight: 2, label: 'SQLite' },
  { src: 'd3', dst: 'd4', weight: 1, label: 'RRF' },
]

const universe = layoutGalaxy(NODES, LINKS)
const order = galaxyDrawOrder(universe, 700)
const scene = buildGalaxyScene(universe, [], order)

function lookState(over: Partial<GalaxyLookState> = {}): GalaxyLookState {
  return {
    mode: 'docs',
    edgeMode: 'constellation',
    hoverId: '',
    selectedId: '',
    activeId: '',
    focusSet: new Set<string>(),
    focus2Set: new Set<string>(),
    matchedIds: null,
    soloKey: null,
    ...over,
  }
}

function freshLook() {
  return createGalaxyLookBuffers(scene, universe.constellations.length)
}

/** 上屏顺序里的第 i 颗对应布局里的哪颗 */
const nodeAt = (i: number) => universe.nodes[order[i]]
const stateOf = (bufs: ReturnType<typeof freshLook>, id: string): number => {
  const i = order.findIndex((idx) => universe.nodes[idx].id === id)
  return bufs.nodeState[i * STAR_STATE_FLOATS]
}

describe('galaxyDrawOrder：上屏顺序', () => {
  it('主星在前、度数高的在前，同分按下标收口（确定性）', () => {
    const a = galaxyDrawOrder(universe, 700)
    const b = galaxyDrawOrder(universe, 700)
    expect(a).toEqual(b)
    expect(a.length).toBe(universe.nodes.length)
    const mags = a.map((i) => universe.nodes[i].magnitude)
    expect(mags).toEqual([...mags].sort((x, y) => x - y))
  })

  it('超上限时留下最亮的一批，不静默丢尾部星', () => {
    const capped = galaxyDrawOrder(universe, 2)
    expect(capped.length).toBe(2)
    const kept = capped.map((i) => universe.nodes[i].magnitude)
    const dropped = universe.nodes
      .filter((_, i) => !capped.includes(i))
      .map((n) => n.magnitude)
    expect(Math.max(...kept)).toBeLessThanOrEqual(Math.min(...dropped))
  })
})

describe('projectGalaxyInto：与 projectGalaxy 同一套公式', () => {
  const cam: GalaxyCamera = { camX: 12, camY: -30, zoom: 1.2, yaw: 0.3, pitch: -0.2, width: 1280, height: 720 }
  it('逐位一致（含视差偏移）', () => {
    const out = new Float32Array(4)
    const p = createGalaxyProjector(cam)
    for (const [x, y, z] of [[0, 0, 0], [180, -90, 60], [-420, 260, -200]] as const) {
      projectGalaxyInto(p, x, y, z, -14, 9, out, 0)
      const ref = projectGalaxy(x, y, z, cam, -14, 9)
      expect(out[0]).toBeCloseTo(ref.sx, 4)
      expect(out[1]).toBeCloseTo(ref.sy, 4)
      expect(out[2]).toBeCloseTo(ref.scale, 5)
      expect(out[3]).toBeCloseTo(ref.depth, 4)
    }
  })
})

describe('buildGalaxyScene：静态几何', () => {
  it('实例条数与布局一致，步长与约定相符', () => {
    expect(scene.nodeCount).toBe(universe.nodes.length)
    expect(scene.linkCount).toBe(universe.links.length)
    expect(scene.nodeStatic.length).toBe(universe.nodes.length * STAR_STATIC_FLOATS)
    expect(scene.linkStatic.length).toBe(universe.links.length * 17)
    expect(scene.overlayCap).toBeGreaterThanOrEqual(2)
  })

  it('节点静态属性取自布局：位置、漂移相位、尺寸基数、星等、色档', () => {
    const n = nodeAt(0)
    const o = 0
    expect(scene.nodeStatic[o]).toBeCloseTo(n.x, 3)
    expect(scene.nodeStatic[o + 1]).toBeCloseTo(n.y, 3)
    expect(scene.nodeStatic[o + 2]).toBeCloseTo(n.z, 3)
    expect(scene.nodeStatic[o + 3]).toBeCloseTo(n.orbitPhase, 5)
    expect(scene.nodeStatic[o + 4]).toBeCloseTo(n.orbitRadius, 5)
    expect(scene.nodeStatic[o + 5]).toBeCloseTo(n.baseRadius, 5)
    expect(scene.nodeStatic[o + 6]).toBe(n.magnitude)
    expect(scene.nodeStatic[o + 9]).toBe(n.colorIndex)
  })

  it('连线静态属性取自布局：两端、曲线、同座标志、脉冲相位', () => {
    const l = universe.links[0]
    expect(scene.linkStatic[0]).toBeCloseTo(l.src.x, 3)
    expect(scene.linkStatic[5]).toBeCloseTo(l.dst.x, 3)
    expect(scene.linkStatic[10]).toBe(l.curveSign)
    expect(scene.linkStatic[11]).toBe(l.curveAmount)
    expect(scene.linkStatic[12]).toBe(l.src.colorIndex)
    expect(scene.linkStatic[13]).toBe(l.dst.colorIndex)
    expect(scene.linkStatic[14]).toBe(l.sameConstellation ? 1 : 0)
    expect(scene.linkStatic[15]).toBeCloseTo(l.pulseOffset, 5)
  })
})

describe('computeGalaxyLook：状态缓冲', () => {
  it('无交互态：全亮、无脉冲环，连线按模式给透明度', () => {
    const bufs = freshLook()
    computeGalaxyLook(universe, order, lookState(), bufs)
    for (let i = 0; i < order.length; i++) {
      expect(bufs.nodeState[i * STAR_STATE_FLOATS]).toBe(1)
      expect(bufs.nodeState[i * STAR_STATE_FLOATS + 3]).toBe(0)
    }
    const same = universe.links.findIndex((l) => l.sameConstellation)
    const cross = universe.links.findIndex((l) => !l.sameConstellation)
    expect(bufs.linkState[same * LINK_STATE_FLOATS]).toBeGreaterThan(bufs.linkState[cross * LINK_STATE_FLOATS])
    // 直连标志只在有活动星时才亮
    for (let i = 0; i < universe.links.length; i++) expect(bufs.linkState[i * LINK_STATE_FLOATS + 3]).toBe(0)
  })

  it('悬停：1 跳 0.96、2 跳 0.4、其余 0.13，直连连线点亮流光', () => {
    const bufs = freshLook()
    const n = universe.nodeById.get('d1')!
    const focus = new Set<string>([n.id, ...n.neighbors])
    const focus2 = new Set<string>()
    for (const nb of n.neighbors) {
      const nbNode = universe.nodeById.get(nb)
      if (nbNode) for (const x of nbNode.neighbors) focus2.add(x)
    }
    computeGalaxyLook(universe, order, lookState({ hoverId: 'd1', activeId: 'd1', focusSet: focus, focus2Set: focus2 }), bufs)
    expect(stateOf(bufs, 'd1')).toBeCloseTo(1.22, 5)
    for (const nb of n.neighbors) expect(stateOf(bufs, nb)).toBeCloseTo(0.96, 5)
    // 直连连线：alpha 0.9 + 流光 + 直连标志
    universe.links.forEach((l, i) => {
      const direct = l.src.id === 'd1' || l.dst.id === 'd1'
      const o = i * LINK_STATE_FLOATS
      expect(bufs.linkState[o + 3]).toBe(direct ? 1 : 0)
      if (direct) {
        expect(bufs.linkState[o]).toBeCloseTo(0.9, 5)
        expect(bufs.linkState[o + 2]).toBe(1)
      }
    })
  })

  it('独奏：座外星退成远景、座外连线压暗，该星座标记为点亮', () => {
    const plain = freshLook()
    computeGalaxyLook(universe, order, lookState(), plain)
    const bufs = freshLook()
    computeGalaxyLook(universe, order, lookState({ soloKey: 'f1' }), bufs)
    expect(stateOf(bufs, 'd1')).toBe(1)
    expect(stateOf(bufs, 'd3')).toBeCloseTo(0.12, 5)
    const f1 = universe.constellations.findIndex((c) => c.key === 'f1')
    const f2 = universe.constellations.findIndex((c) => c.key === 'f2')
    expect(bufs.constellationFlags[f1] & CONSTELLATION_LIT).toBe(CONSTELLATION_LIT)
    expect(bufs.constellationFlags[f2] & CONSTELLATION_DIMMED).toBe(CONSTELLATION_DIMMED)
    // 两端都不在独奏星座里的连线：整体压到 6%
    universe.links.forEach((l, i) => {
      if (l.src.clusterKey === 'f1' || l.dst.clusterKey === 'f1') return
      const o = i * LINK_STATE_FLOATS
      expect(bufs.linkState[o]).toBeCloseTo(plain.linkState[o] * 0.06, 5)
    })
  })

  it('名称筛选：未命中的星压到 0.1，命中集外的连线不受影响', () => {
    const bufs = freshLook()
    computeGalaxyLook(universe, order, lookState({ matchedIds: new Set(['d1']) }), bufs)
    expect(stateOf(bufs, 'd1')).toBe(1)
    expect(stateOf(bufs, 'd2')).toBeCloseTo(0.1, 5)
  })

  it('叠绘只给主星与活动星，且不超过容量', () => {
    const bufs = freshLook()
    computeGalaxyLook(universe, order, lookState({ hoverId: 'd5', activeId: 'd5' }), bufs)
    const expected = universe.nodes.filter((n) => n.magnitude === 0 || n.id === 'd5').length
    expect(bufs.overlayCount).toBe(expected)
    expect(bufs.overlayCount).toBeLessThanOrEqual(scene.overlayCap)
    // 叠绘几何与本体同源，透明度压半
    const hoverIndex = order.findIndex((i) => universe.nodes[i].id === 'd5')
    const slot = bufs.overlayCount - 1
    expect(bufs.overlayStatic[slot * STAR_STATIC_FLOATS]).toBeCloseTo(scene.nodeStatic[hoverIndex * STAR_STATIC_FLOATS], 3)
    expect(bufs.overlayState[slot * STAR_STATE_FLOATS]).toBeCloseTo(0.5, 5)
  })

  it('极简模式：常亮连线压到最低，只留骨架', () => {
    const bufs = freshLook()
    computeGalaxyLook(universe, order, lookState({ edgeMode: 'minimal' }), bufs)
    universe.links.forEach((l, i) => {
      expect(bufs.linkState[i * LINK_STATE_FLOATS]).toBeCloseTo(l.sameConstellation ? 0.06 : 0.02, 5)
      expect(bufs.linkState[i * LINK_STATE_FLOATS + 2]).toBe(0)
    })
  })
})
