<template>
  <div v-if="gp.hasContent" class="gp-panel" data-testid="goal-plan-progress">
    <!-- 目标卡：陈述 + 逐条标准勾选态；裁决与修订由用户显式操作 -->
    <div v-if="gp.snapshot.goal" class="gp-goal">
      <div class="gp-goal-head">
        <span class="gp-badge" :class="goalBadgeClass">{{ goalStatusLabel }}</span>
        <h3 class="gp-goal-title" :title="gp.snapshot.goal.statement">
          {{ gp.snapshot.goal.title || gp.snapshot.goal.statement }}
        </h3>
        <span class="gp-ver">v{{ gp.snapshot.goal.version }}</span>
      </div>
      <p class="gp-statement">{{ gp.snapshot.goal.statement }}</p>
      <ul v-if="gp.snapshot.goal.criteria.length" class="gp-criteria">
        <li
          v-for="c in gp.snapshot.goal.criteria"
          :key="c.id"
          class="gp-criterion"
          :class="{ met: c.met }"
          :title="c.evidence || c.text"
        >
          <span class="gp-tick">{{ c.met ? '✓' : '○' }}</span>
          <span class="gp-criterion-text">{{ c.text }}</span>
        </li>
      </ul>
      <div v-if="!editing" class="gp-actions gp-goal-actions">
        <button
          v-if="goalAdjudicable"
          class="btn btn-xs btn-new"
          :disabled="gp.busy"
          @click="onConfirmAchieved"
        >确认达成</button>
        <button class="btn btn-xs btn-outline" :disabled="gp.busy" @click="onBeginRevise">修订标准</button>
      </div>
      <!-- 修订表单：statement + 逐行标准；提交走乐观锁（expected_version） -->
      <div v-else class="gp-edit">
        <label class="gp-edit-label">
          目标陈述
          <textarea v-model="editStatement" class="gp-input" rows="2" />
        </label>
        <label class="gp-edit-label">
          成功标准（每行一条）
          <textarea v-model="editCriteria" class="gp-input" rows="3" />
        </label>
        <div class="gp-actions">
          <button class="btn btn-xs btn-new" :disabled="gp.busy || !canSubmitRevise" @click="onSubmitRevise">保存</button>
          <button class="btn btn-xs btn-outline" :disabled="gp.busy" @click="onCancelRevise">取消</button>
        </div>
      </div>
    </div>

    <!-- 自动重规划 diff 确认横幅（仅当前计划为自动提案产物且待批准时出现） -->
    <PlanReplanBanner />

    <!-- 计划卡：状态徽标 + 进度条 + 步骤列表 + 用户侧动作 -->
    <div v-if="gp.snapshot.plan" class="gp-plan">
      <div class="gp-plan-head">
        <span class="gp-badge" :class="planBadgeClass">{{ planStatusLabel }}</span>
        <span class="gp-plan-title">计划 v{{ gp.snapshot.plan.version }}</span>
        <span class="gp-progress-num">{{ gp.snapshot.progress.completed }}/{{ gp.snapshot.progress.total }}</span>
        <div class="gp-actions">
          <button
            v-if="gp.awaitingApproval && !editingSteps"
            class="btn btn-xs btn-outline"
            data-testid="goal-plan-edit-steps"
            :disabled="gp.busy"
            @click="onBeginEditSteps"
          >编辑步骤</button>
          <button
            v-if="gp.awaitingApproval"
            class="btn btn-xs btn-new"
            :disabled="gp.busy"
            @click="onApprove"
          >批准计划</button>
          <template v-if="gp.planActionable && !gp.awaitingApproval">
            <button class="btn btn-xs btn-outline" :disabled="gp.busy" @click="onReplan">重置</button>
            <button class="btn btn-xs btn-danger" :disabled="gp.busy" @click="onAbandon">放弃</button>
          </template>
        </div>
      </div>
      <div class="gp-bar" role="progressbar" :aria-valuenow="gp.snapshot.progress.completed"
           aria-valuemin="0" :aria-valuemax="gp.snapshot.progress.total">
        <div class="gp-bar-fill" :style="{ width: progressPct + '%' }" />
      </div>
      <!-- 后台自动推进调度态（T3 控制面）：可随时手动暂停/恢复，不改变目标裁决与计划步骤 -->
      <div v-if="cont" class="gp-cont" data-testid="goal-plan-continuation">
        <span class="gp-badge" :class="cont.paused ? 'wait' : 'run'">{{ continuationLabel }}</span>
        <span v-if="cont.attempts > 0" class="gp-cont-meta">已尝试 {{ cont.attempts }} 次</span>
        <span v-if="!cont.paused && nextRunLabel" class="gp-cont-meta">下次 {{ nextRunLabel }}</span>
        <div class="gp-actions">
          <button v-if="cont.paused" class="btn btn-xs btn-outline" :disabled="gp.busy" @click="onResumeContinuation">恢复推进</button>
          <button v-else class="btn btn-xs btn-outline" :disabled="gp.busy" @click="onPauseContinuation">暂停推进</button>
        </div>
      </div>
      <ol v-if="!editingSteps" class="gp-steps">
        <li
          v-for="s in gp.snapshot.steps"
          :key="s.step_id"
          class="gp-step"
          :class="s.status"
        >
          <span class="gp-step-mark">{{ statusMark(s.status) }}</span>
          <span class="gp-step-title">{{ s.ordinal }}. {{ s.title }}</span>
          <span v-if="s.evidence" class="gp-evidence" :title="s.evidence">{{ s.evidence }}</span>
          <span v-if="s.blocked_reason" class="gp-blocked" :title="s.blocked_reason">
            受阻：{{ s.blocked_reason }}
          </span>
        </li>
      </ol>
      <!-- 批准前步骤编辑（T6）：整表替换、可增删与上下移动；保存不改变批准门状态 -->
      <div v-else class="gp-steps-edit" data-testid="goal-plan-steps-editor">
        <div v-for="(d, i) in stepDrafts" :key="i" class="gp-step-row">
          <span class="gp-step-idx">{{ i + 1 }}.</span>
          <input
            v-model="d.title"
            class="gp-input gp-step-input"
            maxlength="120"
            placeholder="步骤标题"
            aria-label="步骤标题"
          />
          <input
            v-model="d.detail"
            class="gp-input gp-step-input"
            maxlength="1000"
            placeholder="步骤说明（可选）"
            aria-label="步骤说明"
          />
          <div class="gp-actions">
            <button class="btn btn-xs btn-outline" :disabled="i === 0" title="上移" @click="moveStep(i, -1)">↑</button>
            <button class="btn btn-xs btn-outline" :disabled="i === stepDrafts.length - 1" title="下移" @click="moveStep(i, 1)">↓</button>
            <button class="btn btn-xs btn-danger" :disabled="stepDrafts.length <= 1" title="删除" @click="removeStep(i)">删</button>
          </div>
        </div>
        <div class="gp-actions gp-steps-edit-actions">
          <button class="btn btn-xs btn-outline" :disabled="stepDrafts.length >= MAX_STEP_DRAFTS" @click="addStep">添加步骤</button>
          <button class="btn btn-xs btn-new" :disabled="gp.busy || !canSaveSteps" @click="onSaveSteps">保存步骤</button>
          <button class="btn btn-xs btn-outline" :disabled="gp.busy" @click="onCancelEditSteps">取消</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useConfirm } from '@/composables/useConfirm'
import { useGoalPlanStore } from '@/stores/goal-plan'
import type { GoalStatus, PlanStatus, StepStatus } from '@/utils/goal-plan-core'
import PlanReplanBanner from './PlanReplanBanner.vue'

const gp = useGoalPlanStore()
const { confirm } = useConfirm()

const editing = ref(false)
const editStatement = ref('')
const editCriteria = ref('')

interface StepDraft { title: string; detail: string }
const MAX_STEP_DRAFTS = 30
const editingSteps = ref(false)
const stepDrafts = ref<StepDraft[]>([])

const canSaveSteps = computed(() =>
  stepDrafts.value.length > 0 && stepDrafts.value.every(d => d.title.trim().length > 0))

function onBeginEditSteps(): void {
  stepDrafts.value = gp.snapshot.steps.map(s => ({ title: s.title, detail: s.detail }))
  if (stepDrafts.value.length === 0) stepDrafts.value = [{ title: '', detail: '' }]
  editingSteps.value = true
}

function onCancelEditSteps(): void {
  editingSteps.value = false
  stepDrafts.value = []
}

function addStep(): void {
  if (stepDrafts.value.length < MAX_STEP_DRAFTS) stepDrafts.value.push({ title: '', detail: '' })
}

function removeStep(index: number): void {
  if (stepDrafts.value.length > 1) stepDrafts.value.splice(index, 1)
}

function moveStep(index: number, delta: number): void {
  const target = index + delta
  if (target < 0 || target >= stepDrafts.value.length) return
  const [item] = stepDrafts.value.splice(index, 1)
  if (item) stepDrafts.value.splice(target, 0, item)
}

async function onSaveSteps(): Promise<void> {
  const planId = gp.snapshot.plan?.plan_id
  if (!planId || !canSaveSteps.value) return
  const ok = await confirm({
    title: '保存计划步骤',
    message: '保存后待批计划的步骤列表按当前顺序整表替换（编号重排、状态重置为待执行）。确认保存？',
    confirmText: '保存步骤',
  })
  if (!ok) return
  await gp.savePlanSteps(planId, stepDrafts.value.map(d => ({
    title: d.title.trim(), detail: d.detail.trim(),
  })))
  editingSteps.value = false
  stepDrafts.value = []
}

const goalAdjudicable = computed(() => {
  const status = gp.snapshot.goal?.status
  return status !== undefined && status !== 'achieved' && status !== 'abandoned'
})

const canSubmitRevise = computed(() =>
  editStatement.value.trim().length > 0 && editCriteria.value.trim().length > 0)

const GOAL_LABELS: Record<GoalStatus, string> = {
  draft: '草案', active: '进行中', achieved: '已达成', revised: '已修订', abandoned: '已放弃',
}
const PLAN_LABELS: Record<PlanStatus, string> = {
  draft: '草案', awaiting_approval: '等待批准', approved: '已批准', active: '执行中',
  superseded: '已重置', completed: '已完成', abandoned: '已放弃',
}

const goalStatusLabel = computed(() =>
  gp.snapshot.goal ? GOAL_LABELS[gp.snapshot.goal.status] ?? gp.snapshot.goal.status : '')
const planStatusLabel = computed(() =>
  gp.snapshot.plan ? PLAN_LABELS[gp.snapshot.plan.status] ?? gp.snapshot.plan.status : '')

const goalBadgeClass = computed(() => ({
  achieved: 'ok', active: 'run', abandoned: 'off', revised: 'off', draft: 'wait',
}[gp.snapshot.goal?.status ?? 'draft'] ?? 'wait'))
const planBadgeClass = computed(() => ({
  awaiting_approval: 'wait', approved: 'ok', active: 'run',
  completed: 'ok', superseded: 'off', abandoned: 'off', draft: 'wait',
}[gp.snapshot.plan?.status ?? 'draft'] ?? 'wait'))

const progressPct = computed(() => {
  const total = gp.snapshot.progress.total
  return total > 0 ? Math.round((gp.snapshot.progress.completed / total) * 100) : 0
})

// 仅已批准/执行中的计划展示自动推进控制条；待批计划尚未进入后台调度
const cont = computed(() => {
  const c = gp.snapshot.continuation ?? null
  const status = gp.snapshot.plan?.status
  return c && (status === 'approved' || status === 'active') ? c : null
})

const CONTINUATION_REASONS: Record<string, string> = {
  user_resumed: '自动推进中',
  user_paused: '已手动暂停',
  no_progress: '连续无进展已暂停',
  attempt_budget: '尝试次数已耗尽',
  budget: '预算上限已暂停',
  permission: '等待权限处理',
  human_help: '等待人工介入',
  awaiting_replan_approval: '等待批准重规划',
  replan_cooldown: '重规划冷却中',
  replan_budget: '重规划预算已耗尽',
  replan_failed: '重规划生成失败',
  plan_changed: '计划已变更',
  steps_complete: '步骤已全部完成',
}

const continuationLabel = computed(() => {
  const c = cont.value
  if (!c) return ''
  if (!c.paused) return '自动推进中'
  return CONTINUATION_REASONS[c.stop_reason] ?? (c.stop_reason || '已暂停')
})

const nextRunLabel = computed(() => {
  const ts = cont.value?.next_run_at ?? 0
  if (!ts) return ''
  const d = new Date(ts * 1000)
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
})

function onPauseContinuation(): void {
  const goalId = gp.snapshot.goal?.goal_id
  if (goalId) void gp.pauseContinuation(goalId)
}

function onResumeContinuation(): void {
  const goalId = gp.snapshot.goal?.goal_id
  if (goalId) void gp.resumeContinuation(goalId)
}

function statusMark(status: StepStatus): string {
  return { pending: '○', in_progress: '▶', completed: '✓', blocked: '!', skipped: '−' }[status]
}

async function onConfirmAchieved(): Promise<void> {
  const goal = gp.snapshot.goal
  if (!goal) return
  const met = goal.criteria.filter(c => c.met).length
  // 目标达成由用户最终裁决，与逐条自检解耦（criteria.met 当前无生产写入路径）；
  // 文案说出实情，而不是拿 allCriteriaMet 硬阻断裁决。
  const ok = await confirm({
    title: '确认目标达成',
    message: `目标达成由你最终裁决，与逐条标准自检独立。当前 ${goal.criteria.length} 条标准中 ${met} 条标记已满足。确认此目标已达成？`,
    confirmText: '确认达成',
  })
  if (ok) void gp.adjudicateGoal(goal.goal_id, { adjudication: 'user_confirmed', achieved: true })
}

function onBeginRevise(): void {
  const goal = gp.snapshot.goal
  if (!goal) return
  editStatement.value = goal.statement
  editCriteria.value = goal.criteria.map(c => c.text).join('\n')
  editing.value = true
}

function onCancelRevise(): void {
  editing.value = false
}

async function onSubmitRevise(): Promise<void> {
  const goal = gp.snapshot.goal
  if (!goal || !canSubmitRevise.value) return
  const ok = await confirm({
    title: '修订目标标准',
    message: '保存后目标版本递增，成功标准的勾选态重置为未满足，需要重新验收。确认保存？',
    confirmText: '保存修订',
  })
  if (!ok) return
  await gp.reviseGoal(goal.goal_id, {
    expected_version: goal.version,
    statement: editStatement.value.trim(),
    criteria: editCriteria.value.split('\n').map(s => s.trim()).filter(Boolean),
  })
  editing.value = false
}

async function onApprove(): Promise<void> {
  const planId = gp.snapshot.plan?.plan_id
  if (!planId) return
  const ok = await confirm({
    title: '批准计划',
    message: '批准后模型将按步骤执行（写操作解除只读强制）。确认批准？',
    confirmText: '批准',
  })
  if (ok) void gp.approvePlan(planId)
}

async function onReplan(): Promise<void> {
  const planId = gp.snapshot.plan?.plan_id
  if (!planId) return
  const ok = await confirm({
    title: '重置计划',
    message: '重置后当前计划归档，已完成步骤与证据保留，模型将重新提出计划。确认重置？',
    confirmText: '重置',
  })
  if (ok) void gp.replanPlan(planId)
}

async function onAbandon(): Promise<void> {
  const planId = gp.snapshot.plan?.plan_id
  if (!planId) return
  const ok = await confirm({
    title: '放弃计划',
    message: '放弃后本计划终止且不可恢复。确认放弃？',
    confirmText: '放弃',
    danger: true,
  })
  if (ok) void gp.abandonPlan(planId)
}
</script>

<style scoped>
/* 输入区上方的会话级进度面板：与 ApprovalDock 同层级、同为「不属于消息流」
   的常驻卡。颜色全走令牌（DESIGN.md），强调用 --accent-primary（主题感知强调色）。 */
.gp-panel {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-8);
  margin-bottom: var(--spacing-8);
  padding: var(--spacing-10) var(--spacing-12);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-lg);
}

.gp-goal-head,
.gp-focus {
  outline: 1px solid var(--accent-primary);
  outline-offset: var(--spacing-2);
  border-radius: var(--radius-sm);
}

.gp-goal-actions {
  margin-top: var(--spacing-8);
}

.gp-edit {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-8);
  margin-top: var(--spacing-8);
}

.gp-edit-label {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-4);
  color: var(--text-secondary);
  font-size: 0.8462rem;
}

.gp-input {
  width: 100%;
  box-sizing: border-box;
  padding: var(--spacing-6) var(--spacing-8);
  background: var(--bg-input);
  border: 1px solid var(--border-input);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font: inherit;
  font-size: 0.8462rem;
  line-height: var(--line-height-normal);
  resize: vertical;
}

.gp-input:focus-visible {
  outline: 1px solid var(--accent-primary);
}

.gp-plan-head {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
}

.gp-goal-title {
  margin: 0;
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 0.9231rem;
  font-weight: 600;
  color: var(--text-primary);
}

.gp-plan-title {
  flex: 1;
  color: var(--text-primary);
  font-size: 0.9231rem;
  font-weight: 600;
}

.gp-ver {
  color: var(--text-tertiary);
  font-size: 0.8462rem;
}

.gp-badge {
  flex-shrink: 0;
  padding: 1px var(--spacing-8);
  border-radius: var(--radius-pill);
  font-size: 0.7692rem;
  border: 1px solid var(--border-subtle);
  color: var(--text-secondary);
}

.gp-badge.wait { border-color: var(--status-warn-text); color: var(--status-warn-text); }
.gp-badge.ok { border-color: var(--status-success-text); color: var(--status-success-text); }
.gp-badge.run { border-color: var(--accent-primary); color: var(--accent-text); }
.gp-badge.off { color: var(--text-tertiary); }

.gp-statement {
  margin: var(--spacing-6) 0 0;
  color: var(--text-secondary);
  font-size: 0.8462rem;
  line-height: var(--line-height-normal);
}

.gp-criteria {
  list-style: none;
  margin: var(--spacing-6) 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-4);
}

.gp-criterion {
  display: flex;
  align-items: baseline;
  gap: var(--spacing-6);
  color: var(--text-secondary);
  font-size: 0.8462rem;
}

.gp-criterion.met { color: var(--text-primary); }
.gp-criterion.met .gp-tick { color: var(--status-success-text); }

.gp-tick { flex-shrink: 0; }

.gp-criterion-text {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.gp-progress-num {
  flex-shrink: 0;
  color: var(--text-tertiary);
  font-size: 0.8462rem;
  font-variant-numeric: tabular-nums;
}

.gp-actions {
  display: flex;
  gap: var(--spacing-6);
  flex-shrink: 0;
}

.gp-bar {
  height: 4px;
  margin-top: var(--spacing-8);
  border-radius: var(--radius-pill);
  background: var(--bg-input);
  overflow: hidden;
}

.gp-bar-fill {
  height: 100%;
  border-radius: var(--radius-pill);
  background: var(--accent-primary);
  transition: width var(--transition-fast);
}

.gp-cont {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--spacing-8);
  margin-top: var(--spacing-6);
  font-size: 0.8462rem;
}

.gp-cont-meta {
  color: var(--text-tertiary);
  font-size: 0.8462rem;
  font-variant-numeric: tabular-nums;
}

.gp-cont .gp-actions {
  margin-left: auto;
}

.gp-steps-edit {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-6);
  margin-top: var(--spacing-8);
}

.gp-step-row {
  display: flex;
  align-items: center;
  gap: var(--spacing-6);
}

.gp-step-idx {
  flex-shrink: 0;
  min-width: 20px;
  color: var(--text-tertiary);
  font-size: 0.8462rem;
  font-variant-numeric: tabular-nums;
}

.gp-step-input {
  flex: 1;
  min-width: 0;
  padding: var(--spacing-4) var(--spacing-8);
}

.gp-steps-edit-actions {
  justify-content: flex-end;
}

.gp-steps {
  list-style: none;
  margin: var(--spacing-8) 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-4);
}

.gp-step {
  display: flex;
  align-items: baseline;
  gap: var(--spacing-6);
  font-size: 0.8462rem;
  color: var(--text-secondary);
}

.gp-step.completed { color: var(--text-tertiary); }
.gp-step.completed .gp-step-mark { color: var(--status-success-text); }
.gp-step.in_progress { color: var(--text-primary); }
.gp-step.in_progress .gp-step-mark { color: var(--accent-text); }
.gp-step.blocked { color: var(--status-warn-text); }
.gp-step.skipped .gp-step-mark { color: var(--text-tertiary); }

.gp-step-title { flex-shrink: 0; }

.gp-evidence,
.gp-blocked {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.gp-evidence { color: var(--text-tertiary); }
.gp-blocked { color: var(--status-warn-text); }
</style>

