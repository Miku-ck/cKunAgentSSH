<template>
  <div class="kb">
    <KnowledgeDrawer
      :active-id="activeId"
      :active-kind="activeKind"
      :open="drawerOpen"
      @select="onSelect"
      @create="onCreate"
    />

    <main class="kb-desk">
      <div class="kb-mobile-bar">
        <button type="button" class="kb-menu-btn" aria-label="打开笔记列表" @click="drawerOpen = !drawerOpen">
          <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2.5 4h11M2.5 8h11M2.5 12h11" /></svg>
        </button>
        <strong>知识库</strong>
        <span class="kb-stats">{{ statsText }}</span>
      </div>

      <div class="kb-topbar">{{ statsText }}</div>

      <p v-if="store.error || org.error" class="kb-error">
        <span>{{ store.error || org.error }}</span>
        <button type="button" class="btn btn-sm" @click="clearErrors">知道了</button>
      </p>

      <KnowledgeCanvas
        v-if="activeKind === 'canvas' && activeId"
        :canvas-id="activeId"
        @deleted="onDeleted"
      />
      <KnowledgeSheet
        v-else-if="activeId"
        :doc-id="activeId"
        @deleted="onDeleted"
      />
      <div v-else class="kb-empty">
        <p class="kb-empty-text">左边选一条笔记，或者点「知识库」右边的「＋」新建一条。</p>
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
import { computed, onMounted, ref } from 'vue'
import { useKnowledgeStore } from '@/stores/knowledge'
import { useKnowledgeOrgStore } from '@/stores/knowledge-org'
import KnowledgeDrawer, { type ItemKind } from './KnowledgeDrawer.vue'
import KnowledgeSheet from './KnowledgeSheet.vue'
import KnowledgeCanvas from './KnowledgeCanvas.vue'
import KnowledgeImportDialog from './KnowledgeImportDialog.vue'
import type { NewKind } from './KnowledgeNewMenu.vue'

const store = useKnowledgeStore()
const org = useKnowledgeOrgStore()

const activeId = ref('')
const activeKind = ref<ItemKind>('doc')
const drawerOpen = ref(false)
const importOpen = ref(false)

const statsText = computed(() => {
  const s = store.stats
  if (!s) return ''
  return `文档 ${s.doc_count} · 切片 ${s.chunk_count} · 实体 ${s.entity_count}`
})

function clearErrors(): void {
  store.clearError()
  org.clearError()
}

function onSelect(id: string, kind: ItemKind): void {
  activeId.value = id
  activeKind.value = kind
  drawerOpen.value = false
}

function nextTitle(prefix: string): string {
  let n = 1
  const taken = new Set([
    ...store.docs.map(d => d.title),
    ...org.canvases.map(c => c.title),
  ])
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
  if (kind === 'canvas') {
    const created = await org.createCanvas(nextTitle('未命名画布'))
    if (created) onSelect(created.id, 'canvas')
    return
  }
  const title = nextTitle('未命名笔记')
  const created = await store.createManualDoc({
    title,
    // 后端不接受空正文：先落一个标题行，用户写完再覆盖
    content: `# ${title}\n\n`,
    visibility: 'global',
    author_role_id: store.currentRoleId,
  })
  if (created) onSelect(created.id, 'doc')
}

function onDeleted(id: string): void {
  if (activeId.value !== id) return
  activeId.value = ''
  const nextDoc = store.docs[0]
  const nextCanvas = org.canvases[0]
  if (nextDoc) onSelect(nextDoc.id, 'doc')
  else if (nextCanvas) onSelect(nextCanvas.id, 'canvas')
}

function onImported(): void {
  importOpen.value = false
  const first = store.docs[0]
  if (first) onSelect(first.id, 'doc')
}

onMounted(async () => {
  // 抽屉只负责渲染；数据统一由页面拉一次（它自己也会在切角色后重拉）
  await Promise.all([
    store.loadRoles(),
    store.loadStats(),
    store.loadDocs(),
    org.loadFolders(),
    org.loadCanvases(),
  ])
  const first = store.docs[0]
  if (first) onSelect(first.id, 'doc')
})
</script>

<style scoped>
.kb {
  display: grid;
  grid-template-columns: 17rem minmax(0, 1fr);
  height: 100%;
  min-height: 0;
  background: var(--bg-base);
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

/* 桌面端的文档/切片/实体概览；窄屏改在 .kb-mobile-bar 里显示 */
.kb-topbar {
  position: sticky;
  top: 0;
  z-index: 1;
  flex: 0 0 auto;
  padding: var(--spacing-6) var(--spacing-20);
  background: var(--bg-base);
  border-bottom: 1px solid var(--border-subtle);
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}

.kb-error {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  margin: 0;
  padding: var(--spacing-8) var(--spacing-16);
  font-size: 0.8462rem;
  color: var(--danger-text);
}

.kb-empty {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--spacing-24);
}
.kb-empty-text {
  margin: 0;
  font-size: 0.8846rem;
  color: var(--text-tertiary);
}

.kb-backdrop { display: none; }

@media (max-width: 860px) {
  .kb { grid-template-columns: minmax(0, 1fr); }
  .kb-topbar { display: none; }
  .kb :deep(.kbd) {
    position: absolute;
    inset: 0 auto 0 0;
    z-index: 2;
    width: min(19rem, 86%);
    background: var(--bg-base);
    transform: translateX(-100%);
    transition: transform 0.22s cubic-bezier(0.2, 0.7, 0.2, 1);
  }
  .kb :deep(.kbd.open) { transform: none; }
  .kb-mobile-bar {
    display: flex;
    align-items: center;
    gap: var(--spacing-8);
    padding: var(--spacing-8) var(--spacing-16);
    border-bottom: 1px solid var(--border-subtle);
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
