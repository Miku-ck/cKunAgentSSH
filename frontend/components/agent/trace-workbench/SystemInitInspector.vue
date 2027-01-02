<template>
  <div class="sys-pane">
    <div class="sys-head">
      <div class="sys-title-row">
        <span class="sys-tag">系统</span>
        <span class="sys-title">初始系统提示词</span>
        <button type="button" class="sys-link-btn" @click="emit('view-source-io')">查看 LLM 完整输入 →</button>
      </div>
      <div class="sys-meta">
        <span class="mono sys-id" :title="span.span_id">{{ span.span_id }}</span>
        <span>来源：首轮 LLM 请求</span>
        <span v-if="span.model || span.name" class="mono">{{ span.model || span.name }}</span>
      </div>
      <div class="sys-tabs" role="tablist">
        <button
          type="button" role="tab" :aria-selected="tab === 'prompt'"
          :class="{ active: tab === 'prompt' }" @click="tab = 'prompt'"
        >系统提示词</button>
        <button
          type="button" role="tab" :aria-selected="tab === 'tools'"
          :class="{ active: tab === 'tools' }" @click="tab = 'tools'"
        >工具<span v-if="toolsView.tools.length"> ({{ toolsView.tools.length }})</span></button>
      </div>
    </div>

    <div class="sys-body">
      <template v-if="tab === 'prompt'">
        <div class="sys-toolbar">
          <div class="sys-seg">
            <button type="button" :class="{ active: scope === 'all' }" @click="scope = 'all'">
              完整快照 ({{ sections.length }})
            </button>
            <button type="button" :class="{ active: scope === 'static' }" @click="scope = 'static'">
              仅静态提示 ({{ staticCount }})
            </button>
          </div>
          <div class="sys-seg">
            <button type="button" :class="{ active: viewMode === 'sections' }" @click="viewMode = 'sections'">分段</button>
            <button type="button" :class="{ active: viewMode === 'raw' }" @click="viewMode = 'raw'">合并文本</button>
          </div>
          <span class="sys-char-count mono">{{ totalChars.toLocaleString('en-US') }} 字符</span>
          <span class="sys-spacer" />
          <button type="button" class="sys-btn" @click="copyRaw">{{ copiedLabel }}</button>
        </div>

        <div v-if="!visibleSections.length" class="sys-empty">未记录到系统提示词正文</div>
        <template v-else-if="viewMode === 'sections'">
          <div v-for="(sec, idx) in visibleSections" :key="`${sec.key}_${idx}`" class="sys-sec-card">
            <div class="sys-sec-head">
              <span class="sys-sec-label">{{ sec.label }}</span>
              <span v-if="sec.dynamic" class="sys-dyn-badge">动态段</span>
              <span class="sys-sec-key mono">{{ sec.key }}</span>
            </div>
            <div class="sys-sec-text">{{ sec.text }}</div>
          </div>
        </template>
        <template v-else>
          <div class="sys-code-box">{{ rawText }}</div>
        </template>
      </template>

      <template v-else>
        <div v-if="ioLoading" class="sys-loading">正在加载首个 LLM 请求的完整工具列表…</div>
        <div class="sys-toolbar">
          <div class="sys-hint sys-hint-inline">
            <template v-if="toolsView.authoritative">input.tools 原样定义（非调用记录）</template>
            <template v-else>同轨迹工具 Schema 并集（兜底，非本次请求原样列表）</template>
          </div>
          <template v-if="toolsView.tools.length">
            <span class="sys-spacer" />
            <button type="button" class="sys-link-btn" @click="toggleAllTools">{{ allExpanded ? '全部收起' : '全部展开' }}</button>
          </template>
        </div>

        <div v-if="!toolsView.tools.length" class="sys-empty">
          {{ toolsView.authoritative ? '本次请求 tools 为空（未下发工具定义）' : '暂无工具 Schema 记录' }}
        </div>

        <div v-for="tool in toolsView.tools" :key="tool.name || ''" class="sys-tool-card">
          <button
            type="button" class="sys-tool-head"
            :aria-expanded="isToolOpen(tool.name || '')"
            @click="toggleTool(tool.name || '')"
          >
            <span class="sys-caret">{{ isToolOpen(tool.name || '') ? '▾' : '▸' }}</span>
            <span class="sys-tool-name mono">{{ tool.name }}</span>
            <span class="sys-tool-meta">
              {{ toolParamSummary(tool).total }} 参数 · {{ toolParamSummary(tool).required }} 必填
            </span>
          </button>
          <div v-if="isToolOpen(tool.name || '')" class="sys-tool-body">
            <div class="sys-tool-desc">{{ tool.description || '（无描述）' }}</div>
            <template v-if="toolParamRows(tool).length">
              <table class="sys-param-table">
                <thead><tr><th class="col-name">参数</th><th class="col-type">类型</th><th class="col-req">必填</th><th>说明</th></tr></thead>
                <tbody>
                  <tr v-for="row in toolParamRows(tool)" :key="row.name">
                    <td class="mono">{{ row.name }}</td>
                    <td class="mono type-txt">{{ row.type }}</td>
                    <td>
                      <span v-if="row.required" class="req-badge">必填</span>
                      <span v-else class="opt-badge">可选</span>
                    </td>
                    <td class="desc-cell">{{ row.desc || '—' }}</td>
                  </tr>
                </tbody>
              </table>
            </template>
            <div v-else class="sys-none-hint">该工具无 properties 参数定义</div>
            <details class="sys-raw-json">
              <summary>原始 JSON Schema</summary>
              <div class="sys-code-box">{{ formatValue(tool.parameters || {}) }}</div>
            </details>
          </div>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { TraceSpan, TraceStreamItem, TraceToolSchema } from '@/api/trace'
import { logWarn } from '@/utils/logger'
import {
  filterPromptSections, promptSectionsText, resolvePromptSections, resolveSystemTools,
  toolParamRows, toolParamSummary,
} from './tw-system'

const props = withDefaults(defineProps<{
  span: TraceSpan
  item: TraceStreamItem | null
  toolSchemas?: Record<string, TraceToolSchema>
  ioLoading?: boolean
}>(), {
  toolSchemas: () => ({}),
  ioLoading: false,
})

const emit = defineEmits<{
  'view-source-io': []
}>()

const tab = ref<'prompt' | 'tools'>('prompt')
const scope = ref<'all' | 'static'>('all')
const viewMode = ref<'sections' | 'raw'>('sections')
const expandedNames = ref<string[]>([])
const copyState = ref<'idle' | 'ok' | 'fail'>('idle')

watch(() => [props.item?.id, props.span?.span_id], () => {
  tab.value = 'prompt'
  scope.value = 'all'
  viewMode.value = 'sections'
  expandedNames.value = []
  copyState.value = 'idle'
})

const sections = computed(() => resolvePromptSections(props.item, props.span.input))
const staticCount = computed(() => sections.value.filter(s => !s.dynamic).length)
const visibleSections = computed(() => filterPromptSections(sections.value, scope.value))
const rawText = computed(() => promptSectionsText(visibleSections.value))
const totalChars = computed(() => rawText.value.length)
const toolsView = computed(() => resolveSystemTools(props.span.input, props.toolSchemas))
const allExpanded = computed(() =>
  toolsView.value.tools.length > 0
  && toolsView.value.tools.every(t => expandedNames.value.includes(t.name || '')),
)
const copiedLabel = computed(() =>
  copyState.value === 'ok' ? '已复制 ✓' : (copyState.value === 'fail' ? '复制失败，请手动选择' : '复制原文'),
)

function isToolOpen(name: string): boolean {
  return expandedNames.value.includes(name)
}

function toggleTool(name: string) {
  if (!name) return
  expandedNames.value = isToolOpen(name)
    ? expandedNames.value.filter(n => n !== name)
    : [...expandedNames.value, name]
}

function toggleAllTools() {
  if (allExpanded.value) {
    expandedNames.value = []
  } else {
    expandedNames.value = toolsView.value.tools.map(t => t.name || '').filter(Boolean)
  }
}

function formatValue(v: unknown): string {
  try {
    return JSON.stringify(v, null, 2)
  } catch (e) {
    logWarn('SystemInitInspector', 'Schema JSON 序列化失败', e)
    return String(v)
  }
}

async function copyRaw() {
  try {
    if (!navigator.clipboard?.writeText) throw new Error('clipboard unavailable')
    await navigator.clipboard.writeText(rawText.value)
    copyState.value = 'ok'
  } catch (e) {
    logWarn('SystemInitInspector', '复制系统提示词原文失败', e)
    copyState.value = 'fail'
  }
}
</script>

<style scoped>
.sys-pane {
  flex: 1; width: 100%; display: flex; flex-direction: column; min-width: 0; min-height: 0;
  background: var(--bg-elevated);
}
.mono { font-family: var(--font-mono); }
.sys-head { padding: var(--spacing-12) var(--spacing-16) 0; border-bottom: 1px solid var(--divider-primary); flex-shrink: 0; }
.sys-title-row { display: flex; align-items: center; gap: var(--spacing-8); min-width: 0; }
.sys-tag {
  font-size: 0.8462rem; font-weight: 600; padding: 2px var(--spacing-8); border-radius: var(--radius-sm);
  color: var(--accent-text); background: color-mix(in srgb, var(--accent-primary) 12%, transparent); flex-shrink: 0;
}
.sys-title { font-size: 1.0769rem; font-weight: 600; color: var(--text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sys-meta { margin-top: var(--spacing-6); display: flex; flex-wrap: wrap; gap: var(--spacing-10); font-size: 0.8462rem; color: var(--text-secondary); align-items: center; }
.sys-id { color: var(--text-tertiary); max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sys-btn {
  border: 1px solid var(--border-subtle); background: var(--bg-elevated); color: var(--text-primary);
  padding: 3px var(--spacing-10); border-radius: var(--radius-sm); font-size: 0.8462rem; cursor: pointer; font-family: var(--font-sans); flex-shrink: 0;
}
.sys-btn:hover { background: var(--bg-hover); }
.sys-link-btn { margin-left: auto; border: none; background: none; color: var(--accent-text); font-size: 0.8462rem; font-family: var(--font-sans); cursor: pointer; padding: 0; white-space: nowrap; flex-shrink: 0; }
.sys-link-btn:hover { text-decoration: underline; }
.sys-tabs { display: flex; gap: var(--spacing-14); margin-top: var(--spacing-10); }
.sys-tabs button { border: none; background: none; padding: var(--spacing-8) 0 9px; font-size: 0.9231rem; font-family: var(--font-sans); color: var(--text-secondary); border-bottom: 2px solid transparent; font-weight: 500; cursor: pointer; }
.sys-tabs button.active { color: var(--accent-text); border-bottom-color: var(--accent-primary); font-weight: 600; }

.sys-body { flex: 1; overflow-y: auto; padding: var(--spacing-12) var(--spacing-16); min-height: 0; }
.sys-toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: var(--spacing-8); margin-bottom: var(--spacing-8); }
.sys-seg { display: inline-flex; border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); overflow: hidden; }
.sys-seg button { border: none; background: var(--bg-input); color: var(--text-secondary); font-size: 0.8462rem; padding: 3px var(--spacing-8); font-family: var(--font-sans); cursor: pointer; }
.sys-seg button.active { background: var(--bg-elevated); color: var(--accent-text); font-weight: 600; }
.sys-char-count { margin-left: auto; font-size: 0.8462rem; color: var(--text-tertiary); font-family: var(--font-mono); }
.sys-hint { font-size: 0.8462rem; color: var(--text-secondary); line-height: var(--line-height-normal); margin-bottom: var(--spacing-10); }
.sys-hint-inline { margin-bottom: 0; flex: 1; min-width: 200px; }
.sys-spacer { flex: 1; }

.sys-sec-card { border: 1px solid var(--border-subtle); border-left: 2px solid var(--accent-primary); background: var(--bg-input); border-radius: var(--radius-md); margin-bottom: var(--spacing-8); overflow: hidden; }
.sys-sec-head { display: flex; align-items: center; gap: var(--spacing-8); padding: var(--spacing-6) var(--spacing-10); border-bottom: 1px solid var(--divider-primary); }
.sys-sec-label { font-size: 0.8462rem; font-weight: 600; color: var(--text-primary); }
.sys-dyn-badge { font-size: 0.7692rem; color: var(--status-info-text); background: var(--status-tag-bg); border-radius: var(--radius-xs); padding: 1px 5px; }
.sys-sec-key { margin-left: auto; font-size: 0.7692rem; color: var(--text-tertiary); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 45%; }
.sys-sec-text { padding: var(--spacing-8) var(--spacing-10); font-size: 0.9231rem; line-height: var(--line-height-relaxed); color: var(--text-primary); white-space: pre-wrap; word-break: break-word; user-select: text; }

.sys-raw-bar { display: flex; margin-bottom: var(--spacing-6); }
.sys-code-box { background: var(--trace-code-bg); color: var(--trace-code-fg); border-radius: var(--radius-lg); padding: var(--spacing-12); font-family: var(--font-mono); font-size: 0.9231rem; line-height: var(--line-height-relaxed); white-space: pre-wrap; word-break: break-word; user-select: text; }

.sys-loading { margin-bottom: var(--spacing-8); padding: var(--spacing-6) var(--spacing-10); border-radius: var(--radius-sm); background: var(--status-tag-bg); color: var(--status-info-text); font-size: 0.8462rem; }
.sys-empty { padding: var(--spacing-20) var(--spacing-12); text-align: center; color: var(--text-secondary); font-size: 0.9231rem; line-height: var(--line-height-relaxed); background: var(--bg-input); border-radius: var(--radius-md); }
.sys-tool-card { border: 1px solid var(--border-subtle); border-radius: var(--radius-md); margin-bottom: var(--spacing-8); background: var(--bg-input); overflow: hidden; }
.sys-tool-head { width: 100%; display: flex; align-items: center; gap: var(--spacing-8); border: none; background: none; padding: var(--spacing-8) var(--spacing-10); cursor: pointer; font-family: var(--font-sans); text-align: left; }
.sys-tool-head:hover { background: var(--bg-hover); }
.sys-caret { color: var(--text-tertiary); font-size: 0.8462rem; width: 12px; flex-shrink: 0; }
.sys-tool-name { font-weight: 600; color: var(--text-primary); font-size: 0.9231rem; word-break: break-all; }
.sys-tool-meta { margin-left: auto; font-size: 0.7692rem; color: var(--text-tertiary); white-space: nowrap; flex-shrink: 0; }
.sys-tool-body { padding: 0 var(--spacing-10) var(--spacing-10); border-top: 1px solid var(--divider-primary); }
.sys-tool-desc { font-size: 0.9231rem; color: var(--text-primary); line-height: var(--line-height-relaxed); margin: var(--spacing-8) 0; white-space: pre-wrap; word-break: break-word; }
.sys-param-table { width: 100%; border-collapse: collapse; font-size: 0.8462rem; margin-bottom: var(--spacing-8); }
.sys-param-table th, .sys-param-table td { border-bottom: 1px solid var(--divider-primary); padding: var(--spacing-6); text-align: left; vertical-align: top; color: var(--text-primary); }
.sys-param-table th { background: var(--bg-elevated); font-weight: 600; color: var(--text-secondary); }
.sys-param-table th.col-name { width: 22%; }
.sys-param-table th.col-type { width: 14%; }
.sys-param-table th.col-req { width: 12%; }
.type-txt { color: var(--accent-text); }
.desc-cell { color: var(--text-secondary); word-break: break-word; }
.req-badge { font-size: 0.7692rem; background: var(--status-error-bg); color: var(--status-error-text); border-radius: var(--radius-xs); padding: 1px 5px; }
.opt-badge { font-size: 0.7692rem; background: var(--bg-elevated); color: var(--text-tertiary); border-radius: var(--radius-xs); padding: 1px 5px; }
.sys-none-hint { font-size: 0.8462rem; color: var(--text-tertiary); margin: var(--spacing-8) 0; }
.sys-raw-json { margin-top: var(--spacing-4); }
.sys-raw-json > summary { cursor: pointer; font-size: 0.8462rem; color: var(--text-secondary); padding: var(--spacing-4) 0 var(--spacing-8); user-select: none; }
</style>
