/**
 * M1-3 自动重规划提案前端守卫：activeReplanProposal 露出矩阵 + delta 保留提案字段 + 组件形状守卫。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { setActivePinia, createPinia } from 'pinia'
import bannerSrc from '@/components/home/PlanReplanBanner.vue?raw'
import progressSrc from '@/components/home/GoalPlanProgress.vue?raw'
import { applyDelta, type GoalPlanSnapshot, type PlanStatus, type ReplanProposal } from '@/utils/goal-plan-core'

vi.mock('@/api/client', () => ({
  goalPlanApi: {
    state: vi.fn(),
    createGoal: vi.fn(async () => ({})),
    approvePlan: vi.fn(async () => ({})),
    replanPlan: vi.fn(async () => ({ superseded_plan_id: 'p1', archived_steps: [] })),
    abandonPlan: vi.fn(async () => ({ abandoned: true, plan_id: 'p1' })),
    adjudicateGoal: vi.fn(async () => ({})),
    reviseGoal: vi.fn(async () => ({})),
  },
  subscribeGoalPlanProgress: vi.fn(() => () => {}),
}))

vi.mock('@/stores/toast', () => ({
  useToastStore: () => ({ error: vi.fn(), info: vi.fn() }),
}))

const { goalPlanApi } = await import('@/api/client')
const { useGoalPlanStore } = await import('@/stores/goal-plan')

function proposalFixture(): ReplanProposal {
  return {
    id: 'rp1', goal_id: 'g1', conversation_id: 'c1',
    old_plan_id: 'p1', new_plan_id: 'p2', reason: '连续 2 轮推进计划指纹无变化',
    replan_seq: 1, created_at: '2026-12-31 00:00:00',
    diff: { added: ['回滚配置'], removed: [], modified: [{ old: '重启', new: '灰度重启' }] },
  }
}

function snapFixture(status: PlanStatus, planId = 'p2'): GoalPlanSnapshot {
  return {
    goal: null,
    plan: {
      plan_id: planId, goal_id: 'g1', conversation_id: 'c1', version: 2,
      status, approved_by: '', approved_at: '', supersedes_plan_id: 'p1',
      created_at: '', updated_at: '',
    },
    steps: [],
    progress: { total: 0, pending: 0, in_progress: 0, completed: 0, blocked: 0, skipped: 0 },
    replan_proposal: proposalFixture(),
  }
}

describe('goal-plan 自动重规划提案', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.mocked(goalPlanApi.state).mockReset()
  })

  it('只有提案 new_plan_id 与当前待批计划一致时才露出横幅数据', async () => {
    const store = useGoalPlanStore()
    store.conversationId = 'c1'
    store.snapshot = snapFixture('awaiting_approval')
    expect(store.replanProposal).not.toBeNull()
    expect(store.activeReplanProposal?.new_plan_id).toBe('p2')

    // 用户批准后状态变 approved，横幅数据立即不再露出
    store.snapshot = snapFixture('approved')
    expect(store.activeReplanProposal).toBeNull()

    // 用户又手动重置生成了别的计划 -> 旧提案不再误展示
    store.snapshot = snapFixture('awaiting_approval', 'p3')
    expect(store.activeReplanProposal).toBeNull()

    // 无提案字段的旧快照兼容为 null
    store.snapshot = { ...snapFixture('awaiting_approval'), replan_proposal: undefined }
    expect(store.replanProposal).toBeNull()
  })

  it('loadSnapshot 拉取带 replan_proposal 的快照，approvePlan 动作后重新对齐', async () => {
    const apiState = vi.mocked(goalPlanApi.state)
    apiState.mockResolvedValueOnce(snapFixture('awaiting_approval'))
    const store = useGoalPlanStore()
    store.conversationId = 'c1'
    await store.loadSnapshot('c1')
    expect(store.activeReplanProposal?.diff.added).toEqual(['回滚配置'])

    apiState.mockResolvedValueOnce(snapFixture('approved'))
    await store.approvePlan('p2')
    expect(goalPlanApi.approvePlan).toHaveBeenCalledWith('p2')
    expect(store.snapshot.plan?.status).toBe('approved')
    expect(store.activeReplanProposal).toBeNull()
  })

  it('applyDelta 保留 replan_proposal 且不破坏旧快照键形状', () => {
    const snap = snapFixture('awaiting_approval')
    const merged = applyDelta(snap, { mode: 'delta', plan: snap.plan })
    expect(merged.replan_proposal?.id).toBe('rp1')

    const legacy: GoalPlanSnapshot = {
      goal: null, plan: null, steps: [],
      progress: { total: 0, pending: 0, in_progress: 0, completed: 0, blocked: 0, skipped: 0 },
    }
    expect('replan_proposal' in applyDelta(legacy, { mode: 'delta' })).toBe(false)
  })

  it('组件形状守卫：非模态横幅、无裸 console、无 any、主进度组件已挂载', () => {
    expect(bannerSrc).not.toContain('role="dialog"')
    expect(bannerSrc).not.toContain('role=\'dialog\'')
    expect(bannerSrc).not.toMatch(/console\.(warn|error)/)
    expect(bannerSrc).not.toContain(': any')
    expect(bannerSrc).toContain('gp.approvePlan')
    expect(bannerSrc).toContain('gp.abandonPlan')
    expect(bannerSrc).toContain('var(--accent-text)')
    expect(bannerSrc).not.toContain('color: var(--accent-primary)')
    expect(progressSrc).toContain('<PlanReplanBanner />')
  })
})
