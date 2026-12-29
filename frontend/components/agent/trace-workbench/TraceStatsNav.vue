<template>
  <div class="tw-nav-root">
    <div class="tw-nav-head">
      <div class="tw-nav-title">
        <span>统计导航</span>
        <span class="tw-nav-count">{{ rounds.length }} 轮 · {{ stepTotal }} 步</span>
      </div>
      <div class="tw-nav-sub" :title="traceTitle">{{ traceTitle }}</div>
    </div>
    <div class="tw-nav-list">
      <div v-for="r in rounds" :key="r.iter" class="tw-nav-round">
        <div class="tw-nav-round-row">
          <span class="tw-nav-round-label">第 {{ r.iter }} 轮</span>
          <span class="tw-nav-round-meta">{{ r.steps.length }} 步 · {{ twFmtDur(r.wallMs) }}</span>
        </div>
        <div
          v-for="s in r.steps" :key="s.span.span_id"
          class="tw-nav-step" :class="{ active: s.span.span_id === selectedSpanId }"
          title="点击在统计表中定位该步"
          @click="emit('select', s.span.span_id)"
        >
          <span class="tw-nav-step-label">{{ s.label }}</span>
          <span class="tw-nav-step-desc">{{ stepDesc(s) }}</span>
          <span class="tw-nav-step-dur">{{ twFmtDur(s.totalMs) }}</span>
        </div>
        <div v-if="!r.steps.length" class="tw-nav-round-empty">本轮无 LLM 步</div>
      </div>
      <div v-if="!rounds.length" class="tw-empty-state">没有可统计的 LLM 步数</div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { TraceEventRecord, TraceSpan, TraceStreamItem } from '@/api/trace'
import { buildStatsRows, type TwStatsRoundRow, type TwStatsStepRow } from './tw-stats'
import { twFmtDur } from './tw-model'

/**
 * 「统计」页签的左栏导航：展示当前轨迹的轮次/步骤结构，点击步骤在统计表中高亮定位。
 * 统计页不联动右侧详情检查器；导航与会话列表（消息流/树视图的全局导航）互斥显示。
 */
const props = defineProps<{
  spans: TraceSpan[]
  events: TraceEventRecord[]
  stream: TraceStreamItem[]
  traceTitle: string
  selectedSpanId: string
}>()

const emit = defineEmits<{ (e: 'select', spanId: string): void }>()

const rows = computed(() =>
  buildStatsRows(props.spans, props.events, props.stream, { showEvents: false }),
)

const rounds = computed(() => {
  const map = new Map<number, { round: TwStatsRoundRow; steps: TwStatsStepRow[] }>()
  for (const r of rows.value) {
    if (r.kind === 'round') map.set(r.iter, { round: r, steps: [] })
  }
  for (const r of rows.value) {
    if (r.kind === 'step') map.get(r.iter)?.steps.push(r)
  }
  return [...map.values()]
    .sort((a, b) => a.round.iter - b.round.iter)
    .map(({ round, steps }) => ({ iter: round.iter, wallMs: round.wallMs, steps }))
})

const stepTotal = computed(() => rounds.value.reduce((m, r) => m + r.steps.length, 0))

function stepDesc(s: TwStatsStepRow): string {
  if (s.tools.length) return s.tools.map(t => t.name).join('、')
  return (s.span.model || '').split('/').pop() || 'LLM'
}
</script>

<style scoped>
.tw-nav-root {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}
.tw-nav-head { padding: var(--spacing-12) var(--spacing-12) var(--spacing-8); border-bottom: 1px solid var(--divider-primary); }
.tw-nav-title { font-weight: 600; font-size: 0.9231rem; color: var(--text-secondary); display: flex; align-items: center; gap: var(--spacing-6); margin-bottom: var(--spacing-4); }
.tw-nav-count { font-weight: 400; color: var(--text-tertiary); }
.tw-nav-sub { font-size: 0.8462rem; color: var(--text-tertiary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tw-nav-list { flex: 1; overflow-y: auto; padding: var(--spacing-8); min-height: 0; }
.tw-nav-round { margin-bottom: var(--spacing-8); }
.tw-nav-round-row { display: flex; align-items: center; justify-content: space-between; gap: var(--spacing-6); padding: var(--spacing-4) var(--spacing-8); margin-bottom: var(--spacing-2); border-bottom: 1px solid var(--divider-primary); }
.tw-nav-round-label { font-weight: 600; font-size: 0.8462rem; color: var(--text-primary); }
.tw-nav-round-meta { font-size: 0.7692rem; color: var(--text-tertiary); font-family: var(--font-mono); white-space: nowrap; font-variant-numeric: tabular-nums; }
.tw-nav-round-empty { padding: var(--spacing-2) var(--spacing-8) var(--spacing-4) var(--spacing-16); font-size: 0.7692rem; color: var(--text-tertiary); }
.tw-nav-step {
  position: relative;
  display: flex; align-items: center; gap: var(--spacing-6);
  padding: var(--spacing-6) var(--spacing-8) var(--spacing-6) var(--spacing-16);
  border-radius: var(--radius-sm); cursor: pointer; font-size: 0.8462rem; color: var(--text-secondary);
  transition: background var(--transition-fast);
}
.tw-nav-step:hover { background: var(--bg-hover); }
.tw-nav-step.active { background: var(--bg-active); color: var(--accent-text); font-weight: 600; }
.tw-nav-step.active::before { content: ''; position: absolute; left: 0; top: 4px; bottom: 4px; width: 2px; background: var(--accent-primary); border-radius: var(--radius-pill); }
.tw-nav-step-label { flex-shrink: 0; font-family: var(--font-mono); font-size: 0.7692rem; color: var(--text-tertiary); }
.tw-nav-step.active .tw-nav-step-label { color: var(--accent-text); }
.tw-nav-step-desc { flex: 1; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tw-nav-step-dur { flex-shrink: 0; font-family: var(--font-mono); font-size: 0.7692rem; color: var(--text-tertiary); }
.tw-empty-state { padding: var(--spacing-24) var(--spacing-16); text-align: center; color: var(--text-tertiary); font-size: 0.9231rem; }
</style>
