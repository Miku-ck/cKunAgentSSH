<template>
  <div ref="rootEl" class="tw-stats-pane">
    <div class="tw-stats-scroll">
      <table class="tw-stats-table">
        <thead>
          <tr>
            <th class="col-label">轮次 / 步数</th>
            <th class="col-trigger">触发</th>
            <th class="col-exec">执行内容</th>
            <th class="num col-ctx" title="步骤行：本次请求上下文 tokens；轮次行：该轮最后一次请求的窗口大小">上下文</th>
            <th class="num col-out">输出</th>
            <th v-if="showCache" class="num col-cache" title="span 实测 cache_tokens，缺失显示 —">缓存命中</th>
            <th v-if="showTtft" class="num col-ttft" title="span 实测 ttft_ms，缺失显示 —">首 token</th>
            <th class="num col-model" title="LLM Span 时长">模型用时</th>
            <th v-if="showSpeed" class="num col-speed" title="输出 tokens ÷（模型用时 − 首 token 时延）">输出速度</th>
            <th class="num col-tool" title="挂在该步名下的工具 Span 时长之和">工具用时</th>
            <th class="num col-total" title="步骤行：该步含子节点的墙钟跨度；轮次行：该轮首尾跨度；合计行：各轮跨度之和">总用时</th>
            <th class="num col-cost">成本</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="row in visibleRows" :key="row.id">
            <!-- 轮次行 -->
            <tr
              v-if="row.kind === 'round'"
              class="tw-st-round" :class="{ collapsed: collapsedIters.has(row.iter) }"
              @click="toggleRound(row.iter)"
            >
              <td class="col-label">
                <span class="tw-st-twisty">{{ collapsedIters.has(row.iter) ? '▶' : '▼' }}</span>
                <b>{{ row.label }}</b>
                <span class="tw-st-time">{{ row.timeText }}</span>
              </td>
              <td class="col-trigger" :title="row.trigger">{{ row.trigger || '—' }}</td>
              <td class="col-exec">本轮 {{ stepCount(row.iter) }} 步 · 工具 {{ roundToolCount(row.iter) }} 次</td>
              <td class="num">{{ twFmtCompactTokens(row.ctxTok) }}</td>
              <td class="num">{{ twFmtCompactTokens(row.outTok) }}</td>
              <td v-if="showCache" class="num">{{ cacheText(row.cacheTok) }}</td>
              <td v-if="showTtft" class="num">—</td>
              <td class="num">—</td>
              <td v-if="showSpeed" class="num">—</td>
              <td class="num">{{ twFmtDur(row.toolMs) }}</td>
              <td class="num col-total">
                <span class="tw-st-bar-wrap">
                  <span class="tw-st-bar" :style="barStyle(row.wallMs)" />
                  <span class="tw-st-bar-text">{{ twFmtDur(row.wallMs) }}</span>
                </span>
              </td>
              <td class="num">{{ twFmtCost(row.cost) }}</td>
            </tr>

            <!-- 步骤行 -->
            <tr
              v-else-if="row.kind === 'step'"
              class="tw-st-step" :class="{ selected: row.span.span_id === selectedSpanId }"
              :data-span-id="row.span.span_id"
              @click="emit('select', row.span.span_id)"
            >
              <td class="col-label">
                <span class="tw-st-step-label">{{ row.label }}</span>
                <span class="tw-st-time">{{ row.timeText }}</span>
              </td>
              <td class="col-trigger">—</td>
              <td class="col-exec">
                <div v-for="(t, i) in row.tools" :key="i" class="tw-st-tool-line">
                  <span class="tw-st-tool-name">{{ t.name }}</span>
                  <span class="tw-st-tool-summary">{{ t.summary }}</span>
                  <span v-if="t.status === 'failed'" class="tw-st-tool-fail">失败</span>
                </div>
                <span v-if="!row.tools.length" class="tw-st-model">{{ modelShort(row.span.model) }}</span>
              </td>
              <td class="num">
                {{ twFmtCompactTokens(ctxValue(row)) }}
                <span v-if="showDelta && row.ctxDelta !== null" class="tw-st-delta" :class="deltaClass(row.ctxDelta)">
                  {{ deltaText(row.ctxDelta) }}
                </span>
              </td>
              <td class="num">{{ twFmtCompactTokens(row.outTok) }}</td>
              <td v-if="showCache" class="num">{{ cacheText(row.cacheTok) }}</td>
              <td v-if="showTtft" class="num">{{ row.ttftMs !== null ? twFmtDur(row.ttftMs) : '—' }}</td>
              <td class="num">{{ twFmtDur(row.modelMs) }}</td>
              <td v-if="showSpeed" class="num">{{ row.speed !== null ? `${row.speed.toFixed(1)} tok/s` : '—' }}</td>
              <td class="num">{{ twFmtDur(row.toolMs) }}</td>
              <td class="num col-total">
                <span class="tw-st-bar-wrap">
                  <span class="tw-st-bar" :style="barStyle(row.modelMs)" />
                  <span class="tw-st-bar tool" :style="barStyle(row.toolMs)" />
                  <span class="tw-st-bar-text">{{ twFmtDur(row.totalMs) }}</span>
                </span>
              </td>
              <td class="num">{{ twFmtCost(row.cost) }}</td>
            </tr>

            <!-- 事件行 -->
            <tr v-else class="tw-st-event">
              <td class="col-label" :title="row.text">{{ row.text }}</td>
              <td class="col-trigger">—</td>
              <td class="col-exec">—</td>
              <td class="num">—</td>
              <td class="num">—</td>
              <td v-if="showCache" class="num">—</td>
              <td v-if="showTtft" class="num">—</td>
              <td class="num">—</td>
              <td v-if="showSpeed" class="num">—</td>
              <td class="num">—</td>
              <td class="num col-total">—</td>
              <td class="num">—</td>
            </tr>
          </template>
        </tbody>
        <tfoot v-if="showTotals && totals">
          <tr>
            <td class="col-label"><b>合计</b></td>
            <td class="col-trigger">—</td>
            <td class="col-exec">全部轮次</td>
            <td class="num">{{ twFmtCompactTokens(totals.ctxTok) }}</td>
            <td class="num">{{ twFmtCompactTokens(totals.outTok) }}</td>
            <td v-if="showCache" class="num">{{ cacheText(totals.cacheTok) }}</td>
            <td v-if="showTtft" class="num">—</td>
            <td class="num">—</td>
            <td v-if="showSpeed" class="num">—</td>
            <td class="num">{{ twFmtDur(totals.toolMs) }}</td>
            <td class="num col-total"><b>{{ twFmtDur(totals.wallMs) }}</b></td>
            <td class="num">{{ twFmtCost(totals.cost) }}</td>
          </tr>
        </tfoot>
      </table>
      <p v-if="!rows.length" class="tw-empty-state">没有可统计的 LLM 步数</p>
    </div>

    <div class="tw-stats-toolbar">
      <button type="button" class="tw-st-switch" :class="{ on: showTotals }" @click="showTotals = !showTotals">
        显示合计行
      </button>
      <button type="button" class="tw-st-switch" :class="{ on: showEvents }" @click="showEvents = !showEvents">
        显示事件行
      </button>
      <button type="button" class="tw-st-switch" :class="{ on: showDelta }" @click="showDelta = !showDelta">
        显示上下文增量
      </button>
      <span class="tw-st-seg">
        次要列
        <button type="button" :class="{ on: showCache }" title="缓存命中列（span 实测 cache_tokens）" @click="showCache = !showCache">缓存命中</button>
        <button type="button" :class="{ on: showTtft }" title="首 token 时延列（span 实测 ttft_ms）" @click="showTtft = !showTtft">首 token</button>
        <button type="button" :class="{ on: showSpeed }" title="输出速度列（tokens/s）" @click="showSpeed = !showSpeed">输出速度</button>
      </span>
      <span class="tw-st-seg">
        上下文口径
        <button type="button" :class="{ on: ctxMode === 'latest' }" @click="ctxMode = 'latest'">最新</button>
        <button type="button" :class="{ on: ctxMode === 'cumulative' }" @click="ctxMode = 'cumulative'">累计</button>
      </span>
      <span class="tw-toolbar-spacer" />
      <button type="button" class="tw-link-btn" @click="expandAll">展开全部</button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import type { TraceEventRecord, TraceSpan, TraceStreamItem } from '@/api/trace'
import {
  buildStatsRows, twStatsCtxValue, twStatsCumulativeMap, twStatsTotals,
  type TwStatsRow, type TwStatsStepRow,
} from './tw-stats'
import { twFmtCompactTokens, twFmtCost, twFmtDur } from './tw-model'

const props = defineProps<{
  spans: TraceSpan[]
  events: TraceEventRecord[]
  stream: TraceStreamItem[]
  selectedSpanId: string
}>()

const emit = defineEmits<{ (e: 'select', spanId: string): void }>()
const rootEl = ref<HTMLElement | null>(null)

/** 供左栏「统计导航」点击步骤时滚动定位对应行（不打开右侧检查器） */
async function revealSpan(spanId: string) {
  await nextTick()
  const root = rootEl.value
  if (!root) return
  const target = Array.from(root.querySelectorAll<HTMLElement>('tr[data-span-id]'))
    .find(el => el.dataset.spanId === spanId)
  target?.scrollIntoView({ block: 'nearest' })
}

defineExpose({ revealSpan })

const showTotals = ref(false)
const showEvents = ref(true)
const showDelta = ref(false)
/* 次要列默认收起：缓存命中 / 首 token / 输出速度，工具栏按需展开 */
const showCache = ref(false)
const showTtft = ref(false)
const showSpeed = ref(false)
const ctxMode = ref<'latest' | 'cumulative'>('latest')
const collapsedIters = ref<Set<number>>(new Set())

const rows = computed<TwStatsRow[]>(() =>
  buildStatsRows(props.spans, props.events, props.stream, { showEvents: showEvents.value }),
)

const cumulative = computed(() => twStatsCumulativeMap(props.spans))
const totals = computed(() => twStatsTotals(rows.value))

const visibleRows = computed(() =>
  // 轮次行恒显示；折叠只影响该轮的步骤/事件子行
  rows.value.filter(r => r.kind === 'round' || !collapsedIters.value.has(r.iter)),
)

const maxMs = computed(() => {
  let m = 0
  for (const r of rows.value) {
    const v = r.kind === 'round' ? r.wallMs : (r.kind === 'step' ? r.totalMs : 0)
    if (v > m) m = v
  }
  return m || 1
})

function barStyle(ms: number): { width: string } {
  return { width: `${Math.min(100, Math.max(2, (ms / maxMs.value) * 100))}%` }
}

function toggleRound(iter: number) {
  const next = new Set(collapsedIters.value)
  if (next.has(iter)) next.delete(iter)
  else next.add(iter)
  collapsedIters.value = next
}

function expandAll() {
  collapsedIters.value = new Set()
}

function stepCount(iter: number): number {
  return rows.value.filter(r => r.kind === 'step' && r.iter === iter).length
}

function roundToolCount(iter: number): number {
  return rows.value.filter(r => r.kind === 'step' && r.iter === iter)
    .reduce((m, r) => m + (r.kind === 'step' ? r.tools.length : 0), 0)
}

function cacheText(v: number | null): string {
  return v !== null ? twFmtCompactTokens(v) : '—'
}

function modelShort(model: string): string {
  return (model || '').split('/').pop() || 'LLM'
}

function ctxValue(row: TwStatsStepRow): number {
  return twStatsCtxValue(row, cumulative.value.get(row.span.span_id) ?? row.ctxTok, ctxMode.value)
}

function deltaText(delta: number): string {
  const sign = delta > 0 ? '+' : (delta < 0 ? '−' : '±')
  return `${sign}${twFmtCompactTokens(Math.abs(delta))}`
}

function deltaClass(delta: number): string {
  return delta > 0 ? 'up' : (delta < 0 ? 'down' : 'flat')
}
</script>

<style scoped>
.tw-stats-pane { display: flex; flex-direction: column; min-height: 0; height: 100%; }
.tw-stats-scroll { flex: 1; overflow: auto; }
/* 密度策略：关键列给足固定宽度（见下方 nth-child 规则），窄栏横向滚动，绝不挤压换行/重叠；
   表头与首列双向吸附，横向滚动时始终保留「轮次/步数」语境 */
.tw-stats-table { border-collapse: separate; border-spacing: 0; width: max-content; min-width: 100%; font-size: 0.8462rem; }
.tw-stats-table th, .tw-stats-table td { padding: var(--spacing-6) var(--spacing-10); text-align: left; white-space: nowrap; border-bottom: 1px solid var(--divider-primary); }
.tw-stats-table th { position: sticky; top: 0; z-index: 2; background: var(--bg-input); color: var(--text-tertiary); font-weight: 600; font-size: 0.8462rem; }
.tw-stats-table th.num, .tw-stats-table td.num { text-align: right; }
/* 数值等宽 + 表格数字对齐，扫读多行数据不串行 */
.tw-stats-table td.num { font-family: var(--font-mono); font-size: 0.8462rem; font-variant-numeric: tabular-nums; }

.col-label { position: sticky; left: 0; z-index: 1; width: 220px; background: var(--bg-elevated); box-shadow: 1px 0 0 var(--divider-primary); }
.tw-stats-table th.col-label { z-index: 3; }
.col-trigger { width: 200px; overflow: hidden; text-overflow: ellipsis; color: var(--text-secondary); }
.col-exec { width: 240px; }
/* 数值列固定宽度（类名即列序；可选列显隐不影响其余列宽，不再依赖 nth-child） */
.col-ctx { width: 112px; }
.col-out { width: 84px; }
.col-cache { width: 88px; }
.col-ttft { width: 96px; }
.col-model { width: 88px; }
.col-speed { width: 120px; }
.col-tool { width: 88px; }
.col-total { width: 128px; }
.col-cost { width: 84px; }

.tw-st-round { background: var(--bg-input); cursor: pointer; font-weight: 600; }
.tw-st-round:hover { background: var(--bg-hover); }
/* 首列吸附时自带底色，随行动态换色（透明会让滚动内容透出来） */
.tw-st-round .col-label { background: var(--bg-input); }
.tw-st-round:hover .col-label { background: var(--bg-hover); }
.tw-st-twisty { color: var(--text-tertiary); font-size: 0.7692rem; margin-right: var(--spacing-4); }
.tw-st-time { margin-left: var(--spacing-8); color: var(--text-tertiary); font-family: var(--font-mono); font-size: 0.8462rem; font-weight: 400; }
.tw-st-step { cursor: pointer; transition: background var(--transition-fast); }
.tw-st-step:hover { background: var(--bg-hover); }
.tw-st-step.selected { box-shadow: inset 2px 0 0 var(--accent-primary); background: var(--bg-active); }
.tw-st-step.selected .col-label { background: var(--bg-active); }
/* 步骤/事件首列缩进，轮次行为视觉锚点 */
.tw-st-step .col-label, .tw-st-event .col-label { padding-left: calc(var(--spacing-10) + var(--spacing-6)); }
.tw-st-step-label { font-family: var(--font-mono); color: var(--text-secondary); }
.tw-st-event td { color: var(--text-tertiary); font-size: 0.8462rem; }
.tw-st-tool-line { display: flex; gap: var(--spacing-6); align-items: baseline; }
.tw-st-tool-name { color: var(--tw-c-tool, var(--accent-text)); font-family: var(--font-mono); flex-shrink: 0; }
.tw-st-tool-summary { color: var(--text-secondary); overflow: hidden; text-overflow: ellipsis; max-width: 170px; }
.tw-st-tool-fail { color: var(--status-error-text); border: 1px solid var(--border-default); border-radius: var(--radius-sm); padding: 0 var(--spacing-4); font-size: 0.7692rem; }
.tw-st-model { display: inline-block; max-width: 100%; overflow: hidden; text-overflow: ellipsis; vertical-align: bottom; color: var(--text-tertiary); font-family: var(--font-mono); }
.tw-st-delta { margin-left: var(--spacing-4); font-size: 0.7692rem; font-family: var(--font-mono); }
.tw-st-delta.up { color: var(--status-success-text); }
.tw-st-delta.down { color: var(--status-warn-text); }
.tw-st-delta.flat { color: var(--text-tertiary); }

/* 时长条占满单元格底部（从左向右填充），不横穿数字、不碰成本列；
   模型/工具两条叠放便于对比 */
.tw-st-bar-wrap { position: relative; display: block; width: 100%; padding-bottom: var(--spacing-8); }
.tw-st-bar { position: absolute; left: 0; bottom: var(--spacing-4); height: 3px; border-radius: var(--radius-pill); background: var(--accent-primary); opacity: 0.55; }
.tw-st-bar.tool { bottom: 0; background: var(--status-warn-text); opacity: 0.7; }
.tw-st-bar-text { display: block; text-align: right; }

.tw-stats-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: var(--spacing-6) var(--spacing-10); padding: var(--spacing-6) var(--spacing-12); border-top: 1px solid var(--divider-primary); background: var(--bg-elevated); flex-shrink: 0; }
.tw-st-switch { border: 1px solid var(--border-subtle); background: var(--bg-input); color: var(--text-secondary); border-radius: var(--radius-pill); padding: 2px var(--spacing-10); font-size: 0.8462rem; font-family: var(--font-sans); cursor: pointer; transition: background var(--transition-fast), border-color var(--transition-fast); }
.tw-st-switch:hover { color: var(--text-primary); }
.tw-st-switch.on { background: var(--bg-active); color: var(--accent-text); border-color: var(--accent-primary); }
.tw-st-seg { display: inline-flex; align-items: center; gap: var(--spacing-4); color: var(--text-tertiary); font-size: 0.8462rem; }
.tw-st-seg button { border: 1px solid var(--border-default); background: var(--bg-input); color: var(--text-tertiary); border-radius: var(--radius-sm); padding: 1px var(--spacing-6); font-size: 0.8462rem; font-family: var(--font-sans); cursor: pointer; }
.tw-st-seg button.on { background: var(--bg-active); color: var(--accent-text); border-color: var(--accent-primary); }
.tw-toolbar-spacer { flex: 1; }
.tw-link-btn { border: none; background: transparent; color: var(--accent-text); font-size: 0.8462rem; cursor: pointer; font-family: var(--font-sans); }
.tw-empty-state { color: var(--text-tertiary); padding: var(--spacing-12); font-size: 0.9231rem; }
</style>
