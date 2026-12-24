<template>
  <div class="kb">
    <KnowledgeDrawer
      :active-id="activeId"
      :active-kind="activeKind"
      :open="drawerOpen"
      @select="onSelect"
      @create="onCreate"
      @deleted="onDeleted"
    />

    <main class="kb-desk">
      <div class="kb-mobile-bar">
        <button type="button" class="kb-menu-btn" aria-label="打开笔记列表" @click="drawerOpen = !drawerOpen">
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 4h11M2.5 8h11M2.5 12h11" /></svg>
        </button>
        <strong>知识库</strong>
        <span class="kb-stats">{{ statsText }}</span>
      </div>

      <p v-if="store.error || org.error" class="kb-error">
        <span>{{ store.error || org.error }}</span>
        <button type="button" class="btn btn-sm" @click="clearErrors">知道了</button>
      </p>

      <KnowledgeSheet
        v-if="activeId"
        :doc-id="activeId"
        :highlight-chunk-id="activeChunkId"
        @deleted="onDeleted"
      />
      <div v-else class="kb-empty">
        <p v-if="booting" class="kb-empty-title">正在加载知识库…</p>
        <template v-else>
          <p class="kb-empty-title">还没有笔记</p>
          <p class="kb-empty-hint">点左上角「＋」新建一篇，或导入文件 / 网页 / 历史会话。</p>
        </template>
      </div>

      <div v-if="drawerOpen" class="kb-backdrop" @click="drawerOpen = false"></div>
    </main>

    <KnowledgeImportDialog
      v-if="importOpen"
      @close="importOpen = false"
      @imported="onImported"
    />
  </div>
</template>

<script setup lang="ts">
/**
 * 知识库页：左卡片盒 + 右笺纸。
 *
 * 这一页只管写作。图谱是跨笔记的全局视图，已单开为顶级页签（KnowledgeGraphPage）；
 * 队列面板整体下线 —— 它是「后台机器在干什么」的运维视角，混在写作页里只会让
 * 页内状态多出一层「我现在在看什么」。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useKnowledgeStore } from '@/stores/knowledge'
import { useKnowledgeOrgStore } from '@/stores/knowledge-org'
import { useKnowledgeDocFocusStore } from '@/stores/knowledge-doc-focus'
import KnowledgeDrawer, { type ItemKind } from './KnowledgeDrawer.vue'
import KnowledgeSheet from './KnowledgeSheet.vue'
import KnowledgeImportDialog from './KnowledgeImportDialog.vue'
import type { NewKind } from './KnowledgeNewMenu.vue'

const store = useKnowledgeStore()
const org = useKnowledgeOrgStore()
const docFocus = useKnowledgeDocFocusStore()

const activeId = ref('')
const activeKind = ref<ItemKind>('doc')
/** 从检索结果点进来时要高亮的切片；普通点开卡片时为空 */
const activeChunkId = ref('')
const drawerOpen = ref(false)
const importOpen = ref(false)
const booting = ref(true)
const creating = ref(false)

const statsText = computed(() => {
  const s = store.stats
  if (!s) return ''
  return `文档 ${s.doc_count} · 切片 ${s.chunk_count} · 实体 ${s.entity_count}`
})

function clearErrors(): void {
  store.clearError()
  org.clearError()
}

function onSelect(id: string, kind: ItemKind, chunkId?: string): void {
  activeId.value = id
  activeKind.value = kind
  activeChunkId.value = chunkId ?? ''
  drawerOpen.value = false
}

function nextTitle(prefix: string): string {
  let n = 1
  const taken = new Set(store.docs.map(d => d.title))
  while (taken.has(`${prefix}${n}`)) n += 1
  return `${prefix}${n}`
}

async function onCreate(kind: NewKind): Promise<void> {
  if (kind === 'folder') {
    await org.createFolder(nextTitle('新建文件夹'))
    return
  }
  if (kind === 'import') {
    importOpen.value = true
    return
  }
  if (creating.value) return
  creating.value = true
  try {
    const title = nextTitle('未命名笔记')
    const created = await store.createManualDoc({
      title,
      // 后端不接受空正文：先落一个标题行，用户写完再覆盖
      content: `# ${title}\n\n`,
    })
    if (created) onSelect(created.id, 'doc')
  } finally {
    creating.value = false
  }
}

function onDeleted(id: string): void {
  if (activeId.value !== id) return
  activeId.value = ''
  activeChunkId.value = ''
  const nextDoc = store.docs[0]
  if (nextDoc) onSelect(nextDoc.id, 'doc')
}

function onImported(): void {
  importOpen.value = false
  const first = store.docs[0]
  if (first) onSelect(first.id, 'doc')
}

/** 图谱页点证据 → 打开那篇笔记。页面已挂载时走 watch，首次挂载走 onMounted。 */
watch(() => docFocus.navSeq, () => {
  if (docFocus.focusDocId) onSelect(docFocus.focusDocId, 'doc')
})

onMounted(async () => {
  // 抽屉只负责渲染；数据统一由页面拉一次
  await Promise.all([
    store.loadStats(),
    store.loadDocs(),
    org.loadFolders(),
  ])
  booting.value = false
  // 有跨页打开请求就听它的，别用「列表第一篇」把人家的意图盖掉
  const pending = docFocus.focusDocId
  const first = store.docs[0]
  if (pending) onSelect(pending, 'doc')
  else if (first) onSelect(first.id, 'doc')
})
</script>

<style scoped>
.kb {
  display: grid;
  grid-template-columns: 17rem minmax(0, 1fr);
  height: 100%;
  min-height: 0;
  /* 与其余页面同底：统一画布底令牌（DESIGN.md 背景条） */
  background: var(--canvas-bg);
}

.kb-desk {
  position: relative;
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow-y: auto;
}

.kb-mobile-bar { display: none; }

.kb-menu-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 2rem;
  height: 2rem;
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xs);
  color: var(--text-primary);
}
.kb-menu-btn svg {
  width: 1rem;
  height: 1rem;
  stroke: currentColor;
  fill: none;
  stroke-width: 1.5;
  stroke-linecap: round;
}

.kb-stats { margin-left: auto; font-size: 0.7692rem; color: var(--text-tertiary); }

.kb-error {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  margin: 0;
  padding: var(--spacing-8) var(--spacing-16);
  font-size: 0.8462rem;
  color: var(--danger-text);
}

.kb-backdrop { display: none; }

.kb-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-6);
  flex: 1;
  min-height: 0;
  padding: var(--spacing-24);
  text-align: center;
}
.kb-empty-title {
  margin: 0;
  font-size: 0.9231rem;
  color: var(--text-secondary);
}
.kb-empty-hint {
  margin: 0;
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}

/* 规范明文例外（DESIGN.md「唯一例外：知识库页窄屏 ≤860」）：
   左卡片盒收成盖在笺纸上的浮层列表，不是抽屉。 */
@media (max-width: 860px) {
  .kb { grid-template-columns: minmax(0, 1fr); }
  .kb :deep(.kbd) {
    position: absolute;
    inset: 0 auto 0 0;
    z-index: 2;
    width: min(19rem, 86%);
    transform: translateX(-100%);
    transition: transform 0.22s cubic-bezier(0.2, 0.7, 0.2, 1);
  }
  .kb :deep(.kbd.open) { transform: none; }
  .kb-mobile-bar {
    display: flex;
    align-items: center;
    gap: var(--spacing-8);
    padding: var(--spacing-8) var(--spacing-16);
    border-bottom: 1px solid var(--divider-primary);
  }
  .kb-mobile-bar strong { font-size: 0.9231rem; color: var(--text-primary); }
  .kb-backdrop {
    display: block;
    position: absolute;
    inset: 0;
    z-index: 1;
    background: var(--scrim);
    backdrop-filter: blur(2px);
  }
}
</style>
