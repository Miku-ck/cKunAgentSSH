import { describe, expect, it } from 'vitest'
import type { TraceSpan, TraceStreamItem } from '@/api/trace'
import {
  buildContextOverview, contextPillLabel, ctxKindLabel, ctxMetaDisplay, expectedCtxDisplay,
  isContextStreamItem, normalizeCtxId, resolveCtxDelta, resolveCtxRawMessage, stringifyCtxJson,
  verifyCtxInMessages,
} from './tw-context'

function makeItem(overrides: Partial<TraceStreamItem> = {}): TraceStreamItem {
  return {
    id: 'sp1:ctx:0', kind: 'context', span_id: 'sp1', iter: 1, step: 0,
    why: '系统时间 · 上下文', text: '当前时间：2026-12-28', ctx_id: 0, ...overrides,
  }
}

function makeSpan(input: unknown, delta: unknown, extra: Partial<TraceSpan> = {}): TraceSpan {
  return {
    span_id: 'sp1', trace_id: 't1', parent_id: null, seq: 1, span_type: 'llm',
    name: 'llm.qwen', status: 'success', start_ms: 0, end_ms: 100, duration_ms: 100,
    model: 'qwen', tokens_in: 0, tokens_out: 0, tokens_reasoning: 0, cost_usd: 0,
    input, output: null, input_preview: '', output_preview: '', error: '',
    state_diff: [], meta: {}, thumb: null, annotation: '',
    ctx_delta: delta as TraceSpan['ctx_delta'], ...extra,
  }
}

describe('上下文核对纯逻辑层（拒绝作假）', () => {
  it('expectedCtxDisplay 与后端 _strip_bracket / 相关记忆展示口径一致', () => {
    expect(expectedCtxDisplay('[系统时间] 当前时间：2026')).toBe('当前时间：2026')
    expect(expectedCtxDisplay('[相关记忆]\n- 记住端口 22')).toBe('- 记住端口 22')
    expect(expectedCtxDisplay('[相关记忆]')).toBe('[相关记忆]')
    expect(expectedCtxDisplay('[标签无闭合')).toBe('[标签无闭合')
    expect(expectedCtxDisplay('无标签正文')).toBe('无标签正文')
  })

  it('normalizeCtxId 与 isContextStreamItem 边界', () => {
    expect(normalizeCtxId(makeItem())).toBe(0)
    expect(normalizeCtxId(makeItem({ ctx_id: -1 }))).toBeNull()
    expect(normalizeCtxId(makeItem({ ctx_id: 1.5 }))).toBeNull()
    expect(isContextStreamItem(makeItem())).toBe(true)
    expect(isContextStreamItem(makeItem({ kind: 'user' }))).toBe(false)
    expect(isContextStreamItem(null)).toBe(false)
    // 初始化系统提示词与无 ctx_id 的审批/澄清状态行不进专属上下文检查器
    expect(isContextStreamItem(makeItem({ why: '初始化系统提示词', iter: 0 }))).toBe(false)
    expect(isContextStreamItem(makeItem({ why: '审批挂起中', ctx_id: undefined }))).toBe(false)
    expect(contextPillLabel(makeItem())).toBe('上下文')
    expect(contextPillLabel(makeItem({ why: '初始化系统提示词', iter: 0 }))).toBe('系统')
    expect(contextPillLabel(makeItem({ why: '审批挂起中', ctx_id: undefined }))).toBe('上下文')
  })

  it('resolveCtxDelta 从真实 ctx_delta.items[ctx_id] 读取并核对展示口径', () => {
    const rawText = '[系统时间] 当前时间：2026-12-28'
    const delta = { items: [{ kind: '上下文增量 · 系统时间', text: rawText }], total_msgs: 3 }
    const span = makeSpan({ messages: [] }, delta)
    const res = resolveCtxDelta(makeItem({ text: '当前时间：2026-12-28' }), span, false)
    expect(res.status).toBe('verified')
    expect(res.item?.text).toBe(rawText)
    expect(res.totalItems).toBe(1)
    expect(res.reason).toContain('ctx_delta.items[0]')
  })

  it('resolveCtxDelta 区分 loading / missing / mismatch', () => {
    const delta = { items: [{ kind: '上下文增量 · 系统时间', text: '[系统时间] 原文' }], total_msgs: 1 }
    expect(resolveCtxDelta(makeItem(), makeSpan(null, null, { input_blob_hash: 'h' }), true).status).toBe('loading')
    expect(resolveCtxDelta(makeItem(), makeSpan(null, null, { input_blob_hash: 'h' }), false).status).toBe('missing')
    expect(resolveCtxDelta(makeItem({ ctx_id: 5 }), makeSpan(null, delta), false).status).toBe('missing')
    expect(resolveCtxDelta(makeItem({ text: '另一段文字' }), makeSpan(null, delta), false).status).toBe('mismatch')
    expect(resolveCtxDelta(makeItem({ ctx_id: undefined }), makeSpan(null, delta), false).status).toBe('missing')
  })

  it('verifyCtxInMessages 在 system 多段中精确定位段下标，不受非 dict 脏项位移影响', () => {
    const rawText = '[系统时间] 当前时间：2026-12-28'
    const span = makeSpan({
      messages: [
        '脏数据',
        { role: 'system', content: '你是助手。\n\n' + rawText + '\n\n输出格式：简洁' },
        { role: 'user', content: '今天杭州天气' },
      ],
    }, null)
    const res = verifyCtxInMessages(rawText, span, false)
    expect(res.status).toBe('verified')
    expect(res.msgIndex).toBe(1)
    expect(res.role).toBe('system')
    expect(res.segmentIndex).toBe(1)
    expect(res.matchMode).toBe('segment')
  })

  it('verifyCtxInMessages 支持 role=user 策略注入整条匹配，找不到时如实 unmatched', () => {
    const rawText = '[意图引导] 思考预算：256 tokens'
    const span = makeSpan({
      messages: [
        { role: 'user', content: rawText },
        { role: 'user', content: '今天杭州天气' },
      ],
    }, null)
    const res = verifyCtxInMessages(rawText, span, false)
    expect(res.status).toBe('verified')
    expect(res.msgIndex).toBe(0)
    expect(res.matchMode).toBe('content')
    expect(res.segmentIndex).toBeNull()

    const miss = verifyCtxInMessages('[系统时间] 从未出现', span, false)
    expect(miss.status).toBe('unmatched')
    expect(miss.msgIndex).toBeNull()
    expect(miss.reason).toContain('未找到')
  })

  it('verifyCtxInMessages 区分 input 未加载与未记录', () => {
    expect(verifyCtxInMessages('x', makeSpan(null, null, { input_blob_hash: 'h' }), true).status).toBe('loading')
    expect(verifyCtxInMessages('x', makeSpan(null, null, { input_blob_hash: 'h' }), false).status).toBe('missing')
  })

  it('buildContextOverview 与 stringifyCtxJson 真实统计', () => {
    const s = buildContextOverview('第一行很长\n第二行', { kind: 'k', text: '', warn: true }, 4)
    expect(s.charCount).toBe('第一行很长\n第二行'.length)
    expect(s.lineCount).toBe(2)
    expect(s.firstLine).toBe('第一行很')
    expect(s.firstLineTruncated).toBe(true)
    expect(s.isWarn).toBe(true)
    expect(buildContextOverview('', null).lineCount).toBe(0)
    expect(stringifyCtxJson({ kind: 'k', text: 'v' })).toBe('{\n  "kind": "k",\n  "text": "v"\n}')
  })

  it('resolveCtxRawMessage 返回 input.messages 原对象与真实段切片，不混入投影 kind', () => {
    const rawText = '[系统时间] 当前时间：2026-12-28'
    const sysMsg = {
      role: 'system',
      content: '你是助手。\n\n' + rawText + '\n\n[任务性质] 只读',
      name: 'bride-system',
    }
    const span = makeSpan({ messages: [sysMsg, { role: 'user', content: '你好' }] }, null)
    const loc = verifyCtxInMessages(rawText, span, false)
    const res = resolveCtxRawMessage(span, loc, rawText, false)
    expect(res.status).toBe('verified')
    expect(res.message).toBe(sysMsg) // 同一原对象引用，未复制拼装
    expect(res.message?.name).toBe('bride-system')
    expect('kind' in (res.message || {})).toBe(false)
    expect(res.segmentText).toBe(rawText)
    expect(res.segmentIndex).toBe(1)
    expect(res.segmentTotal).toBe(3)
    expect(sysMsg.content.slice(res.charStart ?? -1, res.charEnd ?? -1)).toBe(rawText)
  })

  it('resolveCtxRawMessage 对多余分隔换行仍返回严格子串切片（slice 结果逐字符相等）', () => {
    const rawText = '[目标机环境] 未连接主机（无 SSH 会话）。'
    const content = `[系统时间] 当前时间：09:30\n\n\n${rawText}\n\n  [任务性质] 只读  `
    const sysMsg = { role: 'system', content }
    const span = makeSpan({ messages: [sysMsg] }, null)
    const loc = verifyCtxInMessages(rawText, span, false)
    expect(loc.status).toBe('verified')
    expect(loc.charStart).toBe(content.indexOf(rawText))
    const res = resolveCtxRawMessage(span, loc, rawText, false)
    expect(res.status).toBe('verified')
    expect(content.slice(res.charStart ?? -1, res.charEnd ?? -1)).toBe(res.segmentText)
    expect(res.segmentText?.trim()).toBe(rawText)
  })

  it('resolveCtxRawMessage 整条匹配时 segmentText 为 null 且对象原样返回', () => {
    const rawText = '[意图引导] 思考预算 256'
    const userMsg = { role: 'user', content: rawText }
    const span = makeSpan({ messages: [userMsg] }, null)
    const loc = verifyCtxInMessages(rawText, span, false)
    const res = resolveCtxRawMessage(span, loc, rawText, false)
    expect(res.status).toBe('verified')
    expect(res.message).toBe(userMsg)
    expect(res.segmentText).toBeNull()
  })

  it('resolveCtxRawMessage 在定位未核对/越界/脏类型/二次核对失败时绝不返回 message', () => {
    const rawText = '[系统时间] 当前时间：2026'
    const span = makeSpan({ messages: [{ role: 'system', content: '你是助手。\n\n' + rawText }] }, null)
    const goodLoc = verifyCtxInMessages(rawText, span, false)
    // 定位未通过
    expect(resolveCtxRawMessage(span, { ...goodLoc, status: 'unmatched' }, rawText, false).message).toBeNull()
    // 加载中
    expect(resolveCtxRawMessage(span, { ...goodLoc, status: 'loading' }, rawText, true).status).toBe('loading')
    // 期望文本被篡改（二次核对不一致）
    const tampered = resolveCtxRawMessage(span, goodLoc, '别的文本', false)
    expect(tampered.status).toBe('mismatch')
    expect(tampered.message).toBeNull()
    // 下标处变成非对象脏数据
    const dirtySpan = makeSpan({ messages: ['不是对象'] }, null)
    const dirty = resolveCtxRawMessage(dirtySpan, { ...goodLoc, msgIndex: 0 }, rawText, false)
    expect(dirty.status).toBe('mismatch')
    expect(dirty.message).toBeNull()
    // 越界
    expect(resolveCtxRawMessage(span, { ...goodLoc, msgIndex: 99 }, rawText, false).status).toBe('missing')
  })

  it('ctxMetaDisplay 原样序列化后端 ctx_meta JSON，缺失或畸形时绝不前端猜测补齐', () => {
    const meta = {
      kind: 'time-context', form: 'snapshot', label: '系统时间', role: 'system',
      sections: [{ key: 'time', label: '系统时间' }], origin: 'prompt_builder.py',
      matched_by: 'manifest', round: 1,
    }
    const view = ctxMetaDisplay(makeItem({ ctx_meta: meta }))
    expect(view.available).toBe(true)
    expect(view.meta).toBe(meta)
    expect(view.kindLabel).toBe('时间上下文')
    expect(view.formLabel).toContain('snapshot')
    expect(JSON.parse(view.json)).toEqual(meta)

    // origin 为 null（未定位到注入模块）也属合法投影结果
    const nullOrigin = ctxMetaDisplay(makeItem({ ctx_meta: { ...meta, origin: null, kind: 'guard-policy' } }))
    expect(nullOrigin.available).toBe(true)
    expect(nullOrigin.meta?.origin).toBeNull()
    expect(ctxKindLabel('unidentified')).toBe('未识别上下文')

    const legacy = ctxMetaDisplay(makeItem({ ctx_meta: undefined }))
    expect(legacy.available).toBe(false)
    expect(legacy.json).toBe('')
    const broken = ctxMetaDisplay(makeItem({ ctx_meta: { kind: 'skill' } as never }))
    expect(broken.available).toBe(false)
  })
})
