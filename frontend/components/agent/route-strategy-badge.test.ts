/**
 * T4 策略拓扑徽标守卫：AgentRunPanel 必须消费 intentionInfo.route 并展示
 * 直接执行 / 只读规划中 / 并行巡检等中文标签（无组件测试环境，按 ?raw 源码守卫）。
 */
import { describe, expect, it } from 'vitest'
import agentRunPanel from '@/components/agent/AgentRunPanel.vue?raw'

describe('AgentRunPanel 策略拓扑徽标（T4）', () => {
  it('消费 intentionInfo.route 并映射三策略与关键相位', () => {
    expect(agentRunPanel).toContain('agentStore.intentionInfo?.route')
    expect(agentRunPanel).toContain('react_direct')
    expect(agentRunPanel).toContain('plan_replan')
    expect(agentRunPanel).toContain('parallel_fanout')
    expect(agentRunPanel).toContain('只读规划中')
    expect(agentRunPanel).toContain('并行巡检')
    expect(agentRunPanel).toContain('data-testid="route-strategy-badge"')
  })

  it('没有 route 时不渲染徽标（旧 run 保持原样）', () => {
    expect(agentRunPanel).toContain("if (!route) return ''")
  })
})
