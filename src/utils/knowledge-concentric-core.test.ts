/**
 * 同心圆几何核心的单测 —— 分环依据（度数）、全序确定性、同组聚簇在这里钉死。
 * 与 knowledge-radial-core.test.ts / star-core.test.ts 同法：纯函数、无 DOM、无随机。
 */
import { describe, expect, it } from 'vitest'
import {
  CONCENTRIC_MIN_GAP,
  CONCENTRIC_ROOT_ID,
  layoutConcentric,
  type ConcentricFolder,
  type ConcentricDoc,
} from './knowledge-concentric-core'

const identity = (id: string) => id

describe('layoutConcentric', () => {
  it('空输入只剩虚根，不给半个节点', () => {
    const t = layoutConcentric([], [], identity, 300)
    expect(t.nodes).toHaveLength(1)
    expect(t.nodes[0].kind).toBe('root')
    expect(t.edges).toHaveLength(0)
    expect(t.docCount).toBe(0)
  })

  it('同一份输入永远产出同一组坐标（确定性硬要求）', () => {
    const folders: ConcentricFolder[] = [{ id: 'f1', name: '甲' }, { id: 'f2', name: '乙' }]
    const docs: ConcentricDoc[] = [
      { id: 'd1', folderId: 'f1' },
      { id: 'd2', folderId: 'f1' },
      { id: 'd3', folderId: 'f2' },
    ]
    expect(layoutConcentric(folders, docs, identity, 300))
      .toEqual(layoutConcentric(folders, docs, identity, 300))
  })

  it('分环依据是度数：子文档多的文件夹落内圈，叶子落外圈', () => {
    // f1 有 8 篇（degree 8），另 30 个文件夹各 1 篇（degree 1）；
    // 总节点 69 > 首环容量（≈25）才会真的分出多环，否则「分环」无从验证
    const small = Array.from({ length: 30 }, (_, i) => ({ id: `g${i}`, name: `g${i}` }))
    const folders: ConcentricFolder[] = [{ id: 'f1', name: '甲' }, ...small]
    const docs: ConcentricDoc[] = [
      ...Array.from({ length: 8 }, (_, i) => ({ id: `d${i}`, folderId: 'f1' })),
      ...small.map((g, i) => ({ id: `e${i}`, folderId: g.id })),
    ]
    const t = layoutConcentric(folders, docs, identity, 320)
    const byId = new Map(t.nodes.map(n => [n.id, n]))
    const hub = byId.get('f1')!
    expect(hub.ring).toBe(0)
    // 外环存在，且半径严格大于内环
    const rings = t.nodes.filter(n => n.kind !== 'root').map(n => n.ring)
    expect(Math.max(...rings)).toBeGreaterThan(0)
    const innerR = Math.hypot(hub.x, hub.y)
    const outer = t.nodes.find(n => n.ring === Math.max(...rings))!
    expect(Math.hypot(outer.x, outer.y)).toBeGreaterThan(innerR)
    // 度数单调：任一节点的 ring 不小于度数更小者的 ring（同度可同环或相邻）
    const sorted = [...t.nodes].filter(n => n.kind !== 'root').sort((a, b) => b.degree - a.degree)
    for (let i = 1; i < sorted.length; i += 1) {
      expect(sorted[i].ring).toBeGreaterThanOrEqual(sorted[i - 1].ring)
    }
  })

  it('同环均分整圈：角度等距，首尾各留半格', () => {
    const folders = [{ id: 'f1', name: '甲' }]
    const docs = Array.from({ length: 5 }, (_, i) => ({ id: `d${i}`, folderId: 'f1' }))
    const t = layoutConcentric(folders, docs, identity, 300)
    const members = t.nodes.filter(n => n.kind !== 'root').sort((a, b) => a.angle - b.angle)
    expect(members).toHaveLength(6)
    const span = (Math.PI * 2) / 6
    expect(members[0].angle).toBeCloseTo(-Math.PI / 2 + span / 2, 6)
    for (let i = 1; i < members.length; i += 1) {
      expect(members[i].angle - members[i - 1].angle).toBeCloseTo(span, 6)
    }
  })

  it('同一文件夹的笔记在排序中相邻（环内聚成一段弧，不断裂 scattered）', () => {
    const folders: ConcentricFolder[] = [{ id: 'f1', name: '甲' }, { id: 'f2', name: '乙' }]
    const docs: ConcentricDoc[] = [
      { id: 'b1', folderId: 'f2' },
      { id: 'a1', folderId: 'f1' },
      { id: 'a2', folderId: 'f1' },
      { id: 'b2', folderId: 'f2' },
    ]
    const t = layoutConcentric(folders, docs, identity, 300)
    const ringIdx = t.nodes.filter(n => n.kind === 'doc').map(n => `${n.group}:${n.id}`)
    // 排序键 degree→group→id：f1 的两篇先、f2 的两篇后（f1 的文件夹本体插在 degree 更高处）
    expect(ringIdx.indexOf('f1:a1')).toBeLessThan(ringIdx.indexOf('f2:b1'))
    expect(ringIdx.indexOf('f1:a2')).toBeLessThan(ringIdx.indexOf('f2:b1'))
  })

  it('边 = 从属关系：文件夹→笔记；未归档笔记直连虚根', () => {
    const folders: ConcentricFolder[] = [{ id: 'f1', name: '甲' }]
    const docs: ConcentricDoc[] = [
      { id: 'd1', folderId: 'f1' },
      { id: 'd2', folderId: '' },
      { id: 'd3', folderId: 'ghost' },
    ]
    const t = layoutConcentric(folders, docs, identity, 300)
    expect(t.edges.some(e => e.source === 'f1' && e.target === 'd1')).toBe(true)
    const loose = t.edges.filter(e => e.source === CONCENTRIC_ROOT_ID)
    expect(loose.map(e => e.target).sort()).toEqual(['d2', 'd3'])
    // ghost 归一后同样落进未归档段，直连虚根而不是凭空多一条未知边
    expect(t.docCount).toBe(3)
  })

  it('label 走 nameOf，环半径够放节点（弧长不低于 MIN_GAP）', () => {
    const folders: ConcentricFolder[] = [{ id: 'f1', name: '协议笔记' }]
    const docs: ConcentricDoc[] = [{ id: 'd1', folderId: 'f1' }]
    const t = layoutConcentric(folders, docs, id => `名:${id}`, 300)
    expect(t.nodes.find(n => n.id === 'f1')!.label).toBe('名:f1')
    expect(t.nodes.find(n => n.id === 'd1')!.label).toBe('名:d1')
    // 单环两节点：r 至少让两节点弧长达到 MIN_GAP
    const ring = t.nodes.find(n => n.kind !== 'root')!
    const arc = (2 * Math.PI * ring.radius) / 2
    expect(arc).toBeGreaterThanOrEqual(CONCENTRIC_MIN_GAP - 1e-9)
  })
})
