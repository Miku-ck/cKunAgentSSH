import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

function readLocal(rel: string): string {
  return readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf-8')
}

const asInsp = readLocal('./AssistantInspector.vue')
const tlInsp = readLocal('./ToolInspector.vue')
const inspector = readLocal('./TraceInspector.vue')
const stream = readLocal('./TraceStreamPanel.vue')
const workbench = readLocal('./TraceWorkbench.vue')
const fullTrace = readLocal('../AgentFullTrace.vue')

describe('助手与工具专属检查器接线与去冗余守卫', () => {
  it('消息流助手/工具行分别发出 asst-msg / tool-msg，两个消费方接通且不写 Span 页签映射', () => {
    expect(stream).toContain("emit('select', { spanId: it.span_id, rowId, tab: 'asst-msg' })")
    expect(stream).toContain("emit('select', { spanId: it.span_id, rowId, tab: 'tool-msg' })")
    for (const src of [workbench, fullTrace]) {
      expect(src).toContain(':asst-msg="isAssistantMsgSelected"')
      expect(src).toContain(':tool-item="selectedStreamItem"')
      expect(src).toContain("payload.tab !== 'asst-msg'")
      expect(src).toContain("payload.tab !== 'tool-msg'")
      expect(src).toContain('@open-span-io="onOpenSpanIo"')
    }
    expect(inspector).toContain('<AssistantInspector')
    expect(inspector).toContain("v-else-if=\"span && asstMsg && asstItem && asstItem.kind === 'assistant'\"")
    expect(inspector).toContain('<ToolInspector')
    expect(inspector).toContain("v-else-if=\"span && span.span_type === 'tool'\"")
  })

  it('助手检查器 4 页签单链互斥，原始内容不叠预览正文框、不贴 ctx_delta/整段 input', () => {
    const branches = asInsp.split('\n').filter(
      l => /^      <template (?:v-if="tab ===|v-else-if="tab ===|v-else>)/.test(l),
    )
    expect(branches).toHaveLength(4)
    expect(branches.filter(l => l.includes('v-if='))).toHaveLength(1)

    const raw = asInsp.slice(
      asInsp.indexOf("<!-- 原始内容："),
      asInsp.indexOf('<!-- 来源：'),
    )
    expect(raw).toContain('rawJsonText')
    expect(raw).toContain('span.output')
    expect(raw).not.toContain('previewText')
    expect(raw).not.toContain('renderMarkdown')
    expect(asInsp).toContain('renderMarkdown(previewText.value)')
    expect(asInsp).not.toContain('output_preview')
  })

  it('工具检查器页签单链互斥；参数不用 InlineValue 截断；跳过工具不显示失败/假耗时', () => {
    const branches = tlInsp.split('\n').filter(
      l => /^      <template (?:v-if="tab ===|v-else-if="tab ===|v-else>)/.test(l),
    )
    expect(branches).toHaveLength(5)
    expect(branches.filter(l => l.includes('v-if='))).toHaveLength(1)

    expect(tlInsp).not.toContain('InlineValue')
    expect(tlInsp).not.toContain('limit="110"')
    expect(tlInsp).not.toContain('原始请求 JSON')
    expect(tlInsp).toContain('inputJsonText')
    expect(tlInsp).toContain('outputJsonText')
    expect(tlInsp).toContain('TW_TOOL_TABS')
    // 概述里不再塞 Schema 摘要表，Schema 独立页签并标来源口径
    const overview = tlInsp.slice(
      tlInsp.indexOf('<template v-if="tab === \'overview\'">'),
      tlInsp.indexOf('<!-- 参数与结果：'),
    )
    expect(overview).not.toContain('Schema 摘要')
    expect(overview).not.toContain('schemaView')

    // 消息流跳过状态使用 ⊘ 且隐藏未执行耗时数字
    expect(stream).toContain("if (s?.meta?.skipped) return '⊘'")
    expect(stream).toContain('v-if="!spanMap.get(entry.item.span_id)?.meta?.skipped"')
    expect(stream).toContain('.skip-txt')
  })
})
