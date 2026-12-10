/**
 * 径向树几何核心的单测 —— 确定性与角度分配口径在这里钉死。
 * 与 knowledge-sphere-core.test.ts 同法：纯函数、无 DOM、无随机。
 */
import { describe, expect, it } from 'vitest'
import {
  RADIAL_INNER_RATIO,
  RADIAL_UNGROUPED_ID,
  layoutRadialTree,
  type RadialFolderInput,
  type RadialDocInput,
} from './knowledge-radial-core'

const identity = (id: string) => id

describe('layoutRadialTree', () => {
  it('空输入给空树，不给半个节点', () => {
    const t = layoutRadialTree([], [], identity, 300)
    expect(t.docCount).toBe(0)
    expect(t.edges).toHaveLength(0)
    // 虚根还在（组件画居中底座用），但没有文件夹/笔记
    expect(t.nodes.map(n => n.kind)).toEqual(['root'])
  })

  it('同一份输入永远产出同一组坐标（确定性硬要求）', () => {
    const folders: RadialFolderInput[] = [
      { id: 'f1', name: '协议笔记' },
      { id: 'f2', name: '部署手记' },
    ]
    const docs: RadialDocInput[] = [
      { id: 'd1', folderId: 'f1' },
      { id: 'd2', folderId: 'f1' },
      { id: 'd3', folderId: 'f2' },
      { id: 'd4', folderId: '' },
    ]
    const a = layoutRadialTree(folders, docs, identity, 300)
    const b = layoutRadialTree(folders, docs, identity, 300)
    expect(a).toEqual(b)
    expect(a.docCount).toBe(4)
  })

  it('角度按叶子数比例分配：文件夹角落在其笔记角的中间', () => {
    // 名字用 ASCII 避免中文字符码位排序的不直观
    const folders = [{ id: 'f1', name: 'aa' }, { id: 'f2', name: 'bb' }]
    const docs = [
      { id: 'd1', folderId: 'f1' },
      { id: 'd2', folderId: 'f1' },
      { id: 'd3', folderId: 'f2' },
    ]
    const t = layoutRadialTree(folders, docs, identity, 300)
    const byId = new Map(t.nodes.map(n => [n.id, n]))
    const f1 = byId.get('f1')!
    const d1 = byId.get('d1')!
    const d2 = byId.get('d2')!
    const d3 = byId.get('d3')!
    // f1 有 2 篇 → 扇区 2/3 圈；文件夹角 = 扇区中点，两篇笔记均匀内缩在两侧
    expect(d1.angle).toBeLessThan(f1.angle)
    expect(f1.angle).toBeLessThan(d2.angle)
    expect(d2.angle).toBeLessThan(d3.angle)
    // 文件夹在主环上，笔记在外环上
    expect(Math.hypot(f1.x, f1.y)).toBeCloseTo(300 * RADIAL_INNER_RATIO, 6)
    expect(Math.hypot(d1.x, d1.y)).toBeCloseTo(300, 6)
  })

  it('空文件夹占 1 个叶子档：可见、有边、份额精确', () => {
    // 名字用 ASCII 避免中文字符码位排序的不直观（f1 空文件夹排第一）
    const folders = [{ id: 'f1', name: 'aa' }, { id: 'f2', name: 'bb' }]
    const docs = [
      { id: 'd1', folderId: 'f2' },
      { id: 'd2', folderId: 'f2' },
    ]
    const t = layoutRadialTree(folders, docs, identity, 300)
    const f1 = t.nodes.find(n => n.id === 'f1')!
    expect(f1.kind).toBe('folder')
    // 空文件夹照样落在内环（不是被丢掉）
    expect(Math.hypot(f1.x, f1.y)).toBeCloseTo(300 * RADIAL_INNER_RATIO, 6)
    expect(t.edges.some(e => e.source === '__root__' && e.target === 'f1')).toBe(true)
    // 总叶子 = 1(空) + 2(有货) = 3 → 空文件夹扇区恰为 2π/3，folder 角 = 扇区中点
    expect(f1.angle).toBeCloseTo(-Math.PI / 2 + Math.PI / 3, 6)
    // f2 的笔记全部落在 f2 的扇区里（从 2π/3 之后开始），没侵占 f1 的份额
    for (const id of ['d1', 'd2']) {
      const d = t.nodes.find(n => n.id === id)!
      expect(d.angle).toBeGreaterThan(-Math.PI / 2 + (Math.PI * 2) / 3)
    }
  })

  it('全是空文件夹：各自平分整圈，虚根 → 文件夹边齐全，无笔记边', () => {
    const folders = [{ id: 'a', name: 'aa' }, { id: 'b', name: 'bb' }, { id: 'c', name: 'cc' }]
    const t = layoutRadialTree(folders, [], identity, 300)
    expect(t.docCount).toBe(0)
    const fNodes = t.nodes.filter(n => n.kind === 'folder')
    expect(fNodes).toHaveLength(3)
    for (const f of fNodes) {
      expect(t.edges.some(e => e.source === '__root__' && e.target === f.id)).toBe(true)
    }
    expect(t.edges.filter(e => t.nodes.find(n => n.id === e.target)?.kind === 'doc')).toHaveLength(0)
    // 每个空文件夹 1 档叶子 → 扇区均分 2π/3，角度等距铺满整圈
    const angles = fNodes.map(n => n.angle).sort((x, y) => x - y)
    expect(angles[1] - angles[0]).toBeCloseTo((Math.PI * 2) / 3, 6)
    expect(angles[2] - angles[1]).toBeCloseTo((Math.PI * 2) / 3, 6)
  })

  it('folderId 不在 folders 里 / 为空的笔记进「未归档」虚拟文件夹', () => {
    const folders = [{ id: 'f1', name: '甲' }]
    const docs = [
      { id: 'd1', folderId: 'f1' },
      { id: 'd2', folderId: 'ghost' },
      { id: 'd3', folderId: '' },
    ]
    const t = layoutRadialTree(folders, docs, identity, 300)
    const un = t.nodes.find(n => n.id === RADIAL_UNGROUPED_ID)
    expect(un).toBeDefined()
    expect(un!.label).toBe('未归档')
    expect(t.edges.some(e => e.source === RADIAL_UNGROUPED_ID && e.target === 'd2')).toBe(true)
    expect(t.edges.some(e => e.source === RADIAL_UNGROUPED_ID && e.target === 'd3')).toBe(true)
    expect(t.docCount).toBe(3)
  })

  it('库里没有 folders 时未归档兜底照样成立：虚拟文件夹落内环，笔记落外环', () => {
    const docs = [
      { id: 'd1', folderId: '' },
      { id: 'd2', folderId: 'ghost' },
    ]
    const t = layoutRadialTree([], docs, identity, 300)
    const un = t.nodes.find(n => n.id === RADIAL_UNGROUPED_ID)!
    expect(un.kind).toBe('folder')
    expect(un.label).toBe('未归档')
    expect(Math.hypot(un.x, un.y)).toBeCloseTo(300 * RADIAL_INNER_RATIO, 6)
    // 两篇未归档笔记平分整圈（各占 π），都在外环，边都挂在虚拟文件夹下
    const docNodes = t.nodes.filter(n => n.kind === 'doc')
    expect(docNodes).toHaveLength(2)
    for (const d of docNodes) {
      expect(Math.hypot(d.x, d.y)).toBeCloseTo(300, 6)
      expect(t.edges.some(e => e.source === RADIAL_UNGROUPED_ID && e.target === d.id)).toBe(true)
    }
    expect(docNodes[1].angle - docNodes[0].angle).toBeCloseTo(Math.PI, 6)
  })

  it('空文件夹与未归档同时存在：互不挤占，各按叶子档分角', () => {
    const folders = [{ id: 'f1', name: '空的' }]
    const docs = [{ id: 'd1', folderId: '' }]
    const t = layoutRadialTree(folders, docs, identity, 300)
    // 总叶子 = 1(空文件夹) + 1(未归档) = 2 → 各占半圈，folder 角都是扇区中点
    const f1 = t.nodes.find(n => n.id === 'f1')!
    const un = t.nodes.find(n => n.id === RADIAL_UNGROUPED_ID)!
    expect(Math.abs(f1.angle - un.angle)).toBeCloseTo(Math.PI, 6)
    // 未归档组排在真实文件夹之后（groups 追加在末尾）
    expect(un.angle).toBeGreaterThan(f1.angle)
  })

  it('角度铺满整圈不重叠：笔记角按扇区均匀内缩', () => {
    const folders = [{ id: 'f1', name: '甲' }]
    const docs = Array.from({ length: 5 }, (_, i) => ({ id: `d${i}`, folderId: 'f1' }))
    const t = layoutRadialTree(folders, docs, identity, 300)
    const angles = t.nodes.filter(n => n.kind === 'doc').map(n => n.angle)
    for (let i = 1; i < angles.length; i++) {
      expect(angles[i]).toBeGreaterThan(angles[i - 1])
    }
    // 5 篇笔记占满 2π，最后一片的右边界 = 起始角 + 2π（模 2π 后回到起始角）
    const span = (Math.PI * 2) / 5
    expect(angles[0]).toBeCloseTo(-Math.PI / 2 + span / 2, 6)
    expect(angles[4]).toBeCloseTo(-Math.PI / 2 + span * 4.5, 6)
  })
})
