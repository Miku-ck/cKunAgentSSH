<template>
  <div class="tw-root">
    <aside class="tw-sidebar">
      <!-- 统计页签下左栏换成当前轨迹的轮次/步骤导航；会话列表只属于消息流/树视图 -->
      <TraceStatsNav
        v-if="centerView === 'stats' && traceObj"
        :spans="spans" :events="bundle?.events || []" :stream="stream"
        :trace-title="twTraceTitle(traceObj)"
        :selected-span-id="statsFocusSpanId" @select="onStatsNavSelect"
      />
      <template v-else>
      <div class="tw-side-head">
        <div class="tw-side-title">
          <span>运行轨迹</span>
          <span class="tw-side-count">{{ listMode === 'session' ? `${conversationGroups.length} 会话` : `${traces.length} 条` }}</span>
          <div class="tw-side-mode" role="group" aria-label="列表分组方式">
            <button type="button" :class="{ active: listMode === 'session' }" title="按历史会话聚合（与 AI 历史对话一致）" @click="listMode = 'session'">会话</button>
            <button type="button" :class="{ active: listMode === 'run' }" title="按单次运行平铺" @click="listMode = 'run'">单次</button>
          </div>
        </div>
        <div class="tw-search-box">
          <span class="tw-search-icon" aria-hidden="true">⌕</span>
          <input v-model="search" placeholder="搜索会话 / 目标 / trace_id…" aria-label="搜索轨迹" />
        </div>
      </div>
      <div class="tw-side-filters">
        <button
          v-for="sf in STATUS_FILTERS" :key="sf.value" type="button"
          class="tw-chip" :class="{ active: statusFilter === sf.value }"
          :aria-pressed="statusFilter === sf.value"
          @click="setStatusFilter(sf.value)"
        >{{ sf.label }}</button>
      </div>

      <div class="tw-trace-list">
        <div v-if="listError" class="tw-empty-state">
          {{ listError }}
          <div class="tw-retry-row"><button type="button" class="tw-btn tw-btn-sm" @click="loadTraces(true)">重试</button></div>
        </div>
        <div v-else-if="!traces.length && !listLoading" class="tw-empty-state">没有匹配的轨迹</div>

        <template v-if="listMode === 'session'">
          <div v-for="g in conversationGroups" :key="g.key" class="tw-conv-block">
            <div
              class="tw-trace-card tw-conv-card" :class="{ active: activeGroupKey === g.key }"
              @click="onSelectGroup(g)"
            >
              <div class="tw-tc-top">
                <span class="tw-dot" :class="twDotKind(g.latest.status)" />
                <div class="tw-tc-name" :title="g.title">{{ g.title }}</div>
                <button
                  v-if="g.roundCount > 1" type="button" class="tw-conv-exp"
                  :title="isGroupExpanded(g.key) ? '收起各轮轨迹' : '展开各轮轨迹'"
                  @click.stop="toggleGroupExpand(g.key)"
                ><span class="tw-conv-badge">{{ g.roundCount }}轮</span><span>{{ isGroupExpanded(g.key) ? '▾' : '▸' }}</span></button>
              </div>
              <div class="tw-tc-sub" :title="conversationGroupSubtitle(g)">{{ conversationGroupSubtitle(g) }}</div>
              <div class="tw-tc-meta">
                <span>共 {{ g.roundCount }} 轮</span>
                <span>{{ twFmtCompactTokens(g.totalTokens) }} tok</span>
                <span>{{ formatClock(g.latest.start_ms) }}</span>
              </div>
            </div>
            <div v-if="g.roundCount > 1 && isGroupExpanded(g.key)" class="tw-turn-list">
              <div
                v-for="(r, idx) in g.runs" :key="r.trace_id"
                class="tw-turn-row" :class="{ active: r.trace_id === selectedTraceId }"
                :title="`第 ${idx + 1} 次对话：${r.goal || r.trace_id}`"
                @click="selectTrace(r.trace_id)"
              >
                <span class="tw-dot" :class="twDotKind(r.status)" />
                <span class="tw-turn-no">对话 {{ idx + 1 }}</span>
                <span class="tw-turn-goal">{{ r.goal || r.trace_id }}</span>
                <span class="tw-turn-dur">{{ twFmtDur(r.duration_ms) }}</span>
              </div>
            </div>
          </div>
        </template>

        <template v-else>
          <div
            v-for="t in traces" :key="t.trace_id"
            class="tw-trace-card" :class="{ active: t.trace_id === selectedTraceId }"
            @click="selectTrace(t.trace_id)"
          >
            <div class="tw-tc-top">
              <span class="tw-dot" :class="twDotKind(t.status)" />
              <div class="tw-tc-name" :title="twTraceTitle(t)">{{ twTraceTitle(t) }}</div>
            </div>
            <div class="tw-tc-sub" :title="twTraceSubtitle(t)">{{ twTraceSubtitle(t) }}</div>
            <div class="tw-tc-meta">
              <span v-if="t.span_count > 0">{{ twPlural(t.span_count, 'span') }}</span>
              <span>{{ twFmtCompactTokens(twTraceTokens(t)) }} tok</span>
              <span>{{ twFmtDur(t.duration_ms) }}</span>
              <span v-if="t.source === 'legacy'" class="tw-mini-tag">旧格式</span>
            </div>
          </div>
        </template>

        <div v-if="listLoading" class="tw-list-hint">加载中…</div>
        <div v-else-if="hasMore && traces.length" class="tw-list-more">
          <button type="button" class="tw-link-btn" @click="loadMore">加载更多</button>
        </div>
      </div>
      </template>
    </aside>

    <div class="tw-main">
      <template v-if="traceObj">
        <div class="tw-trace-header">
          <div class="tw-th-row1">
            <span class="tw-th-title" :title="twTraceTitle(traceObj)">{{ twTraceTitle(traceObj) }}</span>
            <span class="tw-status-badge" :class="twBadgeKind(traceObj.status)">
              {{ twStatusText(traceObj.status) }}{{ traceObj.status === 'running' ? ' ● LIVE' : '' }}
            </span>
            <span class="tw-th-id">{{ traceObj.trace_id }}</span>
          </div>
          <div class="tw-th-goal">
            <b>用户目标：</b>{{ traceObj.goal || '—' }}
            <span class="tw-th-goal-meta"> · 模型 {{ traceObj.model || '—' }} · {{ formatClock(traceObj.start_ms) }}</span>
            <span v-if="bundle?.source === 'legacy'" class="tw-legacy-pill">旧格式轨迹</span>
            <span v-if="detailError" class="tw-th-err"> · {{ detailError }}</span>
          </div>
          <div class="tw-metrics-strip">
            <div v-for="m in metrics" :key="m.label" class="tw-metric-card">
              <div class="tw-mc-label">{{ m.label }}</div>
              <div class="tw-mc-val" :class="{ ok: m.tone === 'ok', err: m.tone === 'err' }">
                {{ m.value }}<span v-if="m.sub" class="tw-mc-sub">{{ m.sub }}</span>
              </div>
            </div>
          </div>
        </div>

        <div ref="workspaceEl" class="tw-workspace">
          <div class="tw-center-pane">
            <div class="tw-center-toolbar">
              <div class="tw-view-seg" role="tablist" aria-label="轨迹视图切换">
                <button
                  type="button" role="tab" :aria-selected="centerView === 'stream'"
                  :class="{ active: centerView === 'stream' }"
                  @click="switchCenterView('stream')"
                >消息流</button>
                <button
                  type="button" role="tab" :aria-selected="centerView === 'tree'"
                  :class="{ active: centerView === 'tree' }"
                  @click="switchCenterView('tree')"
                >树与瀑布</button>
                <button
                  type="button" role="tab" :aria-selected="centerView === 'stats'"
                  :class="{ active: centerView === 'stats' }"
                  @click="switchCenterView('stats')"
                >统计</button>
                <button
                  type="button" role="tab" :aria-selected="centerView === 'reflection'"
                  :class="{ active: centerView === 'reflection' }"
                  @click="switchCenterView('reflection')"
                >反思</button>
              </div>
              <div class="tw-toolbar-spacer" />
              <span v-if="!inspOpen" class="tw-insp-hint">
                {{ centerView === 'stats' ? '统计视图不联动详情' : '点击列表行查看详情' }}
              </span>
            </div>

            <TraceStreamPanel
              v-show="centerView === 'stream'"
              :stream="stream" :spans="spans" :loop-alert="bundle?.loop_alert || null"
              :legacy="bundle?.source === 'legacy'"
              :live="traceObj?.status === 'running'"
              :selected-span-id="inspOpen ? activeSpanId : ''" :selected-row-id="inspOpen ? selectedRowId : ''"
              @select="onStreamSelect" @locate-loop="onLocateLoop"
            />
            <TraceTreePanel
              v-show="centerView === 'tree'"
              :spans="spans" :loop-alert="bundle?.loop_alert || null"
              :selected-span-id="inspOpen ? activeSpanId : ''" @select="onTreeSelect"
            />
            <TraceStatsPanel
              ref="statsPanelRef"
              v-show="centerView === 'stats'"
              :spans="spans" :events="bundle?.events || []" :stream="stream"
              :selected-span-id="statsFocusSpanId" @select="onStatsRowSelect"
            />
            <TraceReflectionPanel
              v-show="centerView === 'reflection'"
              :trace-id="traceObj?.trace_id || ''"
              :spans="spans" :selected-span-id="inspOpen ? activeSpanId : ''"
              @select-span="onTreeSelect"
            />
          </div>

          <div
            v-if="inspOpen"
            class="tw-resize-handle" title="拖拽调整检查器宽度，双击恢复默认"
            @pointerdown="startInspDrag" @dblclick="inspWidthPct = 42"
          />

          <div v-if="inspOpen" class="tw-inspector-col" :style="{ width: inspWidthPct + '%' }">
            <div class="tw-insp-topbar">
              <span class="tw-insp-topbar-title">详情</span>
              <span class="tw-insp-topbar-hint">Esc 关闭</span>
              <button type="button" class="modal-close" title="关闭详情" aria-label="关闭详情" @click="closeInspector">×</button>
            </div>
            <TraceInspector
              :span="displaySpan" :trace="traceObj"
              :all-spans="spans" :tool-schemas="bundle?.tool_schemas || {}"
              :stream="stream" :highlight-ctx-id="hlCtxId"
              :active-tab="currentInspTab"
              :io-loading="ioLoading"
              :system-init="isSystemInitSelected"
              :system-item="selectedStreamItem"
              :user-msg="isUserMsgSelected"
              :user-item="selectedStreamItem"
              :ctx-msg="isContextSelected"
              :ctx-item="selectedStreamItem"
              :asst-msg="isAssistantMsgSelected"
              :asst-item="selectedStreamItem"
              :tool-item="selectedStreamItem"
              :llm-span-count="llmSpanCount"
              :session-run-no="sessionRunNo"
              :session-run-total="sessionRunTotal"
              @update:active-tab="onInspectorTab"
              @view-source-io="onViewSourceIo"
              @open-span-io="onOpenSpanIo"
              @close-message="onCloseMessageDetail"
              @reload-io="reloadIo"
            />
          </div>
        </div>
      </template>
      <div v-else class="tw-no-trace">
        <template v-if="detailLoading">正在加载轨迹详情…</template>
        <template v-else>选择左侧一条运行轨迹查看消息流与 Span 瀑布</template>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import {
  traceApi,
  type TraceBundle, type TraceRun, type TraceSpan, type TraceStreamItem,
} from '@/api/trace'
import { toFriendlyMessage } from '@/api/client'
import { logError, logWarn } from '@/utils/logger'
import TraceTreePanel from './TraceTreePanel.vue'
import TraceStreamPanel from './TraceStreamPanel.vue'
import TraceStatsPanel from './TraceStatsPanel.vue'
import TraceStatsNav from './TraceStatsNav.vue'
import TraceReflectionPanel from './TraceReflectionPanel.vue'
import TraceInspector from './TraceInspector.vue'
import { useResolvedSpan } from './use-span-io'
import { isInitSystemItem } from './tw-system'
import { isUserStreamItem } from './tw-user'
import { isContextStreamItem } from './tw-context'
import { isAssistantStreamItem } from './tw-assistant'
import {
  buildConversationGroups, conversationGroupSubtitle, findGroupByTraceId, roundIndexOfTrace,
  type ConversationTraceGroup,
} from './tw-conversations'
import {
  twBadgeKind, twBuildMetrics, twDotKind, twFmtCompactTokens, twFmtDur,
  twPlural, twStatusText, twTraceSubtitle, twTraceTitle, twTraceTokens,
} from './tw-model'

interface TraceListItem extends TraceRun {
  source?: string
}

interface StreamSelectPayload {
  spanId: string
  rowId: string
  tab?: string
  ctxId?: number | null
}

type StatusFilter = 'all' | 'success' | 'failed' | 'running'
const STATUS_FILTERS: Array<{ value: StatusFilter; label: string }> = [
  { value: 'all', label: '全部' },
  { value: 'success', label: '成功' },
  { value: 'failed', label: '失败' },
  { value: 'running', label: '运行中' },
]

const props = defineProps<{
  /** 外部「轨迹」直达指定的 run_id（消息气泡跳转） */
  focusTraceId?: string
  /** SshView auditEntry 直达的 run_id 别名（与 focusTraceId 等价，后者优先） */
  focusRunId?: string
  focusSeq?: number
  /** 轨迹导航页是否当前激活（v-show 常驻，切回时立即重载避免看到已删会话的残留轨迹） */
  active?: boolean
}>()

const traces = ref<TraceListItem[]>([])
const listLoading = ref(false)
const listError = ref('')
const hasMore = ref(false)
const statusFilter = ref<StatusFilter>('all')
const search = ref('')
/** 左栏默认按历史会话聚合（与 AI 历史对话一致），可切到单次 run 平铺 */
const listMode = ref<'session' | 'run'>('session')
const expandedGroupKeys = ref<Record<string, boolean>>({})
const conversationGroups = computed(() => buildConversationGroups(traces.value))
const selectedGroup = computed(() => findGroupByTraceId(conversationGroups.value, selectedTraceId.value))
const activeGroupKey = computed(() => selectedGroup.value?.key || '')
const currentRoundIdx = computed(() => roundIndexOfTrace(selectedGroup.value, selectedTraceId.value))

const selectedTraceId = ref('')
const bundle = ref<TraceBundle | null>(null)
const detailLoading = ref(false)
const detailError = ref('')
const selectedSpanId = ref('')
/* 右栏检查器默认收起：只有点击消息流/树列表才打开；统计页签与切换轨迹时保持关闭 */
const inspOpen = ref(false)
const statsFocusSpanId = ref('')
const statsPanelRef = ref<InstanceType<typeof TraceStatsPanel> | null>(null)
const selectedRowId = ref('')
const hlCtxId = ref<number | null>(null)
const centerView = ref<'stream' | 'tree' | 'stats' | 'reflection'>('stream')
/* 检查器宽度：默认 42%，可拖拽（28%~60%） */
const inspWidthPct = ref(42)
const workspaceEl = ref<HTMLElement | null>(null)
const inspTabBySpan = ref<Record<string, string>>({})

const PAGE_SIZE = 40
let listSeq = 0
let detailSeq = 0
let searchTimer: ReturnType<typeof setTimeout> | null = null
let pollTimer: ReturnType<typeof setInterval> | null = null
let listTimer: ReturnType<typeof setInterval> | null = null

const traceObj = computed<TraceRun | null>(() => bundle.value?.trace || null)
const spans = computed<TraceSpan[]>(() => bundle.value?.spans || [])
const stream = computed<TraceStreamItem[]>(() => bundle.value?.stream || [])
const rawSelectedSpan = computed<TraceSpan | null>(() =>
  spans.value.find(s => s.span_id === selectedSpanId.value) || spans.value[0] || null,
)
const activeSpanId = computed(() => rawSelectedSpan.value?.span_id || '')
const { displaySpan, ioLoading, reloadIo } = useResolvedSpan(rawSelectedSpan)
const metrics = computed(() => traceObj.value ? twBuildMetrics(traceObj.value, spans.value) : [])
const effectiveFocusId = computed(() => props.focusTraceId || props.focusRunId || '')
const currentInspTab = computed(() => {
  const id = rawSelectedSpan.value?.span_id
  return id ? (inspTabBySpan.value[id] || '') : ''
})
const selectedStreamItem = computed<TraceStreamItem | null>(() =>
  selectedRowId.value ? (stream.value.find(it => it.id === selectedRowId.value) || null) : null,
)
const isSystemInitSelected = computed(() => isInitSystemItem(selectedStreamItem.value))
const isUserMsgSelected = computed(() => isUserStreamItem(selectedStreamItem.value))
const isContextSelected = computed(() => isContextStreamItem(selectedStreamItem.value))
const isAssistantMsgSelected = computed(() => isAssistantStreamItem(selectedStreamItem.value))
const llmSpanCount = computed(() => spans.value.filter(s => s.span_type === 'llm').length)
// 会话内运行序号：来自 selectedGroup.runs 的真实索引（currentRoundIdx=-1 时如实传 null 不展示）
const sessionRunNo = computed(() => currentRoundIdx.value >= 0 ? currentRoundIdx.value + 1 : null)
const sessionRunTotal = computed(() => selectedGroup.value?.roundCount ?? null)

function applyTraceList(items: TraceListItem[], total: number | undefined, reset: boolean) {
  traces.value = reset ? items : [...traces.value, ...items]
  hasMore.value = typeof total === 'number'
    ? traces.value.length < total
    : items.length >= PAGE_SIZE
}

async function loadTraces(reset: boolean) {
  if (listLoading.value && !reset) return
  const seq = ++listSeq
  listLoading.value = true
  if (reset) listError.value = ''
  try {
    const res = await traceApi.list({
      status: statusFilter.value === 'all' ? undefined : statusFilter.value,
      q: search.value.trim() || undefined,
      limit: PAGE_SIZE,
      offset: reset ? 0 : traces.value.length,
    })
    if (seq !== listSeq) return
    applyTraceList(res.items as TraceListItem[], res.total, reset)

    if (reset) {
      if (effectiveFocusId.value) {
        await openExternalTrace(effectiveFocusId.value)
        return
      }
      if (!traces.value.some(t => t.trace_id === selectedTraceId.value)) {
        const first = traces.value[0]
        if (first) await selectTrace(first.trace_id)
        else {
          selectedTraceId.value = ''
          bundle.value = null
        }
      }
    }
  } catch (e) {
    if (seq !== listSeq) return
    listError.value = toFriendlyMessage(e, '加载轨迹列表失败')
    logWarn('TraceWorkbench', '加载轨迹列表失败', e)
  } finally {
    if (seq === listSeq) listLoading.value = false
  }
}

/** 静默原位刷新已加载的列表窗口（不再用 offset=0 追加造成第 2 页重复） */
async function refreshTraceListSilent() {
  if (listLoading.value || document.hidden) return
  const seq = listSeq
  const limit = Math.min(200, Math.max(PAGE_SIZE, traces.value.length))
  try {
    const res = await traceApi.list({
      status: statusFilter.value === 'all' ? undefined : statusFilter.value,
      q: search.value.trim() || undefined,
      limit,
      offset: 0,
    })
    if (seq !== listSeq || listLoading.value) return
    traces.value = res.items as TraceListItem[]
    hasMore.value = typeof res.total === 'number' ? traces.value.length < res.total : false
    // 当前选中的轨迹已随会话删除（或超范围不可见）：走 reset 重选首条或清空详情区
    if (selectedTraceId.value && !traces.value.some(t => t.trace_id === selectedTraceId.value)) {
      await loadTraces(true)
    }
  } catch (e) {
    logWarn('TraceWorkbench', '静默刷新轨迹列表失败', e)
  }
}

async function loadMore() {
  if (listLoading.value || !hasMore.value) return
  await loadTraces(false)
}

function setStatusFilter(sf: StatusFilter) {
  if (statusFilter.value === sf) return
  statusFilter.value = sf
  loadTraces(true)
}

function defaultSpanIdOf(data: TraceBundle): string {
  const loopFirst = data.loop_alert?.span_ids?.[0]
  if (loopFirst && data.spans.some(s => s.span_id === loopFirst)) return loopFirst
  const ordered = [...data.spans].sort((a, b) => a.seq - b.seq)
  return ordered.length ? ordered[ordered.length - 1].span_id : ''
}

async function fetchBundle(id: string, resetSelection: boolean, silent: boolean) {
  selectedTraceId.value = id
  const seq = ++detailSeq
  if (!silent) detailLoading.value = true
  detailError.value = ''
  try {
    const data = await traceApi.getBundle(id)
    if (seq !== detailSeq || selectedTraceId.value !== id) return
    bundle.value = data
    if (resetSelection) {
      inspOpen.value = false
      statsFocusSpanId.value = ''
      const nextId = defaultSpanIdOf(data)
      selectedSpanId.value = nextId
      const rows = (data.stream || []).filter(it => it.span_id === nextId)
      selectedRowId.value = rows.length ? rows[rows.length - 1].id : ''
      hlCtxId.value = null
      inspTabBySpan.value = {}
    } else if (!data.spans.some(s => s.span_id === selectedSpanId.value)) {
      selectedSpanId.value = defaultSpanIdOf(data)
      selectedRowId.value = ''
      hlCtxId.value = null
    }
  } catch (e) {
    if (seq !== detailSeq) return
    detailError.value = toFriendlyMessage(e, '加载轨迹详情失败')
    if (!silent) logError('TraceWorkbench', '加载轨迹详情失败:', e)
  } finally {
    if (seq === detailSeq && !silent) detailLoading.value = false
  }
}

async function selectTrace(id: string) {
  if (!id) return
  await fetchBundle(id, true, false)
}

function isGroupExpanded(key: string): boolean {
  const explicit = expandedGroupKeys.value[key]
  return explicit !== undefined ? explicit : key === activeGroupKey.value
}

function toggleGroupExpand(key: string) {
  expandedGroupKeys.value = { ...expandedGroupKeys.value, [key]: !isGroupExpanded(key) }
}

async function onSelectGroup(g: ConversationTraceGroup<TraceListItem>) {
  expandedGroupKeys.value = { ...expandedGroupKeys.value, [g.key]: true }
  if (!g.runs.some(r => r.trace_id === selectedTraceId.value)) {
    await selectTrace(g.latest.trace_id)
  }
}

async function openExternalTrace(traceId: string) {
  statusFilter.value = 'all'
  search.value = ''
  const inList = traces.value.some(t => t.trace_id === traceId)
  if (!inList) {
    try {
      const res = await traceApi.list({ limit: PAGE_SIZE, offset: 0 })
      traces.value = res.items as TraceListItem[]
    } catch (e) {
      logWarn('TraceWorkbench', '直达轨迹时刷新列表失败', e)
    }
  }
  await selectTrace(traceId)
}

function onTreeSelect(spanId: string) {
  inspOpen.value = true
  selectedSpanId.value = spanId
  selectedRowId.value = ''
  hlCtxId.value = null
}

function switchCenterView(view: 'stream' | 'tree' | 'stats' | 'reflection') {
  centerView.value = view
  // 切换中栏页签（消息流/树与瀑布/统计）一律收起右侧详情并清掉行选中，由目标页签点击重新联动
  closeInspector()
}

function onStatsNavSelect(spanId: string) {
  inspOpen.value = false
  statsFocusSpanId.value = spanId
  statsPanelRef.value?.revealSpan(spanId)
}

function onStatsRowSelect(spanId: string) {
  inspOpen.value = false
  statsFocusSpanId.value = statsFocusSpanId.value === spanId ? '' : spanId
}

function closeInspector() {
  inspOpen.value = false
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

/** 打开指定 Span 的「输入 / 输出」（跨 Span 跳转核对 role=tool 或后续 assistant 原文） */
function onOpenSpanIo(spanId: string) {
  inspOpen.value = true
  selectedSpanId.value = spanId
  selectedRowId.value = ''
  hlCtxId.value = null
  inspTabBySpan.value = { ...inspTabBySpan.value, [spanId]: 'io' }
}

/** 从消息专属视图跳回所属 LLM 的「输入 / 输出」完整视图（脱离行选中态，与树选中行为一致） */
function onViewSourceIo() {
  const sid = rawSelectedSpan.value?.span_id
  selectedRowId.value = ''
  hlCtxId.value = null
  if (sid) inspTabBySpan.value = { ...inspTabBySpan.value, [sid]: 'io' }
}

/** 关闭消息详情：清除消息行选中，右侧立即恢复普通 LLM Span 检查器 */
function onCloseMessageDetail() {
  selectedRowId.value = ''
  hlCtxId.value = null
}

function onInspectorTab(tab: string) {
  const sid = rawSelectedSpan.value?.span_id
  if (!sid) return
  inspTabBySpan.value = { ...inspTabBySpan.value, [sid]: tab }
  hlCtxId.value = null
}

/** 拖拽检查器左缘调宽：右移变窄、左移变宽，范围 28%~60% */
function startInspDrag(e: PointerEvent) {
  const host = workspaceEl.value
  if (!host) return
  const startX = e.clientX
  const startPct = inspWidthPct.value
  const total = host.clientWidth || 1
  const move = (ev: PointerEvent) => {
    const next = startPct - ((ev.clientX - startX) / total) * 100
    inspWidthPct.value = Math.round(Math.min(60, Math.max(28, next)))
  }
  const up = () => {
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', up)
    window.removeEventListener('pointercancel', up)
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', up)
  window.addEventListener('pointercancel', up)
}

function formatClock(ms: number): string {
  if (!ms) return ''
  const d = new Date(ms)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

watch(search, () => {
  expandedGroupKeys.value = {}
  if (searchTimer) clearTimeout(searchTimer)
  searchTimer = setTimeout(() => {
    statusFilter.value = 'all'
    loadTraces(true)
  }, 300)
})

watch(effectiveFocusId, (id, prev) => {
  if (id && (id !== prev || props.focusSeq)) {
    openExternalTrace(id)
  }
})

watch(() => props.focusSeq, () => {
  if (effectiveFocusId.value) openExternalTrace(effectiveFocusId.value)
})

watch(() => props.active, (isActive, wasActive) => {
  if (isActive && !wasActive) loadTraces(true)
})

function onEscClose(e: KeyboardEvent) {
  if (e.key !== 'Escape' || !inspOpen.value || props.active === false) return
  if (document.querySelector('[aria-modal="true"]')) return
  closeInspector()
}

onMounted(() => {
  window.addEventListener('keydown', onEscClose)
  loadTraces(true)
  // 轻量轮询：运行中的 trace 静默刷新详情，低频原位刷新左侧列表（保留已加载分页）
  pollTimer = setInterval(() => {
    if (document.hidden) return
    const cur = traces.value.find(t => t.trace_id === selectedTraceId.value)
    if (cur && (cur.status === 'running' || cur.status === 'in_progress') && selectedTraceId.value) {
      fetchBundle(selectedTraceId.value, false, true)
    }
  }, 2500)
  listTimer = setInterval(refreshTraceListSilent, 10_000)
})

onUnmounted(() => {
  window.removeEventListener('keydown', onEscClose)
  if (searchTimer) clearTimeout(searchTimer)
  if (pollTimer) clearInterval(pollTimer)
  if (listTimer) clearInterval(listTimer)
})

defineExpose({ selectTrace, reload: () => loadTraces(true) })
</script>

<style scoped src="./trace-workbench.css"></style>
