/**
 * 运行通知区边界守卫（2026-12-31）：任务规划（意图等级/任务类型/思考预算/策略相位）
 * 属内部运行记录，后端已落成轨迹 span（thought / intention.classify，含 route），
 * 用户对话页的 AgentRunPanel 不再渲染这张卡。
 */
import { describe, expect, it } from 'vitest'
import agentRunPanel from '@/components/agent/AgentRunPanel.vue?raw'
import agentStore from '@/stores/agent.ts?raw'

describe('AgentRunPanel 不再渲染任务规划（内部记录归轨迹页）', () => {
  it('不消费 intentionInfo，也不渲染任务规划卡/策略徽标', () => {
    expect(agentRunPanel).not.toContain('agentStore.intentionInfo')
    expect(agentRunPanel).not.toContain('>任务规划<')
    expect(agentRunPanel).not.toContain('route-strategy-badge')
    expect(agentRunPanel).not.toContain('ap-level')
  })

  it('hasRunNotice 不再因 intention 单独挂载通知区', () => {
    expect(agentStore).not.toContain('!!intentionInfo.value')
  })
})
