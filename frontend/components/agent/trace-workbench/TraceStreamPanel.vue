<template>
  <div class="tw-stream-pane">
    <div v-if="loopAlert" class="tw-alert-banner">
      <span class="tw-alert-text">⚠ {{ loopAlert.text }}</span>
      <button type="button" class="tw-btn tw-btn-sm" @click="onLocateLoop">在瀑布中定位</button>
    </div>
    <div v-if="legacy" class="tw-legacy-banner">
      这是一条 <b>旧格式轨迹</b>：升级前只记录了工具流水，没有 LLM 输入/输出与上下文注入记录，因此消息流只显示「工具」行；可切到「树与瀑布」查看瀑布耗时。
    </div>

    <div class="tw-stream-scroll">
      <div class="tw-stream-inner">
      <template v-for="entry in visibleEntries" :key="entry.key">
        <div v-if="entry.type === 'round'" class="tw-round-divider">{{ roundDivider(entry.iter) }}</div>

        <!-- 重复注入的上下文：逐条平铺显示 -->
        <template v-else-if="entry.item.kind === 'context_dup'">
          <div
            v-for="(txt, j) in (entry.item.texts || [])" :key="`${entry.item.id}_${j}`"
            class="tw-msg-row" :class="{ selected: isSelected(`${entry.rowId}_${j}`, entry.item.span_id) }"
            @click="onSelectDupText(entry.item, `${entry.rowId}_${j}`)"
          >
            <div class="tw-msg-tag"><span class="tw-tag-pill tw-tag-ctx">上下文</span></div>
            <div class="tw-msg-body">
              <div class="tw-msg-text" :title="txt">
                <span class="tw-msg-ctx-why">{{ (entry.item.whys || [])[0] }}</span>
                <span v-if="j === 0 && entry.item.prev_iter && entry.item.prev_iter > 0" class="tw-dup-since">第 {{ entry.item.prev_iter }} 次调用起重复</span>
                <span>{{ txt }}</span>
              </div>
            </div>
          </div>
        </template>

        <!-- 裁剪 / 压缩 -->
        <div
          v-else-if="entry.item.kind === 'trim'"
          class="tw-msg-row" :class="{ selected: isSelected(entry.rowId, entry.item.span_id) }"
          @click="onSelectRow(entry.item, entry.rowId)"
        >
          <div class="tw-msg-tag"><span class="tw-tag-pill tw-tag-trim">裁剪/压缩</span></div>
          <div class="tw-msg-body">
            <div class="tw-trim-box"><b>{{ entry.item.title }}</b> · {{ entry.item.detail }}</div>
          </div>
        </div>

        <!-- 上下文 / 初始系统提示词（后者独立「系统」标签） -->
        <div
          v-else-if="entry.item.kind === 'context'"
          class="tw-msg-row" :class="{ selected: isSelected(entry.rowId, entry.item.span_id) }"
          @click="onSelectRow(entry.item, entry.rowId)"
        >
          <div class="tw-msg-tag">
            <span
              class="tw-tag-pill"
              :class="isInitSystemItem(entry.item) ? 'tw-tag-sys' : 'tw-tag-ctx'"
            >{{ contextPillLabel(entry.item) }}</span>
          </div>
          <div class="tw-msg-body">
            <div class="tw-msg-text" :title="entry.item.text">
              <span
                class="tw-msg-ctx-why"
                :class="{ 'tw-sys-why': isInitSystemItem(entry.item) }"
              >{{ entry.item.why }}</span>
              <span v-if="entry.item.highlight" class="tw-mini-tag tw-mini-flag">关键转向</span>
              <span>{{ entry.item.text }}</span>
            </div>
          </div>
        </div>

        <!-- 用户 -->
        <div
          v-else-if="entry.item.kind === 'user'"
          class="tw-msg-row" :class="{ selected: isSelected(entry.rowId, entry.item.span_id) }"
          @click="onSelectRow(entry.item, entry.rowId)"
        >
          <div class="tw-msg-tag"><span class="tw-tag-pill tw-tag-user">用户</span></div>
          <div class="tw-msg-body">
            <div class="tw-msg-text tw-user-text" :title="entry.item.text">{{ entry.item.text }}</div>
          </div>
        </div>

        <!-- 助手 -->
        <div
          v-else-if="entry.item.kind === 'assistant'"
          class="tw-msg-row" :class="{ selected: isSelected(entry.rowId, entry.item.span_id) }"
          @click="onSelectRow(entry.item, entry.rowId)"
        >
          <div class="tw-msg-tag"><span class="tw-tag-pill tw-tag-asst">助手</span></div>
          <div class="tw-msg-body">
            <div class="tw-msg-text" :title="entry.item.text">{{ assistantStreamPreview(entry.item.text) }}</div>
          </div>
        </div>

        <!-- 工具：调用参数 + 结果/耗时/成败合并一行 -->
        <div
          v-else-if="entry.item.kind === 'tool' && spanMap.get(entry.item.span_id)"
          class="tw-msg-row" :class="{ selected: isSelected(entry.rowId, entry.item.span_id) }"
          @click="onSelectRow(entry.item, entry.rowId)"
        >
          <div class="tw-msg-tag"><span class="tw-tag-pill tw-tag-tool">工具</span></div>
          <div class="tw-msg-body">
            <div class="tw-tool-line">
              <span class="tw-tool-call-inline" :title="spanMap.get(entry.item.span_id)?.name">
                <span class="tw-tc-prefix">调用 </span>
                <span class="tw-tc-name-hl">{{ spanMap.get(entry.item.span_id)?.name }}</span>
                <span class="tw-tc-args">
                <span v-for="p in toolParams(entry.item.span_id)" :key="p.key" class="tw-tc-arg">
                  <span class="tw-tc-key">{{ p.key }}</span>: <InlineValue :value="p.value" :limit="72" />
                </span>
                <InlineValue
                  v-if="!toolParams(entry.item.span_id).length && spanMap.get(entry.item.span_id)?.input_preview"
                  :value="spanMap.get(entry.item.span_id)?.input_preview"
                  :limit="72"
                />
                </span>
                <span class="tw-tc-result-meta">
                  <span :class="toolStatusClass(entry.item.span_id)">{{ toolStatusIcon(entry.item.span_id) }}</span>
                  <span v-if="!spanMap.get(entry.item.span_id)?.meta?.skipped">{{ toolDurationText(entry.item.span_id) }}</span>
                  <span v-if="spanMap.get(entry.item.span_id)?.meta?.skipped" class="tw-mini-tag tw-mini-flag">未执行</span>
                  <span v-if="entry.item.loop" class="tw-mini-tag tw-mini-flag">循环风险</span>
                </span>
              </span>
              <span class="tw-tool-out" :class="{ err: spanMap.get(entry.item.span_id)?.status === 'failed' }" :title="twStreamToolPreview(spanMap.get(entry.item.span_id))">
                {{ twStreamToolPreview(spanMap.get(entry.item.span_id)) }}
              </span>
            </div>
          </div>
        </div>
      </template>

      <div v-if="!visibleEntries.length" class="tw-empty-state">暂无消息流记录</div>
      <!-- 内容短于视口时给出收尾锚点，避免「上半屏内容、下半屏空白」像渲染失败 -->
      <div v-else-if="live" class="tw-stream-end tw-stream-end-live">等待后续消息…</div>
      <div v-else class="tw-stream-end">已到当前轨迹末尾</div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type {
  LoopAlert, TraceSpan, TraceStreamItem,
} from '@/api/trace'
import {
  twFmtDur, twParamEntries, twSpanRoundStep, twStreamToolPreview, type TwParamEntry,
} from './tw-model'
import InlineValue from './InlineValue.vue'
import { isInitSystemItem } from './tw-system'
import { contextPillLabel } from './tw-context'
import { assistantStreamPreview } from './tw-assistant'

interface StreamSelectPayload {
  spanId: string
  rowId: string
  tab?: string
  ctxId?: number | null
}

type RenderEntry =
  | { type: 'round'; key: string; iter: number }
  | { type: 'row'; key: string; kind: 'normal'; rowId: string; item: TraceStreamItem }

const props = withDefaults(defineProps<{
  stream: TraceStreamItem[]
  spans: TraceSpan[]
  loopAlert: LoopAlert | null
  legacy?: boolean
  /** 轨迹仍在运行：末尾锚点显示「等待后续消息…」而不是「已到末尾」 */
  live?: boolean
  selectedSpanId: string
  selectedRowId: string
}>(), { legacy: false, live: false })

const emit = defineEmits<{
  select: [payload: StreamSelectPayload]
  locateLoop: [spanId: string]
}>()

const spanMap = computed(() => new Map(props.spans.map(s => [s.span_id, s] as const)))

/** 分隔线口径与统计页/检查器一致：轮 = driver 轮次，步 = 轮内 LLM Span 序号；旧格式无 LLM Span 时退回轮号 */
function roundDivider(iterNo: number): string {
  const it = props.stream.find(x => x.iter === iterNo)
  const sp = it ? spanMap.value.get(it.span_id) : undefined
  if (!sp || sp.span_type !== 'llm') return `第 ${iterNo} 轮`
  const { iter, step } = twSpanRoundStep(sp, props.stream, props.spans)
  return `第 ${iter} 轮 · 第 ${step} 步`
}

const visibleEntries = computed<RenderEntry[]>(() => {
  const out: RenderEntry[] = []
  let lastIter: number | null = null
  for (const it of props.stream) {
    // iter=0 为初始化系统提示词，置于「第 1 轮」分隔线之前，不生成「第 0 轮」标题
    if (it.iter !== lastIter && it.iter != null && it.iter > 0) {
      out.push({ type: 'round', key: `round_${it.iter}_${out.length}`, iter: it.iter })
      lastIter = it.iter
    }
    out.push({ type: 'row', key: it.id, kind: 'normal', rowId: it.id, item: it })
  }
  return out
})

function isSelected(rowId: string, spanId: string): boolean {
  if (props.selectedRowId) return props.selectedRowId === rowId
  return props.selectedSpanId === spanId
}

function spanKind(spanId: string): string {
  return spanMap.value.get(spanId)?.span_type || ''
}

function onSelectRow(it: TraceStreamItem, rowId: string) {
  if (isInitSystemItem(it)) {
    emit('select', { spanId: it.span_id, rowId, tab: 'sys-prompt', ctxId: null })
    return
  }
  if (it.kind === 'context') {
    const isLlm = spanKind(it.span_id) === 'llm'
    // 带 ctx_id 的真实上下文段进专属上下文检查器；无 ctx_id 的审批/澄清状态行回普通 Span 页签
    const hasCtxCard = it.ctx_id != null
    emit('select', {
      spanId: it.span_id, rowId,
      tab: isLlm ? (hasCtxCard ? 'ctx-msg' : 'ctx') : 'io',
      ctxId: isLlm ? (it.ctx_id ?? null) : null,
    })
    return
  }
  if (it.kind === 'trim') {
    emit('select', { spanId: it.span_id, rowId, tab: 'ctx', ctxId: it.ctx_id ?? null })
    return
  }
  if (it.kind === 'user') {
    emit('select', { spanId: it.span_id, rowId, tab: 'user-msg' })
    return
  }
  if (it.kind === 'assistant') {
    emit('select', { spanId: it.span_id, rowId, tab: 'asst-msg' })
    return
  }
  if (it.kind === 'tool') {
    emit('select', { spanId: it.span_id, rowId, tab: 'tool-msg' })
    return
  }
  emit('select', { spanId: it.span_id, rowId, tab: 'overview' })
}

function onSelectDupText(it: TraceStreamItem, rowId: string) {
  emit('select', { spanId: it.span_id, rowId, tab: spanKind(it.span_id) === 'llm' ? 'ctx' : 'io' })
}

function onLocateLoop() {
  const first = props.loopAlert?.span_ids?.[0]
  if (first) emit('locateLoop', first)
}

function toolParams(spanId: string): TwParamEntry[] {
  const s = spanMap.value.get(spanId)
  if (!s) return []
  const input = (s.input !== undefined && s.input !== null) ? s.input : undefined
  return twParamEntries(input)
}

function toolStatusIcon(spanId: string): string {
  const s = spanMap.value.get(spanId)
  if (s?.meta?.skipped) return '⊘'
  const st = s?.status
  if (st === 'running') return '●'
  if (st === 'success') return '✓'
  return '✕'
}

function toolStatusClass(spanId: string): string {
  const s = spanMap.value.get(spanId)
  if (s?.meta?.skipped) return 'skip-txt'
  const st = s?.status
  if (st === 'success') return 'ok-txt'
  if (st === 'running') return 'run-txt'
  return 'err-txt'
}

function toolDurationText(spanId: string): string {
  const s = spanMap.value.get(spanId)
  if (!s) return '—'
  return s.status === 'running' ? '运行中' : twFmtDur(s.duration_ms)
}

</script>

<style scoped>
.tw-stream-pane {
  /* 类型标签：前景取主题语义色，底用同色 12~14% 淡染（color-mix 派生），
     四套主题自动换档，组件里不写字面量。 */
  --tw-tag-ctx-fg: var(--accent-purple);
  --tw-tag-ctx-bg: color-mix(in srgb, var(--accent-purple) 14%, transparent);
  --tw-tag-user-fg: var(--status-info-text);
  --tw-tag-user-bg: color-mix(in srgb, var(--status-info-text) 12%, transparent);
  --tw-tag-asst-fg: var(--status-success-text);
  --tw-tag-asst-bg: color-mix(in srgb, var(--status-success-text) 12%, transparent);
  --tw-tag-tool-fg: var(--accent-orange);
  --tw-tag-tool-bg: color-mix(in srgb, var(--accent-orange) 14%, transparent);
  --tw-tag-trim-fg: var(--accent-cyan);
  --tw-tag-trim-bg: color-mix(in srgb, var(--accent-cyan) 12%, transparent);
  --tw-trim-box-bg: color-mix(in srgb, var(--accent-cyan) 7%, var(--bg-input));
  --tw-trim-box-border: color-mix(in srgb, var(--accent-cyan) 30%, transparent);
  --tw-tc-name-bg: color-mix(in srgb, var(--status-success-text) 12%, transparent);
}
.tw-stream-pane { flex: 1; display: flex; flex-direction: column; min-height: 0; min-width: 0; }
.tw-alert-banner {
  margin: var(--spacing-8) var(--spacing-10) 0;
  background: var(--status-error-bg); color: var(--status-error-text);
  border: 1px solid var(--status-error-text); border-radius: var(--radius-lg);
  padding: var(--spacing-8) var(--spacing-12); font-size: 0.9231rem;
  display: flex; align-items: center; gap: var(--spacing-8); flex-shrink: 0;
}
.tw-alert-text { flex: 1; min-width: 0; }
.tw-legacy-banner {
  margin: var(--spacing-8) var(--spacing-10) 0;
  background: var(--bg-input); border: 1px solid var(--border-default);
  color: var(--text-secondary); border-radius: var(--radius-lg);
  padding: var(--spacing-8) var(--spacing-12); font-size: 0.9231rem; flex-shrink: 0;
}

.tw-stream-scroll { flex: 1; overflow: auto; position: relative; min-height: 0; }
/* 列表随中栏宽度自适应铺满，单行省略与浮层宽度均跟着列宽走 */
.tw-stream-inner { width: 100%; }
.tw-stream-end { padding: var(--spacing-16) var(--spacing-12); text-align: center; color: var(--text-tertiary); font-size: 0.8462rem; }
.tw-stream-end-live { color: var(--status-info-text); }
.tw-round-divider {
  display: flex; align-items: center;
  padding: var(--spacing-6) var(--spacing-12) var(--spacing-4);
  font-size: 0.8462rem; font-weight: 600; color: var(--text-tertiary);
  background: var(--bg-input); border-bottom: 1px solid var(--divider-primary);
  font-family: var(--font-mono); position: sticky; top: 0; z-index: 1;
}

.tw-msg-row {
  display: flex; align-items: center;
  border-bottom: 1px solid var(--divider-primary);
  cursor: pointer; position: relative; transition: background var(--transition-fast);
}
.tw-msg-row:hover { background: var(--bg-hover); }
.tw-msg-row.selected { background: var(--bg-active); }
.tw-msg-row.selected::before {
  content: ''; position: absolute; left: 0; top: 0; bottom: 0; width: 2px; background: var(--accent-primary);
}
.tw-msg-tag { width: 74px; flex-shrink: 0; padding: var(--spacing-6) var(--spacing-8) var(--spacing-6) 11px; display: flex; align-items: center; justify-content: center; }
.tw-tag-pill { font-size: 0.8462rem; font-weight: 600; padding: 2px var(--spacing-6); border-radius: var(--radius-sm); white-space: nowrap; }
.tw-tag-ctx { color: var(--tw-tag-ctx-fg); background: var(--tw-tag-ctx-bg); }
.tw-tag-user { color: var(--tw-tag-user-fg); background: var(--tw-tag-user-bg); }
.tw-tag-asst { color: var(--tw-tag-asst-fg); background: var(--tw-tag-asst-bg); }
.tw-tag-tool { color: var(--tw-tag-tool-fg); background: var(--tw-tag-tool-bg); }
.tw-tag-trim { color: var(--tw-tag-trim-fg); background: var(--tw-tag-trim-bg); }

/* 列表一律单行省略，完整内容由悬浮浮层承载 */
.tw-msg-body { flex: 1; min-width: 0; overflow: hidden; padding: var(--spacing-6) var(--spacing-12) var(--spacing-6) 2px; }
.tw-msg-text { font-size: 0.9231rem; line-height: var(--line-height-snug); color: var(--text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.tw-user-text { font-weight: 500; }
.tw-tag-sys { color: var(--accent-text); background: color-mix(in srgb, var(--accent-primary) 12%, transparent); }
.tw-msg-ctx-why { font-family: var(--font-mono); font-size: 0.8462rem; color: var(--tw-tag-ctx-fg); font-weight: 600; margin-right: var(--spacing-8); }
.tw-msg-text .tw-msg-ctx-why.tw-sys-why { color: var(--accent-text); }
.tw-dup-since { font-size: 0.7692rem; color: var(--text-tertiary); background: var(--bg-input); border-radius: var(--radius-xs); padding: 1px 5px; margin-right: var(--spacing-8); font-family: var(--font-sans); }
.tw-mini-tag { font-size: 0.7692rem; padding: 1px 5px; border-radius: var(--radius-xs); font-family: var(--font-sans); margin-right: var(--spacing-6); }
.tw-mini-flag { background: var(--status-warn-bg); color: var(--status-warn-text); }

.tw-trim-box {
  background: var(--tw-trim-box-bg); border: 1px solid var(--tw-trim-box-border);
  border-radius: var(--radius-sm); padding: var(--spacing-2) var(--spacing-8);
  font-size: 0.9231rem; color: var(--tw-tag-trim-fg); line-height: var(--line-height-snug);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}

.tw-tool-line {
  font-family: var(--font-mono); font-size: 0.9231rem; line-height: var(--line-height-snug);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
/* InlineValue 自带 pre-wrap，压回单行才不会把命令参数撑成两行 */
.tw-tool-line .tw-iv { white-space: nowrap; word-break: normal; }
.tw-tool-call-inline { display: inline; word-break: normal; }
.tw-tc-prefix { color: var(--text-tertiary); }
.tw-tc-name-hl { font-weight: 600; color: var(--tw-tag-asst-fg); background: var(--tw-tc-name-bg); padding: 1px 5px; border-radius: var(--radius-xs); margin-right: var(--spacing-6); }
.tw-tc-args { display: inline; }
.tw-tc-arg { margin-right: var(--spacing-8); }
.tw-tc-key { color: var(--tw-tag-ctx-fg); font-weight: 600; }
.tw-tc-result-meta { display: inline-flex; align-items: center; vertical-align: baseline; gap: var(--spacing-6); margin-left: var(--spacing-8); font-size: 0.8462rem; font-family: var(--font-mono); color: var(--text-tertiary); }
.ok-txt { color: var(--status-success-text); font-weight: 600; }
.err-txt { color: var(--danger-text); font-weight: 600; }
.run-txt { color: var(--status-info-text); font-weight: 600; }
.skip-txt { color: var(--text-tertiary); font-weight: 600; }
.tw-tool-out {
  display: inline; margin-left: var(--spacing-8); color: var(--text-secondary);
  white-space: nowrap; word-break: normal;
}
.tw-tool-out.err { color: var(--danger-text); }
.tw-empty-state { padding: var(--spacing-24) var(--spacing-16); text-align: center; color: var(--text-tertiary); font-size: 0.9231rem; }
.tw-btn { border: 1px solid var(--border-default); background: var(--bg-elevated); color: var(--text-primary); border-radius: var(--radius-md); padding: var(--spacing-4) var(--spacing-8); font-size: 0.8462rem; font-family: var(--font-sans); cursor: pointer; flex-shrink: 0; }
.tw-btn:hover { background: var(--bg-hover); }
</style>
