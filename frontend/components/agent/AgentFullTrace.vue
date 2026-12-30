<template>
  <div class="full-trace">
    <p v-if="loading && !bundle" class="ft-hint">加载轨迹…</p>
    <p v-else-if="error && !bundle" class="ft-hint err">{{ error }}
      <button type="button" class="ft-retry" @click="fetchTrace(false)">重试</button>
    </p>

    <template v-else-if="bundle && trace">
      <!-- 元信息条：仅放 span，RollbackPanel 紧随其下（契约守卫钉住） -->
      <div class="ft-meta">
        <span class="ft-chip" :class="traceStatusChipClass(trace.status)">{{ twStatusText(trace.status) }}</span>
        <span class="ft-chip">{{ twFmtDur(trace.duration_ms) }}</span>
        <span class="ft-chip">{{ twFmtCompactTokens(trace.tokens_in + trace.tokens_out) }} tok</span>
        <span class="ft-chip">Span {{ spans.length }}</span>
        <span class="ft-chip">工具 {{ trace.tool_count }}</span>
        <span v-if="trace.model" class="ft-chip muted">{{ trace.model }}</span>
        <span v-if="bundle.source === 'legacy'" class="ft-chip warn">旧格式轨迹</span>
      </div>

      <RollbackPanel :run-id="runId" />

      <div class="ft-bar">
        <div class="ft-seg" role="tablist" aria-label="轨迹视图切换">
          <button type="button" :class="{ active: centerView === 'stream' }" @click="switchCenterView('stream')">消息流</button>
          <button type="button" :class="{ active: centerView === 'tree' }" @click="switchCenterView('tree')">树与瀑布</button>
          <button type="button" :class="{ active: centerView === 'stats' }" @click="switchCenterView('stats')">统计</button>
        </div>
        <span class="ft-bar-spacer" />
        <button type="button" class="btn btn-xs" @click="showFlat = !showFlat">
          {{ showFlat ? '收起扁平流水' : `扁平流水 (${process.events.length})` }}
        </button>
        <button type="button" class="btn btn-xs" @click="fetchTrace(false)">刷新</button>
      </div>

      <div v-if="showFlat" class="ft-flat">
        <p v-if="!process.events.length" class="ft-empty">这次运行没有产生工具调用</p>
        <div v-for="(ev, i) in process.events" :key="`${ev.id}_${i}`" class="ft-flat-item mono">
          #{{ ev.iteration ?? '-' }} {{ ev.tool }} → {{ ev.success === undefined ? '未回写' : (ev.success ? '成功' : '失败') }}
        </div>
      </div>

      <div class="ft-tw-wrap">
        <div class="ft-center-col">
          <TraceStreamPanel
            v-show="centerView === 'stream'"
            :stream="stream" :spans="spans" :loop-alert="bundle.loop_alert"
            :legacy="bundle.source === 'legacy'"
            :selected-span-id="inspOpen ? (selectedSpan?.span_id || '') : ''" :selected-row-id="inspOpen ? selectedRowId : ''"
            @select="onStreamSelect" @locate-loop="onLocateLoop"
          />
          <TraceTreePanel
            v-show="centerView === 'tree'"
            :spans="spans" :loop-alert="bundle.loop_alert"
            :selected-span-id="inspOpen ? (selectedSpan?.span_id || '') : ''" @select="onTreeSelect"
          />
          <TraceStatsPanel
            v-show="centerView === 'stats'"
            :spans="spans" :events="bundle.events" :stream="stream"
            :selected-span-id="statsFocusSpanId" @select="onStatsRowSelect"
          />
        </div>
        <div v-if="inspOpen && centerView !== 'stats'" class="ft-insp-col">
          <div class="ft-insp-topbar">
            <span class="ft-insp-topbar-title">详情</span>
            <button type="button" class="modal-close" title="关闭详情" aria-label="关闭详情" @click="inspOpen = false">×</button>
          </div>
          <TraceInspector
            :span="displaySpan" :trace="trace"
            :all-spans="spans" :tool-schemas="bundle.tool_schemas || {}"
            :stream="stream" :highlight-ctx-id="hlCtxId"
            :active-tab="currentInspTab" :io-loading="ioLoading"
            :system-init="isSystemInitSelected" :system-item="selectedStreamItem"
            :user-msg="isUserMsgSelected" :user-item="selectedStreamItem"
            :ctx-msg="isContextSelected" :ctx-item="selectedStreamItem"
            :asst-msg="isAssistantMsgSelected" :asst-item="selectedStreamItem"
            :tool-item="selectedStreamItem"
            :llm-span-count="llmSpanCount"
            @update:active-tab="onInspectorTab"
            @view-source-io="onViewSourceIo"
            @open-span-io="onOpenSpanIo"
            @close-message="onCloseMessageDetail"
            @reload-io="reloadIo"
          />
        </div>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { traceApi, type TraceBundle, type TraceSpan, type TraceStreamItem } from '@/api/trace'
import { toFriendlyMessage } from '@/api/client'
import RollbackPanel from '@/components/agent/RollbackPanel.vue'
import TraceTreePanel from '@/components/agent/trace-workbench/TraceTreePanel.vue'
import TraceStreamPanel from '@/components/agent/trace-workbench/TraceStreamPanel.vue'
import TraceStatsPanel from '@/components/agent/trace-workbench/TraceStatsPanel.vue'
import TraceInspector from '@/components/agent/trace-workbench/TraceInspector.vue'
import { useResolvedSpan } from '@/components/agent/trace-workbench/use-span-io'
import { isInitSystemItem } from '@/components/agent/trace-workbench/tw-system'
import { isUserStreamItem } from '@/components/agent/trace-workbench/tw-user'
import { isContextStreamItem } from '@/components/agent/trace-workbench/tw-context'
import { isAssistantStreamItem } from '@/components/agent/trace-workbench/tw-assistant'
import {
  twFmtCompactTokens, twFmtDur, twStatusText,
} from '@/components/agent/trace-workbench/tw-model'
import { buildTraceModel } from '@/utils/run-trace'
import { logError } from '@/utils/logger'

interface StreamSelectPayload {
  spanId: string
  rowId: string
  tab?: string
  ctxId?: number | null
}

const props = defineProps<{ runId: string }>()

const bundle = ref<TraceBundle | null>(null)
const loading = ref(false)
const error = ref('')
const selectedSpanId = ref('')
const selectedRowId = ref('')
const hlCtxId = ref<number | null>(null)
const centerView = ref<'stream' | 'tree' | 'stats'>('stream')
/* 详情默认收起：仅点击消息流/树列表打开；统计页不联动右侧详情 */
const inspOpen = ref(false)
const statsFocusSpanId = ref('')
const showFlat = ref(false)
const inspTabBySpan = ref<Record<string, string>>({})
let pollTimer: ReturnType<typeof setInterval> | null = null
let seq = 0

const trace = computed(() => bundle.value?.trace ?? null)
const spans = computed(() => bundle.value?.spans ?? [])
const stream = computed<TraceStreamItem[]>(() => bundle.value?.stream || [])
const selectedSpan = computed<TraceSpan | null>(() =>
  spans.value.find(s => s.span_id === selectedSpanId.value) ?? spans.value[0] ?? null,
)
const { displaySpan, ioLoading, reloadIo } = useResolvedSpan(selectedSpan)
const selectedStreamItem = computed<TraceStreamItem | null>(() =>
  selectedRowId.value ? (stream.value.find(it => it.id === selectedRowId.value) || null) : null,
)
const isSystemInitSelected = computed(() => isInitSystemItem(selectedStreamItem.value))
const isUserMsgSelected = computed(() => isUserStreamItem(selectedStreamItem.value))
const isContextSelected = computed(() => isContextStreamItem(selectedStreamItem.value))
const isAssistantMsgSelected = computed(() => isAssistantStreamItem(selectedStreamItem.value))
const llmSpanCount = computed(() => spans.value.filter(s => s.span_type === 'llm').length)
const currentInspTab = computed(() => {
  const id = selectedSpan.value?.span_id
  return id ? (inspTabBySpan.value[id] || '') : ''
})

const process = computed(() => {
  const entries = spans.value
    .filter(s => s.span_type === 'tool')
    .map(s => ({
      id: s.span_id,
      tool: s.name,
      args: (s.input && typeof s.input === 'object' ? s.input : {}) as Record<string, unknown>,
      result: s.status === 'interrupted' || s.status === 'running'
        ? undefined : (typeof s.output === 'string' ? s.output : JSON.stringify(s.output ?? '')),
      success: s.status === 'interrupted' || s.status === 'running'
        ? undefined : s.status === 'success',
      timestamp: s.start_ms,
      iteration: typeof s.meta?.iteration === 'number' ? s.meta.iteration : undefined,
      durationMs: s.duration_ms,
    }))
  return buildTraceModel(entries)
})

function traceStatusChipClass(status: string): string {
  if (status === 'success') return 'ok'
  if (status === 'failed') return 'err'
  if (status === 'running' || status === 'waiting_confirmation') return 'warn'
  return 'muted'
}

async function fetchTrace(silent: boolean) {
  const cur = ++seq
  if (!silent) loading.value = true
  try {
    const data = await traceApi.getBundle(props.runId)
    if (cur !== seq) return
    bundle.value = data
    if (!data.spans.some(s => s.span_id === selectedSpanId.value)) {
      const ordered = [...data.spans].sort((a, b) => a.seq - b.seq)
      selectedSpanId.value = ordered.length ? ordered[ordered.length - 1].span_id : ''
      selectedRowId.value = ''
      hlCtxId.value = null
    }
    error.value = ''
  } catch (e) {
    if (cur !== seq) return
    error.value = toFriendlyMessage(e, '加载轨迹失败')
    logError('AgentFullTrace', '加载轨迹失败:', e)
  } finally {
    if (cur === seq && !silent) loading.value = false
  }
}

function switchCenterView(view: 'stream' | 'tree' | 'stats') {
  centerView.value = view
  // 切换页签即收起右侧详情并清掉行选中，避免跨页签残留旧消息详情
  inspOpen.value = false
  selectedRowId.value = ''
  hlCtxId.value = null
}

function onStatsRowSelect(spanId: string) {
  inspOpen.value = false
  statsFocusSpanId.value = statsFocusSpanId.value === spanId ? '' : spanId
}

function onTreeSelect(spanId: string) {
  inspOpen.value = true
  selectedSpanId.value = spanId
  selectedRowId.value = ''
  hlCtxId.value = null
}

function onLocateLoop(spanId: string) {
  centerView.value = 'tree'
  onTreeSelect(spanId)
}

function onStreamSelect(payload: StreamSelectPayload) {
  inspOpen.value = true
  selectedSpanId.value = payload.spanId
  selectedRowId.value = payload.rowId
  hlCtxId.value = payload.ctxId ?? null
  if (
    payload.tab && payload.tab !== 'sys-prompt' && payload.tab !== 'user-msg' && payload.tab !== 'ctx-msg'
    && payload.tab !== 'asst-msg' && payload.tab !== 'tool-msg'
  ) {
    inspTabBySpan.value = { ...inspTabBySpan.value, [payload.spanId]: payload.tab }
  }
}

function onOpenSpanIo(spanId: string) {
  inspOpen.value = true
  selectedSpanId.value = spanId
  selectedRowId.value = ''
  hlCtxId.value = null
  inspTabBySpan.value = { ...inspTabBySpan.value, [spanId]: 'io' }
}

function onViewSourceIo() {
  const sid = selectedSpan.value?.span_id
  selectedRowId.value = ''
  hlCtxId.value = null
  if (sid) inspTabBySpan.value = { ...inspTabBySpan.value, [sid]: 'io' }
}

function onCloseMessageDetail() {
  selectedRowId.value = ''
  hlCtxId.value = null
}

function onInspectorTab(tab: string) {
  const sid = selectedSpan.value?.span_id
  if (!sid) return
  inspTabBySpan.value = { ...inspTabBySpan.value, [sid]: tab }
  hlCtxId.value = null
}

watch(() => props.runId, () => { inspOpen.value = false; fetchTrace(false) })

onMounted(() => {
  fetchTrace(false)
  pollTimer = setInterval(() => {
    const st = trace.value?.status
    if (!document.hidden && (st === 'running' || st === 'waiting_confirmation')) fetchTrace(true)
  }, 3000)
})

onUnmounted(() => {
  if (pollTimer) clearInterval(pollTimer)
})
</script>

<style scoped>
.full-trace { display: flex; flex-direction: column; gap: var(--spacing-8); padding: var(--spacing-8); }
.ft-hint { color: var(--text-tertiary); font-size: 0.9231rem; padding: var(--spacing-8); margin: 0; }
.ft-hint.err { color: var(--danger-text); }
.ft-retry { margin-left: var(--spacing-8); border: 1px solid var(--border-default); background: var(--bg-elevated); color: var(--text-primary); border-radius: var(--radius-sm); padding: 2px var(--spacing-8); cursor: pointer; font-family: var(--font-sans); }
.ft-meta { display: flex; flex-wrap: wrap; gap: var(--spacing-6); }
.ft-chip { font-size: 0.8462rem; background: var(--bg-input); color: var(--text-secondary); border-radius: var(--radius-pill); padding: 2px var(--spacing-8); }
.ft-chip.ok { background: var(--status-success-bg); color: var(--status-success-text); }
.ft-chip.err { background: var(--status-error-bg); color: var(--status-error-text); }
.ft-chip.warn { background: var(--status-warn-bg); color: var(--status-warn-text); }
.ft-chip.muted { color: var(--text-tertiary); }
.ft-bar { display: flex; align-items: center; gap: var(--spacing-8); }
.ft-bar-spacer { flex: 1; }
.ft-seg { display: inline-flex; gap: 2px; padding: 2px; border: 1px solid var(--border-subtle); background: var(--bg-input); border-radius: var(--radius-md); }
.ft-seg button { border: none; background: transparent; color: var(--text-secondary); border-radius: var(--radius-sm); padding: var(--spacing-4) var(--spacing-10); font-size: 0.8462rem; font-family: var(--font-sans); cursor: pointer; transition: background var(--transition-fast), color var(--transition-fast); }
.ft-seg button:hover { color: var(--text-primary); }
.ft-seg button.active { background: var(--bg-active); color: var(--accent-text); font-weight: 600; }
.ft-tw-wrap { display: flex; height: 560px; min-height: 360px; border: 1px solid var(--border-subtle); border-radius: var(--radius-lg); overflow: hidden; background: var(--bg-elevated); }
.ft-center-col { flex: 1; min-width: 0; min-height: 0; display: flex; flex-direction: column; }
.ft-insp-col { width: 42%; min-width: 320px; max-width: 600px; display: flex; flex-direction: column; flex-shrink: 0; min-height: 0; border-left: 1px solid var(--divider-primary); }
.ft-insp-topbar { display: flex; align-items: center; justify-content: space-between; padding: var(--spacing-4) var(--spacing-12); border-bottom: 1px solid var(--divider-primary); flex-shrink: 0; }
.ft-insp-topbar-title { font-size: 0.8462rem; font-weight: 600; color: var(--text-secondary); }
.ft-flat { max-height: 200px; overflow: auto; border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: var(--spacing-6); }
.ft-flat-item { font-size: 0.8462rem; color: var(--text-secondary); padding: 2px 0; }
.ft-empty { color: var(--text-tertiary); font-size: 0.9231rem; }
.mono { font-family: var(--font-mono); }
</style>
