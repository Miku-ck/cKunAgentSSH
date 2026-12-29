import { describe, expect, it } from 'vitest'
import type { TraceSpan, TraceStreamItem } from '@/api/trace'
import {
  buildUserOverview, compareWithTraceGoal, countNonTextBlocks, extractUserMessageText,
  isUserStreamItem, normalizeMsgIndex, resolveUserRawMessage, stringifyRawJson,
  userRawStatusKind,
} from './tw-user'

function makeItem(overrides: Partial<TraceStreamItem> = {}): TraceStreamItem {
  return {
    id: 'sp1:user:0', kind: 'user', span_id: 'sp1', iter: 1, step: 0,
    text: '杭州西湖介绍', msg_index: 2, ...overrides,
  }
}

function makeSpan(input: unknown, extra: Partial<TraceSpan> = {}): TraceSpan {
  return {
    span_id: 'sp1', trace_id: 't1', seq: 1, span_type: 'llm', name: 'llm.m',
    status: 'success', input, ...extra,
  } as TraceSpan
}

describe('tw-user 文本提取与后端 _msg_text 同口径', () => {
  it('字符串 content 原样返回（不去首尾空白）', () => {
    expect(extractUserMessageText({ role: 'user', content: '  你好\n' })).toBe('  你好\n')
  })

  it('content blocks 只拼接 text/缺省 type 的非空 text 字段', () => {
    const m = {
      role: 'user',
      content: [
        { type: 'text', text: '第一段' },
        { type: 'image_url', image_url: { url: 'data:image/png;base64,xxx' } },
        { text: '第二段' },
        { type: 'text', text: '' },
        '非对象脏数据',
      ],
    }
    expect(extractUserMessageText(m)).toBe('第一段\n第二段')
    expect(countNonTextBlocks(m)).toBe(2)
  })

  it('null / 数字 content 处理与后端一致', () => {
    expect(extractUserMessageText({ content: null })).toBe('')
    expect(extractUserMessageText({ content: 123 })).toBe('123')
    expect(countNonTextBlocks({ content: '纯文本' })).toBe(0)
    expect(countNonTextBlocks(null)).toBe(0)
  })
})

describe('resolveUserRawMessage 真实性与防冒充', () => {
  it('verified：严格按原始数组 msg_index 取对象并保留未 strip 原文', () => {
    const raw = { role: 'user', content: '  杭州西湖介绍  ' }
    const msgs: unknown[] = [
      { role: 'system', content: 'sys' }, '非dict项',
      raw, { role: 'user', content: '[意图引导] 其他' },
    ]
    // 非 dict 项在前时 msg_index=2 指向原始数组的 raw 对象
    const item = makeItem({ text: '杭州西湖介绍', msg_index: 2 })
    const r = resolveUserRawMessage(item, makeSpan({ messages: msgs }), false)
    expect(r.status).toBe('verified')
    expect(r.rawMessage).toBe(raw)
    expect(r.rawText).toBe('  杭州西湖介绍  ')
    expect(r.rawRole).toBe('user')
    expect(r.messagesLength).toBe(4)
  })

  it('msg_index 缺失或负数时绝不猜位置，返回 missing', () => {
    for (const bad of [undefined, -1, 1.5, Number.NaN]) {
      const item = makeItem({ msg_index: bad })
      const r = resolveUserRawMessage(item, makeSpan({ messages: [{ role: 'user', content: '杭州西湖介绍' }] }), false)
      expect(r.status).toBe('missing')
      expect(r.rawMessage).toBeNull()
    }
    expect(normalizeMsgIndex(makeItem({ msg_index: 0 }))).toBe(0)
  })

  it('外置 blob 未加载且 ioLoading=true 时如实报 loading，不报 missing', () => {
    const span = makeSpan(undefined, { input_blob_hash: 'abc123' })
    const r = resolveUserRawMessage(makeItem(), span, true)
    expect(r.status).toBe('loading')
    expect(r.rawMessage).toBeNull()
  })

  it('外置 blob 加载失败（ioLoading=false 仍无 input）时如实报 missing 并说明外置存储', () => {
    const span = makeSpan(null, { input_blob_hash: 'abc123' })
    const r = resolveUserRawMessage(makeItem(), span, false)
    expect(r.status).toBe('missing')
    expect(r.reason).toContain('外置存储')
  })

  it('下标越界时如实报 missing 并给出真实数组长度', () => {
    const r = resolveUserRawMessage(
      makeItem({ msg_index: 9 }),
      makeSpan({ messages: [{ role: 'user', content: '杭州西湖介绍' }] }),
      false,
    )
    expect(r.status).toBe('missing')
    expect(r.messagesLength).toBe(1)
    expect(r.reason).toContain('共 1 条')
  })

  it('下标处 role 不是 user 时判 mismatch，但仍如实返回该真实对象供核对', () => {
    const wrong = { role: 'system', content: '杭州西湖介绍' }
    const r = resolveUserRawMessage(makeItem({ msg_index: 0 }), makeSpan({ messages: [wrong] }), false)
    expect(r.status).toBe('mismatch')
    expect(r.rawMessage).toBe(wrong)
    expect(r.reason).toContain('system')
  })

  it('下标处正文与流文本不一致时判 mismatch，不静默偷换其他消息', () => {
    const other = { role: 'user', content: '今天杭州天气' }
    const msgs = [
      { role: 'user', content: '杭州西湖介绍' }, other,
    ]
    const r = resolveUserRawMessage(makeItem({ msg_index: 1 }), makeSpan({ messages: msgs }), false)
    expect(r.status).toBe('mismatch')
    expect(r.rawMessage).toBe(other)
    expect(r.rawText).toBe('今天杭州天气')
  })

  it('input 直接为数组形态时也能解析', () => {
    const msg = { role: 'user', content: '杭州西湖介绍' }
    const r = resolveUserRawMessage(makeItem({ msg_index: 0 }), makeSpan([msg]), false)
    expect(r.status).toBe('verified')
    expect(r.rawMessage).toBe(msg)
  })
})

describe('compareWithTraceGoal 只陈述事实', () => {
  it('goal 为空时明确写无法对照', () => {
    const r = compareWithTraceGoal('abc', '  ')
    expect(r.matched).toBeNull()
    expect(r.label).toContain('无法做文本对照')
  })

  it('文本一致时说明是去首尾空白比对口径', () => {
    const r = compareWithTraceGoal('  abc ', 'abc')
    expect(r.matched).toBe(true)
    expect(r.label).toContain('去首尾空白')
  })

  it('不一致时不编造原因标签', () => {
    const r = compareWithTraceGoal('新追加的话', '最初目标')
    expect(r.matched).toBe(false)
    expect(r.label).toContain('不作推测')
    expect(r.goalText).toBe('最初目标')
  })

  it('isUserStreamItem 与 stringifyRawJson 基础行为', () => {
    expect(isUserStreamItem(makeItem())).toBe(true)
    expect(isUserStreamItem({ ...makeItem(), kind: 'assistant' })).toBe(false)
    expect(isUserStreamItem(null)).toBe(false)
    expect(stringifyRawJson({ role: 'user' })).toBe('{\n  "role": "user"\n}')
  })
})

describe('buildUserOverview 只统计真实可核实数据', () => {
  it('字符数、行数、首行摘录与非文本块数按原值计算', () => {
    const text = '第一行内容\n第二行内容\n第三行'
    const raw = { role: 'user', content: text }
    const o = buildUserOverview(text, raw, 96)
    expect(o.charCount).toBe(text.length)
    expect(o.lineCount).toBe(3)
    expect(o.firstLine).toBe('第一行内容')
    expect(o.firstLineTruncated).toBe(false)
    expect(o.nonTextBlocks).toBe(0)
  })

  it('首行超限时明确标已截断，首行摘录不含后续行', () => {
    const text = '一二三四五六七八九十\n第二行'
    const o = buildUserOverview(text, null, 4)
    expect(o.firstLine).toBe('一二三四')
    expect(o.firstLineTruncated).toBe(true)
    expect(o.lineCount).toBe(2)
  })

  it('未取到原始对象时 nonTextBlocks 为 null（不伪装成 0）', () => {
    const o = buildUserOverview('你好', null)
    expect(o.nonTextBlocks).toBeNull()
  })

  it('原始对象含多模态块时如实计数，空文本行数为 0', () => {
    const raw = { role: 'user', content: [{ type: 'text', text: '看图' }, { type: 'image_url', image_url: {} }] }
    expect(buildUserOverview('看图', raw).nonTextBlocks).toBe(1)
    const empty = buildUserOverview('', null)
    expect(empty.charCount).toBe(0)
    expect(empty.lineCount).toBe(0)
    expect(empty.firstLine).toBe('')
  })

  it('概述核对状态徽章与既有 status 语义一致', () => {
    expect(userRawStatusKind('verified')).toBe('success')
    expect(userRawStatusKind('loading')).toBe('running')
    expect(userRawStatusKind('missing')).toBe('failed')
    expect(userRawStatusKind('mismatch')).toBe('failed')
  })
})
