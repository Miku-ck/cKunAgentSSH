<template>
  <div class="tw-tree-pane">
    <div v-if="loopAlert" class="tw-alert-banner">
      <div class="tw-alert-text">
        <b>⚠ 异常诊断：</b>{{ loopAlert.text }}
        <div class="tw-alert-sub">连续 {{ loopAlert.count }} 次相似调用（{{ loopAlert.tool }}），建议检查参数构造与工具返回</div>
      </div>
      <button type="button" class="tw-btn tw-btn-sm" @click="locateLoop">定位问题步</button>
    </div>

    <div class="tw-tree-toolbar">
      <button
        v-for="k in TW_TYPE_ORDER" :key="k" type="button"
        class="tw-type-pill" :class="{ on: enabledTypes.has(k) }"
        :aria-pressed="enabledTypes.has(k)"
        @click="toggleType(k)"
      >
        <span class="tw-t-dot" :style="{ background: twTypeMeta(k).colorVar }" />{{ twTypeMeta(k).label }}
      </button>
      <div class="tw-toolbar-spacer" />
      <button type="button" class="tw-link-btn" @click="selectAllTypes">全选</button>
    </div>

    <div class="tw-tree-scroll">
      <div class="tw-ruler">
        <div class="tw-ruler-left">轨迹树（{{ spans.length }} Spans）</div>
        <div class="tw-ruler-right">
          <span
            v-for="(tick, i) in ticks" :key="i" class="tw-ruler-tick"
            :class="{ first: i === 0, last: i === ticks.length - 1 }"
            :style="{ left: `${i * 20}%` }"
          >{{ tick }}</span>
        </div>
      </div>

      <div v-if="rows.length">
        <div
          v-for="row in rows" :key="row.span.span_id"
          class="tw-span-row" :class="{ selected: row.span.span_id === selectedSpanId }"
          @click="emit('select', row.span.span_id)"
        >
          <div class="tw-sr-left" :style="{ paddingLeft: `${row.depth * 16}px` }">
            <span
              class="tw-twisty" :class="{ clickable: row.hasChildren }"
              @click.stop="row.hasChildren && toggleCollapse(row.span.span_id)"
            >{{ row.hasChildren ? (row.collapsed ? '▶' : '▼') : '' }}</span>
            <span
              class="tw-type-icon" :style="{ '--tw-c-icon': twTypeMeta(row.span.span_type).colorVar }"
            >{{ twTypeMeta(row.span.span_type).short }}</span>
            <span class="tw-sr-name" :class="{ failed: row.span.status === 'failed' }" :title="row.span.name">{{ row.span.name }}</span>
            <span v-if="loopFlagged.has(row.span.span_id)" class="tw-loop-flag">↻ 循环</span>
            <span class="tw-sr-summary">{{ row.summary }}</span>
          </div>
          <div class="tw-sr-right">
            <div class="tw-wf-track">
              <div
                class="tw-wf-bar" :class="{ container: row.isContainer }"
                :style="barStyle(row.span)"
              />
              <span class="tw-wf-label" :style="labelStyle(row.span)">{{ twFmtDur(row.span.duration_ms) }}</span>
            </div>
          </div>
        </div>
      </div>
      <div v-else class="tw-empty-state">当前类型过滤条件下无 Span</div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import type { LoopAlert, TraceSpan } from '@/api/trace'
import {
  TW_TYPE_ORDER, twFmtDur, twTypeMeta, twVisibleRows, twWaterfallBar,
} from './tw-model'

const props = defineProps<{
  spans: TraceSpan[]
  loopAlert: LoopAlert | null
  selectedSpanId: string
}>()

const emit = defineEmits<{
  select: [spanId: string]
}>()

const enabledTypes = ref<Set<string>>(new Set(TW_TYPE_ORDER))
const collapsed = ref<Set<string>>(new Set())

const rows = computed(() => twVisibleRows(props.spans, enabledTypes.value, collapsed.value))

const loopFlagged = computed<Set<string>>(() => {
  if (!props.loopAlert) return new Set()
  return new Set(props.loopAlert.span_ids)
})

const startMs = computed(() =>
  props.spans.length ? Math.min(...props.spans.map(s => s.start_ms)) : 0,
)
const totalMs = computed(() => {
  if (!props.spans.length) return 1000
  const maxEnd = Math.max(...props.spans.map(s => Number(s.end_ms ?? (s.start_ms + s.duration_ms))))
  return Math.max(1000, maxEnd - startMs.value)
})

const ticks = computed(() =>
  Array.from({ length: 6 }, (_, i) => twFmtDur((totalMs.value * i) / 5)),
)

function barStyle(s: TraceSpan) {
  const { leftPct, widthPct } = twWaterfallBar(s, startMs.value, totalMs.value)
  return {
    left: `${leftPct}%`,
    width: `${widthPct}%`,
    background: s.status === 'failed' ? 'var(--danger-text)' : twTypeMeta(s.span_type).colorVar,
  }
}

function labelStyle(s: TraceSpan) {
  const { leftPct, widthPct } = twWaterfallBar(s, startMs.value, totalMs.value)
  const rightPct = Math.min(100, leftPct + widthPct)
  if (rightPct > 82) {
    return { right: `${Math.max(0, 100 - leftPct + 1)}%` }
  }
  return { left: `calc(${rightPct}% + 5px)` }
}

function locateLoop() {
  const first = props.loopAlert?.span_ids?.[0]
  if (first) emit('select', first)
}

function toggleType(k: string) {
  const next = new Set(enabledTypes.value)
  if (next.has(k)) {
    if (next.size === 1) return
    next.delete(k)
  } else {
    next.add(k)
  }
  enabledTypes.value = next
}

function selectAllTypes() {
  enabledTypes.value = new Set(TW_TYPE_ORDER)
}

function toggleCollapse(id: string) {
  const next = new Set(collapsed.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  collapsed.value = next
}
</script>

<style scoped>
.tw-tree-pane {
  /* Span 类型色复用主题语义强调色，四套主题自动换档；本地只保留别名。 */
  --tw-c-llm: var(--accent-purple);
  --tw-c-tool: var(--accent-primary);
  --tw-c-thought: var(--accent-yellow);
  --tw-c-retrieval: var(--accent-cyan);
  --tw-c-subagent: var(--accent-indigo);
  --tw-c-human: var(--accent-red);
  --tw-c-guardrail: var(--accent-orange);
  --tw-c-plan: var(--accent-indigo-soft);
  flex: 1;
  width: 100%;
  min-width: 0;
  display: flex;
  flex-direction: column;
  background: var(--bg-elevated);
  min-height: 0;
}
.tw-alert-banner {
  margin: var(--spacing-8) var(--spacing-12) 0;
  background: var(--status-error-bg);
  border: 1px solid var(--status-error-border, var(--accent-red));
  color: var(--status-error-text);
  border-radius: var(--radius-lg);
  padding: var(--spacing-8) var(--spacing-12);
  font-size: 0.9231rem;
  display: flex;
  align-items: center;
  gap: var(--spacing-10);
}
.tw-alert-text { flex: 1; min-width: 0; }
.tw-alert-sub { font-size: 0.8462rem; margin-top: var(--spacing-4); opacity: .85; }
.tw-tree-toolbar {
  padding: var(--spacing-8) var(--spacing-12);
  border-bottom: 1px solid var(--divider-primary);
  display: flex;
  align-items: center;
  gap: var(--spacing-6);
  flex-wrap: wrap;
}
.tw-type-pill {
  display: inline-flex;
  align-items: center;
  gap: var(--spacing-4);
  border: 1px solid var(--border-subtle);
  background: var(--bg-elevated);
  border-radius: var(--radius-pill);
  padding: 2px var(--spacing-8);
  font-size: 0.8462rem;
  font-family: var(--font-sans);
  color: var(--text-tertiary);
  cursor: pointer;
}
.tw-type-pill.on {
  color: var(--text-primary);
  border-color: var(--border-default);
  background: var(--bg-input);
}
.tw-t-dot { width: 7px; height: 7px; border-radius: var(--radius-xs); display: inline-block; }
.tw-toolbar-spacer { flex: 1; }
.tw-link-btn {
  border: none;
  background: none;
  color: var(--accent-text);
  font-size: 0.9231rem;
  padding: 2px var(--spacing-4);
  cursor: pointer;
}
.tw-tree-scroll { flex: 1; overflow: auto; position: relative; min-height: 0; }
.tw-ruler {
  position: sticky;
  top: 0;
  background: var(--bg-elevated-solid);
  z-index: 2;
  border-bottom: 1px solid var(--divider-primary);
  display: flex;
  padding: var(--spacing-6) var(--spacing-12);
  font-family: var(--font-mono);
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}
.tw-ruler-left { width: 56%; font-family: var(--font-sans); font-size: 0.8462rem; flex-shrink: 0; }
.tw-ruler-right { width: 44%; position: relative; height: 14px; border-left: 1px dashed var(--divider-primary); flex-shrink: 0; }
.tw-ruler-tick { position: absolute; top: 0; transform: translateX(-50%); white-space: nowrap; }
.tw-ruler-tick.first { transform: none; }
.tw-ruler-tick.last { transform: translateX(-100%); }
.tw-span-row {
  display: flex;
  align-items: center;
  padding: 0 var(--spacing-12);
  height: 34px;
  cursor: pointer;
  border-bottom: 1px solid var(--divider-primary);
  position: relative;
}
.tw-span-row:hover { background: var(--bg-hover); }
.tw-span-row.selected { background: var(--bg-active); }
.tw-span-row.selected::before {
  content: '';
  position: absolute;
  left: 0;
  top: 0;
  bottom: 0;
  width: 2px;
  background: var(--accent-primary);
}
.tw-sr-left { width: 56%; display: flex; align-items: center; min-width: 0; padding-right: var(--spacing-8); flex-shrink: 0; }
.tw-twisty { width: 16px; text-align: center; color: var(--text-tertiary); font-size: 0.7692rem; flex-shrink: 0; user-select: none; }
.tw-twisty.clickable:hover { color: var(--text-primary); }
.tw-type-icon {
  width: 20px;
  height: 20px;
  border-radius: var(--radius-sm);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 0.7692rem;
  font-weight: 600;
  color: var(--tw-c-icon);
  background: color-mix(in srgb, var(--tw-c-icon) 16%, transparent);
  flex-shrink: 0;
  margin-right: var(--spacing-6);
}
.tw-sr-name { font-size: 0.9231rem; font-weight: 500; color: var(--text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; flex-shrink: 0; max-width: 55%; }
.tw-sr-name.failed { color: var(--danger-text); }
.tw-sr-summary { font-size: 0.8462rem; color: var(--text-tertiary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; margin-left: var(--spacing-8); font-family: var(--font-mono); }
.tw-loop-flag { background: var(--status-warn-bg); color: var(--status-warn-text); font-size: 0.7692rem; padding: 1px 5px; border-radius: var(--radius-xs); margin-left: var(--spacing-6); flex-shrink: 0; }
.tw-sr-right { width: 44%; position: relative; height: 100%; display: flex; align-items: center; border-left: 1px dashed var(--divider-primary); flex-shrink: 0; }
.tw-wf-track { position: relative; width: 100%; height: 100%; }
.tw-wf-bar { height: 12px; border-radius: var(--radius-xs); position: absolute; top: 11px; opacity: .88; }
.tw-wf-bar.container { height: 8px; top: 13px; opacity: .45; }
.tw-wf-label { position: absolute; top: 10px; font-family: var(--font-mono); font-size: 0.7692rem; color: var(--text-secondary); white-space: nowrap; }
.tw-empty-state { padding: var(--spacing-24) var(--spacing-16); text-align: center; color: var(--text-tertiary); font-size: 0.9231rem; }
.tw-btn { border: 1px solid var(--border-default); background: var(--bg-elevated); color: var(--text-primary); border-radius: var(--radius-md); padding: var(--spacing-6) var(--spacing-12); font-size: 0.9231rem; cursor: pointer; flex-shrink: 0; }
.tw-btn-sm { padding: var(--spacing-4) var(--spacing-8); font-size: 0.8462rem; }
</style>
