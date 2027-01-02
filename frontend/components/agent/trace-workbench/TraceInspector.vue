<template>
  <div class="tw-inspector-pane">
    <UserMessageInspector
      v-if="span && userMsg && userItem && userItem.kind === 'user'"
      :span="span"
      :item="userItem"
      :trace="trace"
      :io-loading="ioLoading"
      :llm-span-count="llmSpanCount"
      :session-run-no="sessionRunNo"
      :session-run-total="sessionRunTotal"
      @close="emit('close-message')"
      @view-source-io="emit('view-source-io')"
      @reload-io="emit('reload-io')"
    />
    <SystemInitInspector
      v-else-if="span && systemInit"
      :span="span"
      :item="systemItem"
      :tool-schemas="toolSchemas"
      :io-loading="ioLoading"
      @view-source-io="emit('view-source-io')"
    />
    <ContextInspector
      v-else-if="span && ctxMsg && ctxItem && ctxItem.kind === 'context'"
      :span="span"
      :item="ctxItem"
      :trace="trace"
      :io-loading="ioLoading"
      :llm-span-count="llmSpanCount"
      :session-run-no="sessionRunNo"
      :session-run-total="sessionRunTotal"
      @close="emit('close-message')"
      @view-source-io="emit('view-source-io')"
      @reload-io="emit('reload-io')"
    />
    <AssistantInspector
      v-else-if="span && asstMsg && asstItem && asstItem.kind === 'assistant'"
      :span="span"
      :item="asstItem"
      :trace="trace"
      :io-loading="ioLoading"
      :llm-span-count="llmSpanCount"
      @close="emit('close-message')"
      @view-source-io="emit('view-source-io')"
      @open-span-io="(id: string) => emit('open-span-io', id)"
      @reload-io="emit('reload-io')"
    />
    <ToolInspector
      v-else-if="span && span.span_type === 'tool'"
      :span="span"
      :item="toolItem && toolItem.span_id === span.span_id ? toolItem : null"
      :trace="trace"
      :all-spans="allSpans"
      :tool-schemas="toolSchemas"
      :io-loading="ioLoading"
      @close="emit('close-message')"
      @open-span-io="(id: string) => emit('open-span-io', id)"
      @reload-io="emit('reload-io')"
    />
    <template v-else-if="span">
      <div class="tw-insp-head">
        <div class="tw-insp-title-row">
          <span class="tw-type-icon" :style="{ '--tw-c-icon': meta.colorVar }">{{ meta.short }}</span>
          <span class="tw-insp-title" :title="span.name">{{ span.name }}</span>
          <span class="tw-status-badge" :class="twBadgeKind(span.status)">{{ twSpanStatusText(span.status) }}</span>
        </div>
        <div class="tw-insp-meta">
          <span class="tw-step-loc">第 {{ roundStep.iter }} 轮 · 第 {{ roundStep.step }} 步</span>
          <span v-if="toolOrdinal" class="tw-step-loc">工具 {{ toolOrdinal.index }}/{{ toolOrdinal.total }}</span>
          <span class="tw-insp-id" :title="span.span_id">{{ span.span_id }}</span>
          <span>{{ meta.label }}</span>
          <span>{{ twFmtDur(span.duration_ms) }}</span>
          <span v-if="span.tokens_in || span.tokens_out">
            {{ twFmtTokens(span.tokens_in || 0) }} in / {{ twFmtTokens(span.tokens_out || 0) }} out tok
          </span>
        </div>
        <div class="tw-insp-tabs" role="tablist">
          <button
            v-for="tb in tabs" :key="tb.id" type="button" role="tab"
            :aria-selected="tab === tb.id"
            :class="{ active: tab === tb.id }"
            @click="setTab(tb.id)"
          >{{ tb.label }}</button>
        </div>
      </div>

      <div ref="bodyEl" class="tw-insp-body">
        <div v-if="ioLoading" class="tw-io-loading">正在按需加载完整输入 / 输出…</div>

        <!-- LLM：上下文增量 -->
        <template v-else-if="span.span_type === 'llm' && tab === 'ctx'">
          <div class="tw-sec-label">
            本轮上下文增量
            <span class="tw-spacer" />
            <span class="tw-label-hint mono">input.messages 共 {{ ctxDelta?.total_msgs ?? 0 }} 条</span>
          </div>
          <div class="tw-ctx-intro">
            从本次请求分离出的系统段、策略注入与压缩/裁剪事件；完整请求体见「输入 / 输出」页签。
          </div>
          <div v-if="ctxItems.length" class="tw-ctx-list">
            <div
              v-for="(it, i) in ctxItems" :key="i"
              class="tw-ctx-card" :class="{ hl: i === highlightCtxId, warn: it.warn }"
            >
              <div class="tw-ctx-card-h">
                <span>{{ it.kind }}</span>
                <span class="mono">{{ it.warn ? '压缩/裁剪' : (it.role ? `role=${it.role}` : '事件') }}</span>
              </div>
              <div class="tw-ctx-card-b">{{ it.text }}</div>
            </div>
          </div>
          <div v-else class="tw-ctx-folded">本次输入未分离出上下文条目或压缩事件</div>
        </template>

        <!-- LLM：性能与成本 -->
        <template v-else-if="span.span_type === 'llm' && tab === 'perf'">
          <div class="tw-sec-label">Token 构成</div>
          <div class="tw-bar-meter">
            <div class="tw-bar-seg" :style="{ width: `${pct(tokenIn, tokenSum)}%`, background: 'var(--tw-c-llm)' }" />
            <div class="tw-bar-seg" :style="{ width: `${pct(tokenOut, tokenSum)}%`, background: 'var(--tw-c-tool)' }" />
            <div class="tw-bar-seg" :style="{ width: `${pct(span.tokens_reasoning || 0, tokenSum)}%`, background: 'var(--tw-c-thought)' }" />
          </div>
          <div class="tw-legend-row">
            <span><i class="tw-t-dot" style="background: var(--tw-c-llm)" /> 输入 {{ twFmtTokens(tokenIn) }}</span>
            <span><i class="tw-t-dot" style="background: var(--tw-c-tool)" /> 输出 {{ twFmtTokens(tokenOut) }}</span>
            <span v-if="span.tokens_reasoning"><i class="tw-t-dot" style="background: var(--tw-c-thought)" /> 推理 {{ twFmtTokens(span.tokens_reasoning) }}</span>
          </div>
          <table class="tw-kv-table">
            <tbody>
              <tr><td>模型</td><td class="mono">{{ span.model || trace.model || '—' }}</td></tr>
              <tr><td>耗时</td><td class="mono">{{ twFmtDur(span.duration_ms) }}</td></tr>
              <tr v-if="ttftMs"><td>首 Token 延迟 TTFT</td><td class="mono">{{ twFmtDur(ttftMs) }}（生成吞吐 {{ throughputText }} tok/s）</td></tr>
              <tr><td>估算成本</td><td class="mono">{{ twFmtCost(span.cost_usd) }}</td></tr>
              <tr><td>相对偏移</td><td class="mono">+{{ relStart }}ms → +{{ relEnd }}ms</td></tr>
              <tr v-for="row in extraMetaRows" :key="row.key">
                <td class="mono">{{ row.key }}</td>
                <td class="mono"><InlineValue :value="row.value" :limit="110" /></td>
              </tr>
            </tbody>
          </table>
        </template>

        <!-- LLM：输入 / 输出 -->
        <template v-else-if="span.span_type === 'llm' && tab === 'io'">
          <div class="tw-sec-label">
            <span>输入 messages{{ inputMessages.length ? `（共 ${inputMessages.length} 条）` : '' }}</span>
            <span class="tw-spacer" />
            <div class="tw-seg-toggle">
              <button type="button" :class="{ active: ioPretty }" @click="ioPretty = true">消息气泡</button>
              <button type="button" :class="{ active: !ioPretty }" @click="ioPretty = false">原始 JSON</button>
            </div>
          </div>
          <template v-if="ioPretty && inputMessages.length">
            <!-- 每条只占一行：多余省略号截断，hover 浮层显示全文 -->
            <div v-for="(m, i) in inputMessages" :key="i" class="tw-msg-bubble">
              <div class="tw-msg-role" :class="m.role">{{ m.role.toUpperCase() }}</div>
              <div class="tw-msg-content" :title="m.contentText">{{ m.contentText }}</div>
            </div>
          </template>
          <div v-else class="tw-code-box">{{ twFormatValue(inputVal, true) || '（无输入）' }}</div>

          <div class="tw-sec-label">输出（助手回复与 tool_calls）</div>
          <div v-if="span.error" class="tw-error-box"><b>✕ ERROR</b>{{ '\n' }}{{ span.error }}</div>
          <div class="tw-code-box">{{ twFormatValue(outputVal, true) || outputBoxText }}</div>
        </template>

        <!-- 其他类型：状态变更 -->
        <template v-else-if="tab === 'state'">
          <template v-if="stateDiff.length">
            <div class="tw-sec-label">上下文 / Scratchpad 状态变更</div>
            <table class="tw-kv-table">
              <thead><tr><th class="tw-col-param">字段路径</th><th>Before / After</th></tr></thead>
              <tbody>
                <tr v-for="(d, i) in stateDiff" :key="i">
                  <td class="mono">{{ d.path }}</td>
                  <td>
                    <span class="tw-diff-before">{{ twPlainText(d.before) }}</span>
                    <span class="tw-diff-after">+ {{ twPlainText(d.after) }}</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </template>
          <div v-else class="tw-empty-state">该 Span 未记录外部状态 Diff（只读查询 / 纯推理步骤不产生变更）</div>
          <template v-if="extraMetaRows.length">
            <div class="tw-sec-label">Span 元信息</div>
            <table class="tw-kv-table">
              <tbody>
                <tr v-for="row in extraMetaRows" :key="row.key">
                  <td class="mono">{{ row.key }}</td>
                  <td class="mono"><InlineValue :value="row.value" :limit="110" /></td>
                </tr>
              </tbody>
            </table>
          </template>
        </template>

        <!-- 其他类型：输入 / 输出 -->
        <template v-else>
          <div v-if="span.error" class="tw-error-box"><b>✕ ERROR</b>{{ '\n' }}{{ span.error }}</div>
          <div class="tw-sec-label">输入</div>
          <div v-if="paramEntries.length" class="tw-param-list">
            <div v-for="p in paramEntries" :key="p.key" class="tw-param-row">
              <span class="tw-p-key">{{ p.key }}</span>
              <div class="tw-p-val"><InlineValue :value="p.value" :limit="120" /></div>
            </div>
          </div>
          <div v-else class="tw-code-box">{{ twFormatValue(inputVal, true) || '（无输入）' }}</div>
          <div class="tw-sec-label">输出</div>
          <div class="tw-output-box" :class="{ err: span.status === 'failed' }">{{ outputBoxText }}</div>
        </template>
      </div>
    </template>
    <div v-else class="tw-empty-state">暂无 Span，请选择消息行或树节点</div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { TraceRun, TraceSpan, TraceStreamItem, TraceToolSchema } from '@/api/trace'
import {
  twBadgeKind, twDefaultTabFor, twFmtCost, twFmtDur, twFmtTokens, twFormatValue,
  twParamEntries, twPlainText, twSpanRoundStep, twSpanStatusText, twSpanToolOrdinal,
  twTabsFor, twTypeMeta, twExtractInputMessages,
} from './tw-model'
import InlineValue from './InlineValue.vue'
import SystemInitInspector from './SystemInitInspector.vue'
import UserMessageInspector from './UserMessageInspector.vue'
import ContextInspector from './ContextInspector.vue'
import AssistantInspector from './AssistantInspector.vue'
import ToolInspector from './ToolInspector.vue'

const props = withDefaults(defineProps<{
  span: TraceSpan | null
  trace: TraceRun
  allSpans: TraceSpan[]
  toolSchemas?: Record<string, TraceToolSchema>
  stream?: TraceStreamItem[]
  highlightCtxId?: number | null
  activeTab?: string
  ioLoading?: boolean
  /** 选中「初始化系统提示词」行时为 true：渲染系统标签专属的双页签视图 */
  systemInit?: boolean
  systemItem?: TraceStreamItem | null
  /** 选中「用户」消息行时为 true：渲染用户消息专属的预览/原始内容/来源视图 */
  userMsg?: boolean
  userItem?: TraceStreamItem | null
  /** 选中普通「上下文」行时为 true：渲染上下文核对专属视图 */
  ctxMsg?: boolean
  ctxItem?: TraceStreamItem | null
  asstMsg?: boolean
  asstItem?: TraceStreamItem | null
  toolItem?: TraceStreamItem | null
  llmSpanCount?: number | null
  sessionRunNo?: number | null
  sessionRunTotal?: number | null
}>(), {
  toolSchemas: () => ({}),
  stream: () => [],
  highlightCtxId: null,
  activeTab: '',
  ioLoading: false,
  systemInit: false,
  systemItem: null,
  userMsg: false,
  userItem: null,
  ctxMsg: false,
  ctxItem: null,
  asstMsg: false,
  asstItem: null,
  toolItem: null,
  llmSpanCount: null,
  sessionRunNo: null,
  sessionRunTotal: null,
})

const emit = defineEmits<{
  'update:activeTab': [tab: string]
  'view-source-io': []
  'open-span-io': [spanId: string]
  'close-message': []
  'reload-io': []
}>()

const innerTab = ref('')
const ioPretty = ref(true)
const bodyEl = ref<HTMLElement | null>(null)

watch(() => props.span?.span_id, () => {
  innerTab.value = twDefaultTabFor(props.span)
}, { immediate: true })

const tabs = computed(() => twTabsFor(props.span))
const tab = computed(() => {
  const want = props.activeTab || innerTab.value
  return tabs.value.some(t => t.id === want) ? want : twDefaultTabFor(props.span)
})

function setTab(id: string) {
  innerTab.value = id
  emit('update:activeTab', id)
}

watch([() => props.highlightCtxId, tab, () => props.span?.span_id], () => {
  nextTick(() => {
    const root = bodyEl.value
    if (!root || tab.value !== 'ctx') return
    const el = root.querySelector('.tw-ctx-card.hl')
    if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'nearest' })
  })
}, { immediate: true })

const meta = computed(() => twTypeMeta(props.span?.span_type || 'tool'))
const roundStep = computed(() => twSpanRoundStep(props.span, props.stream, props.allSpans))
const toolOrdinal = computed(() => twSpanToolOrdinal(props.span, props.stream, props.allSpans))

const inputVal = computed(() => {
  const s = props.span
  if (!s) return ''
  return s.input !== undefined && s.input !== null ? s.input : (s.input_preview || '')
})
const outputVal = computed(() => {
  const s = props.span
  if (!s) return ''
  return s.output !== undefined && s.output !== null ? s.output : (s.output_preview || '')
})
const outputBoxText = computed(() => {
  const v = outputVal.value
  if (v !== '' && v !== null && v !== undefined) return typeof v === 'string' ? v : twFormatValue(v, true)
  /* 空输出不等于「运行中」：状态是已中断 / 失败时如实说，否则会自相矛盾 */
  const st = props.span?.status
  if (st === 'running') return '（等待输出…）'
  if (st === 'interrupted') return '（已中断 · 无输出）'
  if (st === 'failed') return '（失败 · 无输出）'
  return '（无输出）'
})
const inputMessages = computed(() => twExtractInputMessages(inputVal.value))
const paramEntries = computed(() => twParamEntries(inputVal.value))

const ctxDelta = computed(() => props.span?.ctx_delta || null)
const ctxItems = computed(() => ctxDelta.value?.items || [])

interface StateRow { path: string; before: unknown; after: unknown }
const stateDiff = computed<StateRow[]>(() => {
  const raw = (props.span?.state_diff || []) as unknown as Array<Record<string, unknown>>
  return raw.map(d => ({ path: String(d.path ?? d.key ?? '/'), before: d.before, after: d.after }))
})

const tokenIn = computed(() => Number(props.span?.tokens_in || 0))
const tokenOut = computed(() => Number(props.span?.tokens_out || 0))
const tokenSum = computed(() => tokenIn.value + tokenOut.value + Number(props.span?.tokens_reasoning || 0) || 1)
const relStart = computed(() => props.span ? Math.max(0, props.span.start_ms - props.trace.start_ms) : 0)
const relEnd = computed(() => props.span ? Math.max(0, relStart.value + props.span.duration_ms) : 0)
const ttftMs = computed(() => {
  const m = props.span?.meta || {}
  const v = Number(m.ttft_ms ?? m.ttftMs ?? 0)
  return v > 0 ? v : 0
})
const throughputText = computed(() => {
  const gen = (props.span?.duration_ms || 0) - ttftMs.value
  if (gen <= 0) return '0.0'
  return ((tokenOut.value || 1) / (gen / 1000)).toFixed(1)
})
const extraMetaRows = computed(() => {
  const m = { ...(props.span?.meta || {}) } as Record<string, unknown>
  for (const k of ['ttft_ms', 'ttftMs', 'compression_applied']) delete m[k]
  return Object.entries(m).filter(([, v]) => v !== undefined && v !== null).map(([key, value]) => ({ key, value }))
})

function pct(n: number, total: number): number {
  return total > 0 ? Math.min(100, (n / total) * 100) : 0
}
</script>

<style scoped>
.tw-inspector-pane {
  /* Span 类型色全部复用主题语义强调色（--accent-*），四套主题自动换档；
     组件里不写字面量，只保留本地别名供本文件多处引用。 */
  --tw-c-llm: var(--accent-purple);
  --tw-c-tool: var(--accent-primary);
  --tw-c-thought: var(--accent-yellow);
  --tw-c-ctx-fg: var(--accent-purple);
  --tw-c-code-bg: var(--trace-code-bg);
  --tw-c-code-fg: var(--trace-code-fg);
  flex: 1;
  width: 100%;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  background: var(--bg-elevated);
}
.tw-insp-head { padding: var(--spacing-12) var(--spacing-16) 0; border-bottom: 1px solid var(--divider-primary); flex-shrink: 0; }
.tw-insp-title-row { display: flex; align-items: center; gap: var(--spacing-8); min-width: 0; }
/* 类型徽标：16% 同色淡染底 + 主题强调色字符，任何主题下都读得清（实心 accent 底 +
   固定白字会在黄色档上糊掉，所以不走实心）。--tw-c-icon 由模板按 Span 类型注入。 */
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
}
.tw-insp-title { font-size: 1.0769rem; font-weight: 600; font-family: var(--font-mono); color: var(--text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tw-status-badge { font-size: 0.8462rem; padding: 2px var(--spacing-8); border-radius: var(--radius-pill); font-weight: 600; flex-shrink: 0; margin-left: auto; }
.tw-status-badge.success { background: var(--status-success-bg); color: var(--status-success-text); }
.tw-status-badge.failed { background: var(--status-error-bg); color: var(--status-error-text); }
.tw-status-badge.running { background: var(--status-tag-bg); color: var(--status-info-text); }
.tw-status-badge.muted { background: var(--bg-input); color: var(--text-secondary); }
.tw-insp-meta { margin-top: var(--spacing-6); display: flex; gap: var(--spacing-10); font-size: 0.8462rem; color: var(--text-secondary); font-family: var(--font-mono); flex-wrap: wrap; align-items: center; }
.tw-step-loc { font-weight: 600; color: var(--text-primary); }
.tw-insp-id { color: var(--text-tertiary); max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tw-insp-tabs { display: flex; gap: var(--spacing-14); margin-top: var(--spacing-10); overflow-x: auto; flex-shrink: 0; }
.tw-insp-tabs button { border: none; background: none; padding: var(--spacing-8) 0 9px; font-size: 0.9231rem; font-family: var(--font-sans); color: var(--text-secondary); border-bottom: 2px solid transparent; font-weight: 500; cursor: pointer; white-space: nowrap; }
.tw-insp-tabs button.active { color: var(--accent-text); border-bottom-color: var(--accent-primary); font-weight: 600; }
.tw-insp-body { flex: 1; overflow-y: auto; padding: var(--spacing-12) var(--spacing-16); min-height: 0; }
.tw-io-loading { margin-bottom: var(--spacing-10); padding: var(--spacing-6) var(--spacing-10); border-radius: var(--radius-sm); background: var(--status-tag-bg); color: var(--status-info-text); font-size: 0.8462rem; }
.tw-sec-label { font-size: 0.8462rem; font-weight: 600; color: var(--text-secondary); margin: var(--spacing-8) 0 var(--spacing-8); display: flex; align-items: center; gap: var(--spacing-8); }
.tw-sec-label:first-child { margin-top: 0; }
.tw-label-hint { font-weight: 400; font-size: 0.7692rem; color: var(--text-tertiary); text-transform: none; }
.tw-spacer { flex: 1; }
.tw-seg-toggle { display: inline-flex; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); overflow: hidden; }
.tw-seg-toggle button { border: none; background: var(--bg-input); color: var(--text-secondary); font-size: 0.7692rem; padding: 2px var(--spacing-8); font-family: var(--font-sans); cursor: pointer; }
.tw-seg-toggle button.active { background: var(--bg-elevated); color: var(--accent-text); font-weight: 600; }
.tw-kv-table { width: 100%; border-collapse: collapse; font-size: 0.9231rem; margin-bottom: var(--spacing-12); }
.tw-kv-table td, .tw-kv-table th { border-bottom: 1px solid var(--divider-primary); padding: var(--spacing-8); text-align: left; vertical-align: top; color: var(--text-primary); word-break: break-word; }
.tw-kv-table th { background: var(--bg-input); font-weight: 600; color: var(--text-secondary); font-size: 0.8462rem; }
.tw-kv-table td:first-child { font-family: var(--font-mono); font-weight: 600; width: 26%; }
.tw-kv-table th.tw-col-param { width: 24%; }
.tw-param-list { border: 1px solid var(--border-subtle); border-radius: var(--radius-md); margin-bottom: var(--spacing-12); overflow: hidden; }
.tw-param-row { display: flex; align-items: flex-start; gap: var(--spacing-10); padding: var(--spacing-8) var(--spacing-10); border-bottom: 1px solid var(--divider-primary); font-family: var(--font-mono); font-size: 0.9231rem; }
.tw-param-row:last-child { border-bottom: none; }
.tw-p-key { width: 108px; flex-shrink: 0; font-weight: 600; color: var(--text-secondary); word-break: break-all; }
.tw-p-val { flex: 1; min-width: 0; color: var(--text-primary); }
.tw-code-box, .tw-output-box {
  background: var(--tw-c-code-bg);
  color: var(--tw-c-code-fg);
  border-radius: var(--radius-lg);
  padding: var(--spacing-12);
  font-family: var(--font-mono);
  font-size: 0.9231rem;
  line-height: var(--line-height-relaxed);
  white-space: pre-wrap;
  word-break: break-word;
  margin-bottom: var(--spacing-12);
  max-height: 340px;
  overflow: auto;
}
.tw-output-box.err, .tw-output-code.err { color: var(--danger-text); }
.tw-msg-bubble { border: 1px solid var(--border-subtle); border-radius: var(--radius-lg); padding: var(--spacing-10) var(--spacing-12); margin-bottom: var(--spacing-8); background: var(--bg-input); }
.tw-msg-role { font-size: 0.8462rem; font-weight: 600; margin-bottom: var(--spacing-4); font-family: var(--font-mono); color: var(--text-primary); }
.tw-msg-role.system { color: var(--tw-c-ctx-fg); }
.tw-msg-role.assistant { color: var(--status-success-text); }
.tw-msg-role.user { color: var(--tw-c-tool); }
.tw-msg-role.tool { color: var(--text-secondary); }
.tw-msg-content { font-size: 0.9231rem; line-height: var(--line-height-relaxed); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-family: var(--font-mono); color: var(--text-primary); }
.tw-raw-json { margin-bottom: var(--spacing-12); }
.tw-raw-json > summary { cursor: pointer; font-size: 0.8462rem; color: var(--text-secondary); padding: var(--spacing-6) 0; user-select: none; }
.tw-error-box { background: var(--status-error-bg); border: 1px solid var(--status-error-text); color: var(--status-error-text); border-radius: var(--radius-lg); padding: var(--spacing-10) var(--spacing-12); font-family: var(--font-mono); font-size: 0.9231rem; margin-bottom: var(--spacing-12); white-space: pre-wrap; }
.tw-none-hint { color: var(--text-tertiary); font-size: 0.9231rem; margin-bottom: var(--spacing-12); }
.tw-schema-desc { background: var(--bg-input); border-left: 2px solid var(--tw-c-tool); padding: var(--spacing-8) var(--spacing-10); font-size: 0.9231rem; color: var(--text-primary); margin-bottom: var(--spacing-12); border-radius: 0 var(--radius-md) var(--radius-md) 0; line-height: var(--line-height-relaxed); }
.tw-req-line { margin-top: var(--spacing-4); font-size: 0.8462rem; color: var(--text-secondary); }
.tw-req-name { color: var(--accent-text); margin-right: var(--spacing-6); }
.tw-prop-type { color: var(--accent-text); font-weight: 600; }
.tw-req-badge { margin-left: var(--spacing-6); font-size: 0.7692rem; background: var(--status-error-bg); color: var(--status-error-text); border-radius: var(--radius-xs); padding: 1px 5px; }
.tw-opt-badge { margin-left: var(--spacing-6); font-size: 0.7692rem; background: var(--bg-input); color: var(--text-tertiary); border-radius: var(--radius-xs); padding: 1px 5px; }
.tw-prop-desc { color: var(--text-secondary); margin-top: var(--spacing-4); font-size: 0.8462rem; }
.tw-ctx-intro { font-size: 0.8462rem; color: var(--text-secondary); margin-bottom: var(--spacing-10); line-height: var(--line-height-relaxed); }
.tw-ctx-list { display: flex; flex-direction: column; }
.tw-ctx-card { border: 1px solid var(--border-default); border-left: 2px solid var(--tw-c-llm); background: var(--bg-input); border-radius: var(--radius-md); padding: var(--spacing-8) var(--spacing-10); margin-bottom: var(--spacing-8); transition: background var(--transition-fast), border-color var(--transition-fast); }
.tw-ctx-card.hl { border-color: var(--accent-primary); background: color-mix(in srgb, var(--accent-primary) 10%, var(--bg-elevated)); box-shadow: 0 0 0 2px color-mix(in srgb, var(--accent-primary) 22%, transparent); }
.tw-ctx-card-h { font-size: 0.7692rem; font-weight: 600; color: var(--tw-c-ctx-fg); margin-bottom: var(--spacing-4); display: flex; justify-content: space-between; gap: var(--spacing-8); font-family: var(--font-mono); }
.tw-ctx-card-b { font-size: 0.8462rem; color: var(--text-primary); line-height: var(--line-height-relaxed); white-space: pre-wrap; word-break: break-word; font-family: var(--font-mono); max-height: 220px; overflow: auto; }
.tw-ctx-folded { font-size: 0.8462rem; color: var(--text-tertiary); background: var(--bg-input); border-radius: var(--radius-md); padding: var(--spacing-8) var(--spacing-10); margin-bottom: var(--spacing-8); line-height: var(--line-height-normal); }
.tw-bar-meter { height: 8px; border-radius: var(--radius-sm); background: var(--bg-input); overflow: hidden; display: flex; margin: var(--spacing-8) 0 var(--spacing-12); }
.tw-bar-seg { height: 100%; }
.tw-legend-row { display: flex; flex-wrap: wrap; gap: var(--spacing-12); font-size: 0.8462rem; color: var(--text-secondary); margin-bottom: var(--spacing-12); }
.tw-t-dot { width: 8px; height: 8px; border-radius: var(--radius-xs); display: inline-block; margin-right: var(--spacing-4); }
.tw-mini-tag { font-size: 0.7692rem; padding: 1px 5px; border-radius: var(--radius-xs); margin-left: var(--spacing-6); }
.tw-mini-flag { background: var(--status-warn-bg); color: var(--status-warn-text); }
.tw-diff-before { background: var(--status-error-bg); color: var(--status-error-text); text-decoration: line-through; padding: 2px 5px; border-radius: var(--radius-xs); display: block; margin-bottom: var(--spacing-4); word-break: break-all; }
.tw-diff-after { background: var(--status-success-bg); color: var(--status-success-text); padding: 2px 5px; border-radius: var(--radius-xs); display: block; word-break: break-all; }
.tw-link-btn { border: none; background: none; color: var(--accent-text); font-size: 0.8462rem; cursor: pointer; font-family: var(--font-sans); padding: 0; }
.tw-ok-text { color: var(--status-success-text); font-weight: 600; }
.tw-run-text { color: var(--status-info-text); font-weight: 600; }
.tw-err-text { color: var(--danger-text); font-weight: 600; }
.tw-dim-note { color: var(--text-tertiary); font-size: 0.8462rem; }
.tw-empty-state { padding: var(--spacing-24) var(--spacing-16); text-align: center; color: var(--text-tertiary); font-size: 0.9231rem; line-height: var(--line-height-relaxed); }
.mono { font-family: var(--font-mono); }
</style>
