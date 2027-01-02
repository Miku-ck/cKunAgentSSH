<template>
  <div class="as-pane">
    <div class="as-head">
      <div class="as-title-row">
        <span class="as-tag">助手</span>
        <span class="as-title">{{ toolCallCount ? `助手回复（含 ${toolCallCount} 个工具调用）` : '助手回复' }}</span>
        <span class="as-spacer" />
        <button
          type="button" class="as-close-btn" title="关闭助手详情，回到模型调用视图"
          aria-label="关闭助手详情" @click="emit('close')"
        >×</button>
      </div>
      <div class="as-meta">
        <span class="mono as-id" :title="span.span_id">LLM {{ item.iter }} · {{ span.span_id }}</span>
        <span v-if="span.model" class="mono">{{ span.model }}</span>
        <span class="as-chip" :class="twBadgeKind(span.status)">{{ twSpanStatusText(span.status) }} · {{ twFmtDur(span.duration_ms) }}</span>
      </div>
      <div class="as-tabs" role="tablist">
        <button type="button" role="tab" :aria-selected="tab === 'overview'" :class="{ active: tab === 'overview' }" @click="tab = 'overview'">概述</button>
        <button type="button" role="tab" :aria-selected="tab === 'preview'" :class="{ active: tab === 'preview' }" @click="tab = 'preview'">预览</button>
        <button type="button" role="tab" :aria-selected="tab === 'raw'" :class="{ active: tab === 'raw' }" @click="tab = 'raw'">原始内容</button>
        <button type="button" role="tab" :aria-selected="tab === 'source'" :class="{ active: tab === 'source' }" @click="tab = 'source'">来源</button>
      </div>
    </div>

    <div class="as-body">
      <!-- 概述：输出形态、调用状态/token、后续核对、规模摘录 -->
      <template v-if="tab === 'overview'">
        <div class="as-sec-label as-sec-first">状态与产出</div>
        <table class="as-kv-table">
          <tbody>
            <tr>
              <td class="as-k">输出形态</td>
              <td v-if="outRes.status === 'verified'">{{ shapeLabel }}</td>
              <td v-else>{{ outRes.status === 'loading' ? '加载中…' : '未获取完整输出' }}</td>
            </tr>
            <tr>
              <td class="as-k">本次 LLM 调用</td>
              <td>
                <span class="as-chip" :class="twBadgeKind(span.status)">{{ twSpanStatusText(span.status) }}</span>
                <span class="as-inline mono">{{ twFmtDur(span.duration_ms) }}（该次 LLM 整体耗时）</span>
              </td>
            </tr>
            <tr>
              <td class="as-k">Token in / out</td>
              <td class="mono">
                {{ span.tokens_in }} / {{ span.tokens_out }}
                <span v-if="span.tokens_reasoning" class="as-sub-note-inline">（含推理 {{ span.tokens_reasoning }}）</span>
                <div class="as-sub-note">span 记录值；模型未返回 usage 时后端按文本估算兜底</div>
              </td>
            </tr>
            <tr>
              <td class="as-k">后续输入核对</td>
              <td>
                <span class="as-chip" :class="checkInfo.chipClass">{{ checkInfo.label }}</span>
                <div class="as-sub-note">{{ checkInfo.detail }}</div>
              </td>
            </tr>
          </tbody>
        </table>

        <div v-if="outRes.status === 'verified'" class="as-stat-line mono">
          {{ outRes.content.length.toLocaleString('en-US') }} 字符 · {{ lineCount.toLocaleString('en-US') }} 行 · {{ toolCallCount }} 个工具调用
        </div>

        <template v-if="outRes.status === 'verified' && outRes.content.trim()">
          <div class="as-sec-label">首行摘录</div>
          <div class="as-excerpt">
            <div class="as-excerpt-text">{{ firstLineText }}</div>
            <button type="button" class="as-link-btn" @click="tab = 'preview'">查看完整回复与工具调用 →</button>
          </div>
        </template>
        <template v-else-if="outRes.status === 'verified' && toolCallCount > 0">
          <div class="as-sec-label">本次发起的工具调用</div>
          <div class="as-tc-mini-list">
            <div v-for="(tc, i) in outRes.toolCalls" :key="i" class="as-tc-mini mono">
              <span>{{ tc.name }}</span><span class="as-tc-id">{{ tc.id || '无 id' }}</span>
            </div>
          </div>
        </template>
      </template>

      <!-- 预览：模型回复可读正文 + 本次发起的工具调用参数（可读排版） -->
      <template v-else-if="tab === 'preview'">
        <div v-if="outRes.status !== 'verified'" class="as-banner" :class="outRes.status === 'loading' ? 'is-info' : 'is-warn'">
          {{ outRes.reason }}
          <button type="button" class="as-link-btn as-banner-btn" @click="emit('reload-io')">重新加载输出</button>
        </div>
        <template v-if="outRes.status === 'verified' || item.text">
          <div v-if="previewText" class="as-toolbar">
            <span class="as-toolbar-stat">{{ previewText.length.toLocaleString('en-US') }} 字符</span>
            <div class="as-seg">
              <button type="button" :class="{ active: viewMode === 'plain' }" @click="viewMode = 'plain'">纯文本</button>
              <button type="button" :class="{ active: viewMode === 'md' }" @click="viewMode = 'md'">Markdown</button>
            </div>
            <button type="button" class="as-btn" @click="copyText(previewText, 'body')">{{ copyLabel('body') }}</button>
          </div>
          <pre v-if="previewText && viewMode === 'plain'" class="as-code-box">{{ previewText }}</pre>
          <div v-else-if="previewText" class="markdown-body as-md-box" v-html="renderedHtml" @click="onMarkdownClick"></div>
          <div v-else-if="!toolCallCount" class="as-empty-hint">本次返回正文为空</div>
        </template>

        <template v-if="outRes.status === 'verified' && outRes.toolCalls.length">
          <div class="as-sec-label">本次回复发起的工具调用（{{ outRes.toolCalls.length }}）</div>
          <div v-for="(tc, i) in outRes.toolCalls" :key="i" class="as-tc-card">
            <div class="as-tc-head">
              <span class="as-tc-name mono">{{ tc.name }}</span>
              <span class="as-tc-id mono">{{ tc.id || '无 id' }}</span>
              <span class="as-spacer" />
              <button type="button" class="as-btn" @click="copyText(formatJson(tc.arguments), `tc_${i}`)">{{ copyLabel(`tc_${i}`) }}</button>
            </div>
            <pre class="as-code-box as-tc-args">{{ formatJson(tc.arguments) }}</pre>
          </div>
        </template>
      </template>

      <!-- 原始内容：唯一主体为 LLM Span output 原对象完整 JSON，不叠可读正文 -->
      <template v-else-if="tab === 'raw'">
        <div v-if="span.error" class="as-error-box">{{ span.error }}</div>
        <template v-if="span.output !== undefined && span.output !== null">
          <div class="as-toolbar">
            <span class="as-raw-source mono">span.output（该次 LLM 返回原对象）</span>
            <span class="as-spacer" />
            <button type="button" class="as-btn" @click="copyText(rawJsonText, 'json')">{{ copyLabel('json') }}</button>
          </div>
          <pre class="as-code-box">{{ rawJsonText }}</pre>
        </template>
        <template v-else>
          <div class="as-banner" :class="ioLoading ? 'is-info' : 'is-warn'">
            {{ outRes.reason }}。不构造替代 JSON 冒充模型原始返回。
            <button type="button" class="as-link-btn as-banner-btn" @click="emit('reload-io')">重新加载完整输出</button>
          </div>
          <div class="as-sec-label">Span 实际记录状态（非 output 替代）</div>
          <pre class="as-code-box">{{ statusJsonText }}</pre>
        </template>
      </template>

      <!-- 来源：产生它的 LLM Span 与后续 input.messages 精确位置 -->
      <template v-else>
        <div class="as-sec-label as-sec-first">来源归属</div>
        <table class="as-kv-table">
          <tbody>
            <tr><td class="as-k">所属 LLM Span</td><td class="mono">{{ span.span_id }}</td></tr>
            <tr><td class="as-k">模型</td><td class="mono">{{ span.model || trace.model || '未记录' }}</td></tr>
            <tr>
              <td class="as-k">调用位置</td>
              <td>本 trace 第 {{ item.iter }} 次 LLM 调用<span v-if="llmSpanCount != null">（共 {{ llmSpanCount }} 次）</span></td>
            </tr>
            <tr><td class="as-k">finish 标记</td><td class="mono">{{ finishLabelText }}</td></tr>
            <tr><td class="as-k">trace_id</td><td class="mono">{{ trace.trace_id }}</td></tr>
            <tr><td class="as-k">所属会话</td><td>{{ trace.conversation_title || trace.conversation_id || '未关联会话' }}</td></tr>
          </tbody>
        </table>

        <div class="as-sec-label">后续 input.messages 核对位置</div>
        <table class="as-kv-table">
          <tbody>
            <tr>
              <td class="as-k">核对结果</td>
              <td>
                {{ checkInfo.label }} · {{ checkInfo.detail }}
              </td>
            </tr>
            <tr v-if="asstMeta?.input_check?.llm_span_id">
              <td class="as-k">位置下标</td>
              <td class="mono">{{ asstMeta.input_check.llm_span_id }} · input.messages[{{ asstMeta.input_check.msg_index }}]</td>
            </tr>
          </tbody>
        </table>
        <div class="as-actions-row">
          <button
            v-if="asstMeta?.input_check?.llm_span_id"
            type="button" class="as-btn" @click="emit('open-span-io', asstMeta.input_check.llm_span_id)"
          >打开核对到的后续 LLM 输入 →</button>
          <button type="button" class="as-btn" @click="emit('view-source-io')">打开本次 LLM 完整输入/输出 →</button>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import type { TraceRun, TraceSpan, TraceStreamItem } from '@/api/trace'
import { renderMarkdown } from '@/utils/markdown'
import { useMarkdownDelegation } from '@/composables/useMarkdownDelegation'
import { logWarn } from '@/utils/logger'
import { twBadgeKind, twFmtDur, twSpanStatusText } from './tw-model'
import {
  assistantInputCheckInfo, assistantShapeLabel, finishLabel, resolveAssistantOutput,
} from './tw-assistant'

const props = withDefaults(defineProps<{
  span: TraceSpan
  item: TraceStreamItem
  trace: TraceRun
  ioLoading?: boolean
  llmSpanCount?: number | null
}>(), { ioLoading: false, llmSpanCount: null })

const emit = defineEmits<{
  close: []
  'view-source-io': []
  'open-span-io': [spanId: string]
  'reload-io': []
}>()

const { onMarkdownClick } = useMarkdownDelegation()

type AsTab = 'overview' | 'preview' | 'raw' | 'source'
const tab = ref<AsTab>('overview')
const viewMode = ref<'plain' | 'md'>('md')
const copiedKey = ref('')
const copyFailed = ref(false)
let copyTimer: ReturnType<typeof setTimeout> | null = null

watch(() => props.item.id, () => {
  tab.value = 'overview'
  viewMode.value = 'md'
  copiedKey.value = ''
  copyFailed.value = false
})

onUnmounted(() => { if (copyTimer) clearTimeout(copyTimer) })

const outRes = computed(() => resolveAssistantOutput(props.span, props.ioLoading))
const asstMeta = computed(() => props.item.asst_meta)
const toolCallCount = computed(() =>
  outRes.value.status === 'verified' ? outRes.value.toolCalls.length : (asstMeta.value?.tool_call_count ?? 0),
)
const shapeLabel = computed(() => assistantShapeLabel(outRes.value.content, outRes.value.toolCalls.length))
const checkInfo = computed(() => assistantInputCheckInfo(asstMeta.value))
const lineCount = computed(() => (outRes.value.content ? outRes.value.content.split(/\r?\n/).length : 0))
const firstLineText = computed(() => {
  const line = (outRes.value.content.split(/\r?\n/).find(l => l.trim()) || '').trim()
  return line.length > 120 ? `${line.slice(0, 120)}…` : line
})
const previewText = computed(() =>
  outRes.value.status === 'verified' ? outRes.value.content : (props.item.text || ''),
)
const renderedHtml = computed(() => renderMarkdown(previewText.value))
const rawJsonText = computed(() => formatJson(props.span.output))
const statusJsonText = computed(() => formatJson({
  span_id: props.span.span_id, status: props.span.status, duration_ms: props.span.duration_ms,
  error: props.span.error || '', meta: props.span.meta || {},
}))
const finishLabelText = computed(() => finishLabel(asstMeta.value?.finish))

function formatJson(v: unknown): string {
  try { return JSON.stringify(v, null, 2) ?? String(v) } catch { return String(v) }
}

function copyLabel(key: string): string {
  if (copyFailed.value && copiedKey.value === key) return '复制失败'
  return copiedKey.value === key ? '已复制' : (key === 'json' ? '复制 JSON' : (key === 'body' ? '复制正文' : '复制参数'))
}

async function copyText(text: string, key: string) {
  if (!text) return
  try {
    await navigator.clipboard.writeText(text)
    copyFailed.value = false
  } catch (e) {
    logWarn('AssistantInspector', '复制助手内容失败', e)
    copyFailed.value = true
  }
  copiedKey.value = key
  if (copyTimer) clearTimeout(copyTimer)
  copyTimer = setTimeout(() => { copiedKey.value = '' }, 2000)
}
</script>

<style scoped>
.as-pane { display: flex; flex-direction: column; height: 100%; min-height: 0; }
.as-head { padding: var(--spacing-12) var(--spacing-16) 0; border-bottom: 1px solid var(--divider-primary); flex-shrink: 0; }
.as-title-row { display: flex; align-items: center; gap: var(--spacing-8); min-width: 0; }
.as-tag {
  font-size: 0.8462rem; font-weight: 600; padding: 2px var(--spacing-8); border-radius: var(--radius-sm);
  color: var(--status-success-text); background: color-mix(in srgb, var(--status-success-text) 12%, transparent); flex-shrink: 0;
}
.as-title { font-size: 1rem; font-weight: 600; color: var(--text-primary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.as-spacer { flex: 1; }
.as-close-btn { border: none; background: none; color: var(--text-tertiary); font-size: 1.2308rem; cursor: pointer; padding: 0 var(--spacing-4); line-height: var(--line-height-none); }
.as-close-btn:hover { color: var(--text-primary); background: var(--bg-hover); }
.as-meta { margin-top: var(--spacing-6); display: flex; flex-wrap: wrap; gap: var(--spacing-10); font-size: 0.8462rem; color: var(--text-secondary); align-items: center; }
.as-id { color: var(--text-tertiary); max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.as-tabs { display: flex; gap: var(--spacing-14); margin-top: var(--spacing-10); }
.as-tabs button { border: none; background: none; padding: var(--spacing-8) 0 9px; font-size: 0.9231rem; font-family: var(--font-sans); color: var(--text-secondary); border-bottom: 2px solid transparent; font-weight: 500; cursor: pointer; }
.as-tabs button.active { color: var(--accent-text); border-bottom-color: var(--accent-primary); font-weight: 600; }

.as-body { flex: 1; overflow-y: auto; padding: var(--spacing-12) var(--spacing-16); min-height: 0; }
.as-banner { padding: var(--spacing-8) var(--spacing-10); border-radius: var(--radius-sm); margin-bottom: var(--spacing-10); font-size: 0.8462rem; line-height: var(--line-height-relaxed); }
.as-banner.is-info { background: var(--status-tag-bg); color: var(--status-info-text); }
.as-banner.is-warn { background: var(--status-warn-bg); color: var(--status-warn-text); }
.as-banner-btn { margin-left: var(--spacing-10); }
.as-error-box { background: var(--status-error-bg); color: var(--status-error-text); padding: var(--spacing-10); border-radius: var(--radius-md); margin-bottom: var(--spacing-10); font-size: 0.8462rem; white-space: pre-wrap; word-break: break-word; }
.as-sec-label { font-size: 0.8462rem; font-weight: 600; color: var(--text-secondary); margin: var(--spacing-12) 0 var(--spacing-8); }
.as-sec-first { margin-top: 0; }
.as-chip { display: inline-block; font-size: 0.8462rem; font-weight: 600; padding: 2px var(--spacing-8); border-radius: var(--radius-pill); flex-shrink: 0; }
.as-chip.success { background: var(--status-success-bg); color: var(--status-success-text); }
.as-chip.failed { background: var(--status-error-bg); color: var(--status-error-text); }
.as-chip.running { background: var(--status-tag-bg); color: var(--status-info-text); }
.as-chip.muted { background: var(--bg-input); color: var(--text-secondary); }
.as-inline { margin-left: var(--spacing-8); font-size: 0.8462rem; color: var(--text-secondary); }
.as-sub-note { margin-top: var(--spacing-4); font-size: 0.7692rem; color: var(--text-tertiary); line-height: var(--line-height-normal); }
.as-sub-note-inline { font-size: 0.7692rem; color: var(--text-tertiary); }
.as-stat-line { font-size: 0.8462rem; color: var(--text-secondary); padding: var(--spacing-6) 0 var(--spacing-2); }
.as-excerpt { background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: var(--spacing-10) var(--spacing-12); }
.as-excerpt-text { font-size: 0.9231rem; color: var(--text-primary); line-height: var(--line-height-relaxed); word-break: break-word; margin-bottom: var(--spacing-6); }
.as-tc-mini-list { border: 1px solid var(--border-subtle); border-radius: var(--radius-md); overflow: hidden; }
.as-tc-mini { display: flex; justify-content: space-between; gap: var(--spacing-10); padding: var(--spacing-6) var(--spacing-10); font-size: 0.8462rem; border-bottom: 1px solid var(--divider-primary); color: var(--text-primary); }
.as-tc-mini:last-child { border-bottom: none; }
.as-tc-id { color: var(--text-tertiary); font-size: 0.7692rem; }
.as-tc-card { border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: var(--spacing-8) var(--spacing-10); margin-bottom: var(--spacing-8); background: var(--bg-input); }
.as-tc-head { display: flex; align-items: center; gap: var(--spacing-8); margin-bottom: var(--spacing-6); }
.as-tc-name { font-size: 0.9231rem; font-weight: 600; color: var(--text-primary); }
.as-code-box { margin: 0 0 var(--spacing-10); padding: var(--spacing-10) var(--spacing-12); background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); font-family: var(--font-mono); font-size: 0.8462rem; line-height: var(--line-height-relaxed); white-space: pre-wrap; word-break: break-word; color: var(--text-primary); }
.as-tc-card .as-tc-args { margin-bottom: 0; background: var(--bg-elevated); border: none; }
.as-md-box { font-size: 0.9231rem; color: var(--text-primary); line-height: var(--line-height-loose); background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: var(--spacing-12) var(--spacing-14); word-break: break-word; margin-bottom: var(--spacing-10); }
.as-toolbar { display: flex; align-items: center; gap: var(--spacing-8); margin-bottom: var(--spacing-10); }
.as-toolbar-stat { font-size: 0.8462rem; color: var(--text-secondary); margin-right: auto; }
.as-seg { display: inline-flex; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); overflow: hidden; }
.as-seg button { border: none; background: transparent; padding: 3px var(--spacing-8); font-size: 0.8462rem; color: var(--text-secondary); cursor: pointer; font-family: var(--font-sans); }
.as-seg button.active { background: var(--bg-input); color: var(--accent-text); font-weight: 600; }
.as-btn { border: 1px solid var(--border-subtle); background: var(--bg-elevated); color: var(--text-primary); padding: 3px var(--spacing-10); border-radius: var(--radius-sm); font-size: 0.8462rem; cursor: pointer; font-family: var(--font-sans); }
.as-btn:hover { background: var(--bg-hover); }
.as-link-btn { border: none; background: none; color: var(--accent-text); font-size: 0.8462rem; font-family: var(--font-sans); cursor: pointer; padding: 0; }
.as-link-btn:hover { text-decoration: underline; }
.as-raw-source { font-size: 0.8462rem; font-weight: 600; color: var(--text-primary); }
.as-empty-hint { color: var(--text-tertiary); font-size: 0.8462rem; padding: var(--spacing-10) 0; }
.as-kv-table { width: 100%; border-collapse: collapse; font-size: 0.8462rem; }
.as-kv-table td { padding: var(--spacing-6) var(--spacing-8); border-bottom: 1px solid var(--divider-primary); vertical-align: top; color: var(--text-primary); word-break: break-word; }
.as-kv-table td.as-k { width: 108px; color: var(--text-secondary); white-space: nowrap; }
.as-actions-row { display: flex; flex-wrap: wrap; gap: var(--spacing-8); margin-top: var(--spacing-12); }
</style>
