<template>
  <aside class="kgi" aria-label="检视">
    <header class="kgi-head">
      <h2 class="kgi-heading">检视</h2>
      <span class="kgi-kind">{{ kindLabel }}</span>
    </header>

    <div class="kgi-body">
      <!-- 未选中：全图概览 -->
      <template v-if="kind === 'overview'">
        <p class="kgi-crumb">知识图谱 · 全图</p>
        <h3 class="kgi-name">全图概览</h3>
        <div class="kgi-stats">
          <div class="kgi-stat">
            <span class="kgi-stat-label">文件夹</span>
            <span class="kgi-stat-value">{{ counts.folders }}</span>
          </div>
          <div class="kgi-stat">
            <span class="kgi-stat-label">笔记</span>
            <span class="kgi-stat-value">{{ counts.docs }}</span>
          </div>
          <div class="kgi-stat">
            <span class="kgi-stat-label">实体</span>
            <span class="kgi-stat-value">{{ stats?.entity_count ?? 0 }}</span>
          </div>
          <div class="kgi-stat">
            <span class="kgi-stat-label">关系</span>
            <span class="kgi-stat-value">{{ stats?.relation_count ?? 0 }}</span>
          </div>
        </div>

        <h4 class="kgi-sec">星座占比</h4>
        <p v-if="!folders.length" class="kgi-note">图谱里还没有文件夹</p>
        <div v-for="f in folders" :key="f.id" class="kgi-bar-row">
          <span class="kgi-bar-name">{{ f.name }}</span>
          <span class="kgi-bar-track">
            <span class="kgi-bar-fill" :style="{ width: barPct(f.count) + '%', background: f.color }"></span>
          </span>
          <span class="kgi-bar-count">{{ f.count }}</span>
        </div>

        <p class="kgi-hint">点画布上的星，或从左侧星表定位。选中后这里显示笔记 / 实体 / 文件夹详情。</p>
      </template>

      <!-- 笔记 -->
      <template v-else-if="kind === 'doc' && selectedDoc">
        <p class="kgi-crumb">{{ selectedDoc.folder_name || '未归档' }} · 笔记</p>
        <h3 class="kgi-name">{{ selectedDoc.title }}</h3>
        <div class="kgi-meta">
          <span>更新 {{ formatDate(selectedDoc.updated_at) }}</span>
          <span>切片 {{ selectedDoc.chunk_count }}</span>
          <span>实体 {{ selectedDoc.entity_count }}</span>
        </div>

        <h4 class="kgi-sec">提到的实体（{{ entities.length }}）</h4>
        <p v-if="entitiesLoading" class="kgi-note">加载中…</p>
        <p v-else-if="entitiesError" class="kgi-note">{{ entitiesError }}</p>
        <p v-else-if="!entities.length" class="kgi-note">这篇笔记暂未抽取到实体</p>
        <ul v-else class="kgi-list">
          <li v-for="e in entities" :key="e.id">
            <button type="button" class="kgi-link" @click="onEntityPick(e.id)">{{ e.name }}</button>
            <span class="kgi-tag">{{ typeLabel(e.type) }}</span>
          </li>
        </ul>
        <p v-if="entitiesTruncated" class="kgi-note">仅列出前 {{ MAX_DOC_ENTITIES }} 个</p>

        <div class="kgi-actions">
          <button type="button" class="btn btn-primary" @click="onOpenDoc">打开这篇笔记</button>
          <button type="button" class="btn" @click="onExpand">展开实体到图</button>
        </div>
      </template>

      <!-- 文件夹 -->
      <template v-else-if="kind === 'folder' && selectedFolder">
        <p class="kgi-crumb">文件夹</p>
        <h3 class="kgi-name">{{ selectedFolder.name }}</h3>
        <div class="kgi-meta"><span>{{ selectedFolder.docs.length }} 篇笔记</span></div>

        <h4 class="kgi-sec">从属笔记</h4>
        <ul v-if="selectedFolder.docs.length" class="kgi-list">
          <li v-for="d in selectedFolder.docs" :key="d.id">
            <button type="button" class="kgi-link" @click="onDocPick(d.id)">{{ d.title }}</button>
            <span class="kgi-tag">笔记</span>
          </li>
        </ul>
        <p v-else class="kgi-note">该文件夹暂无可见笔记</p>

        <div class="kgi-actions">
          <button type="button" class="btn" @click="onFilterFolder">筛选此文件夹</button>
        </div>
      </template>

      <!-- 实体 -->
      <template v-else-if="kind === 'entity' && entity">
        <p class="kgi-crumb">实体{{ entityType ? ` · ${entityType}` : '' }}</p>
        <h3 class="kgi-name">{{ entity.name }}</h3>
        <div class="kgi-meta">
          <span v-if="entity.mention_count !== undefined">被提及 {{ entity.mention_count }} 次</span>
          <span v-if="entity.status">状态 {{ statusLabel(entity.status) }}</span>
        </div>

        <template v-if="entity.aliases?.length">
          <h4 class="kgi-sec">别名</h4>
          <div class="kgi-chips">
            <span v-for="a in entity.aliases" :key="a" class="kgi-chip">{{ a }}</span>
          </div>
        </template>

        <div class="kgi-actions">
          <button type="button" class="btn btn-primary" @click="onOpenEntity">查看实体详情</button>
          <button type="button" class="btn" @click="onFilterName">筛选相关笔记</button>
        </div>
      </template>
    </div>

    <!-- 完整实体详情（编辑 / 合并 / 驳回）按需弹出；检视列只放摘要 -->
    <KnowledgeEntityPanel
      v-if="entityPanelId"
      :entity-id="entityPanelId"
      :name-of="selection.nameOf"
      @close="entityPanelId = ''"
      @changed="onEntityChanged"
      @navigate="onEntityNavigate"
      @renamed="onEntityChanged"
    />
  </aside>
</template>

<script setup lang="ts">
/**
 * 图谱页右栏「检视」：常驻的单页信息区。
 *
 * 未选中显示全图概览；选中笔记 / 文件夹 / 实体后原地换成对应摘要，
 * 不再叠弹窗。实体摘要保留「查看实体详情」入口，完整编辑 / 合并 / 驳回
 * 仍走 KnowledgeEntityPanel（Teleport 弹窗），不在这里重复实现。
 *
 * 选中态来自 knowledge-graph-selection store（由各视图的
 * useKnowledgeGraphPanels 同步），动作回调也由当前挂载视图注册。
 */
import { computed, ref, watch } from 'vue'
import { useKnowledgeStore } from '@/stores/knowledge'
import { useKnowledgeGraphSelectionStore } from '@/stores/knowledge-graph-selection'
import { useKnowledgeGraphSettingsStore } from '@/stores/knowledge-graph-settings'
import { useKnowledgeDocFocusStore } from '@/stores/knowledge-doc-focus'
import { KG_TYPE_LABEL, knowledgeGraphApi, type KgDocEntity } from '@/api/knowledge-graph'
import { toFriendlyMessage } from '@/api/base'
import { MAX_DOC_ENTITIES } from '../../composables/knowledge-graph/limits'
import KnowledgeEntityPanel from './KnowledgeEntityPanel.vue'

interface FolderRow {
  id: string
  name: string
  count: number
  color: string
}

const props = defineProps<{
  counts: { folders: number; docs: number; hidden: number }
  folders: FolderRow[]
}>()
const emit = defineEmits<{ locate: [id: string] }>()

interface EntityView {
  id: string
  name: string
  type: string
  mention_count?: number
  status?: string
  aliases?: string[]
}

const STATUS_TEXT: Record<string, string> = {
  active: '生效中',
  pending: '待处理',
  merged: '已合并',
  rejected: '已驳回',
}

const store = useKnowledgeStore()
const selection = useKnowledgeGraphSelectionStore()
const settings = useKnowledgeGraphSettingsStore()
const docFocus = useKnowledgeDocFocusStore()

const stats = computed(() => store.stats)
const selectedDoc = computed(() => selection.selectedDoc)
const selectedFolder = computed(() => selection.selectedFolder)
const entity = computed<EntityView | null>(() => {
  if (selection.selectedEntity) return selection.selectedEntity
  if (selection.entitySummary) {
    return { id: selection.entitySummary.id, name: selection.entitySummary.name, type: '' }
  }
  return null
})

const kind = computed<'overview' | 'doc' | 'folder' | 'entity'>(() => {
  if (selectedDoc.value) return 'doc'
  if (selectedFolder.value) return 'folder'
  if (entity.value) return 'entity'
  return 'overview'
})
const kindLabel = computed(() => ({
  overview: '全图',
  doc: '笔记',
  folder: '文件夹',
  entity: '实体',
}[kind.value]))
const entityType = computed(() => {
  const type = entity.value?.type ?? ''
  return type ? (KG_TYPE_LABEL[type] ?? type) : ''
})

const barPct = (count: number): number => {
  const total = props.folders.reduce((sum, f) => sum + f.count, 0)
  return total ? Math.round((count / total) * 100) : 0
}
const typeLabel = (type: string): string => KG_TYPE_LABEL[type] ?? type
const statusLabel = (status: string): string => STATUS_TEXT[status] ?? status

function formatDate(raw: string): string {
  if (!raw) return '—'
  const d = new Date(raw)
  if (Number.isNaN(d.getTime())) return raw
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  const dd = String(d.getDate()).padStart(2, '0')
  return `${mm}-${dd}`
}

// 笔记提到的实体：选中变化时按 doc id 拉一次，过期响应丢弃
const entities = ref<KgDocEntity[]>([])
const entitiesLoading = ref(false)
const entitiesError = ref('')
const entitiesTruncated = ref(false)
let entitiesSeq = 0

watch(() => selectedDoc.value?.id ?? '', async (id) => {
  entities.value = []
  entitiesError.value = ''
  entitiesTruncated.value = false
  if (!id) {
    entitiesLoading.value = false
    return
  }
  const seq = ++entitiesSeq
  entitiesLoading.value = true
  try {
    const res = await knowledgeGraphApi.docEntities(id, { limit: MAX_DOC_ENTITIES + 1 })
    if (seq !== entitiesSeq) return
    entitiesTruncated.value = res.entities.length > MAX_DOC_ENTITIES
    entities.value = res.entities.slice(0, MAX_DOC_ENTITIES)
  } catch (e) {
    if (seq !== entitiesSeq) return
    entities.value = []
    entitiesError.value = toFriendlyMessage(e, '实体列表加载失败')
  } finally {
    if (seq === entitiesSeq) entitiesLoading.value = false
  }
}, { immediate: true })

const entityPanelId = ref('')

// 选中目标变化时收起按需打开的完整实体面板
watch(
  () => [selection.selectedId, selection.entitySummary?.id],
  () => { entityPanelId.value = '' },
)

function onEntityPick(id: string): void {
  selection.focusEntity(id)
}

function onDocPick(id: string): void {
  // 走页面定位：视图居中 + 选中，避免只在检视列换了内容、画布不动
  emit('locate', id)
}

function onOpenDoc(): void {
  const doc = selectedDoc.value
  if (doc) docFocus.focus(doc.id)
}

function onExpand(): void {
  selection.expandSelectedDoc()
}

function onFilterFolder(): void {
  const folder = selectedFolder.value
  if (folder) settings.filterText = `folder:${folder.id}`
}

function onFilterName(): void {
  if (entity.value) settings.filterText = entity.value.name
}

function onOpenEntity(): void {
  if (entity.value) entityPanelId.value = entity.value.id
}

function onEntityChanged(): void {
  selection.reload()
}

function onEntityNavigate(id: string): void {
  entityPanelId.value = ''
  selection.focusEntity(id)
}
</script>

<style scoped>
.kgi {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  border-left: 1px solid var(--divider-primary);
}

.kgi-head {
  flex: none;
  height: var(--page-head-h);
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  padding: 0 var(--spacing-16);
  border-bottom: 1px solid var(--divider-primary);
}

.kgi-heading {
  margin: 0;
  font-size: 1.0769rem;
  font-weight: 600;
  color: var(--text-primary);
}

.kgi-kind {
  margin-left: auto;
  padding: 1px var(--spacing-8);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-pill);
  font-size: 0.7692rem;
  letter-spacing: var(--letter-spacing-label);
  color: var(--text-tertiary);
}

.kgi-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: var(--spacing-16);
}

.kgi-crumb {
  margin: 0;
  font-family: var(--font-mono);
  font-size: 0.7692rem;
  letter-spacing: var(--letter-spacing-label);
  color: var(--text-tertiary);
}

.kgi-name {
  margin: var(--spacing-8) 0 var(--spacing-6);
  font-size: 1.2308rem;
  font-weight: 600;
  letter-spacing: -0.2px;
  line-height: var(--line-height-tight);
  color: var(--text-primary);
  word-break: break-word;
}

.kgi-meta {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-10);
  padding-bottom: var(--spacing-14);
  border-bottom: 1px solid var(--divider-primary);
  font-size: 0.8462rem;
  color: var(--text-tertiary);
}

.kgi-stats {
  display: grid;
  grid-template-columns: 1fr 1fr;
  margin-top: var(--spacing-10);
  border-top: 1px solid var(--divider-primary);
  border-left: 1px solid var(--divider-primary);
}

.kgi-stat {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: var(--spacing-10) var(--spacing-12);
  border-right: 1px solid var(--divider-primary);
  border-bottom: 1px solid var(--divider-primary);
}

.kgi-stat-label {
  font-family: var(--font-mono);
  font-size: 0.7692rem;
  letter-spacing: var(--letter-spacing-label);
  color: var(--text-tertiary);
}

.kgi-stat-value {
  font-size: 1.2308rem;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  color: var(--text-primary);
}

.kgi-sec {
  margin: var(--spacing-20) 0 var(--spacing-8);
  font-family: var(--font-mono);
  font-size: 0.7692rem;
  font-weight: 600;
  letter-spacing: var(--letter-spacing-label);
  text-transform: uppercase;
  color: var(--text-tertiary);
}

.kgi-bar-row {
  display: grid;
  grid-template-columns: 64px 1fr 44px;
  align-items: center;
  gap: var(--spacing-8);
  height: 26px;
  font-size: 0.8462rem;
  color: var(--text-secondary);
}

.kgi-bar-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kgi-bar-track {
  height: 4px;
  overflow: hidden;
  border-radius: var(--radius-pill);
  background: var(--bg-input);
}

.kgi-bar-fill {
  display: block;
  height: 100%;
  border-radius: var(--radius-pill);
}

.kgi-bar-count {
  text-align: right;
  font-family: var(--font-mono);
  font-size: 0.7692rem;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

.kgi-list {
  list-style: none;
  margin: 0;
  padding: 0;
  border-top: 1px solid var(--divider-primary);
}

.kgi-list li {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  min-height: var(--control-h-sm);
  border-bottom: 1px solid var(--divider-primary);
}

.kgi-link {
  flex: 1;
  min-width: 0;
  padding: var(--spacing-4) 0;
  overflow: hidden;
  text-align: left;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 0.9231rem;
  color: var(--text-secondary);
  background: none;
  border: 0;
  cursor: pointer;
}

.kgi-link:hover {
  color: var(--text-primary);
}

.kgi-tag {
  flex: none;
  margin-left: auto;
  font-family: var(--font-mono);
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}

.kgi-chips {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-6);
}

.kgi-chip {
  padding: 2px var(--spacing-10);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-pill);
  font-size: 0.8462rem;
  color: var(--text-secondary);
}

.kgi-actions {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-8);
  margin-top: var(--spacing-20);
}

.kgi-note {
  margin: var(--spacing-4) 0 0;
  font-size: 0.8462rem;
  color: var(--text-tertiary);
}

.kgi-hint {
  margin: var(--spacing-14) 0 0;
  font-size: 0.8462rem;
  line-height: var(--line-height-normal);
  color: var(--text-tertiary);
}
</style>
