import { describe, expect, it } from 'vitest'
import type { TracePromptSection, TraceStreamItem } from '@/api/trace'
import {
  extractInputTools, filterPromptSections, isInitSystemItem, promptSectionsText,
  resolvePromptSections, resolveSystemTools, toolParamRows, toolParamSummary,
} from './tw-system'

function item(over: Partial<TraceStreamItem> = {}): TraceStreamItem {
  return { id: 's:context:0', kind: 'context', span_id: 's', iter: 0, step: 0, why: '初始化系统提示词', ...over }
}

describe('tw-system 系统提示词与工具纯逻辑', () => {
  it('isInitSystemItem 只认 iter=0 的初始化系统提示词 context 行', () => {
    expect(isInitSystemItem(item())).toBe(true)
    expect(isInitSystemItem(item({ iter: 1 }))).toBe(false)
    expect(isInitSystemItem(item({ kind: 'user' }))).toBe(false)
    expect(isInitSystemItem(item({ why: '系统时间 · 上下文' }))).toBe(false)
    expect(isInitSystemItem(null)).toBe(false)
  })

  it('resolvePromptSections 优先用后端 sys_sections，保留 dynamic 标记', () => {
    const secs: TracePromptSection[] = [
      { key: 'base_identity', label: '基础身份', text: '你是 cKun…', dynamic: false },
      { key: 'time', label: '系统时间', text: '[系统时间] 现在', dynamic: true },
    ]
    const out = resolvePromptSections(item({ sys_sections: secs, text: '不应使用' }), {})
    expect(out).toHaveLength(2)
    expect(out[0].label).toBe('基础身份')
    expect(out[1].dynamic).toBe(true)
  })

  it('resolvePromptSections 无 sys_sections 时从 spanInput system 消息兜底切段', () => {
    const out = resolvePromptSections(item({ text: '短预览' }), {
      messages: [
        { role: 'system', content: '你是测试助手。\n\n[系统时间] 今天\n\n工具使用效率：专用工具优先' },
        { role: 'user', content: 'hi' },
      ],
    })
    expect(out.map(s => s.label)).toEqual(['角色与身份', '系统时间', '工具使用纪律'])
    expect(out.map(s => Boolean(s.dynamic))).toEqual([false, true, false])
  })

  it('filterPromptSections 过滤动态段且永不返回空列表', () => {
    const secs: TracePromptSection[] = [
      { key: 'a', label: 'A', text: '甲', dynamic: false },
      { key: 'b', label: 'B', text: '乙', dynamic: true },
    ]
    expect(filterPromptSections(secs, 'all')).toHaveLength(2)
    expect(filterPromptSections(secs, 'static')).toEqual([secs[0]])
    expect(filterPromptSections([secs[1]], 'static')).toHaveLength(1)
    expect(promptSectionsText(secs)).toBe('甲\n\n乙')
  })

  it('extractInputTools 区分「未加载/无字段(null)」与「明确空数组([])」，兼容 OpenAI 与裸格式', () => {
    expect(extractInputTools(undefined)).toBeNull()
    expect(extractInputTools({ messages: [] })).toBeNull()
    expect(extractInputTools({ tools: [] })).toEqual([])
    const out = extractInputTools({
      tools: [
        { type: 'function', function: { name: 'shell_exec', description: '执行', parameters: { properties: { cmd: { type: 'string', description: '命令' } }, required: ['cmd'] } } },
        { name: 'web_search', description: '搜索', parameters: { properties: { q: { type: 'string' } } } },
        { function: { name: 'shell_exec', description: '执行2', parameters: { properties: { cmd: { type: 'string', description: '命令' } }, required: ['cmd'] } } },
        { description: '缺 name 被跳过' },
      ],
    })
    expect(out).toHaveLength(2)
    expect(out?.map(t => t.name)).toEqual(['shell_exec', 'web_search'])
    expect(out?.[0].description).toBe('执行2')
    expect(toolParamSummary(out![0])).toEqual({ total: 1, required: 1 })
    expect(toolParamRows(out![0])[0]).toEqual({ name: 'cmd', type: 'string', required: true, desc: '命令' })
  })

  it('resolveSystemTools 优先本次 input.tools，缺失时回退 tool_schemas 并集', () => {
    const fallback = { t1: { name: 't1', description: '兜底', parameters: {} } }
    expect(resolveSystemTools({ tools: [] }, fallback)).toEqual({ tools: [], authoritative: true })
    const merged = resolveSystemTools(undefined, fallback)
    expect(merged.authoritative).toBe(false)
    expect(merged.tools.map(t => t.name)).toEqual(['t1'])
  })
})
