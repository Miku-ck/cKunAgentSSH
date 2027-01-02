/**
 * 运行通知区边界守卫（2026-12-31）：任务规划（意图等级/任务类型/思考预算/策略相位）
 * 属内部运行记录，后端已落成轨迹 span（thought / intention.classify，含 route），
 * 用户对话页的 AgentRunPanel 不再渲染这张卡；文档交付物下载卡移到助手消息下持久渲染。
 */
import { describe, expect, it } from 'vitest'
import agentRunPanel from '@/components/agent/AgentRunPanel.vue?raw'
import messageItem from '@/components/chat/MessageItem.vue?raw'
import documentArtifacts from '@/components/chat/DocumentArtifacts.vue?raw'
import documentArtifactsUtil from '@/utils/document-artifacts.ts?raw'
import agentStore from '@/stores/agent.ts?raw'

describe('AgentRunPanel 不再渲染任务规划（内部记录归轨迹页）', () => {
  it('不消费 intentionInfo，也不渲染任务规划卡/策略徽标/文档意图徽标', () => {
    expect(agentRunPanel).not.toContain('agentStore.intentionInfo')
    expect(agentRunPanel).not.toContain('>任务规划<')
    expect(agentRunPanel).not.toContain('route-strategy-badge')
    expect(agentRunPanel).not.toContain('document-intent-badge')
    expect(agentRunPanel).not.toContain('ap-level')
  })

  it('hasRunNotice 不再因 intention 单独挂载通知区', () => {
    expect(agentStore).not.toContain('!!intentionInfo.value')
  })
})

describe('文档交付物下载卡挂在助手消息下（持久回放）', () => {
  it('MessageItem 从 agentTrace 收集交付物并渲染 DocumentArtifacts', () => {
    expect(messageItem).toContain('DocumentArtifacts')
    expect(messageItem).toContain('collectDocumentArtifacts')
    expect(messageItem).toContain('stripDocumentDownloadPaths')
  })

  it('DocumentArtifacts 调用 downloadDocument 并展示格式与下载按钮', () => {
    expect(documentArtifacts).toContain('downloadDocument')
    expect(documentArtifacts).toContain('文档交付物')
    expect(documentArtifacts).toContain('documentTypeLabel')
    expect(documentArtifactsUtil).toContain("md: 'Markdown'")
    expect(documentArtifacts).toContain('下载')
  })

  it('运行通知区不再重复渲染交付物，快照固化 artifact 供历史还原', () => {
    expect(agentRunPanel).not.toContain('documentArtifacts')
    expect(agentRunPanel).not.toContain('downloadDocument')
    expect(agentStore).toContain('artifact: tc.artifact')
    expect(agentStore).not.toContain('toolCalls.value.some(t => !!t.artifact)')
  })
})
