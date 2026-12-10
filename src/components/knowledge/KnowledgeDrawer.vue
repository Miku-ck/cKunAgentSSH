<template>
  <aside class="kbd" :class="{ open }" aria-label="笔记列表">
    <div class="kbd-head">
      <div class="brand">
        <h2 class="brand-name">知识库</h2>
        <span class="brand-count">{{ totalLabel }}</span>
        <button
          ref="plusRef"
          type="button"
          class="btn-plus"
          aria-label="新增"
          aria-haspopup="menu"
          :aria-expanded="menuOpen"
          @click="menuOpen = !menuOpen"
        >
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3.5v9M3.5 8h9" /></svg>
        </button>
      </div>
      <div class="kbd-search-wrap">
        <svg class="search-ic" viewBox="0 0 16 16" aria-hidden="true">
          <circle cx="7" cy="7" r="4.2" /><path d="m10.2 10.2 3 3" />
        </svg>
        <input
          class="kbd-search"
          type="search"
          :value="store.filters.q"
          placeholder="搜索文件…"
          aria-label="搜索笔记"
          @input="onQuery"
        />
        <svg class="filter-ic" viewBox="0 0 16 16" aria-hidden="true">
          <path d="M2.5 3h11l-4.3 5v4l-2.4 1.5V8z" />
        </svg>
      </div>
    </div>

    <ul class="cards" @dragover.prevent="onDragOverLoose" @drop.prevent="onDropLoose">
      <!-- 文件夹分组卡：一张白卡收一个分组，组内行用虚线枝杈连到组头 -->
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
          @contextmenu.prevent="openFolderMenu(folder, $event)"
          @dragover.prevent="onDragOver($event, folder.id)"
          @dragleave="onDragLeave"
          @drop.prevent="onDrop($event, folder.id)"
        >
          <span class="tw" aria-hidden="true">
            <svg viewBox="0 0 16 16"><path d="M4 6l4 4 4-4" /></svg>
          </span>
          <span class="f-ic" aria-hidden="true">
            <svg viewBox="0 0 16 16"><path d="M2 5.2A1.2 1.2 0 0 1 3.2 4h3l1.4 1.6h5.2A1.2 1.2 0 0 1 14 6.8v5A1.2 1.2 0 0 1 12.8 13H3.2A1.2 1.2 0 0 1 2 11.8z" /></svg>
          </span>
          <input
            v-if="renaming?.kind === 'folder' && renaming.id === folder.id"
            ref="renameInput"
            v-model="renaming.value"
            class="rename-input"
            aria-label="重命名文件夹"
            @click.stop
            @keyup.enter="commitRename"
            @blur="commitRename"
            @keydown.esc.prevent="renaming = null"
          />
          <span v-else class="name" :title="folder.name">{{ folder.name }}</span>
          <span class="n">{{ folder.doc_count }}</span>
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
              :title="item.title"
              @click="emit('select', item.id, item.kind)"
              @contextmenu.prevent="openDocMenu(item, $event)"
            >
              <span class="doc-ic" aria-hidden="true">
                <svg viewBox="0 0 16 16"><path d="M9.5 2.5H4.5a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h7a1 1 0 0 0 1-1V5.5z" /><path d="M9.5 2.5v3h3" /></svg>
              </span>
              <input
                v-if="renaming?.kind === 'doc' && renaming.id === item.id"
                ref="renameInput"
                v-model="renaming.value"
                class="rename-input"
                aria-label="重命名笔记"
                @click.stop
                @keyup.enter="commitRename"
                @blur="commitRename"
                @keydown.esc.prevent="renaming = null"
              />
              <span v-else class="card-title">{{ item.title }}</span>
              <svg v-if="item.ai" class="ai-flag" viewBox="0 0 16 16" aria-label="AI 参与整理">
                <path d="M8 3.5 9.1 6.4 12 7.5 9.1 8.6 8 11.5 6.9 8.6 4 7.5 6.9 6.4z" />
              </svg>
              <span class="card-count">{{ item.count }}</span>
            </button>
          </li>
          <li v-if="!itemsOf(folder.id).length" class="folder-empty">空文件夹，把笔记拖进来</li>
        </ul>
      </li>

      <!-- 顶层散笔记：各自一张独立白卡 -->
      <li
        v-for="item in looseItems"
        :key="item.id"
        draggable="true"
        @dragstart="onDragStart($event, item)"
        @dragend="onDragEnd"
      >
        <button
          type="button"
          class="card card-loose"
          :aria-current="isActive(item)"
          :title="item.title"
          @click="emit('select', item.id, item.kind)"
          @contextmenu.prevent="openDocMenu(item, $event)"
        >
          <span class="doc-ic" aria-hidden="true">
            <svg viewBox="0 0 16 16"><path d="M9.5 2.5H4.5a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h7a1 1 0 0 0 1-1V5.5z" /><path d="M9.5 2.5v3h3" /></svg>
          </span>
          <input
            v-if="renaming?.kind === 'doc' && renaming.id === item.id"
            ref="renameInput"
            v-model="renaming.value"
            class="rename-input"
            aria-label="重命名笔记"
            @click.stop
            @keyup.enter="commitRename"
            @blur="commitRename"
            @keydown.esc.prevent="renaming = null"
          />
          <span v-else class="card-title">{{ item.title }}</span>
          <svg v-if="item.ai" class="ai-flag" viewBox="0 0 16 16" aria-label="AI 参与整理">
            <path d="M8 3.5 9.1 6.4 12 7.5 9.1 8.6 8 11.5 6.9 8.6 4 7.5 6.9 6.4z" />
          </svg>
          <span class="card-count">{{ item.count }}</span>
        </button>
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

    <KnowledgeDocMenu
      :open="!!ctxMenu"
      :x="ctxMenu?.x ?? 0"
      :y="ctxMenu?.y ?? 0"
      :target="ctxMenu?.target ?? null"
      @pick="onMenuPick"
      @close="ctxMenu = null"
    />
  </aside>
</template>

<script setup lang="ts">
/**
 * 知识库左侧「卡片盒」·粉彩分组卡：文件夹是一张白色圆角组卡，组头（折叠箭头 +
 * 文件夹图标 + 计数）压顶，组内笔记行用虚线枝杈连到组头；顶层散笔记各自成一张
 * 独立白卡。当前选中行铺朱丝淡底；AI 抽取的（source_type='session'）标题后缀
 * 一枚藤紫星标 —— 星标是信息，不是装饰。
 * 色源全部由 --kb-zhu 经 color-mix 派生，四套主题自动落档，不写死浅色值。
 */
import { computed, nextTick, onUnmounted, ref } from 'vue'
import { useKnowledgeStore } from '@/stores/knowledge'
import { useKnowledgeOrgStore } from '@/stores/knowledge-org'
import { useConfirm } from '@/composables/useConfirm'
import { toFriendlyMessage } from '@/api/base'
import { knowledgeApi } from '@/api/knowledge'
import KnowledgeNewMenu, { type NewKind } from './KnowledgeNewMenu.vue'
import KnowledgeDocMenu, { type DocMenuAction, type DocMenuTarget } from './KnowledgeDocMenu.vue'

export type ItemKind = 'doc'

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
  /** 左栏内删除了文档：让页面清掉指向它的 activeId */
  deleted: [id: string]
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
  return store.docs.map(d => ({
    id: d.id,
    kind: 'doc' as const,
    title: d.title || '未命名文档',
    count: d.chunk_count,
    ai: d.source_type === 'session',
    folderId: org.docFolders[d.id] ?? null,
  }))
})

const looseItems = computed(() => items.value.filter(i => !i.folderId))

const visibleFolders = computed(() =>
  org.folders.filter(f => !query.value || itemsOf(f.id).length > 0),
)

const totalLabel = computed(() => {
  const n = items.value.length
  return query.value ? `${n} / ${store.docsTotal} 条` : `${n} 条`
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
  await org.fileDoc(item.id, folderId)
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
  await org.fileDoc(item.id, null)
}

// ── 右键菜单：副本 / 重命名 / 删除 ──

const ctxMenu = ref<{ x: number; y: number; target: DocMenuTarget } | null>(null)

function openDocMenu(item: CardItem, e: MouseEvent): void {
  ctxMenu.value = { x: e.clientX, y: e.clientY, target: { kind: 'doc', id: item.id, name: item.title } }
}

function openFolderMenu(folder: { id: string; name: string }, e: MouseEvent): void {
  ctxMenu.value = { x: e.clientX, y: e.clientY, target: { kind: 'folder', id: folder.id, name: folder.name } }
}

/** 行内重命名目标；null = 没在编辑 */
const renaming = ref<{ kind: 'doc' | 'folder'; id: string; value: string } | null>(null)
const renameInput = ref<HTMLInputElement | null>(null)

async function startRename(target: DocMenuTarget): Promise<void> {
  renaming.value = { kind: target.kind, id: target.id, value: target.name }
  await nextTick()
  renameInput.value?.focus()
  renameInput.value?.select()
}

async function commitRename(): Promise<void> {
  const r = renaming.value
  if (!r) return
  const name = r.value.trim()
  renaming.value = null
  if (!name) return
  if (r.kind === 'folder') {
    await org.renameFolder(r.id, name)
    return
  }
  await store.updateDoc(r.id, { title: name })
}

async function duplicateDoc(item: CardItem): Promise<void> {
  let detail
  try {
    detail = await knowledgeApi.getDoc(item.id)
  } catch (e) {
    // 复制要拿全文；失败直接进页面顶部错误条，别让副本静默消失
    store.error = toFriendlyMessage(e, '读取原文档失败，无法创建副本')
    return
  }
  const created = await store.createManualDoc({
    title: `${detail.title || item.title} 副本`,
    content: detail.content,
    visibility: detail.visibility,
    author_role_id: detail.author_role_id || store.currentRoleId,
    // 副本内容与原文完全相同：显式跳过同内容去重，用户就是要第二篇
    allow_duplicate: true,
  })
  if (created) emit('select', created.id, 'doc')
}

async function deleteDocItem(item: CardItem): Promise<void> {
  const ok = await confirm({
    title: '删除笔记',
    message: `确定删除「${item.title}」？删除后不可恢复。`,
    confirmText: '删除',
    danger: true,
  })
  if (!ok) return
  if (await store.deleteDoc(item.id)) emit('deleted', item.id)
}

async function onMenuPick(action: DocMenuAction): Promise<void> {
  const target = ctxMenu.value?.target
  ctxMenu.value = null
  if (!target) return
  if (action === 'rename') return startRename(target)
  if (target.kind === 'folder') {
    if (action === 'delete') {
      await onDeleteFolder({ id: target.id, name: target.name })
    }
    return
  }
  const item = items.value.find(i => i.id === target.id)
  if (!item) return
  if (action === 'duplicate') await duplicateDoc(item)
  else if (action === 'delete') await deleteDocItem(item)
}
</script>

<style scoped>
/* 粉彩卡片盒：一切粉色由 --kb-zhu 调色（color-mix），暗色主题下同一套结构
   自动落回深底粉痕；组卡/散卡读 --bg-elevated，随主题换底不写死白色。 */
.kbd {
  --kbd-accent: var(--kb-zhu);
  --kbd-card: var(--bg-elevated);
  --kbd-tint-wash: color-mix(in srgb, var(--kb-zhu) 7%, var(--bg-base));
  --kbd-tint-hover: color-mix(in srgb, var(--kb-zhu) 10%, var(--kbd-card));
  --kbd-tint-sel: color-mix(in srgb, var(--kb-zhu) 18%, var(--kbd-card));
  --kbd-line: color-mix(in srgb, var(--kb-zhu) 45%, transparent);
  --kbd-shadow:
    0 1px 2px color-mix(in srgb, var(--kb-zhu) 12%, transparent),
    0 6px 16px color-mix(in srgb, var(--kb-zhu) 9%, transparent);

  display: flex;
  flex-direction: column;
  min-height: 0;
  min-width: 0;
  overflow: hidden;
  background: linear-gradient(180deg, var(--kbd-tint-wash), var(--bg-base) 78%);
  border-right: 1px solid var(--divider-primary);
}

.kbd-head { padding: var(--spacing-16) var(--spacing-12) var(--spacing-8); }

.brand {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  margin-bottom: var(--spacing-12);
}

.brand-name {
  margin: 0;
  font-size: 1.0769rem;
  font-weight: 700;
  color: var(--text-primary);
}

.brand-count {
  margin-left: auto;
  font-size: 0.7692rem;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

/* 实心朱丝圆角钮：截图里的「＋」，白图标压朱底（图标属非文字元素，≥3:1 达标） */
.btn-plus {
  display: flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 1.75rem;
  height: 1.75rem;
  color: var(--accent-on);
  background: var(--kbd-accent);
  border: none;
  border-radius: var(--radius-lg);
  transition: filter var(--transition-fast), transform var(--transition-fast);
}
.btn-plus:hover,
.btn-plus[aria-expanded='true'] { filter: brightness(1.1); transform: scale(1.05); }
.btn-plus svg {
  width: 0.875rem;
  height: 0.875rem;
  stroke: currentColor;
  fill: none;
  stroke-width: 2;
  stroke-linecap: round;
}

/* 胶囊搜索条：白卡底 + 放大镜 / 漏斗随行 */
.kbd-search-wrap {
  display: flex;
  align-items: center;
  height: var(--control-h-sm);
  background: var(--kbd-card);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-pill);
  transition: border-color var(--transition-fast);
}
.kbd-search-wrap:focus-within { border-color: var(--kbd-accent); }
.kbd-search-wrap .search-ic {
  flex: none;
  width: 0.875rem;
  height: 0.875rem;
  margin-left: var(--spacing-10);
  stroke: var(--text-tertiary);
  fill: none;
  stroke-width: 1.5;
  stroke-linecap: round;
}
.kbd-search-wrap .filter-ic {
  flex: none;
  width: 0.875rem;
  height: 0.875rem;
  margin-right: var(--spacing-10);
  stroke: var(--text-tertiary);
  fill: none;
  stroke-width: 1.4;
  stroke-linejoin: round;
}
.kbd-search {
  flex: 1;
  min-width: 0;
  height: 100%;
  padding: 0 var(--spacing-8);
  background: transparent;
  border: none;
  color: var(--text-primary);
  font-family: var(--font-sans);
  font-size: 0.9231rem;
}
.kbd-search:focus-visible { outline: none; }
.kbd-search::placeholder { color: var(--text-tertiary); }

.cards {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-10);
  margin: 0;
  padding: var(--spacing-4) var(--spacing-12) var(--spacing-16);
  list-style: none;
}
.cards li { margin: 0; }
.cards li[draggable='true'] { cursor: grab; }

/* 文件夹组卡：白卡收一个分组 */
.folder {
  background: var(--kbd-card);
  border-radius: var(--radius-xl);
  box-shadow: var(--kbd-shadow);
  padding: var(--spacing-4) var(--spacing-8) var(--spacing-6);
}
.folder-head {
  display: flex;
  align-items: center;
  gap: var(--spacing-6);
  padding: var(--spacing-6);
  border-radius: var(--radius-lg);
  font-size: 0.9231rem;
  font-weight: 600;
  color: var(--text-primary);
  cursor: pointer;
  transition: background-color 0.15s;
}
.folder-head:hover { background: var(--kbd-tint-hover); }
.folder-head:focus-visible { outline: 1.5px solid var(--kbd-accent); outline-offset: -1.5px; }
.folder-head.is-drop { outline: 1.5px dashed var(--kbd-accent); outline-offset: 2px; }
.folder-head .tw {
  flex: none;
  width: 0.75rem;
  height: 0.75rem;
  color: var(--text-tertiary);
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
.folder-head .f-ic {
  flex: none;
  width: 0.875rem;
  height: 0.875rem;
  color: var(--kbd-accent);
}
.folder-head .f-ic svg {
  width: 100%;
  height: 100%;
  stroke: currentColor;
  fill: none;
  stroke-width: 1.3;
  stroke-linejoin: round;
}
.folder-head .name { flex: 1; min-width: 0; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.folder-head .n {
  flex: none;
  font-size: 0.8462rem;
  font-weight: 600;
  color: var(--kbd-accent);
  font-variant-numeric: tabular-nums;
}
.folder-head .x {
  flex: none;
  width: 1rem;
  height: 1rem;
  font-size: 0.9231rem;
  line-height: var(--line-height-none);
  color: var(--text-tertiary);
  border-radius: var(--radius-xs);
  opacity: 0;
}
.folder-head:hover .x,
.folder-head .x:focus-visible { opacity: 1; }
.folder-head .x:hover { color: var(--danger-text); }

/* 组内枝杈：左侧一根虚线干从组头连下来，每行再出一节虚线肘接到文档图标 */
.folder-cards {
  position: relative;
  margin: 0;
  padding: 0 0 var(--spacing-4) var(--spacing-16);
  list-style: none;
}
.folder-cards::before {
  content: '';
  position: absolute;
  left: var(--spacing-8);
  top: 0;
  bottom: calc(var(--kb-row) / 2);
  border-left: 1px dashed var(--kbd-line);
}
.folder-cards > li { position: relative; }
.folder-cards > li::before {
  content: '';
  position: absolute;
  left: calc(-1 * var(--spacing-8));
  right: auto;
  width: var(--spacing-8);
  top: 50%;
  border-top: 1px dashed var(--kbd-line);
}

.card {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  width: 100%;
  min-height: var(--kb-row);
  padding: 0 var(--spacing-8);
  text-align: left;
  border-radius: var(--radius-lg);
  transition: background-color 0.15s;
}
.card:focus-visible { outline: 1.5px solid var(--kbd-accent); outline-offset: -1.5px; }
.card .doc-ic {
  flex: none;
  width: 0.875rem;
  height: 0.875rem;
  color: var(--text-tertiary);
  transition: color 0.15s;
}
.card .doc-ic svg {
  width: 100%;
  height: 100%;
  stroke: currentColor;
  fill: none;
  stroke-width: 1.2;
  stroke-linejoin: round;
}
.card .card-title {
  flex: 1;
  min-width: 0;
  font-size: 0.9231rem;
  line-height: var(--line-height-snug);
  color: var(--text-primary);
  /* 组卡内是扫读面：长短标题都占一行才齐整；完整标题在原生 title 里 */
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.card .ai-flag {
  flex: none;
  width: 0.75rem;
  height: 0.75rem;
  stroke: var(--kb-teng);
  fill: none;
  stroke-width: 1.2;
  stroke-linejoin: round;
}
.card .card-count {
  flex: none;
  font-size: 0.7692rem;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}
.card:hover { background: var(--kbd-tint-hover); }
.card[aria-current='true'] { background: var(--kbd-tint-sel); }
.card[aria-current='true'] .card-title { font-weight: 600; }
.card[aria-current='true'] .doc-ic { color: var(--kbd-accent); }

/* 顶层散笔记：各自一张独立白卡，选中改朱丝描边 */
.card-loose {
  background: var(--kbd-card);
  border-radius: var(--radius-xl);
  box-shadow: var(--kbd-shadow);
  padding: var(--spacing-8) var(--spacing-10);
}
.card-loose[aria-current='true'] {
  background: var(--kbd-tint-sel);
  outline: 1.5px solid var(--kbd-accent);
  outline-offset: -1.5px;
}

.folder-empty {
  padding: var(--spacing-6) var(--spacing-8);
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}

/* 行内重命名：贴住原文字位置的一根输入框，Enter/失焦提交、Esc 取消 */
.rename-input {
  flex: 1;
  min-width: 0;
  height: 1.5rem;
  padding: 0 var(--spacing-4);
  background: var(--bg-input);
  border: 1px solid var(--kbd-accent);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font-family: var(--font-sans);
  font-size: 0.9231rem;
}
.rename-input:focus-visible { outline: none; }

.cards-empty {
  padding: var(--spacing-16) var(--spacing-8);
  font-size: 0.8462rem;
  line-height: var(--line-height-loose);
  color: var(--text-tertiary);
}
</style>
