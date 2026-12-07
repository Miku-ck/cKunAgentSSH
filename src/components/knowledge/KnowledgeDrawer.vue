<template>
  <aside class="kbd" :class="{ open }" aria-label="笔记列表">
    <div class="kbd-head">
      <div class="brand">
        <span class="brand-mark" aria-hidden="true"></span>
        <h2 class="brand-name">知识库</h2>
        <span class="brand-count">{{ totalLabel }}</span>
        <button
          ref="plusRef"
          type="button"
          class="btn-plus"
          aria-label="新建"
          aria-haspopup="menu"
          :aria-expanded="menuOpen"
          @click="menuOpen = !menuOpen"
        >
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3.5v9M3.5 8h9" /></svg>
        </button>
      </div>
      <input
        class="kbd-search"
        type="search"
        :value="store.filters.q"
        placeholder="搜索标题或正文"
        aria-label="搜索笔记"
        @input="onQuery"
      />
    </div>

    <ul class="cards" @dragover.prevent="onDragOverLoose" @drop.prevent="onDropLoose">
      <li
        v-for="item in looseItems"
        :key="item.id"
        draggable="true"
        @dragstart="onDragStart($event, item)"
        @dragend="onDragEnd"
      >
        <button
          type="button"
          class="card"
          :aria-current="isActive(item)"
          :data-ai="item.ai ? '1' : undefined"
          :title="item.title"
          @click="emit('select', item.id, item.kind)"
        >
          <span class="spine" aria-hidden="true"></span>
          <span class="card-title">{{ item.title }}</span>
          <span class="card-count">{{ item.count }}</span>
        </button>
      </li>

      <li
        v-for="folder in visibleFolders"
        :key="folder.id"
        class="folder"
        :data-open="folder.open ? 1 : 0"
      >
        <div
          class="folder-head"
          :class="{ 'is-drop': dropFolderId === folder.id }"
          role="button"
          tabindex="0"
          :aria-expanded="folder.open ? 'true' : 'false'"
          :aria-label="`文件夹 ${folder.name}`"
          @click="onToggleFolder(folder)"
          @keydown.enter.prevent="onToggleFolder(folder)"
          @keydown.space.prevent="onToggleFolder(folder)"
          @dragover.prevent="onDragOver($event, folder.id)"
          @dragleave="onDragLeave"
          @drop.prevent="onDrop($event, folder.id)"
        >
          <span class="tw" aria-hidden="true">
            <svg viewBox="0 0 16 16"><path d="M4 6l4 4 4-4" /></svg>
          </span>
          <span class="name" :title="folder.name">{{ folder.name }}</span>
          <span class="n">{{ folder.doc_count + folder.canvas_count }}</span>
          <button
            type="button"
            class="x"
            :aria-label="`删除文件夹 ${folder.name}`"
            @click.stop="onDeleteFolder(folder)"
          >×</button>
        </div>
        <ul v-if="folder.open" class="folder-cards">
          <li
            v-for="item in itemsOf(folder.id)"
            :key="item.id"
            draggable="true"
            @dragstart="onDragStart($event, item)"
            @dragend="onDragEnd"
          >
            <button
              type="button"
              class="card"
              :aria-current="isActive(item)"
              :data-ai="item.ai ? '1' : undefined"
              :title="item.title"
              @click="emit('select', item.id, item.kind)"
            >
              <span class="spine" aria-hidden="true"></span>
              <span class="card-title">{{ item.title }}</span>
              <span class="card-count">{{ item.count }}</span>
            </button>
          </li>
          <li v-if="!itemsOf(folder.id).length" class="folder-empty">空文件夹，把笔记拖进来</li>
        </ul>
      </li>

      <li v-if="!looseItems.length && !visibleFolders.length" class="cards-empty">
        {{ emptyText }}
      </li>
    </ul>

    <KnowledgeNewMenu
      :open="menuOpen"
      :anchor="plusRef"
      @pick="onPick"
      @close="menuOpen = false"
    />
  </aside>
</template>

<script setup lang="ts">
/**
 * 知识库左侧「卡片盒」：每条笔记是一张带脊的卡片，当前那张向右抽出、脊变朱丝；
 * AI 抽取出来的（source_type='session'）脊是藤紫 —— 脊的颜色是信息，不是装饰。
 */
import { computed, onUnmounted, ref } from 'vue'
import { useKnowledgeStore } from '@/stores/knowledge'
import { useKnowledgeOrgStore } from '@/stores/knowledge-org'
import { useConfirm } from '@/composables/useConfirm'
import KnowledgeNewMenu, { type NewKind } from './KnowledgeNewMenu.vue'

export type ItemKind = 'doc' | 'canvas'

interface CardItem {
  id: string
  kind: ItemKind
  title: string
  count: number
  ai: boolean
  folderId: string | null
}

const props = defineProps<{
  activeId: string
  activeKind: ItemKind
  /** 窄屏抽屉是否展开（宽屏恒展开，样式里用媒体查询收口） */
  open: boolean
}>()

const emit = defineEmits<{
  select: [id: string, kind: ItemKind]
  create: [kind: NewKind]
}>()

const store = useKnowledgeStore()
const org = useKnowledgeOrgStore()
const { confirm } = useConfirm()

const plusRef = ref<HTMLElement | null>(null)
const menuOpen = ref(false)
const dragging = ref<CardItem | null>(null)
const dropFolderId = ref('')

const query = computed(() => store.filters.q.trim())

const items = computed<CardItem[]>(() => {
  const docs: CardItem[] = store.docs.map(d => ({
    id: d.id,
    kind: 'doc' as const,
    title: d.title || '未命名文档',
    count: d.chunk_count,
    ai: d.source_type === 'session',
    folderId: org.docFolders[d.id] ?? null,
  }))
  const canvases: CardItem[] = org.canvases
    .filter(c => !query.value || c.title.toLowerCase().includes(query.value.toLowerCase()))
    .map(c => ({
      id: c.id,
      kind: 'canvas' as const,
      title: c.title || '未命名画布',
      count: c.node_count,
      ai: false,
      folderId: c.folder_id,
    }))
  return [...docs, ...canvases]
})

const looseItems = computed(() => items.value.filter(i => !i.folderId))

const visibleFolders = computed(() =>
  org.folders.filter(f => !query.value || itemsOf(f.id).length > 0),
)

const totalLabel = computed(() => {
  const n = items.value.length
  return query.value ? `${n} / ${store.docsTotal + org.canvases.length} 条` : `${n} 条`
})

const emptyText = computed(() => {
  if (store.loading) return '正在加载…'
  if (query.value) return `没有笔记匹配「${query.value}」`
  if (store.roleScope === 'none') return '该角色不读知识库，所以这里没有笔记'
  return '知识库还没有笔记，点右上角的「＋」建一条'
})

function itemsOf(folderId: string): CardItem[] {
  return items.value.filter(i => i.folderId === folderId)
}

function isActive(item: CardItem): 'true' | undefined {
  return item.id === props.activeId && item.kind === props.activeKind ? 'true' : undefined
}

let queryTimer: ReturnType<typeof setTimeout> | undefined

/** 搜索即时化：input 触发 + 250ms 防抖（原来要按回车才搜，可用性差） */
function onQuery(e: Event): void {
  const value = (e.target as HTMLInputElement).value
  clearTimeout(queryTimer)
  queryTimer = setTimeout(() => { void store.setFilters({ q: value }) }, 250)
}

onUnmounted(() => clearTimeout(queryTimer))

function onPick(kind: NewKind): void {
  menuOpen.value = false
  emit('create', kind)
}

async function onToggleFolder(folder: { id: string; open: number }): Promise<void> {
  await org.toggleFolder(folder.id, !folder.open)
}

async function onDeleteFolder(folder: { id: string; name: string }): Promise<void> {
  const ok = await confirm({
    title: '删除文件夹',
    message: `确定删除「${folder.name}」？里面的笔记会回到顶层，不会被删除。`,
    confirmText: '删除',
    danger: true,
  })
  if (ok) await org.deleteFolder(folder.id)
}

// ── 拖拽：把卡片拖进文件夹 / 拖回顶层 ──

function onDragStart(e: DragEvent, item: CardItem): void {
  dragging.value = item
  e.dataTransfer?.setData('text/plain', item.id)
  if (e.dataTransfer) e.dataTransfer.effectAllowed = 'move'
}

function onDragEnd(): void {
  dragging.value = null
  dropFolderId.value = ''
}

function onDragOver(e: DragEvent, folderId: string): void {
  if (!dragging.value) return
  dropFolderId.value = folderId
  if (e.dataTransfer) e.dataTransfer.dropEffect = 'move'
}

function onDragLeave(): void {
  dropFolderId.value = ''
}

async function onDrop(e: DragEvent, folderId: string): Promise<void> {
  const item = dragging.value
  dragging.value = null
  dropFolderId.value = ''
  if (!item || item.folderId === folderId) return
  if (item.kind === 'doc') await org.fileDoc(item.id, folderId)
  else await org.fileCanvas(item.id, folderId)
  e.stopPropagation()
}

function onDragOverLoose(e: DragEvent): void {
  if (!dragging.value) return
  if (e.dataTransfer) e.dataTransfer.dropEffect = 'move'
}

/** 拖到列表空白处 = 移回顶层（文件夹头自己 stopPropagation，不会走到这里） */
async function onDropLoose(): Promise<void> {
  const item = dragging.value
  dragging.value = null
  dropFolderId.value = ''
  if (!item || !item.folderId) return
  if (item.kind === 'doc') await org.fileDoc(item.id, null)
  else await org.fileCanvas(item.id, null)
}
</script>

<style scoped>
.kbd {
  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
  overflow: hidden;
  background: var(--bg-base);
  border-right: 1px solid var(--border-subtle);
}

.kbd-head { padding: var(--spacing-16) var(--spacing-12) var(--spacing-8); }

.brand {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  margin-bottom: var(--spacing-12);
}

/* 朱丝栏的缩影：一根朱线 + 三道横格 */
.brand-mark {
  position: relative;
  flex: none;
  width: 0.875rem;
  height: 1.125rem;
}
.brand-mark::before {
  content: '';
  position: absolute;
  left: 0;
  top: 0;
  bottom: 0;
  width: 2px;
  background: var(--kb-zhu);
}
.brand-mark::after {
  content: '';
  position: absolute;
  left: 5px;
  right: 0;
  top: 0;
  bottom: 0;
  background:
    linear-gradient(var(--border-default), var(--border-default)) 0 20% / 100% 1px no-repeat,
    linear-gradient(var(--border-default), var(--border-default)) 0 60% / 100% 1px no-repeat,
    linear-gradient(var(--border-default), var(--border-default)) 0 100% / 100% 1px no-repeat;
}

.brand-name {
  margin: 0;
  font-size: 1.0769rem;
  font-weight: 600;
  color: var(--text-primary);
}

.brand-count {
  margin-left: auto;
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}

.btn-plus {
  display: flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 1.75rem;
  height: 1.75rem;
  color: var(--text-primary);
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xs);
  transition: border-color var(--transition-fast), color var(--transition-fast);
}
.btn-plus:hover,
.btn-plus[aria-expanded='true'] { border-color: var(--kb-zhu); color: var(--kb-zhu); }
.btn-plus svg {
  width: 0.875rem;
  height: 0.875rem;
  stroke: currentColor;
  fill: none;
  stroke-width: 1.5;
  stroke-linecap: round;
}

.kbd-search {
  width: 100%;
  height: var(--control-h-sm);
  padding: 0 var(--spacing-8);
  background: var(--bg-input);
  border: 1px solid var(--border-input);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font-family: var(--font-sans);
  font-size: 0.9231rem;
}
.kbd-search:focus-visible { border-color: var(--accent-primary); }

.cards {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  /* 当前卡片要向右抽出 10px：x 轴必须藏掉，右侧预留 10px 让它抽出来也不被裁；
     不预留的话 translateX 会撑出横向滚动条（overflow-y:auto 会把 x 轴升成 auto） */
  overflow-x: hidden;
  margin: 0;
  padding: var(--spacing-4) 10px var(--spacing-4) 0;
  list-style: none;
}
.cards li { margin: 0; }
.cards li[draggable='true'] { cursor: grab; }

.card {
  display: flex;
  align-items: baseline;
  gap: var(--spacing-8);
  width: 100%;
  padding: var(--spacing-8) var(--spacing-12) var(--spacing-8) 0;
  text-align: left;
  border-radius: var(--radius-xs);
  transition: transform 0.18s cubic-bezier(0.2, 0.7, 0.2, 1), background-color 0.18s;
}
.card .spine {
  flex: none;
  align-self: stretch;
  width: 3px;
  background: var(--border-subtle);
  border-radius: 0 var(--radius-xs) var(--radius-xs) 0;
  transition: background-color 0.18s;
}
.card .card-title {
  flex: 1;
  min-width: 0;
  font-size: 0.9231rem;
  line-height: 1.45;
  color: var(--text-primary);
  /* 单行省略：卡片盒是扫读面，长短标题都占一行才齐整；完整标题在原生 title 里 */
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.card .card-count {
  flex: none;
  font-size: 0.7692rem;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}
.card:hover { background: var(--bg-hover); }
.card[data-ai='1'] .spine { background: var(--kb-teng); }
.card[aria-current='true'] { transform: translateX(10px); background: var(--bg-elevated); }
.card[aria-current='true'] .spine { background: var(--kb-zhu); }
.card[aria-current='true'] .card-title { font-weight: 600; }

.folder { margin-top: var(--spacing-8); }
.folder-head {
  display: flex;
  align-items: center;
  gap: var(--spacing-4);
  padding: var(--spacing-4) var(--spacing-12) var(--spacing-4) var(--spacing-6);
  font-size: 0.7692rem;
  color: var(--text-tertiary);
  border-radius: var(--radius-xs);
  cursor: pointer;
}
.folder-head:hover { color: var(--text-primary); background: var(--bg-hover); }
.folder-head.is-drop { color: var(--kb-zhu); outline: 1px dashed var(--kb-zhu); outline-offset: -1px; }
.folder-head .tw {
  flex: none;
  width: 0.75rem;
  height: 0.75rem;
  transition: transform 0.16s;
}
.folder-head .tw svg {
  width: 100%;
  height: 100%;
  stroke: currentColor;
  fill: none;
  stroke-width: 1.5;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.folder[data-open='0'] .tw { transform: rotate(-90deg); }
.folder-head .name { flex: 1; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.folder-head .n { flex: none; font-variant-numeric: tabular-nums; }
.folder-head .x {
  flex: none;
  width: 1rem;
  height: 1rem;
  font-size: 0.9231rem;
  line-height: 1;
  color: var(--text-tertiary);
  border-radius: var(--radius-xs);
  opacity: 0;
}
.folder-head:hover .x,
.folder-head .x:focus-visible { opacity: 1; }
.folder-head .x:hover { color: var(--danger-text); }
.folder-cards { margin: 0; padding: 0 0 0 var(--spacing-10); list-style: none; }
.folder-empty {
  padding: var(--spacing-4) var(--spacing-12);
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}

.cards-empty {
  padding: var(--spacing-16) var(--spacing-12);
  font-size: 0.8462rem;
  line-height: 1.7;
  color: var(--text-tertiary);
}
</style>
