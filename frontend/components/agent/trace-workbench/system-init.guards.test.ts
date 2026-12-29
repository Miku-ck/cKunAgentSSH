import { describe, expect, it } from 'vitest'
import streamSrc from './TraceStreamPanel.vue?raw'
import workbenchSrc from './TraceWorkbench.vue?raw'
import inspectorSrc from './TraceInspector.vue?raw'
import systemInitSrc from './SystemInitInspector.vue?raw'

describe('轨迹「初始系统提示词」系统视图接线守卫（?raw）', () => {
  it('消息流为初始化系统提示词渲染独立「系统」胶囊并发出 sys-prompt 选择', () => {
    expect(streamSrc).toContain("'tw-tag-sys'")
    expect(streamSrc).toContain('contextPillLabel(entry.item)')
    expect(streamSrc).toContain("tab: 'sys-prompt'")
    expect(streamSrc).toContain('.tw-tag-sys')
  })

  it('TraceWorkbench 把 systemInit 与 systemItem 传给检查器并处理跳回 LLM IO', () => {
    expect(workbenchSrc).toContain(':system-init="isSystemInitSelected"')
    expect(workbenchSrc).toContain(':system-item="selectedStreamItem"')
    expect(workbenchSrc).toContain('@view-source-io="onViewSourceIo"')
  })

  it('TraceInspector 在 systemInit 下渲染 SystemInitInspector 且保留 v-else 原检查器', () => {
    const branchIdx = inspectorSrc.indexOf('<SystemInitInspector')
    const normalIdx = inspectorSrc.indexOf('<template v-else-if="span">')
    expect(branchIdx).toBeGreaterThan(0)
    expect(normalIdx).toBeGreaterThan(branchIdx)
    expect(inspectorSrc).toContain('v-else-if="span && systemInit"')
  })

  it('SystemInitInspector 具备双页签、完整分段展示与样式硬规则（无 hex、无 accent-primary 文字、无 console）', () => {
    expect(systemInitSrc).toContain('初始系统提示词')
    expect(systemInitSrc).toContain('系统提示词')
    expect(systemInitSrc).toContain('工具')
    expect(systemInitSrc).toContain('white-space: pre-wrap')
    expect(systemInitSrc).toContain('var(--accent-text)')
    expect(systemInitSrc).not.toMatch(/(?<![a-zA-Z-])color:\s*var\(--accent-primary\)/)
    expect(systemInitSrc).not.toMatch(/#[0-9a-fA-F]{3,8}\b/)
    expect(systemInitSrc).not.toContain('console.')
    expect(systemInitSrc).not.toMatch(/:\s*any\b/)
    expect(systemInitSrc).toContain('<style scoped>')
  })
})
