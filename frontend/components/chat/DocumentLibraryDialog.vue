<template>
  <BaseModal wide title="我的产物" @close="emit('close')">
    <div class="dl-toolbar">
      <input
        v-model="keyword"
        type="search"
        class="dl-search"
        placeholder="搜索标题或文件名"
        aria-label="搜索文档产物"
      />
      <select v-model="formatFilter" class="dl-select" aria-label="按格式筛选">
        <option value="">全部格式</option>
        <option v-for="fmt in formatOptions" :key="fmt" :value="fmt">{{ formatLabel(fmt) }}</option>
      </select>
      <button type="button" class="btn btn-sm btn-ghost" :disabled="loading" @click="loadList">
        {{ loading ? '刷新中…' : '刷新' }}
      </button>
    </div>
    <div v-if="loading && !items.length" class="dl-state">正在加载产物列表…</div>
    <div v-else-if="error" class="dl-state dl-error">
      <span>{{ error }}</span>
      <button type="button" class="btn btn-sm btn-ghost" @click="loadList">重试</button>
    </div>
    <div v-else-if="!filteredItems.length" class="dl-state">
      {{ items.length ? '没有匹配的文档产物' : '还没有生成过文档，让 AI 生成一份后会自动出现在这里。' }}
    </div>
    <div v-else class="dl-list">
      <div v-for="doc in filteredItems" :key="doc.id" class="dl-item">
        <div class="dl-info">
          <span class="dl-name" :title="doc.filename">{{ doc.filename }}</span>
          <span class="dl-meta">
            {{ formatLabel(doc.format) }}
            <template v-if="doc.size_bytes > 0"> · {{ formatSize(doc.size_bytes) }}</template>
            <template v-if="(doc.version ?? 1) > 1"> · 第 {{ doc.version }} 版</template>
            <template v-if="doc.created_at"> · {{ formatTime(doc.created_at) }}</template>
          </span>
        </div>
        <div class="dl-actions">
          <button type="button" class="btn btn-xs btn-primary" @click="previewDoc = doc">继续编辑</button>
          <button type="button" class="btn btn-xs btn-ghost" @click="handleDownload(doc.id)">下载</button>
          <button
            type="button"
            class="btn btn-xs btn-danger-ghost"
            :disabled="deletingId === doc.id"
            @click="handleDelete(doc)"
          >
            {{ deletingId === doc.id ? '删除中…' : '删除' }}
          </button>
        </div>
      </div>
    </div>
  </BaseModal>
  <DocumentPreviewDialog
    v-if="previewDoc"
    :artifact="previewDoc"
    @close="previewDoc = null"
  />
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import BaseModal from '@/components/common/BaseModal.vue'
import DocumentPreviewDialog from './DocumentPreviewDialog.vue'
import { deleteDocument, downloadDocument, listDocuments, type AgentDocumentArtifact } from '@/api/client'
import { documentTypeLabel as formatLabel } from '@/utils/document-artifacts'
import { useConfirm } from '@/composables/useConfirm'
import { useToastStore } from '@/stores/toast'

const emit = defineEmits<{ close: [] }>()

const toast = useToastStore()
const { confirm } = useConfirm()

const loading = ref(true)
const error = ref('')
const items = ref<AgentDocumentArtifact[]>([])
const keyword = ref('')
const formatFilter = ref('')
const deletingId = ref('')
const previewDoc = ref<AgentDocumentArtifact | null>(null)

function formatSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 KB'
  if (bytes < 1024) return `${bytes} B`
  return `${(bytes / 1024).toFixed(1)} KB`
}
function formatTime(ts: number): string {
  const d = new Date(ts * 1000)
  if (Number.isNaN(d.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

const formatOptions = computed(() => {
  const set = new Set<string>()
  for (const doc of items.value) {
    if (doc.format) set.add(doc.format.toLowerCase())
  }
  return Array.from(set).sort()
})
const filteredItems = computed(() => {
  const q = keyword.value.trim().toLowerCase()
  return items.value.filter((doc) => {
    if (formatFilter.value && (doc.format || '').toLowerCase() !== formatFilter.value) return false
    if (!q) return true
    return `${doc.title || ''} ${doc.filename || ''}`.toLowerCase().includes(q)
  })
})

async function loadList(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    const res = await listDocuments({ limit: 200 })
    items.value = res.items || []
  } catch (e: unknown) {
    error.value = e instanceof Error ? e.message : '产物列表加载失败'
  } finally {
    loading.value = false
  }
}

async function handleDownload(docId: string): Promise<void> {
  try {
    await downloadDocument(docId)
  } catch (e: unknown) {
    toast.error(`文档下载失败：${e instanceof Error ? e.message : '未知错误'}`)
  }
}

async function handleDelete(doc: AgentDocumentArtifact): Promise<void> {
  const ok = await confirm({
    title: '删除文档',
    message: `确定删除「${doc.filename}」吗？删除后消息里的下载卡片将失效。`,
    confirmText: '删除',
    danger: true,
  })
  if (!ok) return
  deletingId.value = doc.id
  try {
    await deleteDocument(doc.id)
    items.value = items.value.filter((item) => item.id !== doc.id)
    if (previewDoc.value?.id === doc.id) previewDoc.value = null
    toast.success('文档已删除')
  } catch (e: unknown) {
    toast.error(`删除失败：${e instanceof Error ? e.message : '未知错误'}`)
  } finally {
    deletingId.value = ''
  }
}

onMounted(() => { void loadList() })
</script>

<style scoped>
.dl-toolbar {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
}
.dl-search {
  flex: 1;
  min-width: 0;
  height: var(--control-h-sm);
  padding: 0 var(--spacing-10);
  border: 1px solid var(--border-input);
  border-radius: var(--radius-md);
  background: var(--bg-input);
  color: var(--text-primary);
  font-size: 0.9231rem;
}
.dl-search:focus,
.dl-select:focus {
  outline: none;
  border-color: var(--accent-primary);
}
.dl-select {
  height: var(--control-h-sm);
  padding: 0 var(--spacing-8);
  border: 1px solid var(--border-input);
  border-radius: var(--radius-md);
  background: var(--bg-input);
  color: var(--text-primary);
  font-size: 0.9231rem;
}
.dl-state {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-8);
  min-height: 140px;
  color: var(--text-secondary);
  font-size: 0.9231rem;
  text-align: center;
}
.dl-error {
  color: var(--status-error-text);
}
.dl-list {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-8);
}
.dl-item {
  display: flex;
  align-items: center;
  gap: var(--spacing-10);
  padding: var(--spacing-8) var(--spacing-12);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  background: var(--bg-input);
}
.dl-info {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-2);
  flex: 1;
  min-width: 0;
}
.dl-name {
  color: var(--text-primary);
  font-size: 0.9231rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.dl-meta {
  color: var(--text-secondary);
  font-size: 0.8462rem;
}
.dl-actions {
  display: flex;
  align-items: center;
  gap: var(--spacing-6);
  flex: none;
}
</style>
