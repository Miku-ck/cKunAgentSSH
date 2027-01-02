<template>
  <div class="trp-root">
    <div v-if="!traceId" class="trp-empty">选择左侧一条运行轨迹查看反思</div>
    <div v-else-if="loading" class="trp-empty">正在加载反思…</div>
    <div v-else class="trp-scroll">
      <div class="trp-bar">
        <div class="trp-bar-info">
          <template v-if="data">
            <span class="trp-score" :class="scoreTone">{{ scoreText }}</span>
            <span class="trp-meta">{{ data.engine_version }} · {{ data.status || '—' }}</span>
            <span v-if="data.reflected_at" class="trp-meta">· {{ formatTime(data.reflected_at) }}</span>
            <span v-if="data.model" class="trp-meta">· {{ data.model }}</span>
          </template>
          <span v-else-if="notGenerated" class="trp-meta">该轨迹尚未生成反思</span>
        </div>
        <button
          type="button" class="tw-btn tw-btn-sm" :disabled="generating"
          @click="generate"
        >{{ generating ? '反思中…' : (data ? '重新反思' : '生成反思') }}</button>
      </div>
      <div v-if="error" class="trp-err">{{ error }}</div>

      <template v-if="data">
        <section v-if="data.l1" class="trp-card">
          <div class="trp-card-title">L1 规则评估</div>
          <div class="trp-dims">
            <div v-for="d in dims" :key="d.label" class="trp-dim">
              <span class="trp-dim-label">{{ d.label }}</span>
              <span class="trp-dim-val">{{ d.value }}</span>
            </div>
          </div>
          <div v-if="data.l1.summary" class="trp-text">{{ data.l1.summary }}</div>
          <div v-if="findings.length" class="trp-block">
            <div class="trp-sub">证据化发现（{{ findings.length }}）</div>
            <div v-for="(f, i) in findings" :key="f.code + i" class="trp-finding">
              <div class="trp-finding-head">
                <span class="trp-sev" :class="severityClass(f.severity)">{{ f.severity || 'info' }}</span>
                <span class="trp-finding-code">{{ codeLabel(f.code) }}</span>
                <span class="trp-finding-msg">{{ f.message || '' }}</span>
              </div>
              <div v-if="f.evidence_span_ids?.length" class="trp-evidence">
                <button
                  v-for="sid in f.evidence_span_ids" :key="sid" type="button"
                  class="trp-span-chip" :class="{ active: sid === selectedSpanId }"
                  :disabled="!hasSpan(sid)"
                  :title="hasSpan(sid) ? '定位到该 Span' : '该 Span 不在当前轨迹中'"
                  @click="selectSpan(sid)"
                >{{ shortSpan(sid) }}</button>
              </div>
            </div>
          </div>
          <div v-if="data.l1.insights?.length" class="trp-block">
            <div class="trp-sub">洞察</div>
            <ul class="trp-list"><li v-for="(t, i) in data.l1.insights" :key="i">{{ t }}</li></ul>
          </div>
          <div v-if="data.l1.suggestions?.length" class="trp-block">
            <div class="trp-sub">建议</div>
            <ul class="trp-list"><li v-for="(t, i) in data.l1.suggestions" :key="i">{{ t }}</li></ul>
          </div>
        </section>

        <section class="trp-card">
          <div class="trp-card-title">
            L2 结构化反思
            <span v-if="data.l2" class="trp-conf">置信度 {{ pct(data.l2.confidence) }}</span>
            <span v-else-if="data.l2_skipped_reason" class="trp-meta">（未生成：{{ skipReason(data.l2_skipped_reason) }}）</span>
          </div>
          <template v-if="data.l2">
            <div v-if="data.l2.summary" class="trp-text">{{ data.l2.summary }}</div>
            <div v-if="data.l2.what_went_well?.length" class="trp-block">
              <div class="trp-sub">做得好</div>
              <ul class="trp-list"><li v-for="(t, i) in data.l2.what_went_well" :key="i">{{ t }}</li></ul>
            </div>
            <div v-if="data.l2.what_went_wrong?.length" class="trp-block">
              <div class="trp-sub">问题与根因</div>
              <div v-for="(w, i) in data.l2.what_went_wrong" :key="i" class="trp-wrong">
                <div class="trp-wrong-text">{{ w.root_cause }}</div>
                <div v-if="w.evidence_span_ids?.length" class="trp-evidence">
                  <button
                    v-for="sid in w.evidence_span_ids" :key="sid" type="button"
                    class="trp-span-chip" :class="{ active: sid === selectedSpanId }"
                    :disabled="!hasSpan(sid)"
                    :title="hasSpan(sid) ? '定位到该 Span' : '该 Span 不在当前轨迹中'"
                    @click="selectSpan(sid)"
                  >{{ shortSpan(sid) }}</button>
                </div>
              </div>
            </div>
            <div v-if="data.l2.lessons?.length" class="trp-block">
              <div class="trp-sub">可复用经验{{ data.memory_written ? '（已沉淀为记忆）' : '' }}</div>
              <ul class="trp-list"><li v-for="(t, i) in data.l2.lessons" :key="i">{{ t }}</li></ul>
            </div>
            <div v-if="data.l2.suggestions?.length" class="trp-block">
              <div class="trp-sub">改进建议</div>
              <ul class="trp-list"><li v-for="(t, i) in data.l2.suggestions" :key="i">{{ t }}</li></ul>
            </div>
            <div v-if="data.l2.dropped_evidence_ids?.length" class="trp-block">
              <div class="trp-sub">已剔除的无效证据引用</div>
              <div class="trp-evidence">
                <span v-for="sid in data.l2.dropped_evidence_ids" :key="sid" class="trp-span-chip invalid">{{ shortSpan(sid) }}</span>
              </div>
            </div>
          </template>
          <div v-else class="trp-muted">
            当前状态未触发 L2 LLM 反思（失败 / 达到上限 / 人工差评 / 手动触发时会生成），可点击右上角「生成反思」强制触发。
          </div>
        </section>
      </template>

      <div v-else-if="notGenerated && !error" class="trp-empty-inline">
        尚未生成轨迹反思。可点击右上角「生成反思」手动触发（L1 规则 + L2 LLM）。
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ApiError, toFriendlyMessage } from '@/api/client'
import { traceApi, type TraceReflection, type TraceReflectionFinding, type TraceSpan } from '@/api/trace'

const props = defineProps<{
  traceId: string
  spans: TraceSpan[]
  selectedSpanId: string
}>()
const emit = defineEmits<{ selectSpan: [spanId: string] }>()

const data = ref<TraceReflection | null>(null)
const loading = ref(false)
const generating = ref(false)
const notGenerated = ref(false)
const error = ref('')
let loadSeq = 0

const CODE_LABELS: Record<string, string> = {
  low_efficiency: '效率偏低',
  tool_failure: '工具失败',
  tool_loop: '工具循环',
  safety_blocked: '安全拦截',
  safety_recovered: '安全恢复',
  max_reached: '达到迭代上限',
  run_failed: '运行失败',
  direct_answer: '直接回答',
  frequent_tool: '高频工具',
  cost_high: '成本偏高',
  state_anomaly: '状态异常',
}
const SKIP_REASONS: Record<string, string> = {
  not_triggered: '当前状态未触发',
  disabled: '轨迹反思已关闭',
  no_llm_config: '未配置模型',
  invalid_output: '模型输出无效',
  llm_error: '模型调用失败（已保留 L1）',
}

const findings = computed<TraceReflectionFinding[]>(() => data.value?.l1?.findings || [])
const dims = computed(() => {
  const l1 = data.value?.l1
  if (!l1) return []
  return [
    { label: '效率', value: fmtNum(l1.efficiency) },
    { label: '鲁棒性', value: fmtNum(l1.robustness) },
    { label: '安全', value: fmtNum(l1.safety) },
    { label: '完成度', value: fmtNum(l1.completion) },
    { label: '成本', value: fmtNum(l1.cost) },
  ]
})
const scoreText = computed(() => {
  const s = data.value?.score ?? data.value?.l1?.score
  return typeof s === 'number' ? `综合 ${(s * 100).toFixed(0)}` : '—'
})
const scoreTone = computed(() => {
  const s = data.value?.score ?? data.value?.l1?.score
  if (typeof s !== 'number') return ''
  return s >= 0.75 ? 'good' : s >= 0.5 ? 'mid' : 'bad'
})

function fmtNum(v: number | null | undefined): string {
  return typeof v === 'number' ? v.toFixed(2) : '—'
}
function pct(v: number | null | undefined): string {
  return typeof v === 'number' ? `${Math.round(v * 100)}%` : '—'
}
function codeLabel(code: string): string {
  return CODE_LABELS[code] || code
}
function skipReason(r: string): string {
  return SKIP_REASONS[r] || r
}
function severityClass(sev?: string): string {
  if (sev === 'error' || sev === 'high') return 'sev-high'
  if (sev === 'warning' || sev === 'warn' || sev === 'medium') return 'sev-mid'
  return 'sev-low'
}
function hasSpan(spanId: string): boolean {
  return props.spans.some(s => s.span_id === spanId)
}
function selectSpan(spanId: string) {
  if (hasSpan(spanId)) emit('selectSpan', spanId)
}
function shortSpan(spanId: string): string {
  return spanId.length > 14 ? `${spanId.slice(0, 6)}…${spanId.slice(-4)}` : spanId
}
function formatTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const p = (n: number) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

async function load(traceId: string) {
  const seq = ++loadSeq
  error.value = ''
  notGenerated.value = false
  data.value = null
  if (!traceId) return
  loading.value = true
  try {
    const res = await traceApi.getReflection(traceId)
    if (seq !== loadSeq) return
    data.value = res
  } catch (e) {
    if (seq !== loadSeq) return
    if (e instanceof ApiError && e.status === 404) {
      notGenerated.value = true
    } else {
      error.value = toFriendlyMessage(e, '加载轨迹反思失败')
    }
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

async function generate() {
  if (!props.traceId || generating.value) return
  generating.value = true
  error.value = ''
  try {
    const res = await traceApi.reflect(props.traceId)
    if (props.traceId) {
      data.value = res
      notGenerated.value = false
    }
  } catch (e) {
    error.value = toFriendlyMessage(e, '生成轨迹反思失败')
  } finally {
    generating.value = false
  }
}

watch(() => props.traceId, (id) => { load(id) }, { immediate: true })
</script>

<style scoped>
.trp-root { flex: 1; min-height: 0; display: flex; flex-direction: column; overflow: hidden; }
.trp-scroll { flex: 1; overflow-y: auto; padding: var(--spacing-12) var(--padding); display: flex; flex-direction: column; gap: var(--spacing-10); }
.trp-empty, .trp-empty-inline { padding: var(--spacing-24) var(--spacing-16); text-align: center; color: var(--text-tertiary); font-size: 0.9231rem; }
.trp-bar { display: flex; align-items: center; gap: var(--spacing-10); flex-wrap: wrap; }
.trp-bar-info { display: flex; align-items: center; gap: var(--spacing-8); flex-wrap: wrap; min-width: 0; }
.trp-bar .tw-btn { margin-left: auto; }
.trp-score { font-family: var(--font-mono); font-weight: 600; font-size: 1rem; padding: 2px var(--spacing-8); border-radius: var(--radius-md); background: var(--bg-input); color: var(--text-primary); }
.trp-score.good { color: var(--status-success-text); }
.trp-score.mid { color: var(--accent-yellow); }
.trp-score.bad { color: var(--danger-text); }
.trp-meta { font-size: 0.8462rem; color: var(--text-tertiary); }
.trp-err { color: var(--danger-text); font-size: 0.9231rem; padding: var(--spacing-4) 0; }
.trp-card { background: var(--bg-input); border: 1px solid var(--border-subtle); border-radius: var(--radius-lg); padding: var(--spacing-12); display: flex; flex-direction: column; gap: var(--spacing-8); }
.trp-card-title { font-weight: 600; font-size: 0.9231rem; color: var(--text-primary); display: flex; align-items: center; gap: var(--spacing-8); flex-wrap: wrap; }
.trp-conf { font-weight: 400; font-size: 0.8462rem; color: var(--text-tertiary); font-family: var(--font-mono); }
.trp-dims { display: grid; grid-template-columns: repeat(auto-fit, minmax(92px, 1fr)); gap: var(--spacing-6); }
.trp-dim { display: flex; flex-direction: column; gap: 2px; background: var(--bg-elevated); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: var(--spacing-4) var(--spacing-8); }
.trp-dim-label { font-size: 0.7692rem; color: var(--text-tertiary); }
.trp-dim-val { font-family: var(--font-mono); font-size: 0.9231rem; color: var(--text-primary); }
.trp-text { font-size: 0.9231rem; color: var(--text-secondary); line-height: var(--line-height-snug); white-space: pre-wrap; word-break: break-word; }
.trp-block { display: flex; flex-direction: column; gap: var(--spacing-4); }
.trp-sub { font-size: 0.8462rem; font-weight: 600; color: var(--text-tertiary); }
.trp-list { margin: 0; padding-left: var(--spacing-16); color: var(--text-secondary); font-size: 0.9231rem; line-height: var(--line-height-snug); display: flex; flex-direction: column; gap: 2px; }
.trp-finding { background: var(--bg-elevated); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: var(--spacing-6) var(--spacing-8); display: flex; flex-direction: column; gap: var(--spacing-4); }
.trp-finding-head { display: flex; align-items: center; gap: var(--spacing-6); flex-wrap: wrap; }
.trp-sev { font-size: 0.7692rem; padding: 0 5px; border-radius: var(--radius-xs); background: var(--bg-input); color: var(--text-secondary); }
.trp-sev.sev-high { background: var(--status-error-bg); color: var(--status-error-text); }
.trp-sev.sev-mid { background: var(--status-tag-bg); color: var(--status-info-text); }
.trp-finding-code { font-size: 0.8462rem; font-weight: 600; color: var(--text-primary); }
.trp-finding-msg { font-size: 0.8462rem; color: var(--text-secondary); word-break: break-word; }
.trp-evidence { display: flex; flex-wrap: wrap; gap: var(--spacing-4); }
.trp-span-chip { border: 1px solid var(--border-subtle); background: var(--bg-input); color: var(--accent-text); border-radius: var(--radius-sm); padding: 1px var(--spacing-6); font-size: 0.7692rem; font-family: var(--font-mono); cursor: pointer; }
.trp-span-chip:hover:not(:disabled) { border-color: var(--accent-primary); }
.trp-span-chip.active { border-color: var(--accent-primary); background: var(--bg-active); font-weight: 600; }
.trp-span-chip:disabled { color: var(--text-tertiary); cursor: default; }
.trp-span-chip.invalid { color: var(--text-tertiary); text-decoration: line-through; cursor: default; }
.trp-wrong { display: flex; flex-direction: column; gap: var(--spacing-4); padding: var(--spacing-4) 0; }
.trp-wrong-text { font-size: 0.9231rem; color: var(--text-secondary); }
.trp-muted { font-size: 0.8462rem; color: var(--text-tertiary); line-height: var(--line-height-snug); }
</style>
