<template>
  <article class="sheet" aria-label="画布">
    <div class="sheet-inner">
      <input
        v-model="title"
        class="doc-title"
        type="text"
        placeholder="给这张画布起个名字"
        aria-label="画布标题"
        @input="markDirty"
      />

      <div class="meta">
        <span>创建 {{ created }}</span>
        <span>{{ nodes.length }} 张卡片</span>
        <span class="status" role="status" aria-live="polite">{{ statusText }}</span>
        <button type="button" class="meta-link danger" :disabled="busy" @click="onDelete">删除画布</button>
      </div>

      <p class="hint">画布不进检索：卡片是随手记，不是已经验证过的结论。</p>

      <div ref="boardRef" class="canvas">
        <div
          v-for="node in nodes"
          :key="node.id"
          class="node"
          :class="{ 'is-drag': draggingId === node.id }"
          :data-tone="node.tone"
          :style="{ left: `${node.x}px`, top: `${node.y}px` }"
        >
          <div class="bar" @pointerdown="onGrab($event, node)">
            <svg viewBox="0 0 16 16" aria-hidden="true">
              <path d="M5 5h.01M8 5h.01M11 5h.01M5 8h.01M8 8h.01M11 8h.01" />
            </svg>
            <button type="button" aria-label="删除这张卡片" @click.stop="removeNode(node.id)">×</button>
          </div>
          <div
            class="txt"
            contenteditable="true"
            spellcheck="false"
            role="textbox"
            aria-label="卡片内容"
            @input="onEdit(node, $event)"
          >{{ node.text }}</div>
        </div>
        <button type="button" class="add-node" @click="addNode">＋ 卡片</button>
      </div>
    </div>
  </article>
</template>

<script setup lang="ts">
/**
 * 画布：一张没有横格的白纸，卡片可以拖。
 *
 * 与笺的分工：笺是「写」，画布是「摆」——卡片是还没成结论的碎片，
 * 所以它不进切片、不进向量、不进检索（后端也不投 job）。
 */
import { computed, onUnmounted, ref, watch } from 'vue'
import type { KnowledgeCanvasNode } from '@/api/knowledge-org'
import { useKnowledgeOrgStore } from '@/stores/knowledge-org'
import { useConfirm } from '@/composables/useConfirm'

const props = defineProps<{ canvasId: string }>()

const emit = defineEmits<{ deleted: [id: string] }>()

const org = useKnowledgeOrgStore()
const { confirm } = useConfirm()

const boardRef = ref<HTMLElement | null>(null)
const title = ref('')
const nodes = ref<KnowledgeCanvasNode[]>([])
const statusText = ref('')
const busy = ref(false)
const draggingId = ref('')
let saveTimer: ReturnType<typeof setTimeout> | undefined
/** 防抖窗口内有没有未落盘的改动（切画布前要补存） */
let pending = false

const created = computed(() => org.currentCanvas?.created_at?.slice(0, 10) ?? '—')

function sync(): void {
  const canvas = org.currentCanvas
  if (!canvas || canvas.id !== props.canvasId) return
  title.value = canvas.title
  nodes.value = canvas.nodes.map(n => ({ ...n }))
  pending = false
  statusText.value = '已保存'
}

function markDirty(): void {
  pending = true
  statusText.value = '正在保存…'
  clearTimeout(saveTimer)
  saveTimer = setTimeout(() => { void saveNow() }, 900)
}

async function saveNow(): Promise<void> {
  clearTimeout(saveTimer)
  const trimmed = title.value.trim()
  if (!trimmed) {
    statusText.value = '标题不能为空'
    return
  }
  busy.value = true
  const ok = await org.saveCanvas(props.canvasId, { title: trimmed, nodes: nodes.value })
  busy.value = false
  pending = false
  statusText.value = ok ? '已保存' : (org.error || '保存失败')
}

function addNode(): void {
  const n = nodes.value.length
  nodes.value = [
    ...nodes.value,
    { id: `k${Date.now()}`, x: 24 + (n % 5) * 28, y: 24 + (n % 5) * 24, text: '' },
  ]
  markDirty()
}

function removeNode(id: string): void {
  nodes.value = nodes.value.filter(n => n.id !== id)
  markDirty()
}

function onEdit(node: KnowledgeCanvasNode, e: Event): void {
  node.text = (e.target as HTMLElement).textContent ?? ''
  markDirty()
}

/** 拖卡片：只认顶部横条，文字区照常能点进去改 */
function onGrab(e: PointerEvent, node: KnowledgeCanvasNode): void {
  if ((e.target as HTMLElement).closest('button')) return
  const el = e.currentTarget as HTMLElement
  const card = el.closest('.node') as HTMLElement | null
  const board = boardRef.value
  if (!card || !board) return
  const box = board.getBoundingClientRect()
  const rect = card.getBoundingClientRect()
  const dx = e.clientX - rect.left
  const dy = e.clientY - rect.top
  draggingId.value = node.id
  el.setPointerCapture(e.pointerId)

  const move = (ev: PointerEvent): void => {
    const x = Math.max(0, Math.min(ev.clientX - box.left - dx, box.width - card.offsetWidth))
    const y = Math.max(0, Math.min(ev.clientY - box.top - dy, box.height - card.offsetHeight))
    node.x = Math.round(x)
    node.y = Math.round(y)
  }
  const up = (): void => {
    draggingId.value = ''
    el.removeEventListener('pointermove', move)
    el.removeEventListener('pointerup', up)
    el.removeEventListener('pointercancel', up)
    markDirty()
  }
  el.addEventListener('pointermove', move)
  el.addEventListener('pointerup', up)
  el.addEventListener('pointercancel', up)
  e.preventDefault()
}

async function onDelete(): Promise<void> {
  const ok = await confirm({
    title: '删除画布',
    message: `确定删除「${title.value}」？画布上的卡片会一起删掉。`,
    confirmText: '删除',
    danger: true,
  })
  if (!ok) return
  busy.value = true
  const done = await org.deleteCanvas(props.canvasId)
  busy.value = false
  if (done) emit('deleted', props.canvasId)
}

watch(() => props.canvasId, async (id, oldId) => {
  clearTimeout(saveTimer)
  // 防抖窗口内切走：把没存上的改动补存到旧画布
  if (oldId && oldId !== id && pending && title.value.trim()) {
    await org.saveCanvas(oldId, { title: title.value.trim(), nodes: nodes.value })
    pending = false
  }
  statusText.value = ''
  if (!id) return
  await org.loadCanvas(id)
  sync()
}, { immediate: true })

onUnmounted(() => {
  clearTimeout(saveTimer)
  // 页面卸载前的最后一枪（fire-and-forget）
  if (pending && props.canvasId && title.value.trim()) {
    void org.saveCanvas(props.canvasId, { title: title.value.trim(), nodes: nodes.value })
    pending = false
  }
})
</script>

<style scoped>
.sheet {
  --line-x: 3.5rem;
  position: relative;
  width: min(46rem, 100%);
  min-height: calc(100% - 6rem);
  margin: var(--spacing-16) 0 var(--spacing-24) clamp(var(--spacing-16), 4vw, var(--spacing-32));
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
}
.sheet::before,
.sheet::after {
  content: '';
  position: absolute;
  top: 0;
  bottom: 0;
  width: 1px;
  pointer-events: none;
}
.sheet::before { left: var(--line-x); background: color-mix(in srgb, var(--kb-zhu) 60%, transparent); }
.sheet::after { left: calc(var(--line-x) + 4px); background: color-mix(in srgb, var(--kb-zhu) 28%, transparent); }

.sheet-inner { padding: var(--spacing-24) clamp(var(--spacing-16), 5%, var(--spacing-24)) var(--spacing-24) 5.5rem; }

.doc-title {
  width: 100%;
  padding: 0;
  background: transparent;
  border: none;
  color: var(--text-primary);
  font: 700 clamp(1.625rem, 3.4vw, 2.125rem) / 1.3 var(--kb-font-kai);
  letter-spacing: 0.01em;
}
.doc-title::placeholder { color: var(--text-tertiary); }
.doc-title:focus-visible { outline: none; }

.meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--spacing-8);
  margin-top: var(--spacing-10);
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}
.meta .status { min-width: 4.5em; }
.meta-link { margin-left: auto; font-size: 0.7692rem; color: var(--text-tertiary); }
.meta-link:hover { color: var(--danger-text); }

.hint {
  margin: var(--spacing-8) 0 0;
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}

.canvas {
  position: relative;
  min-height: calc(var(--kb-row) * 12);
  margin-top: var(--spacing-12);
  background-color: var(--bg-base);
  background-image: radial-gradient(circle, var(--border-default) 1px, transparent 1.2px);
  background-size: 17px 17px;
  background-position: -1px -1px;
  border: 1px solid var(--border-subtle);
  overflow: hidden;
}

.node {
  position: absolute;
  width: 11.5rem;
  padding: 0 var(--spacing-8) var(--spacing-8);
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-left: 2px solid var(--kb-zhu);
  border-radius: var(--radius-xs);
  box-shadow: var(--shadow-sm);
  color: var(--text-primary);
  font: 400 0.9231rem / 1.6 var(--kb-font-kai);
}
.node[data-tone='teng'] { border-left-color: var(--kb-teng); }
.node.is-drag { box-shadow: var(--shadow-lg); z-index: 2; }

.node .bar {
  display: flex;
  align-items: center;
  gap: var(--spacing-4);
  margin: 0 calc(var(--spacing-8) * -1) var(--spacing-4);
  padding: var(--spacing-4) var(--spacing-6);
  color: var(--text-tertiary);
  cursor: grab;
  touch-action: none;
}
.node.is-drag .bar { cursor: grabbing; }
.node .bar svg {
  width: 0.875rem;
  height: 0.875rem;
  stroke: currentColor;
  fill: none;
  stroke-width: 1.4;
  stroke-linecap: round;
}
.node .bar button {
  margin-left: auto;
  width: 1rem;
  height: 1rem;
  font-size: 0.8462rem;
  line-height: 1;
  color: var(--text-tertiary);
  border-radius: var(--radius-xs);
}
.node .bar button:hover { color: var(--danger-text); }

.node .txt {
  min-height: 1.6em;
  outline: none;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.node .txt:empty::before {
  content: '写点字…';
  color: var(--text-tertiary);
}

.add-node {
  position: absolute;
  right: var(--spacing-8);
  bottom: var(--spacing-8);
  padding: var(--spacing-4) var(--spacing-8);
  font-size: 0.7692rem;
  color: var(--text-secondary);
  background: var(--bg-elevated);
  border: 1px dashed var(--border-default);
  border-radius: var(--radius-xs);
}
.add-node:hover { color: var(--kb-zhu); border-color: var(--kb-zhu); }
</style>
