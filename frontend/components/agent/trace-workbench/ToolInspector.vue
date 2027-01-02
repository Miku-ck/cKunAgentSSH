<template>
  <div class="tl-pane">
    <div class="tl-head">
      <div class="tl-title-row">
        <span class="tl-tag">工具</span>
        <span class="tl-title" :title="span.name">{{ span.name }}</span>
        <span class="tl-chip" :class="exec.chipClass">{{ exec.label }}</span>
        <span class="tl-spacer" />
        <button
          v-if="item"
          type="button" class="tl-close-btn" title="关闭工具详情，回到模型调用视图"
          aria-label="关闭工具详情" @click="emit('close')"
        >×</button>
      </div>
      <div class="tl-meta">
        <span v-if="item" class="mono">LLM {{ item.iter }}</span>
        <span class="mono tl-id" :title="span.span_id">{{ span.span_id }}</span>
        <span class="mono">耗时 {{ exec.statusKey === 'skipped' ? '—（未执行）' : twFmtDur(span.duration_ms) }}</span>
      </div>
      <div class="tl-tabs" role="tablist">
        <button
          v-for="tb in TW_TOOL_TABS" :key="tb.id" type="button" role="tab"
          :aria-selected="tab === tb.id" :class="{ active: tab === tb.id }" @click="setTab(tb.id)"
        >{{ tb.label }}</button>
      </div>
    </div>

    <div class="tl-body">
      <!-- 概述：只放执行真相、规模与核对结论，不堆参数值和 Schema 摘要 -->
      <template v-if="tab === 'overview'">
        <table class="tl-kv-table">
          <tbody>
            <tr>
              <td class="tl-k">执行状态</td>
              <td>
                <span class="tl-chip" :class="exec.chipClass">{{ exec.label }}</span>
                <span v-if="exec.detail" class="tl-sub-note-block">{{ exec.detail }}</span>
              </td>
            </tr>
            <tr>
              <td class="tl-k">耗时</td>
              <td class="mono">
                {{ exec.statusKey === 'skipped' ? '—（未执行工具）' : twFmtDur(span.duration_ms) }}
                <span v-if="span.meta?.duration_reported === false && exec.statusKey !== 'skipped'" class="tl-sub-note-inline">（本地时钟差）</span>
              </td>
            </tr>
            <tr>
              <td class="tl-k">参数概况</td>
              <td>{{ inInfo.label }}</td>
            </tr>
            <tr>
              <td class="tl-k">返回概况</td>
              <td>{{ outInfo.recorded ? `${outInfo.charCount.toLocaleString('en-US')} 字符${outInfo.hasTruncateMarker ? '（记录内含截断标记）' : ''}` : outInfo.label }}</td>
            </tr>
            <tr>
              <td class="tl-k">模型侧结果核对</td>
              <td>
                <span class="tl-chip" :class="resultInfo.chipClass">{{ resultInfo.label }}</span>
                <div class="tl-sub-note">{{ resultInfo.detail }}</div>
              </td>
            </tr>
          </tbody>
        </table>
        <div v-if="exec.statusKey === 'failed' && span.error" class="tl-error-box">{{ span.error }}</div>
        <div class="tl-actions-row">
          <button type="button" class="tl-btn" @click="tab = 'detail'">查看完整参数与结果 →</button>
          <button v-if="toolMeta?.request_span_id" type="button" class="tl-btn" @click="emit('open-span-io', toolMeta.request_span_id)">
            查看发起本次调用的 LLM 输入 →
          </button>
        </div>
      </template>

      <!-- 参数与结果：完整可读排版（不截断、不套 JSON 字符串转义） -->
      <template v-else-if="tab === 'detail'">
        <div v-if="!inInfo.recorded || !outInfo.recorded" class="tl-banner is-info">
          <span v-if="!inInfo.recorded">参数：{{ inInfo.label }}。</span>
          <span v-if="!outInfo.recorded">结果：{{ outInfo.label }}。</span>
          <button type="button" class="tl-link-btn tl-banner-btn" @click="emit('reload-io')">重新加载完整 IO</button>
        </div>

        <div class="tl-sec-label tl-sec-first">调用参数</div>
        <template v-if="inInfo.recorded">
          <div v-if="paramEntries.length" class="tl-param-list">
            <div v-for="p in paramEntries" :key="p.key" class="tl-param-row">
              <div class="tl-p-key mono">{{ p.key }}</div>
              <pre class="tl-p-val mono">{{ formatParamValue(p.value) }}</pre>
            </div>
          </div>
          <div v-else class="tl-none-hint">空参数对象 {}</div>
        </template>
        <div v-else class="tl-none-hint">{{ inInfo.label }}</div>

        <div class="tl-sec-label">{{ exec.statusKey === 'skipped' ? '未执行返回原因（原样文本）' : '工具返回结果' }}</div>
        <template v-if="outInfo.recorded">
          <div class="tl-toolbar">
            <span class="tl-toolbar-stat mono">{{ outInfo.charCount.toLocaleString('en-US') }} 字符</span>
            <span v-if="outInfo.hasTruncateMarker" class="tl-truncate-tag">含运行时截断标记</span>
            <span class="tl-spacer" />
            <button type="button" class="tl-btn" @click="copyText(outInfo.text, 'out')">{{ copyLabel('out') }}</button>
          </div>
          <pre class="tl-code-box" :class="{ 'is-err': exec.statusKey === 'failed' }">{{ outInfo.text }}</pre>
        </template>
        <div v-else class="tl-none-hint">{{ outInfo.label }}</div>
      </template>

      <!-- 原始内容：Tool Span input / output 原对象 JSON，不叠可读排版 -->
      <template v-else-if="tab === 'raw'">
        <div class="tl-sec-label tl-sec-first">
          <span>Tool Span input（调用入参原值）</span>
          <span class="tl-spacer" />
          <button v-if="inInfo.recorded" type="button" class="tl-btn" @click="copyText(inputJsonText, 'inJson')">{{ copyLabel('inJson') }}</button>
        </div>
        <pre v-if="inInfo.recorded" class="tl-code-box">{{ inputJsonText }}</pre>
        <div v-else class="tl-none-hint">{{ inInfo.label }}</div>

        <div class="tl-sec-label">
          <span>Tool Span output（harness 收到的工具返回原值，JSON 字面量）</span>
          <span class="tl-spacer" />
          <button v-if="outInfo.recorded" type="button" class="tl-btn" @click="copyText(outputJsonText, 'outJson')">{{ copyLabel('outJson') }}</button>
        </div>
        <pre v-if="outInfo.recorded" class="tl-code-box">{{ outputJsonText }}</pre>
        <div v-else class="tl-none-hint">{{ outInfo.label }}</div>

        <div class="tl-sec-label">模型实际收到的 role=tool 消息</div>
        <template v-if="toolMeta?.result_msg">
          <div class="tl-none-hint tl-loc-line mono">
            {{ toolMeta.result_msg.llm_span_id }} · input.messages[{{ toolMeta.result_msg.msg_index }}]
          </div>
          <div v-if="roleToolJson" class="tl-sub-note tl-role-note">下方为该次 LLM input 已在本地时的 role=tool 原对象 JSON</div>
          <pre v-if="roleToolJson" class="tl-code-box">{{ roleToolJson }}</pre>
          <div v-else class="tl-none-hint">该后续 LLM 的完整 input 位于外置存储，不在此处构造替代消息；可打开核对。</div>
          <button type="button" class="tl-btn" @click="emit('open-span-io', toolMeta.result_msg.llm_span_id)">
            打开该次 LLM 输入核对 role=tool →
          </button>
        </template>
        <div v-else class="tl-none-hint">{{ resultInfo.detail }}</div>
      </template>

      <!-- Schema：工具定义参考，标明来源口径 -->
      <template v-else-if="tab === 'schema'">
        <template v-if="schemaView.schema">
          <div class="tl-banner" :class="schemaView.exactCall ? 'is-info' : 'is-warn'">{{ schemaView.sourceLabel }}</div>
          <div class="tl-sec-label">描述</div>
          <div class="tl-schema-desc">{{ schemaView.schema.description || '（无描述）' }}</div>
          <div class="tl-sec-label">JSON Schema · properties</div>
          <table v-if="schemaPropRows.length" class="tl-kv-table">
            <thead><tr><th class="tl-col-param">参数</th><th>类型与说明</th></tr></thead>
            <tbody>
              <tr v-for="row in schemaPropRows" :key="row.name">
                <td class="mono">{{ row.name }}</td>
                <td>
                  <span class="tl-prop-type mono">{{ row.type }}</span>
                  <span v-if="row.required" class="tl-req-badge">必填</span>
                  <span v-else class="tl-opt-badge">可选</span>
                  <div v-if="row.desc" class="tl-prop-desc">{{ row.desc }}</div>
                </td>
              </tr>
            </tbody>
          </table>
          <div v-else class="tl-none-hint">该工具无 properties 参数定义</div>
          <div class="tl-sec-label">原始 Schema JSON</div>
          <pre class="tl-code-box">{{ formatJson(schemaView.schema.parameters || {}) }}</pre>
        </template>
        <div v-else class="tl-none-hint">未记录工具 <b class="mono">{{ span.name }}</b> 的 Schema（可能未在本次下发 tools 列表中，或旧轨迹未记录）。</div>
      </template>

      <!-- 来源：tool_call_id 配对与跨 Span 核对事实 -->
      <template v-else>
        <div class="tl-sec-label tl-sec-first">调用来源核对</div>
        <table class="tl-kv-table">
          <tbody>
            <tr><td class="tl-k">tool_call_id</td><td class="mono">{{ toolMeta?.tool_call_id || span.meta?.tool_call_id || '未记录' }}</td></tr>
            <tr>
              <td class="tl-k">发起请求的 LLM</td>
              <td>
                <template v-if="toolMeta?.request_span_id">
                  <span class="mono">{{ toolMeta.request_span_id }}</span>
                  <span v-if="toolMeta.request_tc_index !== null" class="tl-sub-note-inline"> · tool_calls[{{ toolMeta.request_tc_index }}]</span>
                </template>
                <span v-else>未在任何 LLM output.tool_calls 中核对到该 tool_call_id</span>
              </td>
            </tr>
            <tr>
              <td class="tl-k">入参一致性</td>
              <td>{{ argsMatchLabel }}</td>
            </tr>
            <tr v-if="toolMeta?.orphan_result">
              <td class="tl-k">Span 补建标记</td>
              <td>orphan_result=true（迟到/恢复场景补建的工具 Span）</td>
            </tr>
            <tr v-if="exec.statusKey === 'skipped'">
              <td class="tl-k">跳过原因码</td>
              <td class="mono">{{ toolMeta?.skip_reason || (typeof span.meta?.skip_reason === 'string' ? span.meta.skip_reason : '') || '未记录' }}</td>
            </tr>
          </tbody>
        </table>

        <div class="tl-sec-label">Span 归属与时间</div>
        <table class="tl-kv-table">
          <tbody>
            <tr><td class="tl-k">工具 Span</td><td class="mono">{{ span.span_id }}</td></tr>
            <tr><td class="tl-k">来源事件源</td><td class="mono">{{ span.meta?.source || 'driver' }}</td></tr>
            <tr><td class="tl-k">起止时钟</td><td class="mono">{{ formatClockMs(span.start_ms) }} → {{ span.end_ms ? formatClockMs(span.end_ms) : '未结束' }}</td></tr>
            <tr><td class="tl-k">trace_id</td><td class="mono">{{ trace.trace_id }}</td></tr>
            <tr><td class="tl-k">所属会话</td><td>{{ trace.conversation_title || trace.conversation_id || '未关联会话' }}</td></tr>
          </tbody>
        </table>
        <div class="tl-actions-row">
          <button v-if="toolMeta?.request_span_id" type="button" class="tl-btn" @click="emit('open-span-io', toolMeta.request_span_id)">
            打开发起调用的 LLM 完整 IO →
          </button>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import type { TraceRun, TraceSpan, TraceStreamItem, TraceToolSchema } from '@/api/trace'
import { logWarn } from '@/utils/logger'
import { TW_TOOL_TABS, twFmtDur, twFormatValue, twParamEntries } from './tw-model'
import {
  resolveToolSchemaWithSource, toolExecState, toolInputInfo, toolOutputInfo, toolResultStatusInfo,
} from './tw-tool'

const props = withDefaults(defineProps<{
  span: TraceSpan
  item?: TraceStreamItem | null
  trace: TraceRun
  allSpans: TraceSpan[]
  toolSchemas?: Record<string, TraceToolSchema>
  ioLoading?: boolean
}>(), { item: null, toolSchemas: () => ({}), ioLoading: false })

const emit = defineEmits<{
  close: []
  'open-span-io': [spanId: string]
  'reload-io': []
}>()

const tab = ref<string>('overview')
function setTab(id: string) { tab.value = id }
const copiedKey = ref('')
const copyFailed = ref(false)
let copyTimer: ReturnType<typeof setTimeout> | null = null

watch(() => props.span.span_id, () => {
  tab.value = 'overview'
  copiedKey.value = ''
  copyFailed.value = false
})
onUnmounted(() => { if (copyTimer) clearTimeout(copyTimer) })

const toolMeta = computed(() => props.item?.tool_meta)
const exec = computed(() => toolExecState(props.span, toolMeta.value?.skipped))
const isOrphan = computed(() => Boolean(toolMeta.value?.orphan_result || props.span.meta?.orphan_result))
const inInfo = computed(() => toolInputInfo(props.span, isOrphan.value, props.ioLoading))
const outInfo = computed(() => toolOutputInfo(props.span, props.ioLoading))
const paramEntries = computed(() => inInfo.value.recorded ? twParamEntries(inInfo.value.value) : [])
const resultInfo = computed(() => toolResultStatusInfo(toolMeta.value?.result_status, toolMeta.value?.result_msg))
const schemaView = computed(() => resolveToolSchemaWithSource(
  props.span, toolMeta.value?.request_span_id, props.toolSchemas, props.allSpans,
))
const schemaPropRows = computed(() => {
  const params = schemaView.value.schema?.parameters || {}
  const propsObj = params.properties || {}
  const req = params.required || []
  return Object.entries(propsObj).map(([name, p]) => ({
    name,
    type: p?.type || 'unknown',
    desc: p?.description || '',
    required: req.includes(name),
  }))
})

const argsMatchLabel = computed(() => {
  const m = toolMeta.value?.args_match
  if (m === true) return 'Tool Span input 与 LLM output.tool_calls 中记录的 arguments 一致'
  if (m === false) return '不一致（Tool Span input 与 LLM tool_calls arguments 有差异或经脱敏改写）'
  return '未核对（未找到发起请求或参数未加载）'
})

const inputJsonText = computed(() => formatJson(props.span.input))
const outputJsonText = computed(() => formatJson(props.span.output))
const roleToolJson = computed(() => {
  const rm = toolMeta.value?.result_msg
  if (!rm) return ''
  const llm = props.allSpans.find(s => s.span_id === rm.llm_span_id)
  const inp = llm?.input
  const msgs = Array.isArray(inp) ? inp : (inp && typeof inp === 'object' ? (inp as { messages?: unknown }).messages : null)
  if (!Array.isArray(msgs)) return ''
  const raw = msgs[rm.msg_index]
  if (!raw || typeof raw !== 'object') return ''
  const rec = raw as Record<string, unknown>
  if (rec.role !== 'tool' || rec.tool_call_id !== (toolMeta.value?.tool_call_id || '')) return ''
  return formatJson(raw)
})

function formatParamValue(v: unknown): string {
  if (typeof v === 'string') return v
  return twFormatValue(v, true) || String(v ?? '')
}

function formatJson(v: unknown): string {
  try { return JSON.stringify(v, null, 2) ?? String(v) } catch { return String(v) }
}

function formatClockMs(ms: number): string {
  if (!ms) return '—'
  const d = new Date(ms)
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}.${String(d.getMilliseconds()).padStart(3, '0')}`
}

function copyLabel(key: string): string {
  if (copyFailed.value && copiedKey.value === key) return '复制失败'
  return copiedKey.value === key ? '已复制' : (key.endsWith('Json') ? '复制 JSON' : '复制文本')
}

async function copyText(text: string, key: string) {
  if (!text) return
  try {
    await navigator.clipboard.writeText(text)
    copyFailed.value = false
  } catch (e) {
    logWarn('ToolInspector', '复制工具内容失败', e)
    copyFailed.value = true
  }
  copiedKey.value = key
  if (copyTimer) clearTimeout(copyTimer)
  copyTimer = setTimeout(() => { copiedKey.value = '' }, 2000)
}
</script>

<style scoped>
.tl-pane { display: flex; flex-direction: column; height: 100%; min-height: 0; }
.tl-head { padding: var(--spacing-12) var(--spacing-16) 0; border-bottom: 1px solid var(--divider-primary); flex-shrink: 0; }
.tl-title-row { display: flex; align-items: center; gap: var(--spacing-8); min-width: 0; }
.tl-tag {
  font-size: 0.8462rem; font-weight: 600; padding: 2px var(--spacing-8); border-radius: var(--radius-sm);
  color: var(--accent-orange); background: color-mix(in srgb, var(--accent-orange) 14%, transparent); flex-shrink: 0;
}
.tl-title { font-size: 1rem; font-weight: 600; color: var(--text-primary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tl-spacer { flex: 1; }
.tl-close-btn { border: none; background: none; color: var(--text-tertiary); font-size: 1.2308rem; cursor: pointer; padding: 0 var(--spacing-4); line-height: var(--line-height-none); }
.tl-close-btn:hover { color: var(--text-primary); background: var(--bg-hover); }
.tl-meta { margin-top: var(--spacing-6); display: flex; flex-wrap: wrap; gap: var(--spacing-10); font-size: 0.8462rem; color: var(--text-secondary); align-items: center; }
.tl-id { color: var(--text-tertiary); max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tl-tabs { display: flex; flex-wrap: wrap; gap: var(--spacing-14); margin-top: var(--spacing-10); }
.tl-tabs button { border: none; background: none; padding: var(--spacing-8) 0 9px; font-size: 0.9231rem; font-family: var(--font-sans); color: var(--text-secondary); border-bottom: 2px solid transparent; font-weight: 500; cursor: pointer; }
.tl-tabs button.active { color: var(--accent-text); border-bottom-color: var(--accent-primary); font-weight: 600; }

.tl-body { flex: 1; overflow-y: auto; padding: var(--spacing-12) var(--spacing-16); min-height: 0; }
.tl-banner { padding: var(--spacing-8) var(--spacing-10); border-radius: var(--radius-sm); margin-bottom: var(--spacing-10); font-size: 0.8462rem; line-height: var(--line-height-relaxed); }
.tl-banner.is-info { background: var(--status-tag-bg); color: var(--status-info-text); }
.tl-banner.is-warn { background: var(--status-warn-bg); color: var(--status-warn-text); }
.tl-banner-btn { margin-left: var(--spacing-10); }
.tl-error-box { background: var(--status-error-bg); color: var(--status-error-text); padding: var(--spacing-10); border-radius: var(--radius-md); margin: var(--spacing-10) 0; font-size: 0.8462rem; white-space: pre-wrap; word-break: break-word; }
.tl-sec-label { font-size: 0.8462rem; font-weight: 600; color: var(--text-secondary); margin: var(--spacing-12) 0 var(--spacing-8); display: flex; align-items: center; gap: var(--spacing-8); }
.tl-sec-first { margin-top: 0; }
.tl-chip { display: inline-block; font-size: 0.8462rem; font-weight: 600; padding: 2px var(--spacing-8); border-radius: var(--radius-pill); flex-shrink: 0; }
.tl-chip.success { background: var(--status-success-bg); color: var(--status-success-text); }
.tl-chip.failed { background: var(--status-error-bg); color: var(--status-error-text); }
.tl-chip.running { background: var(--status-tag-bg); color: var(--status-info-text); }
.tl-chip.muted { background: var(--bg-input); color: var(--text-secondary); }
.tl-sub-note { margin-top: var(--spacing-4); font-size: 0.7692rem; color: var(--text-tertiary); line-height: var(--line-height-normal); }
.tl-sub-note-block { display: block; margin-top: var(--spacing-4); font-size: 0.7692rem; color: var(--text-secondary); line-height: var(--line-height-normal); }
.tl-sub-note-inline { font-size: 0.7692rem; color: var(--text-tertiary); margin-left: var(--spacing-4); }
.tl-param-list { border: 1px solid var(--border-subtle); border-radius: var(--radius-md); overflow: hidden; margin-bottom: var(--spacing-6); }
.tl-param-row { border-bottom: 1px solid var(--divider-primary); padding: var(--spacing-8) var(--spacing-10); }
.tl-param-row:last-child { border-bottom: none; }
.tl-p-key { font-size: 0.8462rem; font-weight: 600; color: var(--text-primary); margin-bottom: var(--spacing-4); }
.tl-p-val { margin: 0; font-size: 0.8462rem; line-height: var(--line-height-relaxed); color: var(--text-secondary); white-space: pre-wrap; word-break: break-word; background: none; border: none; padding: 0; }
.tl-toolbar { display: flex; align-items: center; gap: var(--spacing-8); margin-bottom: var(--spacing-6); }
.tl-toolbar-stat { font-size: 0.8462rem; color: var(--text-secondary); }
.tl-truncate-tag { font-size: 0.7692rem; color: var(--text-tertiary); background: var(--bg-input); padding: 2px var(--spacing-6); border-radius: var(--radius-sm); }
.tl-code-box { margin: 0 0 var(--spacing-10); padding: var(--spacing-10) var(--spacing-12); background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); font-family: var(--font-mono); font-size: 0.8462rem; line-height: var(--line-height-relaxed); white-space: pre-wrap; word-break: break-word; color: var(--text-primary); }
.tl-code-box.is-err { border-color: var(--status-error-text); }
.tl-btn { border: 1px solid var(--border-subtle); background: var(--bg-elevated); color: var(--text-primary); padding: 3px var(--spacing-10); border-radius: var(--radius-sm); font-size: 0.8462rem; cursor: pointer; font-family: var(--font-sans); }
.tl-btn:hover { background: var(--bg-hover); }
.tl-link-btn { border: none; background: none; color: var(--accent-text); font-size: 0.8462rem; font-family: var(--font-sans); cursor: pointer; padding: 0; }
.tl-none-hint { font-size: 0.8462rem; color: var(--text-tertiary); margin-bottom: var(--spacing-8); line-height: var(--line-height-relaxed); }
.tl-loc-line { color: var(--text-secondary); margin-bottom: var(--spacing-4); }
.tl-role-note { margin: var(--spacing-4) 0 var(--spacing-6); }
.tl-schema-desc { font-size: 0.8462rem; color: var(--text-primary); line-height: var(--line-height-relaxed); }
.tl-col-param { width: 38%; }
.tl-prop-type { font-size: 0.8462rem; color: var(--text-primary); margin-right: var(--spacing-6); }
.tl-req-badge { font-size: 0.7692rem; color: var(--status-error-text); }
.tl-opt-badge { font-size: 0.7692rem; color: var(--text-tertiary); }
.tl-prop-desc { margin-top: var(--spacing-4); font-size: 0.8462rem; color: var(--text-secondary); line-height: var(--line-height-normal); }
.tl-kv-table { width: 100%; border-collapse: collapse; font-size: 0.8462rem; margin-bottom: var(--spacing-8); }
.tl-kv-table td { padding: var(--spacing-6) var(--spacing-8); border-bottom: 1px solid var(--divider-primary); vertical-align: top; color: var(--text-primary); word-break: break-word; }
.tl-kv-table th { text-align: left; padding: var(--spacing-6) var(--spacing-8); color: var(--text-secondary); font-weight: 500; border-bottom: 1px solid var(--divider-primary); }
.tl-kv-table td.tl-k { width: 108px; color: var(--text-secondary); white-space: nowrap; }
.tl-actions-row { display: flex; flex-wrap: wrap; gap: var(--spacing-8); margin-top: var(--spacing-12); }
</style>
