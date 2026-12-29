import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

function readLocal(rel: string): string {
  return readFileSync(fileURLToPath(new URL(rel, import.meta.url)), 'utf-8')
}

const streamSrc = readLocal('./TraceStreamPanel.vue')
const userInspSrc = readLocal('./UserMessageInspector.vue')
const inspectorSrc = readLocal('./TraceInspector.vue')
const workbenchSrc = readLocal('./TraceWorkbench.vue')
const fullTraceSrc = readLocal('../AgentFullTrace.vue')
const spanIoSrc = readLocal('./use-span-io.ts')

describe('用户消息专属检查器接线守卫', () => {
  it('消息流用户行发出 user-msg 选择，助手行仍走 io', () => {
    expect(streamSrc).toContain("if (it.kind === 'user') {")
    expect(streamSrc).toContain("tab: 'user-msg'")
    expect(streamSrc).toContain("if (it.kind === 'assistant') {")
  })

  it('两个消费方（轨迹页 + AgentFullTrace）都接通用户视图且不误写 LLM 页签映射', () => {
    expect(workbenchSrc).toContain(':user-msg="isUserMsgSelected"')
    expect(workbenchSrc).toContain("payload.tab !== 'user-msg'")
    expect(workbenchSrc).toContain('@close-message="onCloseMessageDetail"')
    expect(workbenchSrc).toContain('@reload-io="reloadIo"')

    expect(fullTraceSrc).toContain(':user-msg="isUserMsgSelected"')
    expect(fullTraceSrc).toContain("payload.tab !== 'user-msg'")
    expect(fullTraceSrc).toContain('@close-message="onCloseMessageDetail"')
    expect(fullTraceSrc).toContain('@reload-io="reloadIo"')
  })

  it('TraceInspector 按 userMsg 与 kind=user 双条件挂载专属组件', () => {
    expect(inspectorSrc).toContain('<UserMessageInspector')
    expect(inspectorSrc).toContain("v-if=\"span && userMsg && userItem && userItem.kind === 'user'\"")
    expect(inspectorSrc).toContain("emit('close-message')")
    expect(inspectorSrc).toContain("emit('reload-io')")
  })

  it('关闭按钮与概述/预览/原始内容/来源四页签真实接线（概述为默认）', () => {
    expect(userInspSrc).toContain('概述</button>')
    expect(userInspSrc).toContain('预览</button>')
    expect(userInspSrc).toContain('原始内容</button>')
    expect(userInspSrc).toContain('来源</button>')
    expect(userInspSrc).toContain("const tab = ref<UserTab>('overview')")
    expect(userInspSrc).toContain("aria-label=\"关闭用户消息详情\"")
    expect(userInspSrc).toContain("@click=\"emit('close')\"")
    expect(workbenchSrc).toContain(':llm-span-count="llmSpanCount"')
    expect(fullTraceSrc).toContain(':llm-span-count="llmSpanCount"')
  })

  it('概述简约三块，溯源字段唯一落在来源页，耗时只取真实 Span 与 Run 字段', () => {
    const overview = userInspSrc.slice(
      userInspSrc.indexOf('<template v-if="tab === \'overview\'">'),
      userInspSrc.indexOf('<!-- 预览'),
    )
    const source = userInspSrc.slice(
      userInspSrc.indexOf('<!-- 来源'),
      userInspSrc.indexOf('</template>\n  </div>\n</template>'),
    )
    expect(overview.indexOf('状态与耗时')).toBeLessThan(overview.indexOf('内容统计'))
    expect(overview.indexOf('内容统计')).toBeLessThan(overview.indexOf('正文开头摘录'))
    expect(overview).toContain('twSpanStatusText(span.status)')
    expect(overview).toContain('twFmtDur(span.duration_ms)')
    expect(overview).toContain('twStatusText(trace.status)')
    expect(overview).toContain('twFmtDur(trace.duration_ms)')
    expect(overview).not.toContain('用户消息本身无独立耗时')
    expect(overview).not.toContain('token')
    expect(overview).not.toContain('trace.goal')
    expect(overview).not.toContain('input.messages[')

    expect(source).toContain('消息记录')
    expect(source).toContain('role / 位置')
    expect(source).toContain('trace.goal')
    expect(source).not.toContain('核对结论')
    expect(source).not.toContain('消息流位置口径')
    expect(source).not.toContain('相关操作')
    expect(source).not.toContain('回到模型 Span 详情')
    expect(source).not.toContain('twFmtDur(')
    expect(source).not.toContain('内容统计')
  })

  it('四个页签分支互斥（单条 v-if / v-else-if / v-else 链），概述不会同时渲染来源', () => {
    const topBranches = userInspSrc.split('\n').filter(
      l => /^      <template (?:v-if="tab ===|v-else-if="tab ===|v-else>)/.test(l),
    )
    expect(topBranches).toHaveLength(4)
    expect(topBranches[0]).toContain('v-if="tab === \'overview\'"')
    expect(topBranches[1]).toContain('v-else-if="tab === \'preview\'"')
    expect(topBranches[2]).toContain('v-else-if="tab === \'raw\'"')
    expect(topBranches[3]).toContain('<template v-else>')
  })

  it('拒绝作假：不伪造原始消息对象字面量，复制与 Markdown 均为真实现', () => {
    // 原始 JSON 只能来自 stringifyRawJson(rawRes.rawMessage) 或如实标注的流投影字段
    expect(userInspSrc).not.toContain('"role": "user"')
    expect(userInspSrc).not.toMatch(/\{\s*role:\s*'user'/)
    expect(userInspSrc).toContain('navigator.clipboard.writeText(text)')
    expect(userInspSrc).toContain('renderMarkdown(displayText.value)')
    expect(userInspSrc).toContain('onMarkdownClick')
    expect(spanIoSrc).toContain('reloadIo')
  })
})
