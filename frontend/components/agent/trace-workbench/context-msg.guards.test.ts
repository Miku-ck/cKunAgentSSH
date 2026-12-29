import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

function readLocal(rel: string): string {
  return readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf-8')
}

const ctxInspSrc = readLocal('./ContextInspector.vue')
const ctxLogicSrc = readLocal('./tw-context.ts')
const streamSrc = readLocal('./TraceStreamPanel.vue')
const inspectorSrc = readLocal('./TraceInspector.vue')
const workbenchSrc = readLocal('./TraceWorkbench.vue')
const fullTraceSrc = readLocal('../AgentFullTrace.vue')

describe('上下文专属检查器接线与真实性守卫', () => {
  it('上下文行发出 ctx-msg 选择（带 ctx_id 才进），两消费方接通且不写 LLM 页签映射', () => {
    expect(streamSrc).toContain("hasCtxCard ? 'ctx-msg' : 'ctx'")
    expect(streamSrc).toContain('contextPillLabel(entry.item)')
    expect(workbenchSrc).toContain(':ctx-msg="isContextSelected"')
    expect(workbenchSrc).toContain("payload.tab !== 'ctx-msg'")
    expect(fullTraceSrc).toContain(':ctx-msg="isContextSelected"')
    expect(fullTraceSrc).toContain("payload.tab !== 'ctx-msg'")
    expect(inspectorSrc).toContain('<ContextInspector')
    expect(inspectorSrc).toContain("v-else-if=\"span && ctxMsg && ctxItem && ctxItem.kind === 'context'\"")
  })

  it('四个页签分支互斥（单条 v-if / v-else-if / v-else 链）', () => {
    const topBranches = ctxInspSrc.split('\n').filter(
      l => /^      <template (?:v-if="tab ===|v-else-if="tab ===|v-else>)/.test(l),
    )
    expect(topBranches).toHaveLength(4)
    expect(topBranches[0]).toContain('v-if="tab === \'overview\'"')
    expect(topBranches[1]).toContain('v-else-if="tab === \'preview\'"')
    expect(topBranches[2]).toContain('v-else-if="tab === \'raw\'"')
    expect(topBranches[3]).toContain('<template v-else>')
  })

  it('概述只放核心状态/位置/耗时与紧凑统计，不含投影卡片自证核对与解释段', () => {
    const overview = ctxInspSrc.slice(
      ctxInspSrc.indexOf('<template v-if="tab === \'overview\'">'),
      ctxInspSrc.indexOf('<!-- 预览'),
    )
    const source = ctxInspSrc.slice(
      ctxInspSrc.indexOf('<!-- 来源'), ctxInspSrc.indexOf('</template>\n  </div>\n</template>'),
    )
    expect(overview.indexOf('状态与归属')).toBeLessThan(overview.indexOf('内容统计'))
    expect(overview.indexOf('内容统计')).toBeLessThan(overview.indexOf('正文开头摘录'))
    expect(overview).toContain('twSpanStatusText(span.status)')
    expect(overview).toContain('twFmtDur(span.duration_ms)')
    expect(overview).toContain('twStatusText(trace.status)')
    expect(overview).toContain('twFmtDur(trace.duration_ms)')
    expect(overview).toContain('ctxMetaView.meta.kind')
    expect(overview).not.toContain('trace_id')
    expect(overview).not.toContain('trace.goal')
    // 去冗余反向钉住：投影卡片自证核对、无独立耗时说明均不再展示
    expect(overview).not.toContain('投影卡片核对')
    expect(overview).not.toContain('上下文本身无独立耗时')
    expect(overview).not.toContain('ctx-stat-grid')

    expect(source).toContain('ctxMetaView.json')
    expect(source).toContain('归属记录')
    expect(source).toContain('trace_id')
    expect(source).not.toContain('卡片核对')
    expect(source).not.toContain('协议原字段 role')
    expect(source).not.toContain('展示口径')
    expect(source).not.toContain('消息流位置口径')
    expect(source).not.toContain('相关操作')
    expect(source).not.toContain('twFmtDur(')
  })

  it('预览为去标签正文，原始内容为 input.messages 原对象 JSON，二者不复用同一段正文框', () => {
    const preview = ctxInspSrc.slice(
      ctxInspSrc.indexOf('<!-- 预览'), ctxInspSrc.indexOf('<!-- 原始内容'),
    )
    const raw = ctxInspSrc.slice(
      ctxInspSrc.indexOf('<!-- 原始内容'), ctxInspSrc.indexOf('<!-- 来源'),
    )
    expect(preview).toContain('previewText')
    expect(preview).not.toContain('rawJsonText')
    expect(raw).toContain('rawJsonText')
    expect(raw).toContain('rawMsgRes.message')
    expect(raw).toContain('input.messages[{{ rawMsgRes.msgIndex }}]')
    expect(raw).toContain('rawMsgRes.segmentText')
    // 原始内容不再折叠也不再重复渲染预览同文大框
    expect(raw).not.toContain('showFullRawMsg')
    expect(raw).not.toContain('rawPrimaryText')
    expect(raw).not.toContain('本条上下文原始内容')
    expect(raw).not.toContain('ctxMetaView.json')
    expect(ctxLogicSrc).toContain('resolveCtxRawMessage')
    expect(ctxLogicSrc).toContain('ctxMetaDisplay')
    expect(ctxLogicSrc).toContain("return '上下文'")
    expect(ctxLogicSrc).not.toContain("'系统注入'")
  })

  it('拒绝作假：原文位置从真实 input.messages 核对，复制与 Markdown 为真实现', () => {
    expect(ctxLogicSrc).toContain('verifyCtxInMessages')
    expect(ctxLogicSrc).toContain('unmatched')
    expect(ctxInspSrc).toContain("aria-label=\"关闭上下文详情\"")
    expect(ctxInspSrc).toContain("@click=\"emit('close')\"")
    expect(ctxInspSrc).toContain('navigator.clipboard.writeText(text)')
    expect(ctxInspSrc).toContain('renderMarkdown(previewText.value)')
    expect(ctxInspSrc).toContain('onMarkdownClick')
    expect(ctxInspSrc).not.toContain('"role": "user"')
    // LLM 通用上下文页签不再把 snapshot 段误标为「新增」
    expect(inspectorSrc).not.toContain("it.warn ? '压缩事件' : '新增'")
    expect(inspectorSrc).toContain('role=${it.role}')
  })
})
