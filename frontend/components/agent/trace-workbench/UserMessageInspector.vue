<template>
  <div class="usr-pane">
    <div class="usr-head">
      <div class="usr-title-row">
        <span class="usr-tag">用户</span>
        <span class="usr-title">用户消息</span>
        <span class="usr-sub">{{ item.iter !== undefined ? `LLM 第 ${item.iter} 次调用输入` : '' }}</span>
        <span class="usr-spacer" />
        <button
          type="button" class="usr-close-btn" title="关闭用户消息详情，回到模型调用视图"
          aria-label="关闭用户消息详情" @click="emit('close')"
        >×</button>
      </div>
      <div class="usr-meta">
        <span class="mono usr-id" :title="span.span_id">{{ span.span_id }}</span>
        <span v-if="msgIndex !== null" class="mono">messages[{{ msgIndex }}]</span>
        <span v-if="span.model" class="mono">{{ span.model }}</span>
      </div>
      <div class="usr-tabs" role="tablist">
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

    <div class="usr-body">
      <!-- 概述：只放一眼可读的状态、耗时、统计与正文摘录；溯源细节全部归「来源」页 -->
      <template v-if="tab === 'overview'">
        <div class="usr-sec-label usr-sec-first">状态与耗时</div>
        <table class="usr-kv-table">
          <tbody>
            <tr>
              <td class="usr-k">消息核对</td>
              <td>
                <span class="usr-status-chip" :class="userRawStatusKind(rawRes.status)">{{ rawStatusLabel }}</span>
                <span v-if="rawRes.status !== 'verified'" class="usr-status-inline">{{ rawRes.reason }}</span>
              </td>
            </tr>
            <tr>
              <td class="usr-k">所属 LLM 调用</td>
              <td>
                <span class="usr-status-chip" :class="twBadgeKind(span.status)">{{ twSpanStatusText(span.status) }}</span>
                <span class="usr-dur mono" :title="`span.duration_ms = ${span.duration_ms}`">{{ twFmtDur(span.duration_ms) }}</span>
              </td>
            </tr>
            <tr>
              <td class="usr-k">所属运行</td>
              <td>
                <span class="usr-status-chip" :class="twBadgeKind(trace.status)">{{ twStatusText(trace.status) }}</span>
                <span class="usr-dur mono" :title="`trace.duration_ms = ${trace.duration_ms}`">{{ twFmtDur(trace.duration_ms) }}</span>
              </td>
            </tr>
          </tbody>
        </table>

        <div class="usr-sec-label">内容统计</div>
        <div class="usr-stat-grid">
          <div class="usr-stat-card">
            <div class="usr-stat-label">字符数</div>
            <div class="usr-stat-val">{{ overview.charCount.toLocaleString('en-US') }}</div>
          </div>
          <div class="usr-stat-card">
            <div class="usr-stat-label">行数</div>
            <div class="usr-stat-val">{{ overview.lineCount.toLocaleString('en-US') }}</div>
          </div>
          <div class="usr-stat-card">
            <div class="usr-stat-label">非文本块</div>
            <div class="usr-stat-val usr-stat-sm">
              {{ overview.nonTextBlocks === null ? '未取到原始对象' : (overview.nonTextBlocks === 0 ? '纯文本' : `${overview.nonTextBlocks} 个`) }}
            </div>
          </div>
        </div>

        <div class="usr-sec-label">正文开头摘录</div>
        <div class="usr-excerpt">
          <div class="usr-excerpt-text">{{ overview.firstLine }}{{ overview.firstLineTruncated ? '…' : '' }}</div>
          <button type="button" class="usr-link-btn" @click="tab = 'preview'">完整正文预览 →</button>
        </div>
      </template>

      <!-- 预览 -->
      <template v-else-if="tab === 'preview'">
        <div
          v-if="rawRes.status !== 'verified'" class="usr-banner"
          :class="rawRes.status === 'loading' ? 'is-info' : 'is-warn'"
        >
          {{ rawRes.status === 'loading' ? rawRes.reason : '未核对到原始消息对象，当前为消息流展示文本' }}
          <button
            v-if="rawRes.status !== 'loading'" type="button"
            class="usr-link-btn usr-banner-inline-btn" @click="emit('reload-io')"
          >重新加载 input</button>
        </div>

        <div class="usr-toolbar">
          <div class="usr-stats mono">
            <span>{{ displayText.length.toLocaleString('en-US') }} 字符</span>
            <span v-if="overview.nonTextBlocks !== null && overview.nonTextBlocks > 0" class="usr-nontext-note">
              · 另含 {{ overview.nonTextBlocks }} 个非文本块（见原始内容）
            </span>
          </div>
          <div class="usr-seg">
            <button type="button" :class="{ active: viewMode === 'plain' }" @click="viewMode = 'plain'">纯文本</button>
            <button type="button" :class="{ active: viewMode === 'md' }" @click="viewMode = 'md'">Markdown</button>
          </div>
          <button type="button" class="usr-btn" @click="copyText(displayText, 'body')">{{ copyLabel('body') }}</button>
        </div>

        <div v-if="viewMode === 'plain'" class="usr-plain-box">{{ displayText }}</div>
        <div
          v-else class="markdown-body usr-md-box" v-html="renderedHtml" @click="onMarkdownClick"
        ></div>
      </template>

      <!-- 原始内容 -->
      <template v-else-if="tab === 'raw'">
        <template v-if="rawRes.status === 'verified'">
          <div class="usr-toolbar">
            <span class="usr-verified-note mono">input.messages[{{ msgIndex }}] · role={{ rawRes.rawRole || 'user' }}</span>
            <span class="usr-spacer" />
            <button type="button" class="usr-btn" @click="copyText(rawJsonText, 'json')">{{ copyLabel('json') }}</button>
          </div>
          <pre class="usr-code-box">{{ rawJsonText }}</pre>
        </template>
        <template v-else>
          <div class="usr-banner" :class="rawRes.status === 'loading' ? 'is-info' : 'is-warn'">
            {{ rawRes.status === 'loading' ? rawRes.reason : `未核对到原始消息：${rawRes.reason}` }}
            <div v-if="rawRes.status !== 'loading'" class="usr-banner-actions">
              <button type="button" class="usr-link-btn" @click="emit('reload-io')">重新加载完整 input</button>
              <button type="button" class="usr-link-btn" @click="emit('view-source-io')">查看 LLM 完整输入 →</button>
            </div>
          </div>
          <template v-if="rawRes.rawMessage && rawRes.status === 'mismatch'">
            <div class="usr-sec-label">input.messages[{{ msgIndex }}] 实际对象（与消息流文本不一致）</div>
            <pre class="usr-code-box">{{ stringifyRawJson(rawRes.rawMessage) }}</pre>
          </template>
          <div class="usr-sec-label">流投影 item（非 input.messages 对象）</div>
          <pre class="usr-code-box">{{ streamProjectionJson }}</pre>
        </template>
      </template>

      <!-- 来源：协议位置、归属 ID 与 trace.goal 对照 -->
      <template v-else>
        <div class="usr-sec-label usr-sec-first">消息记录</div>
        <table class="usr-kv-table">
          <tbody>
            <tr>
              <td class="usr-k">role / 位置</td>
              <td class="mono">
                {{ rawRes.status === 'verified' ? rawRes.rawRole : 'user（未核对）' }} ·
                {{ msgIndex !== null ? `input.messages[${msgIndex}]` : '未记录下标' }}<template v-if="rawRes.messagesLength !== null">（共 {{ rawRes.messagesLength }} 条消息）</template>
              </td>
            </tr>
            <tr>
              <td class="usr-k">所在 LLM 调用</td>
              <td class="mono">第 {{ item.iter }}<template v-if="llmSpanCount != null"> / {{ llmSpanCount }}</template> 次</td>
            </tr>
            <tr>
              <td class="usr-k">trace_id</td>
              <td class="mono">{{ trace.trace_id }}</td>
            </tr>
            <tr>
              <td class="usr-k">所属会话</td>
              <td>
                {{ trace.conversation_title || trace.conversation_id || '未关联会话' }}
                <span v-if="sessionRunNo != null && sessionRunTotal != null && sessionRunNo > 0" class="mono"> · 第 {{ sessionRunNo }}/{{ sessionRunTotal }} 次运行</span>
              </td>
            </tr>
          </tbody>
        </table>

        <div class="usr-sec-label">与 trace.goal 文本对照</div>
        <div class="usr-goal-card">
          <div class="usr-goal-verdict" :class="{ 'is-match': goalRel.matched === true }">{{ goalRel.label }}</div>
          <div v-if="goalRel.goalText" class="usr-goal-text">{{ goalRel.goalText }}</div>
        </div>
        <div class="usr-actions-row">
          <button type="button" class="usr-btn" @click="emit('view-source-io')">打开该次 LLM 完整输入 →</button>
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
import {
  buildUserOverview, compareWithTraceGoal, normalizeMsgIndex,
  resolveUserRawMessage, stringifyRawJson, userRawStatusKind,
} from './tw-user'
import { twBadgeKind, twFmtDur, twSpanStatusText, twStatusText } from './tw-model'

const props = withDefaults(defineProps<{
  span: TraceSpan
  item: TraceStreamItem
  trace: TraceRun
  ioLoading?: boolean
  /** 本 trace 中 LLM Span 真实总数（用于概述页展示口径，不传则不展示） */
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

type UserTab = 'overview' | 'preview' | 'raw' | 'source'
type CopyKey = 'body' | 'json'

const tab = ref<UserTab>('overview')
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

const msgIndex = computed(() => normalizeMsgIndex(props.item))
const rawRes = computed(() => resolveUserRawMessage(props.item, props.span, props.ioLoading))
const displayText = computed(() =>
  rawRes.value.status === 'verified' ? rawRes.value.rawText : (props.item.text || ''),
)
const overview = computed(() => buildUserOverview(displayText.value, rawRes.value.rawMessage))
const renderedHtml = computed(() => renderMarkdown(displayText.value))
const rawJsonText = computed(() => stringifyRawJson(rawRes.value.rawMessage))
const goalRel = computed(() => compareWithTraceGoal(displayText.value, props.trace.goal))

const rawStatusLabel = computed(() => {
  switch (rawRes.value.status) {
    case 'verified': return '已核对'
    case 'loading': return '加载中'
    case 'missing': return '未核对到'
    case 'mismatch': return '不一致'
  }
})

const streamProjectionJson = computed(() => stringifyRawJson({
  id: props.item.id,
  kind: props.item.kind,
  text: props.item.text,
  span_id: props.item.span_id,
  iter: props.item.iter,
  step: props.item.step,
  msg_index: props.item.msg_index ?? null,
}))

function copyLabel(key: CopyKey): string {
  if (copyFailed.value && copiedKey.value === key) return '复制失败'
  return copiedKey.value === key ? '已复制' : (key === 'json' ? '复制 JSON' : '复制')
}

async function copyText(text: string, key: CopyKey): Promise<void> {
  if (copyTimer) clearTimeout(copyTimer)
  try {
    if (!navigator.clipboard?.writeText) throw new Error('clipboard unavailable')
    await navigator.clipboard.writeText(text)
    copiedKey.value = key
    copyFailed.value = false
  } catch (e) {
    logWarn('UserMessageInspector', '复制用户消息失败', e)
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
.usr-pane {
  flex: 1; width: 100%; display: flex; flex-direction: column; min-width: 0; min-height: 0;
  background: var(--bg-elevated);
}
.mono { font-family: var(--font-mono); }
.usr-spacer { flex: 1; }
.usr-head { padding: var(--spacing-12) var(--spacing-16) 0; border-bottom: 1px solid var(--divider-primary); flex-shrink: 0; }
.usr-title-row { display: flex; align-items: center; gap: var(--spacing-8); min-width: 0; }
.usr-tag {
  font-size: 0.8462rem; font-weight: 600; padding: 2px var(--spacing-8); border-radius: var(--radius-sm);
  color: var(--status-info-text); background: color-mix(in srgb, var(--status-info-text) 12%, transparent); flex-shrink: 0;
}
.usr-title { font-size: 1.0769rem; font-weight: 600; color: var(--text-primary); white-space: nowrap; }
.usr-sub { font-size: 0.8462rem; color: var(--text-secondary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.usr-close-btn {
  border: none; background: transparent; color: var(--text-secondary); font-size: 1.2308rem; line-height: var(--line-height-none);
  width: 26px; height: 26px; border-radius: var(--radius-sm); cursor: pointer; flex-shrink: 0;
  display: inline-flex; align-items: center; justify-content: center;
}
.usr-close-btn:hover { color: var(--text-primary); background: var(--bg-hover); }
.usr-meta { margin-top: var(--spacing-6); display: flex; flex-wrap: wrap; gap: var(--spacing-10); font-size: 0.8462rem; color: var(--text-secondary); align-items: center; }
.usr-id { color: var(--text-tertiary); max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.usr-tabs { display: flex; gap: var(--spacing-14); margin-top: var(--spacing-10); }
.usr-tabs button { border: none; background: none; padding: var(--spacing-8) 0 9px; font-size: 0.9231rem; font-family: var(--font-sans); color: var(--text-secondary); border-bottom: 2px solid transparent; font-weight: 500; cursor: pointer; }
.usr-tabs button.active { color: var(--accent-text); border-bottom-color: var(--accent-primary); font-weight: 600; }

.usr-body { flex: 1; overflow-y: auto; padding: var(--spacing-12) var(--spacing-16); min-height: 0; }
.usr-banner {
  padding: var(--spacing-8) var(--spacing-10); border-radius: var(--radius-sm); margin-bottom: var(--spacing-10);
  font-size: 0.8462rem; line-height: var(--line-height-relaxed); border: 1px solid var(--border-subtle);
}
.usr-banner.is-info { background: var(--status-tag-bg); color: var(--status-info-text); border-color: transparent; }
.usr-banner.is-ok { background: var(--status-success-bg); color: var(--status-success-text); border-color: transparent; }
.usr-banner.is-warn { background: var(--status-warn-bg); color: var(--status-warn-text); border-color: transparent; }
.usr-banner b { font-weight: 600; }
.usr-banner-reason { margin-top: 2px; font-weight: 400; }
.usr-banner-actions { margin-top: var(--spacing-6); display: flex; gap: var(--spacing-12); }

.usr-stat-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: var(--spacing-8); margin-bottom: var(--spacing-12); }
.usr-stat-card { background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: var(--spacing-8) var(--spacing-10); min-width: 0; }
.usr-stat-label { font-size: 0.7692rem; color: var(--text-secondary); }
.usr-stat-val { font-size: 1.0769rem; font-weight: 600; color: var(--text-primary); line-height: var(--line-height-snug); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.usr-stat-val.usr-stat-sm { font-size: 0.9231rem; }
.usr-sec-first { margin-top: 0; }
.usr-status-chip {
  display: inline-block; font-size: 0.8462rem; font-weight: 600; padding: 2px var(--spacing-8);
  border-radius: var(--radius-pill); flex-shrink: 0;
}
.usr-status-chip.success { background: var(--status-success-bg); color: var(--status-success-text); }
.usr-status-chip.failed { background: var(--status-error-bg); color: var(--status-error-text); }
.usr-status-chip.running { background: var(--status-tag-bg); color: var(--status-info-text); }
.usr-status-chip.muted { background: var(--bg-input); color: var(--text-secondary); }
.usr-status-inline { margin-left: var(--spacing-8); font-size: 0.7692rem; color: var(--text-secondary); }
.usr-dur { margin-left: var(--spacing-8); font-size: 0.8462rem; font-weight: 600; color: var(--text-primary); }
.usr-note-flush { margin-top: var(--spacing-6); }
.usr-excerpt { background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: var(--spacing-10) var(--spacing-12); }
.usr-excerpt-label { font-size: 0.7692rem; color: var(--text-secondary); margin-bottom: var(--spacing-6); }
.usr-excerpt-text { font-size: 0.9231rem; color: var(--text-primary); line-height: var(--line-height-relaxed); word-break: break-word; white-space: pre-wrap; margin-bottom: var(--spacing-8); }

.usr-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: var(--spacing-8); margin-bottom: var(--spacing-10); }
.usr-stats { font-size: 0.8462rem; color: var(--text-secondary); }
.usr-nontext-note { color: var(--text-tertiary); }
.usr-banner-inline-btn { margin-left: var(--spacing-10); }
.usr-seg { display: inline-flex; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); overflow: hidden; margin-left: auto; }
.usr-seg button { border: none; background: transparent; padding: 3px var(--spacing-8); font-size: 0.8462rem; color: var(--text-secondary); cursor: pointer; font-family: var(--font-sans); }
.usr-seg button.active { background: var(--bg-input); color: var(--accent-text); font-weight: 600; }

.usr-btn {
  border: 1px solid var(--border-subtle); background: var(--bg-elevated); color: var(--text-primary);
  padding: 3px var(--spacing-10); border-radius: var(--radius-sm); font-size: 0.8462rem; cursor: pointer; font-family: var(--font-sans);
}
.usr-btn:hover { background: var(--bg-hover); }
.usr-link-btn { border: none; background: none; color: var(--accent-text); font-size: 0.8462rem; font-family: var(--font-sans); cursor: pointer; padding: 0; }
.usr-link-btn:hover { text-decoration: underline; }

.usr-plain-box {
  font-size: 0.9231rem; color: var(--text-primary); line-height: var(--line-height-loose); white-space: pre-wrap; word-break: break-word;
  background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: var(--radius-md);
  padding: var(--spacing-12) var(--spacing-14);
}
.usr-md-box {
  font-size: 0.9231rem; color: var(--text-primary); line-height: var(--line-height-loose);
  background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: var(--radius-md);
  padding: var(--spacing-12) var(--spacing-14); word-break: break-word;
}
.usr-code-box {
  margin: 0 0 var(--spacing-12); padding: var(--spacing-10) var(--spacing-12); background: var(--bg-input);
  border: 1px solid var(--border-subtle); border-radius: var(--radius-md); font-family: var(--font-mono);
  font-size: 0.8462rem; line-height: var(--line-height-relaxed); white-space: pre-wrap; word-break: break-word; color: var(--text-primary);
}
.usr-verified-note { font-size: 0.8462rem; color: var(--text-secondary); }
.usr-sec-label { font-size: 0.8462rem; font-weight: 600; color: var(--text-secondary); margin: var(--spacing-12) 0 var(--spacing-8); }

.usr-kv-table { width: 100%; border-collapse: collapse; font-size: 0.8462rem; }
.usr-kv-table td { padding: var(--spacing-6) var(--spacing-8); border-bottom: 1px solid var(--divider-primary); vertical-align: top; color: var(--text-primary); word-break: break-word; }
.usr-kv-table td.usr-k { width: 108px; color: var(--text-secondary); white-space: nowrap; }

.usr-goal-card { background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: var(--spacing-10) var(--spacing-12); }
.usr-goal-verdict { font-size: 0.8462rem; color: var(--text-primary); font-weight: 500; }
.usr-goal-verdict.is-match { color: var(--status-success-text, var(--text-primary)); }
.usr-goal-text { margin-top: var(--spacing-6); font-size: 0.8462rem; color: var(--text-secondary); white-space: pre-wrap; word-break: break-word; }

.usr-actions-row { display: flex; flex-wrap: wrap; gap: var(--spacing-8); }
.usr-note { margin: var(--spacing-12) 0 0; font-size: 0.7692rem; line-height: var(--line-height-relaxed); color: var(--text-tertiary); }
</style>
