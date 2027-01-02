<template>
  <div class="ctx-pane">
    <div class="ctx-head">
      <div class="ctx-title-row">
        <span class="ctx-tag">{{ ctxTagLabel }}</span>
        <span class="ctx-title">{{ item.why || '上下文增量' }}</span>
        <span v-if="deltaRes.item?.warn" class="ctx-warn-tag">压缩 / 裁剪</span>
        <span class="ctx-spacer" />
        <button
          type="button" class="ctx-close-btn" title="关闭上下文详情，回到模型调用视图"
          aria-label="关闭上下文详情" @click="emit('close')"
        >×</button>
      </div>
      <div class="ctx-meta">
        <span class="mono ctx-id" :title="span.span_id">LLM {{ item.iter }} · {{ span.span_id }}</span>
        <span v-if="locRes.status === 'verified'" class="mono">input.messages[{{ locRes.msgIndex }}]</span>
        <span v-if="span.model" class="mono">{{ span.model }}</span>
      </div>
      <div class="ctx-tabs" role="tablist">
        <button
          type="button" role="tab" :aria-selected="tab === 'overview'"
          :class="{ active: tab === 'overview' }" @click="tab = 'overview'"
        >概述</button>
        <button
          type="button" role="tab" :aria-selected="tab === 'preview'"
          :class="{ active: tab === 'preview' }" @click="tab = 'preview'"
        >预览</button>
        <button
          type="button" role="tab" :aria-selected="tab === 'raw'"
          :class="{ active: tab === 'raw' }" @click="tab = 'raw'"
        >原始内容</button>
        <button
          type="button" role="tab" :aria-selected="tab === 'source'"
          :class="{ active: tab === 'source' }" @click="tab = 'source'"
        >来源</button>
      </div>
    </div>

    <div class="ctx-body">
      <!-- 概述：类型/形态、真实位置核对、所属耗时与紧凑规模 -->
      <template v-if="tab === 'overview'">
        <div class="ctx-sec-label ctx-sec-first">状态与归属</div>
        <table class="ctx-kv-table">
          <tbody>
            <tr>
              <td class="ctx-k">类型 / 形态</td>
              <td v-if="ctxMetaView.meta" class="mono">{{ ctxMetaView.meta.kind }} / {{ ctxMetaView.meta.form }}</td>
              <td v-else>未下发 ctx_meta（重启后端后重投影生成）</td>
            </tr>
            <tr>
              <td class="ctx-k">输入原文核对</td>
              <td>
                <span class="ctx-chip" :class="ctxStatusKind(locRes.status)">{{ locStatusLabel }}</span>
                <span v-if="locRes.status === 'verified'" class="ctx-inline mono">input.messages[{{ locRes.msgIndex }}] · role={{ locRes.role || '未记录' }}</span>
                <span v-else class="ctx-inline">{{ locRes.reason }}</span>
              </td>
            </tr>
            <tr>
              <td class="ctx-k">所属 LLM 调用</td>
              <td>
                <span class="ctx-chip" :class="twBadgeKind(span.status)">{{ twSpanStatusText(span.status) }}</span>
                <span class="ctx-dur mono" :title="`span.duration_ms = ${span.duration_ms}`">{{ twFmtDur(span.duration_ms) }}</span>
              </td>
            </tr>
            <tr>
              <td class="ctx-k">所属运行</td>
              <td>
                <span class="ctx-chip" :class="twBadgeKind(trace.status)">{{ twStatusText(trace.status) }}</span>
                <span class="ctx-dur mono" :title="`trace.duration_ms = ${trace.duration_ms}`">{{ twFmtDur(trace.duration_ms) }}</span>
              </td>
            </tr>
          </tbody>
        </table>

        <div class="ctx-sec-label">内容统计</div>
        <div class="ctx-stat-line mono">{{ overview.charCount.toLocaleString('en-US') }} 字符 · {{ overview.lineCount.toLocaleString('en-US') }} 行</div>

        <div class="ctx-sec-label">正文开头摘录</div>
        <div class="ctx-excerpt">
          <div class="ctx-excerpt-text">{{ overview.firstLine }}{{ overview.firstLineTruncated ? '…' : '' }}</div>
          <button type="button" class="ctx-link-btn" @click="tab = 'preview'">完整正文预览 →</button>
        </div>
      </template>

      <!-- 预览：去标签可读正文（Markdown / 纯文本） -->
      <template v-else-if="tab === 'preview'">
        <div v-if="locRes.status !== 'verified' && locRes.status !== 'loading'" class="ctx-banner is-warn">
          未在 input.messages 逐字核对到本段（当前为消息流展示文本）
          <button type="button" class="ctx-link-btn ctx-banner-inline-btn" @click="emit('reload-io')">重新加载 input</button>
        </div>
        <div class="ctx-toolbar">
          <span class="ctx-stats mono">{{ previewText.length.toLocaleString('en-US') }} 字符</span>
          <div class="ctx-seg">
            <button type="button" :class="{ active: viewMode === 'plain' }" @click="viewMode = 'plain'">纯文本</button>
            <button type="button" :class="{ active: viewMode === 'md' }" @click="viewMode = 'md'">Markdown</button>
          </div>
          <button type="button" class="ctx-btn" @click="copyText(previewText, 'body')">{{ copyLabel('body') }}</button>
        </div>
        <div v-if="viewMode === 'plain'" class="ctx-plain-box">{{ previewText }}</div>
        <div v-else class="markdown-body ctx-md-box" v-html="renderedHtml" @click="onMarkdownClick"></div>
      </template>

      <!-- 原始内容：承载它的 input.messages[i] 原对象完整 JSON，不重复贴预览正文 -->
      <template v-else-if="tab === 'raw'">
        <template v-if="rawMsgRes.status === 'verified' && rawMsgRes.message">
          <div class="ctx-toolbar">
            <span class="ctx-raw-source mono">
              input.messages[{{ rawMsgRes.msgIndex }}] · role={{ rawMsgRes.role || '未记录' }}
              <template v-if="rawMsgRes.segmentText !== null && rawMsgRes.charStart !== null && rawMsgRes.charEnd !== null">
                · content[{{ rawMsgRes.charStart }}:{{ rawMsgRes.charEnd }}]
              </template>
            </span>
            <span class="ctx-spacer" />
            <button type="button" class="ctx-btn" @click="copyText(rawSegmentFullText, 'segment')">{{ copyLabel('segment') }}</button>
            <button type="button" class="ctx-btn" @click="copyText(rawJsonText, 'json')">{{ copyLabel('json') }}</button>
          </div>
          <pre class="ctx-code-box">{{ rawJsonText }}</pre>
        </template>
        <template v-else>
          <div class="ctx-banner is-warn">
            {{ rawMsgRes.status === 'loading' ? rawMsgRes.reason : `未核对到原始消息：${rawMsgRes.reason}` }}
            <div class="ctx-banner-actions">
              <button type="button" class="ctx-link-btn" @click="emit('reload-io')">重新加载完整 input</button>
              <button type="button" class="ctx-link-btn" @click="emit('view-source-io')">查看 LLM 完整输入 →</button>
            </div>
          </div>
          <div class="ctx-sec-label">流投影 item（非 input.messages 对象）</div>
          <pre class="ctx-code-box">{{ streamProjectionJson }}</pre>
        </template>
      </template>

      <!-- 来源：ctx_meta 溯源 JSON + 精简归属 -->
      <template v-else>
        <div class="ctx-toolbar ctx-sec-first">
          <span class="ctx-sec-label-inline">上下文描述 JSON（投影推导）</span>
          <span class="ctx-spacer" />
          <button v-if="ctxMetaView.available" type="button" class="ctx-btn" @click="copyText(ctxMetaView.json, 'meta')">{{ copyLabel('meta') }}</button>
        </div>
        <pre v-if="ctxMetaView.available" class="ctx-code-box">{{ ctxMetaView.json }}</pre>
        <p v-if="ctxMetaView.meta && ctxMetaView.meta.origin === null" class="ctx-note ctx-note-flush">
          origin=null 表示当前业务源码未定位到该文本前缀的注入模板。
        </p>
        <p v-if="!ctxMetaView.available" class="ctx-note ctx-note-flush">未下发 ctx_meta，重启后端重新投影后生成。</p>

        <div class="ctx-sec-label">归属记录</div>
        <table class="ctx-kv-table">
          <tbody>
            <tr>
              <td class="ctx-k">首次出现</td>
              <td class="mono">第 {{ ctxMetaView.meta ? ctxMetaView.meta.round : item.iter }} 次 LLM 调用</td>
            </tr>
            <tr>
              <td class="ctx-k">所在调用</td>
              <td class="mono">
                第 {{ item.iter }} / {{ llmSpanCount ?? '—' }} 次 LLM 调用
                <template v-if="sessionRunNo != null && sessionRunTotal != null && sessionRunNo > 0"> · 会话第 {{ sessionRunNo }}/{{ sessionRunTotal }} 次运行</template>
              </td>
            </tr>
            <tr>
              <td class="ctx-k">trace_id</td>
              <td class="mono">{{ trace.trace_id }}</td>
            </tr>
            <tr>
              <td class="ctx-k">所属会话</td>
              <td>{{ trace.conversation_title || trace.conversation_id || '未关联会话' }}</td>
            </tr>
          </tbody>
        </table>
        <div class="ctx-actions-row">
          <button type="button" class="ctx-btn" @click="emit('view-source-io')">打开该次 LLM 完整输入 →</button>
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
import { twBadgeKind, twFmtDur, twSpanStatusText, twStatusText } from './tw-model'
import type { CtxLocation } from './tw-context'
import {
  buildContextOverview, contextPillLabel, ctxMetaDisplay, ctxStatusKind,
  resolveCtxDelta, resolveCtxRawMessage, stringifyCtxJson, verifyCtxInMessages,
} from './tw-context'

const props = withDefaults(defineProps<{
  span: TraceSpan
  item: TraceStreamItem
  trace: TraceRun
  ioLoading?: boolean
  llmSpanCount?: number | null
  sessionRunNo?: number | null
  sessionRunTotal?: number | null
}>(), {
  ioLoading: false,
  llmSpanCount: null,
  sessionRunNo: null,
  sessionRunTotal: null,
})

const emit = defineEmits<{
  close: []
  'view-source-io': []
  'reload-io': []
}>()

const { onMarkdownClick } = useMarkdownDelegation()

type CtxTab = 'overview' | 'preview' | 'raw' | 'source'
type CopyKey = 'body' | 'json' | 'segment' | 'meta'

const tab = ref<CtxTab>('overview')
const viewMode = ref<'plain' | 'md'>('plain')
const copiedKey = ref<CopyKey | ''>('')
const copyFailed = ref(false)
let copyTimer: ReturnType<typeof setTimeout> | null = null

watch(() => props.item.id, () => {
  tab.value = 'overview'
  viewMode.value = 'plain'
  copiedKey.value = ''
  copyFailed.value = false
})

onUnmounted(() => {
  if (copyTimer) clearTimeout(copyTimer)
})

const deltaRes = computed(() => resolveCtxDelta(props.item, props.span, props.ioLoading))
const locRes = computed<CtxLocation>(() =>
  deltaRes.value.item
    ? verifyCtxInMessages(deltaRes.value.item.text, props.span, props.ioLoading)
    : {
      status: deltaRes.value.status === 'loading' ? 'loading' : 'missing',
      msgIndex: null, role: '', segmentIndex: null, charStart: null, charEnd: null, matchMode: null,
      reason: deltaRes.value.status === 'loading'
        ? '正在加载完整 input 以定位原文位置…'
        : '上下文条目未定位，无法核对 input.messages 原文位置',
    },
)
const rawMsgRes = computed(() => resolveCtxRawMessage(
  props.span,
  locRes.value,
  deltaRes.value.item?.text ?? '',
  props.ioLoading,
))
const ctxTagLabel = computed(() => contextPillLabel(props.item))
const ctxMetaView = computed(() => ctxMetaDisplay(props.item))
const rawSegmentFullText = computed(() =>
  rawMsgRes.value.segmentText ?? rawMsgRes.value.contentText ?? '',
)
// 预览只放去标签可读正文（item.text 与 expectedCtxDisplay 口径一致）
const previewText = computed(() => props.item.text || '')
const overview = computed(() => buildContextOverview(previewText.value, deltaRes.value.item))
const renderedHtml = computed(() => renderMarkdown(previewText.value))
const rawJsonText = computed(() => stringifyCtxJson(rawMsgRes.value.message))
const locStatusLabel = computed(() => {
  switch (locRes.value.status) {
    case 'verified': return '已核对'
    case 'loading': return '加载中'
    case 'missing': return '未核对到'
    case 'mismatch': return '不一致'
    case 'unmatched': return '未逐字匹配'
  }
})

const streamProjectionJson = computed(() => stringifyCtxJson({
  id: props.item.id,
  kind: props.item.kind,
  why: props.item.why,
  text: props.item.text,
  span_id: props.item.span_id,
  iter: props.item.iter,
  step: props.item.step,
  ctx_id: props.item.ctx_id ?? null,
  highlight: props.item.highlight ?? false,
}))

function copyLabel(key: CopyKey): string {
  if (copyFailed.value && copiedKey.value === key) return '复制失败'
  if (copiedKey.value === key) return '已复制'
  return (key === 'json' || key === 'meta') ? '复制 JSON' : (key === 'segment' ? '复制本条原段' : '复制')
}

async function copyText(text: string, key: CopyKey): Promise<void> {
  if (copyTimer) clearTimeout(copyTimer)
  try {
    if (!navigator.clipboard?.writeText) throw new Error('clipboard unavailable')
    await navigator.clipboard.writeText(text)
    copiedKey.value = key
    copyFailed.value = false
  } catch (e) {
    logWarn('ContextInspector', '复制上下文内容失败', e)
    copiedKey.value = key
    copyFailed.value = true
  }
  copyTimer = setTimeout(() => {
    copiedKey.value = ''
    copyFailed.value = false
  }, 2000)
}
</script>

<style scoped>
.ctx-pane {
  flex: 1; width: 100%; display: flex; flex-direction: column; min-width: 0; min-height: 0;
  background: var(--bg-elevated);
}
.mono { font-family: var(--font-mono); }
.ctx-spacer { flex: 1; }
.ctx-head { padding: var(--spacing-12) var(--spacing-16) 0; border-bottom: 1px solid var(--divider-primary); flex-shrink: 0; }
.ctx-title-row { display: flex; align-items: center; gap: var(--spacing-8); min-width: 0; }
.ctx-tag {
  font-size: 0.8462rem; font-weight: 600; padding: 2px var(--spacing-8); border-radius: var(--radius-sm);
  color: var(--accent-purple); background: color-mix(in srgb, var(--accent-purple) 14%, transparent); flex-shrink: 0;
}
.ctx-title { font-size: 1.0769rem; font-weight: 600; color: var(--text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.ctx-warn-tag { font-size: 0.7692rem; padding: 2px var(--spacing-8); border-radius: var(--radius-sm); color: var(--status-warn-text); background: var(--status-warn-bg); flex-shrink: 0; }
.ctx-close-btn {
  border: none; background: transparent; color: var(--text-secondary); font-size: 1.2308rem; line-height: var(--line-height-none);
  width: 26px; height: 26px; border-radius: var(--radius-sm); cursor: pointer; flex-shrink: 0;
  display: inline-flex; align-items: center; justify-content: center;
}
.ctx-close-btn:hover { color: var(--text-primary); background: var(--bg-hover); }
.ctx-meta { margin-top: var(--spacing-6); display: flex; flex-wrap: wrap; gap: var(--spacing-10); font-size: 0.8462rem; color: var(--text-secondary); align-items: center; }
.ctx-id { color: var(--text-tertiary); max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ctx-tabs { display: flex; gap: var(--spacing-14); margin-top: var(--spacing-10); }
.ctx-tabs button { border: none; background: none; padding: var(--spacing-8) 0 9px; font-size: 0.9231rem; font-family: var(--font-sans); color: var(--text-secondary); border-bottom: 2px solid transparent; font-weight: 500; cursor: pointer; }
.ctx-tabs button.active { color: var(--accent-text); border-bottom-color: var(--accent-primary); font-weight: 600; }

.ctx-body { flex: 1; overflow-y: auto; padding: var(--spacing-12) var(--spacing-16); min-height: 0; }
.ctx-banner {
  padding: var(--spacing-8) var(--spacing-10); border-radius: var(--radius-sm); margin-bottom: var(--spacing-10);
  font-size: 0.8462rem; line-height: var(--line-height-relaxed); border: 1px solid var(--border-subtle);
}
.ctx-banner.is-info { background: var(--status-tag-bg); color: var(--status-info-text); border-color: transparent; }
.ctx-banner.is-warn { background: var(--status-warn-bg); color: var(--status-warn-text); border-color: transparent; }
.ctx-banner-actions { margin-top: var(--spacing-6); display: flex; gap: var(--spacing-12); }

.ctx-sec-label { font-size: 0.8462rem; font-weight: 600; color: var(--text-secondary); margin: var(--spacing-12) 0 var(--spacing-8); }
.ctx-sec-first { margin-top: 0; }
.ctx-chip {
  display: inline-block; font-size: 0.8462rem; font-weight: 600; padding: 2px var(--spacing-8);
  border-radius: var(--radius-pill); flex-shrink: 0;
}
.ctx-chip.success { background: var(--status-success-bg); color: var(--status-success-text); }
.ctx-chip.failed { background: var(--status-error-bg); color: var(--status-error-text); }
.ctx-chip.running { background: var(--status-tag-bg); color: var(--status-info-text); }
.ctx-chip.muted { background: var(--bg-input); color: var(--text-secondary); }
.ctx-inline { margin-left: var(--spacing-8); font-size: 0.7692rem; color: var(--text-secondary); }
.ctx-dur { margin-left: var(--spacing-8); font-size: 0.8462rem; font-weight: 600; color: var(--text-primary); }
.ctx-note { margin: var(--spacing-12) 0 0; font-size: 0.7692rem; line-height: var(--line-height-relaxed); color: var(--text-tertiary); }
.ctx-note-flush { margin-top: var(--spacing-6); }

.ctx-stat-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: var(--spacing-8); margin-bottom: var(--spacing-12); }
.ctx-stat-card { background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: var(--spacing-8) var(--spacing-10); min-width: 0; }
.ctx-stat-label { font-size: 0.7692rem; color: var(--text-secondary); }
.ctx-stat-val { font-size: 1.0769rem; font-weight: 600; color: var(--text-primary); line-height: var(--line-height-snug); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ctx-stat-val.ctx-stat-sm { font-size: 0.9231rem; }
.ctx-excerpt { background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: var(--spacing-10) var(--spacing-12); }
.ctx-excerpt-label { font-size: 0.7692rem; color: var(--text-secondary); margin-bottom: var(--spacing-6); }
.ctx-excerpt-text { font-size: 0.9231rem; color: var(--text-primary); line-height: var(--line-height-relaxed); word-break: break-word; white-space: pre-wrap; margin-bottom: var(--spacing-8); }

.ctx-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: var(--spacing-8); margin-bottom: var(--spacing-10); }
.ctx-stats { font-size: 0.8462rem; color: var(--text-secondary); }
.ctx-nontext-note { color: var(--text-tertiary); }
.ctx-seg { display: inline-flex; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); overflow: hidden; margin-left: auto; }
.ctx-seg button { border: none; background: transparent; padding: 3px var(--spacing-8); font-size: 0.8462rem; color: var(--text-secondary); cursor: pointer; font-family: var(--font-sans); }
.ctx-seg button.active { background: var(--bg-input); color: var(--accent-text); font-weight: 600; }
.ctx-btn {
  border: 1px solid var(--border-subtle); background: var(--bg-elevated); color: var(--text-primary);
  padding: 3px var(--spacing-10); border-radius: var(--radius-sm); font-size: 0.8462rem; cursor: pointer; font-family: var(--font-sans);
}
.ctx-btn:hover { background: var(--bg-hover); }
.ctx-link-btn { border: none; background: none; color: var(--accent-text); font-size: 0.8462rem; font-family: var(--font-sans); cursor: pointer; padding: 0; }
.ctx-link-btn:hover { text-decoration: underline; }
.ctx-verified-note { font-size: 0.8462rem; color: var(--text-secondary); }
.ctx-verified-block { margin-bottom: var(--spacing-8); line-height: var(--line-height-normal); }
.ctx-sub-note { margin-top: var(--spacing-4); font-size: 0.7692rem; color: var(--text-tertiary); line-height: var(--line-height-normal); }
.ctx-kind-code { font-size: 0.8462rem; color: var(--text-secondary); }
.ctx-raw-source { font-size: 0.8462rem; font-weight: 600; color: var(--text-primary); }
.ctx-seg-toolbar { margin-top: var(--spacing-4); margin-bottom: var(--spacing-6); }
.ctx-seg-hint { font-size: 0.7692rem; color: var(--text-tertiary); }
.ctx-stat-line { font-size: 0.9231rem; color: var(--text-primary); padding: var(--spacing-4) 0; }
.ctx-sec-label-inline { font-size: 0.8462rem; font-weight: 600; color: var(--text-secondary); }
.ctx-banner-inline-btn { margin-left: var(--spacing-10); }

.ctx-plain-box {
  font-size: 0.9231rem; color: var(--text-primary); line-height: var(--line-height-loose); white-space: pre-wrap; word-break: break-word;
  background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: var(--radius-md);
  padding: var(--spacing-12) var(--spacing-14);
}
.ctx-md-box {
  font-size: 0.9231rem; color: var(--text-primary); line-height: var(--line-height-loose);
  background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: var(--radius-md);
  padding: var(--spacing-12) var(--spacing-14); word-break: break-word;
}
.ctx-code-box {
  margin: 0 0 var(--spacing-12); padding: var(--spacing-10) var(--spacing-12); background: var(--bg-input);
  border: 1px solid var(--border-subtle); border-radius: var(--radius-md); font-family: var(--font-mono);
  font-size: 0.8462rem; line-height: var(--line-height-relaxed); white-space: pre-wrap; word-break: break-word; color: var(--text-primary);
}
.ctx-kv-table { width: 100%; border-collapse: collapse; font-size: 0.8462rem; }
.ctx-kv-table td { padding: var(--spacing-6) var(--spacing-8); border-bottom: 1px solid var(--divider-primary); vertical-align: top; color: var(--text-primary); word-break: break-word; }
.ctx-kv-table td.ctx-k { width: 108px; color: var(--text-secondary); white-space: nowrap; }
.ctx-actions-row { display: flex; flex-wrap: wrap; gap: var(--spacing-8); }
</style>
