/**
 * 后台执行回显（#1）纯逻辑回归：消息尾部对齐、后台活跃条件、delta 保留调度态。
 */
import { describe, expect, it } from 'vitest'
import {
  isBackgroundEchoActive,
  mapBackendRows,
  mergeBackendMessages,
} from '@/utils/background-echo'
import { applyDelta } from '@/utils/goal-plan-core'
import type { GoalInfo, GoalPlanSnapshot, PlanInfo } from '@/utils/goal-plan-core'
import type { ModeMessage } from '@/types/chat'

function msg(role: 'user' | 'assistant', content: string, id = ''): ModeMessage {
  return { id: id || `${role}-${content}`, role, content, created_at: '' }
}

function goal(status: GoalInfo['status'] = 'active'): GoalInfo {
  return {
    goal_id: 'g1', conversation_id: 'c1', title: '', statement: '完成巡检',
    context: '', criteria: [], status, version: 1, adjudication: 'pending',
    adjudicated_by: '', created_at: '', updated_at: '',
  }
}

function plan(status: PlanInfo['status'] = 'approved'): PlanInfo {
  return {
    plan_id: 'p1', goal_id: 'g1', conversation_id: 'c1', version: 1, status,
    approved_by: 'user', approved_at: '', supersedes_plan_id: '', created_at: '', updated_at: '',
  }
}

function snapshot(over: Partial<GoalPlanSnapshot> = {}): GoalPlanSnapshot {
  return {
    goal: goal(),
    plan: plan(),
    steps: [],
    progress: { total: 2, pending: 1, in_progress: 0, completed: 1, blocked: 0, skipped: 0 },
    continuation: {
      paused: false, stop_reason: '', attempts: 1, no_progress: 0,
      next_run_at: 0, last_attempt_at: 0,
    },
    ...over,
  }
}

describe('mapBackendRows', () => {
  it('agent_trace 归一为 agentTrace 且不再保留 snake_case 键', () => {
    const row = {
      ...msg('assistant', '后台回答', 'ba2'),
      agent_trace: { status: 'completed' } as never,
    }
    const [mapped] = mapBackendRows([row])
    expect(mapped.agentTrace).toEqual({ status: 'completed' })
    expect('agent_trace' in mapped).toBe(false)
  })
})

describe('mergeBackendMessages', () => {
  it('本地尾消息命中锚点：只追加后台新增的消息', () => {
    const local = [msg('user', '帮我巡检', 'u1'), msg('assistant', '先看磁盘', 'a1')]
    const server = [
      msg('user', '帮我巡检', 'bu1'), msg('assistant', '先看磁盘', 'ba1'),
      msg('user', '[系统] 自动接续已批准目标计划。', 'bu2'),
      msg('assistant', '后台步骤完成，已附证据', 'ba2'),
    ]
    const merged = mergeBackendMessages(local, server)
    expect(merged).not.toBe(local)
    expect(merged.map((m) => m.content)).toEqual([
      '帮我巡检', '先看磁盘', '[系统] 自动接续已批准目标计划。', '后台步骤完成，已附证据',
    ])
    expect(merged[0]).toBe(local[0])  // 旧消息对象保持不动
  })

  it('服务端没有新消息 → 返回原数组引用（不写回）', () => {
    const local = [msg('user', '你好', 'u1'), msg('assistant', '你好呀', 'a1')]
    const server = [msg('user', '你好', 'bu1'), msg('assistant', '你好呀', 'ba1')]
    expect(mergeBackendMessages(local, server)).toBe(local)
  })

  it('服务端落后于本地（刚发完尚未落库）→ 绝不回滚本地', () => {
    const local = [msg('user', '你好', 'u1'), msg('assistant', '刚生成的回复', 'temp')]
    const server = [msg('user', '你好', 'bu1')]
    expect(mergeBackendMessages(local, server)).toBe(local)
  })

  it('服务端窗口更长但对不齐锚点 → 采用服务端窗口', () => {
    const local = [msg('user', '旧内容', 'u1')]
    const server = [
      msg('user', '更早的历史', 'b0'),
      msg('user', '帮我巡检', 'bu1'), msg('assistant', '后台回答', 'ba1'),
    ]
    expect(mergeBackendMessages(local, server)).toEqual(server)
  })

  it('本地为空直接采用服务端；服务端为空保持本地', () => {
    const server = [msg('user', 'x', 'b1')]
    expect(mergeBackendMessages([], server)).toEqual(server)
    const local = [msg('user', 'x', 'u1')]
    expect(mergeBackendMessages(local, [])).toBe(local)
  })

  it('同文重复消息按前一条一起校验锚点，避免锚错位置', () => {
    const local = [
      msg('user', '继续', 'u1'), msg('assistant', '好', 'a1'),
      msg('user', '继续', 'u2'),
    ]
    const server = [
      msg('user', '继续', 'b0'), msg('assistant', '好', 'b1'),
      msg('user', '继续', 'bu2'), msg('assistant', '第二轮完成', 'ba2'),
    ]
    const merged = mergeBackendMessages(local, server)
    expect(merged.map((m) => m.content)).toEqual(['继续', '好', '继续', '第二轮完成'])
  })
})

describe('isBackgroundEchoActive', () => {
  it('目标 active + 计划已批准 + 仍有未完成步骤 + 调度未暂停 → 轮询', () => {
    expect(isBackgroundEchoActive(snapshot())).toBe(true)
    expect(isBackgroundEchoActive(snapshot({ plan: plan('active') }))).toBe(true)
  })

  it('调度暂停 / 无调度行 / 计划待批准 / 步骤全完成 → 不轮询', () => {
    expect(isBackgroundEchoActive(snapshot({
      continuation: {
        paused: true, stop_reason: 'awaiting_replan_approval', attempts: 2,
        no_progress: 1, next_run_at: 0, last_attempt_at: 0,
      },
    }))).toBe(false)
    expect(isBackgroundEchoActive(snapshot({ continuation: null }))).toBe(false)
    expect(isBackgroundEchoActive(snapshot({ plan: plan('awaiting_approval') }))).toBe(false)
    expect(isBackgroundEchoActive(snapshot({
      progress: { total: 2, pending: 0, in_progress: 0, completed: 2, blocked: 0, skipped: 0 },
    }))).toBe(false)
    expect(isBackgroundEchoActive(snapshot({ goal: goal('achieved') }))).toBe(false)
  })
})

describe('applyDelta 保留调度态', () => {
  it('delta 归并后 continuation 不回退丢失', () => {
    const snap = snapshot()
    const next = applyDelta(snap, { mode: 'delta', progress: { ...snap.progress, completed: 2 } })
    expect(next.continuation).toEqual(snap.continuation)
    expect(next.progress.completed).toBe(2)
  })
})
