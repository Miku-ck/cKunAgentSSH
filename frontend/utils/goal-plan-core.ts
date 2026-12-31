/**
 * goal / plan 前端纯逻辑 — 状态集合、转移矩阵、进度计算与 SSE delta 归并。
 *
 * 与后端 `backend/agent/harness/goal_plan_fsm.py`、`backend/db/goal_plan_store.py`
 * 的 DDL 注释**手工同源**：状态取值与合法转移两侧必须一致，改动必须同步。
 * 归并函数只做纯计算（无网络、无 store 依赖），供 `frontend/stores/goal-plan.ts`
 * 在订阅总线上消费 `goal_plan_progress` 事件使用。
 */

export type GoalStatus = 'draft' | 'active' | 'achieved' | 'revised' | 'abandoned'
export type GoalAdjudication = 'pending' | 'user_confirmed' | 'auto_suggested'
export type PlanStatus =
  | 'draft' | 'awaiting_approval' | 'approved' | 'active'
  | 'superseded' | 'completed' | 'abandoned'
export type StepStatus = 'pending' | 'in_progress' | 'completed' | 'blocked' | 'skipped'

/** 与后端 ACTIVE_PLAN_STATUSES 同值：同会话至多一个活动 plan。 */
export const ACTIVE_PLAN_STATUSES: readonly PlanStatus[] = [
  'awaiting_approval', 'approved', 'active',
]

/** 与后端 LEGAL_STEP_TRANSITIONS 同值：键为当前状态，值为允许的目标状态。 */
export const LEGAL_STEP_TRANSITIONS: Readonly<Record<StepStatus, readonly StepStatus[]>> = {
  pending: ['in_progress', 'skipped'],
  in_progress: ['completed', 'blocked'],
  blocked: ['in_progress'],
  completed: [],
  skipped: [],
}

export interface GoalCriterion {
  id: string
  text: string
  met: boolean
  evidence: string
}

export interface GoalInfo {
  goal_id: string
  conversation_id: string
  title: string
  statement: string
  context: string
  criteria: GoalCriterion[]
  status: GoalStatus
  version: number
  adjudication: GoalAdjudication
  adjudicated_by: string
  created_at: string
  updated_at: string
}

export interface PlanInfo {
  plan_id: string
  goal_id: string
  conversation_id: string
  version: number
  status: PlanStatus
  approved_by: string
  approved_at: string
  supersedes_plan_id: string
  created_at: string
  updated_at: string
}

export interface StepInfo {
  step_id: string
  plan_id: string
  ordinal: number
  title: string
  detail: string
  status: StepStatus
  blocked_reason: string
  evidence: string
  run_id: string
  iteration: number
  started_at: string
  finished_at: string
  updated_at: string
}

export interface GoalPlanProgress {
  total: number
  pending: number
  in_progress: number
  completed: number
  blocked: number
  skipped: number
}

export interface ReplanProposalDiff {
  added: string[]
  removed: string[]
  modified: Array<{ old: string; new: string }>
  old_hosts?: string[]
  new_hosts?: string[]
  host_scope_expanded?: boolean
  unexpected_hosts?: string[]
}

export interface ReplanProposal {
  id: string
  goal_id: string
  conversation_id: string
  old_plan_id: string
  new_plan_id: string
  reason: string
  replan_seq: number
  created_at: string
  diff: ReplanProposalDiff
}

export interface GoalPlanSnapshot {
  goal: GoalInfo | null
  plan: PlanInfo | null
  steps: StepInfo[]
  progress: GoalPlanProgress
  /** 最近一次自动重规划提案（GET /goal-plan/state 附带；无则缺省或为 null） */
  replan_proposal?: ReplanProposal | null
  /** 自动推进调度态（GET /goal-plan/state 只读附带；无调度行时为 null） */
  continuation?: GoalContinuationInfo | null
}

/** 与后端 goal_continuations 表同源（paused/stop_reason/attempts/...）。 */
export interface GoalContinuationInfo {
  paused: boolean
  stop_reason: string
  attempts: number
  no_progress: number
  next_run_at: number
  last_attempt_at: number
}

/** SSE `goal_plan_progress` 事件 payload。mode=snapshot 是「重新拉 REST 全量」
 *  的信号（事件刻意不带完整 steps —— `steps` 键已被澄清向导占用）；mode=delta
 *  携带单条 step 由前端按 id 归并。 */
export interface GoalPlanDelta {
  mode: 'snapshot' | 'delta'
  goal?: GoalInfo | null
  plan?: PlanInfo | null
  step?: StepInfo | null
  progress?: GoalPlanProgress
}

export function emptySnapshot(): GoalPlanSnapshot {
  return {
    goal: null,
    plan: null,
    steps: [],
    progress: { total: 0, pending: 0, in_progress: 0, completed: 0, blocked: 0, skipped: 0 },
  }
}

/** 判定一次 step 跃迁是否合法（与后端 can_transition 同语义，fail-closed）。 */
export function canTransition(
  current: StepStatus,
  target: StepStatus,
  evidence = '',
  blockedReason = '',
): { ok: boolean; reason: string } {
  if (!(current in LEGAL_STEP_TRANSITIONS)) {
    return { ok: false, reason: `未知当前状态 ${current}` }
  }
  if (!LEGAL_STEP_TRANSITIONS[current].includes(target)) {
    return { ok: false, reason: `不允许 ${current} → ${target} 的状态转移` }
  }
  if (target === 'completed' && !evidence.trim()) {
    return { ok: false, reason: '转移到 completed 必须携带 evidence（完成证据）' }
  }
  if (target === 'blocked' && !blockedReason.trim()) {
    return { ok: false, reason: '转移到 blocked 必须携带 blocked_reason（受阻原因）' }
  }
  return { ok: true, reason: '' }
}

/** 按状态分桶统计步骤进度（未知状态不计入任何分桶，total 仍取条数）。 */
export function computeProgress(steps: StepInfo[]): GoalPlanProgress {
  const counts: GoalPlanProgress = {
    total: steps.length, pending: 0, in_progress: 0, completed: 0, blocked: 0, skipped: 0,
  }
  for (const step of steps) {
    if (step && step.status in counts) {
      counts[step.status] += 1
    }
  }
  return counts
}

/** 全部条目 met 才算达成（空 criteria 不算达成）。 */
export function allCriteriaMet(criteria: GoalCriterion[]): boolean {
  if (criteria.length === 0) {
    return false
  }
  return criteria.every(item => item.met)
}

/**
 * 把一条 `goal_plan_progress` 事件归并进当前快照（字段级替换 + step 按 id 归并）：
 * - `goal` / `plan` / `progress`：字段存在即整体替换（服务端真值优先）；
 * - `step`：按 step_id 原位替换，未知 id 追加（UI 不丢新步骤）并重算 progress；
 * - 完整步骤列表不在事件里（`steps` 键已被澄清向导占用）：mode=snapshot 时
 *   store 应重新拉取 REST 全量后再归并。
 * 返回新对象，不修改入参快照。
 */
export function applyDelta(
  snapshot: GoalPlanSnapshot,
  delta: GoalPlanDelta,
): GoalPlanSnapshot {
  const next: GoalPlanSnapshot = {
    goal: delta.goal !== undefined ? delta.goal : snapshot.goal,
    plan: delta.plan !== undefined ? delta.plan : snapshot.plan,
    steps: snapshot.steps,
    progress: delta.progress !== undefined ? delta.progress : snapshot.progress,
    // 保留已拉到的提案 diff / 调度态；入参原本没带该键时不新增键，保持旧调用方形状不变
    ...(snapshot.replan_proposal !== undefined ? { replan_proposal: snapshot.replan_proposal } : {}),
    ...(snapshot.continuation !== undefined ? { continuation: snapshot.continuation } : {}),
  }
  if (delta.step) {
    const incoming = delta.step
    const index = next.steps.findIndex(item => item.step_id === incoming.step_id)
    next.steps = index >= 0
      ? next.steps.map((item, i) => (i === index ? incoming : item))
      : [...next.steps, incoming]
    next.progress = computeProgress(next.steps)
  }
  return next
}
