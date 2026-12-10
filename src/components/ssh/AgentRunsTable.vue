<script setup lang="ts">
/**
 * 「运行列表」—— 运维轨迹页的分段之一，一条指令跑完之后从哪里找回它
 * （原 spec 2026-09-30-retire-ai-side-panel R2 的独立页；2026-10-19 并入轨迹页，
 *  不再单占顶栏一栏：追溯这一族在同一页里看，事件流与按 run 汇总的列表是两个视图而不是两个入口）
 *
 * 接的是 `agent_runs` 表：按发起时间倒序，可按状态与 trace 号筛，点开一行读 DB 权威轨迹
 * （复用 AgentFullTrace，不重画一份事件流）。
 *
 * 刻意没有的两列：目标主机、审批方式。`agent_runs` 没存这两样（列清单见
 * client.ts 的 AgentRunRow），凭空画就等于拿"当前设置里的选择"去标历史 ——
 * 运行中改设置会改写过去的外观，那是 run 归因那一轮已经踩过并修掉的串台。
 */
import { computed, ref, watch } from 'vue'
import {
  agentAdminApi,
  toFriendlyMessage,
  type AgentRunRow,
} from '@/api/client'
import AgentFullTrace from '@/components/agent/AgentFullTrace.vue'
import { runStatusLabel } from '@/utils/agent-run-status'
import { formatBackendTs } from '@/utils/format'

const PAGE = 50

const props = defineProps<{
  /** 消息气泡「轨迹」直达的 run 号；挂载时预填筛选并展开该行 */
  focusRunId?: string
  /** 同一个 run 被重复点击时也要重新定位 —— 递增序号驱动 watch */
  focusSeq?: number
  /** 状态筛选（住在 AuditView 页头，筛选条也渲染在那里） */
  statusFilter?: string
  /** trace 筛选（同上；输入/清空都在页头发生） */
  traceFilter?: string
}>()

const emit = defineEmits<{ total: [total: number] }>()

const rows = ref<AgentRunRow[]>([])
const total = ref(0)
const offset = ref(0)
const loading = ref(false)
const error = ref('')
/** 展开详情的行 id；同一时刻只开一条，读起来像表而不是手风琴 */
const expanded = ref('')

/** 状态取值来自后端 `database._TERMINAL_RUN_STATUSES` + 两个在途值，
 *  少列一个就有一类 run 筛不出来；对不上的值这里显示原文，不猜翻译。
 *  表收敛在 src/utils/agent-run-status.ts —— AgentFullTrace 的卡片标签与这里
 *  曾经是两份手抄（S9-13 同族的「各抄一份」形态）。 */
const statusLabel = runStatusLabel

const hasMore = computed(() => offset.value + rows.value.length < total.value)

async function load() {
  const seq = ++loadSeq
  loading.value = true
  error.value = ''
  try {
    const res = await agentAdminApi.listRuns({
      status: props.statusFilter || undefined,
      runId: props.traceFilter?.trim() || undefined,
      limit: PAGE,
      offset: offset.value,
    })
    if (seq !== loadSeq) return
    rows.value = res.items
    total.value = res.total
    // 总数经页头计数条展示（计数条也住在页头）
    emit('total', res.total)
  } catch (e) {
    if (seq !== loadSeq) return
    error.value = toFriendlyMessage(e, '读取运行记录失败')
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

/** 请求序号：连着点筛选/翻页会并发多个请求，慢的那个后到会覆盖新结果（轨迹页同法） */
let loadSeq = 0

function reloadFirst() {
  offset.value = 0
  expanded.value = ''
  void load()
}

// 页头筛选变化 → 重新拉第一页（筛选输入/清空都发生在 AuditView 页头）
watch(() => [props.statusFilter, props.traceFilter], () => {
  reloadFirst()
})

function page(delta: number) {
  const next = offset.value + delta * PAGE
  if (loading.value || next < 0 || (delta > 0 && !hasMore.value)) return
  offset.value = next
  expanded.value = ''
  void load()
}

function toggle(row: AgentRunRow) {
  expanded.value = expanded.value === row.id ? '' : row.id
}

function copyTrace(id: string) {
  navigator.clipboard.writeText(id).then(
    () => { /* 行里就印着整串号，看得见就不用再弹一句 */ },
    () => { error.value = '复制失败，请手动选中 trace 号' },
  )
}

function fmtDuration(ms: number): string {
  if (!ms) return '—'
  if (ms < 1000) return `${ms}ms`
  const s = ms / 1000
  return s < 60 ? `${s.toFixed(1)}s` : `${Math.floor(s / 60)}m${Math.round(s % 60)}s`
}

// 直达：首次挂载没有 focus 时也走这里完成首屏加载。
// seq 变化即重新定位并展开该行；筛选状态的写入（清状态、预填/清空 trace）
// 由宿主页头负责（AuditView 的 focusSeq watch），这里只管展开与加载。
// 双路 reload（页头筛选 watch + 这里）由 loadSeq 去重，不担心重复请求。
watch(() => props.focusSeq, () => {
  expanded.value = props.focusRunId ?? ''
  offset.value = 0
  void load()
}, { immediate: true })

defineExpose({ reloadFirst })
</script>

<template>
  <div class="art">
    <!-- 筛选条已上提至 AuditView 页头（与事件流筛选同一行、随激活分段切换）；
         本组件只剩表格本体，筛选状态经 props 感知 -->
    <p v-if="error" class="art-error">{{ error }}</p>
    <p v-else-if="loading && !rows.length" class="art-hint">读取中…</p>
    <p v-else-if="!rows.length" class="art-hint">
      {{ props.traceFilter || props.statusFilter ? '没有符合条件的运行' : '还没有跑过 Agent 指令' }}
    </p>

    <div v-else class="art-table-wrap">
      <table class="art-table">
        <thead>
          <tr>
            <th>发起时间</th>
            <th>trace</th>
            <th>指令</th>
            <th>状态</th>
            <th title="实际迭代 / 本次发出的上限（上限是自己发的值，不是后端算出来的）">步数</th>
            <th>耗时</th>
            <th>tokens</th>
            <th>成本</th>
            <th>调用</th>
            <th title="收尾时留有已落库的回滚快照，展开行内可发起一键回滚">回滚</th>
          </tr>
        </thead>
        <tbody>
          <template v-for="r in rows" :key="r.id">
            <tr class="row" :class="{ open: expanded === r.id }" @click="toggle(r)">
              <td class="mono">{{ formatBackendTs(r.started_at) }}</td>
              <td>
                <button
                  type="button"
                  class="mono trace-cell"
                  title="点击复制整串 trace 号"
                  @click.stop="copyTrace(r.id)"
                >{{ r.id }}</button>
              </td>
              <td class="task" :title="r.task || ''">{{ r.task || '（没有指令文本）' }}</td>
              <td><span class="st" :class="`st-${r.status}`">{{ statusLabel(r.status) }}</span></td>
              <td class="num">{{ r.iteration }}/{{ r.max_iterations }}</td>
              <td class="num">{{ fmtDuration(r.duration_ms) }}</td>
              <td class="num">{{ r.total_tokens || '—' }}</td>
              <td class="num">{{ r.cost_usd ? `$${r.cost_usd.toFixed(4)}` : '—' }}</td>
              <td class="num">{{ r.tool_call_count }}</td>
              <td class="num">{{ r.undo_recorded ? '✓' : '—' }}</td>
            </tr>
            <tr v-if="expanded === r.id" class="detail">
              <td colspan="10">
                <!-- DB 权威回放：状态流转 + 工具调用时间线（含输出）。
                     消息气泡的「轨迹」就是带 run_id 跳到这里。 -->
                <AgentFullTrace :run-id="r.id" />
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>

    <div v-if="rows.length" class="art-pager">
      <button class="btn" :disabled="loading || offset === 0" @click="page(-1)">上一页</button>
      <span class="art-pager-info mono">
        第 {{ offset + 1 }}–{{ offset + rows.length }} 条 / 共 {{ total }} 条
      </span>
      <button class="btn" :disabled="loading || !hasMore" @click="page(1)">下一页</button>
    </div>
  </div>
</template>

<style scoped>
/* 只用各主题都已有的令牌，且与轨迹页同一份外壳：卡片边距、表头字号、分页条照抄 AuditView */
.art {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  overflow: hidden;
}
/* 筛选条（.art-filters/.art-count）已随上提迁往 AuditView 页头样式 */
.art-error { font-size: 0.9231rem; color: var(--danger-text); padding: var(--spacing-10) var(--spacing-16) }
.art-hint { font-size: 0.9231rem; color: var(--text-tertiary); padding: var(--spacing-14) var(--spacing-16) }
.art-table-wrap {
  flex: 1;
  min-height: 0;
  overflow: auto;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-lg);
  margin: var(--spacing-12) var(--spacing-16) 0;
  background: var(--bg-elevated);
}
.art-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 0.9231rem;
}
.art-table th {
  position: sticky;
  top: 0;
  z-index: 1;
  /* 表头浮在滚动行之上须不透明：实体主题与卡面同值，渐变模式下滚动行不会从表头底下透出 */
  background: var(--bg-elevated-solid);
  text-align: left;
  padding: var(--spacing-8) var(--spacing-10);
  font-size: 0.8462rem;
  text-transform: uppercase;
  letter-spacing: 0.4px;
  color: var(--text-tertiary);
  border-bottom: 1px solid var(--divider-primary);
}
.art-table td {
  padding: var(--spacing-6) var(--spacing-10);
  border-bottom: 1px solid var(--divider-primary);
  color: var(--text-secondary);
  vertical-align: top;
  text-align: left;
}
.art-table .row { cursor: pointer }
.art-table .row:hover td { background: var(--bg-hover) }
.art-table .row.open td { background: var(--bg-active) }
.trace-cell {
  padding: 0;
  border: 0;
  background: none;
  font: inherit;
  color: var(--text-tertiary);
  cursor: pointer;
  text-decoration: underline dotted;
  text-underline-offset: 2px;
}
.trace-cell:hover { color: var(--text-primary) }
.task {
  max-width: 340px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-primary);
  text-align: left;
}
.num { text-align: left; font-family: var(--font-mono); white-space: nowrap }
.st {
  display: inline-block;
  padding: 1px var(--spacing-8);
  border-radius: var(--radius-pill);
  font-size: 0.8462rem;
  border: 1px solid var(--border-default);
  color: var(--text-secondary);
}
.st-completed { color: var(--status-success-text); border-color: var(--status-success-border) }
.st-failed,
.st-max_reached { color: var(--danger-text); border-color: var(--danger-border) }
.st-running,
.st-human_help { color: var(--status-warn-text); background: var(--status-warn-bg) }
.detail td { background: var(--bg-elevated); padding: var(--spacing-4) var(--spacing-10) var(--spacing-10) }
.art-pager {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-12);
  flex-shrink: 0;
  padding: var(--spacing-12) var(--spacing-16);
}
.art-pager-info { font-size: 0.9231rem; color: var(--text-tertiary) }
</style>
