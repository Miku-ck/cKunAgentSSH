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

    <!-- 计划卡：待确认内联编辑 / 执行中折叠进度 / 继续执行 -->
    <PlanTaskCard />
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useConfirm } from '@/composables/useConfirm'
import { useGoalPlanStore } from '@/stores/goal-plan'
import type { GoalStatus } from '@/utils/goal-plan-core'
import PlanTaskCard from '@/components/home/PlanTaskCard.vue'

const gp = useGoalPlanStore()
const { confirm } = useConfirm()

const editing = ref(false)
const editStatement = ref('')
const editCriteria = ref('')

const goalAdjudicable = computed(() => {
  const status = gp.snapshot.goal?.status
  return status !== undefined && status !== 'achieved' && status !== 'abandoned'
})

const canSubmitRevise = computed(() =>
  editStatement.value.trim().length > 0 && editCriteria.value.trim().length > 0)

const GOAL_LABELS: Record<GoalStatus, string> = {
  draft: '草案', active: '进行中', achieved: '已达成', revised: '已修订', abandoned: '已放弃',
}
const goalStatusLabel = computed(() =>
  gp.snapshot.goal ? GOAL_LABELS[gp.snapshot.goal.status] ?? gp.snapshot.goal.status : '')

const goalBadgeClass = computed(() => ({
  achieved: 'ok', active: 'run', abandoned: 'off', revised: 'off', draft: 'wait',
}[gp.snapshot.goal?.status ?? 'draft'] ?? 'wait'))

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

.gp-actions {
  display: flex;
  gap: var(--spacing-6);
  flex-shrink: 0;
}
</style>

