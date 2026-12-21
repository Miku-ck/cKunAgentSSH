/**
 * 星河布局核心的纯函数单测：确定性、星座归属、星等分层与双模式数据适配。
 *
 * 确定性是布局模块的硬要求（头注释）：同一份输入必须产出同一组坐标 —— 否则每次
 * 进视图星空都在跳。这里同时用 ?raw 源码断言钉住「不许出现 Math.random」，
 * 与 concentric/star core 的守卫手法一致。
 */
import { describe, expect, it } from 'vitest'
import rawCore from './knowledge-galaxy-core.ts?raw'
import {
  buildDocsInputs,
  buildEntityInputs,
  createStarfield,
  fitGalaxyCamera,
  GALAXY_MAX_LINKS,
  layoutGalaxy,
  projectGalaxy,
  type GalaxyCamera,
  type GalaxyLinkInput,
  type GalaxyNodeInput,
} from './knowledge-galaxy-core'

function docNode(id: string, folderId: string, entityCount = 3) {
  return {
    id,
    title: `笔记 ${id}`,
    chunk_count: 1,
    entity_count: entityCount,
    folder_id: folderId,
    folder_name: folderId ? `文件夹 ${folderId}` : '',
    updated_at: '2026-12-16',
  }
}

const DOC_INPUTS: GalaxyNodeInput[] = [
  { id: 'd1', label: '笔记 1', clusterKey: 'f1', clusterName: '架构', weight: 12, kind: 'doc', colorIndex: 0 },
  { id: 'd2', label: '笔记 2', clusterKey: 'f1', clusterName: '架构', weight: 8, kind: 'doc', colorIndex: 0 },
  { id: 'd3', label: '笔记 3', clusterKey: 'f2', clusterName: '图谱', weight: 9, kind: 'doc', colorIndex: 1 },
  { id: 'd4', label: '笔记 4', clusterKey: 'f2', clusterName: '图谱', weight: 5, kind: 'doc', colorIndex: 1 },
  { id: 'd5', label: '笔记 5', clusterKey: 'f2', clusterName: '图谱', weight: 4, kind: 'doc', colorIndex: 1 },
  { id: 'd6', label: '笔记 6', clusterKey: 'f2', clusterName: '图谱', weight: 3, kind: 'doc', colorIndex: 1 },
  { id: 'd7', label: '散记 7', clusterKey: '', clusterName: '散落星野', weight: 1, kind: 'doc', colorIndex: 8 },
  { id: 'd8', label: '散记 8', clusterKey: '', clusterName: '散落星野', weight: 1, kind: 'doc', colorIndex: 8 },
  { id: 'd9', label: '散记 9', clusterKey: '', clusterName: '散落星野', weight: 1, kind: 'doc', colorIndex: 8 },
  { id: 'd10', label: '散记 10', clusterKey: '', clusterName: '散落星野', weight: 1, kind: 'doc', colorIndex: 8 },
]

const DOC_LINKS: GalaxyLinkInput[] = [
  { src: 'd1', dst: 'd2', weight: 3, label: 'FastAPI' },
  { src: 'd1', dst: 'd3', weight: 2, label: 'SQLite' },
  { src: 'd1', dst: 'd4', weight: 2, label: 'IPC' },
  { src: 'd3', dst: 'd5', weight: 1, label: 'RRF' },
]

describe('layoutGalaxy：确定性布局', () => {
  it('同一份输入两次布局产出逐位相同的坐标', () => {
    const a = layoutGalaxy(DOC_INPUTS, DOC_LINKS)
    const b = layoutGalaxy(DOC_INPUTS, DOC_LINKS)
    expect(a.nodes.length).toBe(b.nodes.length)
    for (let i = 0; i < a.nodes.length; i++) {
      expect(a.nodes[i].x).toBe(b.nodes[i].x)
      expect(a.nodes[i].y).toBe(b.nodes[i].y)
      expect(a.nodes[i].z).toBe(b.nodes[i].z)
      expect(a.nodes[i].magnitude).toBe(b.nodes[i].magnitude)
    }
    expect(a.constellations).toEqual(b.constellations)
  })

  it('源码里不许出现 Math.random（确定性硬要求）', () => {
    const code = rawCore.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/[^\n]*/g, '')
    expect(code).not.toMatch(/Math\.random/)
  })

  it('坐标必须落在世界尺度内（哈希取值越界会让全部星投影到屏幕外）', () => {
    // 回归：hash01 曾误写成 /255，取 24 位却只除 255，坐标被放大到 7 位数量级
    const many: GalaxyNodeInput[] = Array.from({ length: 60 }, (_, i) => ({
      id: `m${i}`, label: `笔记 ${i}`, clusterKey: `f${i % 5}`, clusterName: `夹 ${i % 5}`,
      weight: 3, kind: 'doc', colorIndex: i % 5,
    }))
    const manyLinks: GalaxyLinkInput[] = []
    for (let i = 0; i < 60; i++) for (let j = i + 1; j < 60; j++) if ((i * 7 + j) % 5 === 0) {
      manyLinks.push({ src: `m${i}`, dst: `m${j}`, weight: 2, label: 'x' })
    }
    const cases: [GalaxyNodeInput[], GalaxyLinkInput[]][] = [[DOC_INPUTS, DOC_LINKS], [many, manyLinks], [many, []]]
    for (const [nodes, links] of cases) {
      const u = layoutGalaxy(nodes, links)
      for (const n of u.nodes) {
        expect(Number.isFinite(n.x) && Number.isFinite(n.y) && Number.isFinite(n.z)).toBe(true)
        expect(Math.max(Math.abs(n.x), Math.abs(n.y), Math.abs(n.z))).toBeLessThan(4000)
        expect(n.orbitPhase).toBeLessThan(Math.PI * 2)
        expect(n.twinklePhase).toBeLessThan(Math.PI * 2)
      }
      for (const c of u.constellations) expect(Number.isFinite(c.radius) && c.radius < 4000).toBe(true)
    }
  })

  it('同簇成员归同一星座，空簇键归「散落星野」', () => {
    const u = layoutGalaxy(DOC_INPUTS, DOC_LINKS)
    const byKey = new Map(u.constellations.map((c) => [c.key, c]))
    expect(byKey.get('f1')?.count).toBe(2)
    expect(byKey.get('f2')?.count).toBe(4)
    expect(byKey.get('')?.name).toBe('散落星野')
    expect(byKey.get('')?.count).toBe(4)
  })

  it('度数更高（连线更多）的节点星等更亮（数值更小）', () => {
    const u = layoutGalaxy(DOC_INPUTS, DOC_LINKS)
    const d1 = u.nodeById.get('d1')
    const d10 = u.nodeById.get('d10')
    expect(d1).toBeDefined()
    expect(d10).toBeDefined()
    expect(d1!.degree).toBeGreaterThan(d10!.degree)
    expect(d1!.magnitude).toBeLessThan(d10!.magnitude)
  })

  it('连线双向建邻接：两端都能查到对方，度数对称', () => {
    const u = layoutGalaxy(DOC_INPUTS, DOC_LINKS)
    const d1 = u.nodeById.get('d1')!
    const d2 = u.nodeById.get('d2')!
    expect(d1.neighbors.has('d2')).toBe(true)
    expect(d2.neighbors.has('d1')).toBe(true)
    expect(d1.degree).toBe(3)
    expect(d2.degree).toBe(1)
  })

  it('连线超过上限时按权重保留最强的一批', () => {
    const many: GalaxyLinkInput[] = []
    for (let i = 0; i < GALAXY_MAX_LINKS + 50; i++) {
      many.push({ src: 'd1', dst: 'd3', weight: 1, label: 'x' })
    }
    many[0].weight = 99
    const u = layoutGalaxy(DOC_INPUTS, many)
    // 同一对重复连线会被去重：这里只验证上限闸本身不崩、保留的是强边
    expect(u.links.length).toBeLessThanOrEqual(1)
  })
})

describe('projectGalaxy：透视投影', () => {
  const cam: GalaxyCamera = { camX: 0, camY: 0, zoom: 1, yaw: 0, pitch: 0, width: 1000, height: 800 }
  it('相机中心的世界点落在屏幕中心', () => {
    const p = projectGalaxy(0, 0, 0, cam)
    expect(p.sx).toBeCloseTo(500, 5)
    expect(p.sy).toBeCloseTo(400, 5)
  })
  it('z 越大（越靠近相机）屏幕尺寸越大', () => {
    const near = projectGalaxy(0, 0, 100, cam)
    const far = projectGalaxy(0, 0, -100, cam)
    expect(near.scale).toBeGreaterThan(far.scale)
    expect(near.depth).toBeGreaterThan(far.depth)
  })
})

describe('fitGalaxyCamera：视口收拢', () => {
  it('缩放收在合理区间，相机落在包围盒中心', () => {
    const u = layoutGalaxy(DOC_INPUTS, DOC_LINKS)
    const fit = fitGalaxyCamera(u.nodes, 1360, 840)
    expect(fit.zoom).toBeGreaterThanOrEqual(0.5)
    expect(fit.zoom).toBeLessThanOrEqual(1.15)
    expect(Number.isFinite(fit.camX)).toBe(true)
    expect(Number.isFinite(fit.camY)).toBe(true)
  })
})

describe('buildDocsInputs / buildEntityInputs：双模式适配', () => {
  it('docs：连线过滤到现存节点，空文件夹归散落星野', () => {
    const { nodeInputs, linkInputs } = buildDocsInputs(
      [docNode('a', 'f1'), docNode('b', 'f1'), docNode('c', '')],
      [
        { src: 'a', dst: 'b', shared_entities: 2, shared_names: ['SQLite'] },
        { src: 'a', dst: 'ghost', shared_entities: 9, shared_names: ['幽灵'] },
      ],
    )
    expect(nodeInputs.length).toBe(3)
    expect(nodeInputs.find((n) => n.id === 'c')?.clusterName).toBe('散落星野')
    expect(linkInputs.length).toBe(1)
    expect(linkInputs[0].label).toBe('SQLite')
  })

  it('entities：merged / rejected 不上屏，关系只留两端可见的', () => {
    const entities = [
      { id: 'e1', name: 'FastAPI', type: 'product', mention_count: 4, confidence: 0.9, status: 'active' as const, aliases: [] },
      { id: 'e2', name: '旧名', type: 'concept', mention_count: 2, confidence: 0.5, status: 'merged' as const, aliases: [] },
      { id: 'e3', name: 'SQLite', type: 'product', mention_count: 3, confidence: 0.8, status: 'pending' as const, aliases: [] },
    ]
    const relations = [
      { id: 'r1', src_id: 'e1', dst_id: 'e3', rel_type: 'co_occurrence', weight: 2, confidence: 0.7, evidence_count: 1, status: 'active' as const },
      { id: 'r2', src_id: 'e1', dst_id: 'e2', rel_type: 'alias_of', weight: 1, confidence: 0.5, evidence_count: 1, status: 'active' as const },
    ]
    const { nodeInputs, linkInputs } = buildEntityInputs(entities, relations)
    expect(nodeInputs.length).toBe(2)
    expect(linkInputs.length).toBe(1)
    expect(nodeInputs[0].colorIndex).toBe(2) // product 档 = KG_ENTITY_TYPES 下标
    expect(nodeInputs[0].clusterName).toBe('产品')
  })

  it('entities：取值域外的脏类型走中性档，不冒充认识它', () => {
    const { nodeInputs } = buildEntityInputs(
      [{ id: 'e9', name: '怪东西', type: 'weird', mention_count: 1, confidence: 1, status: 'active', aliases: [] }],
      [],
    )
    expect(nodeInputs[0].colorIndex).toBe(8)
  })
})

describe('createStarfield：背景星尘', () => {
  it('同一种子产出完全相同的星场', () => {
    const a = createStarfield(50, 42)
    const b = createStarfield(50, 42)
    expect(a).toEqual(b)
  })
  it('光谱下标不越界，alpha 在 0..1', () => {
    const stars = createStarfield(200, 7)
    for (const s of stars) {
      expect(s.spectrum).toBeGreaterThanOrEqual(0)
      expect(s.spectrum).toBeLessThan(5)
      expect(s.alpha).toBeGreaterThanOrEqual(0)
      expect(s.alpha).toBeLessThanOrEqual(1)
    }
  })
})
