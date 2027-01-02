<template>
  <section v-if="plan && plan.status !== 'abandoned'" class="ptc" :class="{ 'with-goal': !!gp.snapshot.goal }" data-testid="plan-task-card">
    <!-- 待确认：内联草稿编辑 + 确认并执行 / 保存草稿 / 放弃 -->
    <template v-if="plan.status === 'awaiting_approval'">
      <div class="ptc-head">
        <span class="ptc-badge wait">待确认</span>
        <span class="ptc-title">计划 v{{ plan.version }}</span>
        <span class="ptc-num">{{ stepDrafts.length }} 步</span>
      </div>
      <p class="ptc-hint">确认前只读，不会改动目标环境；确认后在当前对话按计划执行。</p>
      <div class="ptc-editor" data-testid="plan-steps-editor">
        <div v-for="(d, i) in stepDrafts" :key="i" class="ptc-draft-row">
          <span class="ptc-idx">{{ i + 1 }}</span>
          <input v-model="d.title" class="ptc-input" maxlength="120" placeholder="步骤标题" aria-label="步骤标题" />
          <input v-model="d.detail" class="ptc-input ptc-detail-input" maxlength="1000" placeholder="说明（可选）" aria-label="步骤说明" />
          <button type="button" class="icon-btn" title="上移" aria-label="上移步骤" :disabled="i === 0 || gp.busy" @click="moveStep(i, -1)">↑</button>
          <button type="button" class="icon-btn" title="下移" aria-label="下移步骤" :disabled="i === stepDrafts.length - 1 || gp.busy" @click="moveStep(i, 1)">↓</button>
          <button type="button" class="icon-btn" title="删除步骤" aria-label="删除步骤" :disabled="gp.busy" @click="removeStep(i)">×</button>
        </div>
      </div>
      <div class="ptc-actions">
        <button type="button" class="btn btn-xs btn-outline" :disabled="stepDrafts.length >= MAX_STEP_DRAFTS || gp.busy" @click="addStep">添加步骤</button>
        <button type="button" class="btn btn-xs btn-outline" data-testid="plan-save-draft" :disabled="gp.busy || !canSubmitDrafts" @click="onSaveDraft">保存草稿</button>
        <span v-if="savedHint" class="ptc-ok-note">草稿已保存</span>
        <span class="ptc-sp"></span>
        <button type="button" class="btn btn-xs btn-outline btn-danger" data-testid="plan-abandon" :disabled="gp.busy || agent.isRunning" @click="onAbandon">放弃</button>
        <button type="button" class="btn btn-xs btn-outline btn-primary" data-testid="plan-confirm-run" :disabled="gp.busy || approving || agent.isRunning || !canSubmitDrafts" @click="onConfirmAndRun">
          {{ approving ? '正在确认…' : '确认并执行' }}
        </button>
      </div>
    </template>

    <!-- 执行中 / 已完成：折叠摘要行 + 展开步骤与证据 -->
    <template v-else>
      <div class="ptc-summary" data-testid="plan-summary-row">
        <button type="button" class="ptc-toggle" :aria-expanded="expanded" @click="expanded = !expanded">
          <span class="ptc-caret">{{ expanded ? '▾' : '▸' }}</span>
          <span v-if="plan.status === 'active'" class="ptc-dot" :class="{ running: isCurrentRunActive }"></span>
          <span class="ptc-status-text">{{ plan.status === 'completed' ? `✓ ${doneCount}/${total} 步已完成` : `已完成 ${doneCount}/${total}` }}</span>
          <span v-if="plan.status === 'active' && !expanded" class="ptc-cur" :title="currentStepTitle">{{ currentStepTitle }}</span>
          <span v-if="plan.status === 'completed' && !expanded" class="ptc-cur">计划已完成</span>
        </button>
        <span v-if="adjustHint" class="ptc-adjust-note" role="status">{{ adjustHint }}</span>
        <span class="ptc-sp"></span>
        <button v-if="plan.status === 'active' && isCurrentRunActive" type="button" class="btn btn-xs btn-outline" @click="onStop">停止本轮</button>
        <button v-else-if="plan.status === 'active' && remainingCount > 0" type="button" class="btn btn-xs btn-outline btn-primary" data-testid="plan-continue" :disabled="agent.isRunning" @click="onContinue">继续执行（剩 {{ remainingCount }} 步）</button>
        <button v-if="plan.status === 'active'" type="button" class="btn btn-xs btn-outline btn-danger" :disabled="gp.busy || isCurrentRunActive" @click="onAbandon">放弃</button>
      </div>
      <ol v-if="expanded" class="ptc-steps" data-testid="plan-steps-list">
        <li v-for="s in steps" :key="s.step_id" class="ptc-step" :class="s.status">
          <div class="ptc-step-line">
            <span class="ptc-mark">{{ statusMark(s.status) }}</span>
            <span class="ptc-step-title">{{ s.ordinal }}. {{ s.title }}</span>
            <span class="ptc-step-state">{{ STEP_LABELS[s.status] }}</span>
          </div>
          <p v-if="s.detail" class="ptc-step-sub">{{ s.detail }}</p>
          <p v-if="s.evidence" class="ptc-step-sub" :title="s.evidence">证据：{{ s.evidence }}</p>
          <p v-if="s.blocked_reason" class="ptc-blocked" :title="s.blocked_reason">受阻：{{ s.blocked_reason }}</p>
          <ul v-if="s.status === 'in_progress' && activitySummaries(s).length" class="ptc-acts">
            <li v-for="(line, idx) in activitySummaries(s)" :key="idx">{{ line }}</li>
          </ul>
        </li>
      </ol>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { useConfirm } from '@/composables/useConfirm'
import { useAgentStore } from '@/stores/agent'
import { useGoalPlanStore } from '@/stores/goal-plan'
import { useSshAiStore } from '@/stores/ssh-ai'
import type { StepInfo, StepStatus } from '@/utils/goal-plan-core'
import { recentStepToolSummaries } from '@/utils/plan-trace-groups'

const gp = useGoalPlanStore()
const agent = useAgentStore()
const sshAi = useSshAiStore()
const { confirm } = useConfirm()

const MAX_STEP_DRAFTS = 30
const STEP_LABELS: Record<StepStatus, string> = {
  pending: '待执行', in_progress: '进行中', completed: '已完成', blocked: '受阻', skipped: '已跳过',
}

const plan = computed(() => gp.snapshot.plan)
const steps = computed(() => gp.snapshot.steps)
const expanded = ref(false)
const approving = ref(false)
const savedHint = ref(false)
const adjustHint = ref('')
const stepDrafts = ref<Array<{ title: string; detail: string }>>([])

let savedTimer: ReturnType<typeof setTimeout> | null = null
let adjustTimer: ReturnType<typeof setTimeout> | null = null

const doneCount = computed(() =>
  steps.value.length
    ? steps.value.filter(s => s.status === 'completed' || s.status === 'skipped').length
    : gp.snapshot.progress.completed + gp.snapshot.progress.skipped)
const total = computed(() => steps.value.length || gp.snapshot.progress.total)
const remainingCount = computed(() =>
  steps.value.filter(s => s.status !== 'completed' && s.status !== 'skipped').length)
const currentStep = computed(() =>
  steps.value.find(s => s.status === 'in_progress') ?? steps.value.find(s => s.status === 'pending') ?? null)
const currentStepTitle = computed(() => currentStep.value ? `当前：${currentStep.value.title}` : (remainingCount.value ? '待继续' : '全部步骤已处理'))
const isCurrentRunActive = computed(() =>
  agent.isRunning && (!agent.currentConversationId || agent.currentConversationId === gp.conversationId))

const canSubmitDrafts = computed(() =>
  stepDrafts.value.filter(d => d.title.trim().length > 0).length > 0)

function cleanDrafts(): Array<{ title: string; detail: string }> {
  return stepDrafts.value
    .map(d => ({ title: d.title.trim(), detail: d.detail.trim() }))
    .filter(d => d.title.length > 0)
    .slice(0, MAX_STEP_DRAFTS)
}

watch(
  () => [gp.conversationId, plan.value?.plan_id, plan.value?.version, plan.value?.status] as const,
  (next, prev) => {
    const [cid, pid, ver, status] = next
    if (status === 'awaiting_approval') {
      stepDrafts.value = steps.value.map(s => ({ title: s.title, detail: s.detail }))
      if (stepDrafts.value.length === 0) stepDrafts.value = [{ title: '', detail: '' }]
    }
    if (prev && prev[0] === cid && prev[1] === pid && prev[3] === 'active' && status === 'active' && ver !== prev[2]) {
      adjustHint.value = '步骤已调整'
      if (adjustTimer) clearTimeout(adjustTimer)
      adjustTimer = setTimeout(() => { adjustHint.value = '' }, 2500)
    }
  },
  { immediate: true },
)

onUnmounted(() => {
  if (savedTimer) clearTimeout(savedTimer)
  if (adjustTimer) clearTimeout(adjustTimer)
})

function statusMark(status: StepStatus): string {
  return { pending: '○', in_progress: '▶', completed: '✓', blocked: '!', skipped: '−' }[status]
}

function activitySummaries(s: StepInfo): string[] {
  const live = recentStepToolSummaries(agent.toolCalls, s.ordinal, 3)
  if (live.length) return live
  return (s.activity ?? []).slice(-3).reverse().map(a => a.summary).filter(Boolean)
}

function addStep(): void {
  if (stepDrafts.value.length < MAX_STEP_DRAFTS) stepDrafts.value.push({ title: '', detail: '' })
}

function removeStep(index: number): void {
  stepDrafts.value.splice(index, 1)
}

function moveStep(index: number, delta: number): void {
  const target = index + delta
  if (target < 0 || target >= stepDrafts.value.length) return
  const [item] = stepDrafts.value.splice(index, 1)
  if (item) stepDrafts.value.splice(target, 0, item)
}

async function onSaveDraft(): Promise<void> {
  const p = plan.value
  if (!p || !canSubmitDrafts.value) return
  const ok = await gp.savePlanSteps(p.plan_id, cleanDrafts())
  if (ok) {
    savedHint.value = true
    if (savedTimer) clearTimeout(savedTimer)
    savedTimer = setTimeout(() => { savedHint.value = false }, 2000)
  }
}

async function onConfirmAndRun(): Promise<void> {
  const p = plan.value
  if (!p || approving.value || gp.busy || agent.isRunning || !canSubmitDrafts.value) return
  approving.value = true
  try {
    const ok = await gp.approvePlan(p.plan_id, cleanDrafts())
    if (!ok) return
    await sshAi.sendMessage('按已确认计划继续执行', { executePlanId: p.plan_id, approval: sshAi.approvalMode })
  } finally {
    approving.value = false
  }
}

function onContinue(): void {
  const p = plan.value
  if (!p || agent.isRunning) return
  void sshAi.sendMessage('继续执行剩余计划步骤', { executePlanId: p.plan_id, approval: sshAi.approvalMode })
}

function onStop(): void {
  agent.abort()
}

async function onAbandon(): Promise<void> {
  const p = plan.value
  if (!p) return
  const ok = await confirm({
    title: '放弃计划',
    message: '放弃后本计划终止且不可恢复（Goal 不受影响）。确认放弃？',
    confirmText: '放弃',
    danger: true,
  })
  if (ok) void gp.abandonPlan(p.plan_id)
}
</script>

<style scoped>
.ptc {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-8);
  color: var(--text-primary);
  font-size: 0.8462rem;
  line-height: var(--line-height-normal);
}

.ptc.with-goal {
  border-top: 1px solid var(--border-subtle);
  padding-top: var(--spacing-10);
}

.ptc-head,
.ptc-actions,
.ptc-summary {
  display: flex;
  align-items: center;
  gap: var(--spacing-6);
}

.ptc-head .ptc-title {
  font-weight: 600;
  font-size: 0.9231rem;
}

.ptc-num {
  color: var(--text-tertiary);
  font-size: 0.8462rem;
  font-variant-numeric: tabular-nums;
}

.ptc-sp {
  flex: 1;
}

.ptc-badge {
  flex-shrink: 0;
  padding: 1px var(--spacing-8);
  border-radius: var(--radius-pill);
  font-size: 0.7692rem;
  border: 1px solid var(--status-warn-text);
  color: var(--status-warn-text);
}

.ptc-hint {
  margin: 0;
  color: var(--text-secondary);
  font-size: 0.8462rem;
}

.ptc-editor {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-6);
}

.ptc-draft-row {
  display: flex;
  align-items: center;
  gap: var(--spacing-4);
}

.ptc-idx {
  flex-shrink: 0;
  min-width: 18px;
  text-align: right;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

.ptc-input {
  flex: 1;
  min-width: 0;
  padding: var(--spacing-4) var(--spacing-8);
  background: var(--bg-input);
  border: 1px solid var(--border-input);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font-family: var(--font-sans);
  font-size: 0.8462rem;
  line-height: var(--line-height-normal);
}

.ptc-detail-input {
  flex: 1.2;
}

.ptc-input:focus-visible {
  outline: 1px solid var(--accent-primary);
}

.ptc-ok-note,
.ptc-adjust-note {
  color: var(--status-success-text);
  font-size: 0.7692rem;
}

.ptc-adjust-note {
  color: var(--accent-text);
}

.ptc-summary {
  min-height: var(--control-h-xs);
}

.ptc-toggle {
  display: flex;
  align-items: center;
  gap: var(--spacing-6);
  min-width: 0;
  flex: 1;
  padding: var(--spacing-2) 0;
  border: none;
  background: transparent;
  color: var(--text-primary);
  font: inherit;
  font-size: 0.8462rem;
  text-align: left;
  cursor: pointer;
}

.ptc-caret {
  color: var(--text-tertiary);
}

.ptc-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--accent-primary);
  flex-shrink: 0;
}

.ptc-dot.running {
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent-primary) 25%, transparent);
}

.ptc-status-text {
  flex-shrink: 0;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}

.ptc-cur {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-secondary);
  font-weight: 400;
}

.ptc-steps {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-8);
}

.ptc-step {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-2);
  color: var(--text-secondary);
}

.ptc-step-line {
  display: flex;
  align-items: baseline;
  gap: var(--spacing-6);
}

.ptc-mark {
  flex-shrink: 0;
  width: 14px;
  color: var(--text-tertiary);
}

.ptc-step.completed .ptc-mark { color: var(--status-success-text); }
.ptc-step.in_progress { color: var(--text-primary); }
.ptc-step.in_progress .ptc-mark { color: var(--accent-text); }
.ptc-step.blocked { color: var(--status-warn-text); }

.ptc-step-title {
  min-width: 0;
  flex: 1;
  overflow-wrap: anywhere;
}

.ptc-step-state {
  flex-shrink: 0;
  color: var(--text-tertiary);
  font-size: 0.7692rem;
}

.ptc-step-sub {
  margin: 0 0 0 calc(14px + var(--spacing-6));
  color: var(--text-tertiary);
  font-size: 0.7692rem;
  overflow-wrap: anywhere;
}

.ptc-blocked {
  margin: 0 0 0 calc(14px + var(--spacing-6));
  color: var(--status-warn-text);
  font-size: 0.7692rem;
}

.ptc-acts {
  margin: var(--spacing-2) 0 0 calc(14px + var(--spacing-6));
  padding-left: var(--spacing-14);
  color: var(--text-tertiary);
  font-family: var(--font-mono);
  font-size: 0.7692rem;
  line-height: var(--line-height-snug);
}
</style>
