<template>
  <div
    v-if="proposal && plan"
    class="replan-banner"
    data-testid="plan-replan-banner"
  >
    <div class="rb-head">
      <span class="rb-badge">自动修订第 {{ proposal.replan_seq }} 版</span>
      <span class="rb-title">目标执行受阻，已生成修订计划（计划 v{{ plan.version }}），待你批准</span>
    </div>
    <p v-if="proposal.reason" class="rb-reason">触发原因：{{ proposal.reason }}</p>
    <ul v-if="hasDiff" class="rb-diff">
      <li v-for="t in proposal.diff.added" :key="'a-' + t" class="rb-item rb-added">新增：{{ t }}</li>
      <li v-for="m in proposal.diff.modified" :key="'m-' + m.old" class="rb-item rb-mod">
        调整：{{ m.old }} → {{ m.new }}
      </li>
      <li v-for="t in proposal.diff.removed" :key="'r-' + t" class="rb-item rb-removed">移除：{{ t }}</li>
    </ul>
    <p v-else class="rb-reason">步骤目标已按受阻情况重写，请核对下方步骤列表后决定。</p>
    <div class="rb-actions">
      <button
        class="btn btn-xs btn-new"
        :disabled="gp.busy"
        data-testid="replan-approve"
        @click="onApprove"
      >批准修订计划</button>
      <button
        class="btn btn-xs btn-danger"
        :disabled="gp.busy"
        @click="onAbandon"
      >放弃计划</button>
      <span class="rb-hint">未批准前计划保持只读，不会自动执行写操作</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted } from 'vue'
import { useGoalPlanStore } from '@/stores/goal-plan'

const gp = useGoalPlanStore()
const proposal = computed(() => gp.activeReplanProposal)
const plan = computed(() => gp.snapshot.plan)
const hasDiff = computed(() => {
  const d = proposal.value?.diff
  return !!d && (d.added.length > 0 || d.removed.length > 0 || d.modified.length > 0)
})

function onApprove(): void {
  if (plan.value) void gp.approvePlan(plan.value.plan_id)
}

function onAbandon(): void {
  if (plan.value) void gp.abandonPlan(plan.value.plan_id)
}

// 无头持续推进结束后没有活跃 SSE 流，挂载期间每 15s 对齐一次服务端快照；
// 页面不可见或正在执行按钮动作时跳过，卸载即清理。
const POLL_MS = 15000
let timer: ReturnType<typeof setInterval> | null = null
onMounted(() => {
  timer = setInterval(() => {
    if (typeof document !== 'undefined' && document.hidden) return
    if (!gp.conversationId || gp.busy) return
    void gp.loadSnapshot(gp.conversationId)
  }, POLL_MS)
})
onUnmounted(() => {
  if (timer !== null) clearInterval(timer)
  timer = null
})
</script>

<style scoped>
.replan-banner {
  margin-bottom: 8px;
  padding: 8px 10px;
  border: 1px solid var(--accent-primary);
  border-radius: var(--radius-md);
  background: color-mix(in srgb, var(--accent-primary) 8%, transparent);
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.rb-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.rb-badge {
  font-size: 0.8462rem;
  padding: 1px 6px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--accent-primary);
  color: var(--accent-text);
}
.rb-title { font-size: 0.9231rem; font-weight: 600; color: var(--text-primary); }
.rb-reason { margin: 0; font-size: 0.9231rem; color: var(--text-secondary); }
.rb-diff { margin: 0; padding-left: 16px; font-size: 0.9231rem; display: flex; flex-direction: column; gap: 2px; }
.rb-added { color: var(--status-success-text); }
.rb-mod { color: var(--accent-text); }
.rb-removed { color: var(--status-warn-text); }
.rb-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.rb-hint { font-size: 0.8462rem; color: var(--text-tertiary); }
</style>
