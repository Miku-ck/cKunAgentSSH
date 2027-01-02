<template>
  <div
    v-if="artifacts.length"
    class="doc-artifacts"
    data-testid="document-artifacts"
    aria-label="文档交付物"
  >
    <div v-for="doc in artifacts" :key="doc.id" class="doc-card">
      <div class="doc-meta">
        <button type="button" class="doc-name" :title="`点击预览 ${doc.filename}`" @click="previewDoc = doc">{{ doc.filename }}</button>
        <span class="doc-tag" :data-format="(doc.format || 'md').toLowerCase()">
          {{ documentTypeLabel(doc.format) }}<template v-if="doc.size_bytes > 0"> · {{ formatSize(doc.size_bytes) }}</template><template v-if="(doc.version ?? 1) > 1"> · 第 {{ doc.version }} 版</template>
        </span>
      </div>
      <div class="doc-actions">
        <button type="button" class="btn btn-sm btn-ghost doc-preview" @click="previewDoc = doc">预览</button>
        <button type="button" class="btn btn-primary btn-sm doc-download" @click="handleDownload(doc.id)">下载</button>
      </div>
    </div>
  </div>
  <DocumentPreviewDialog v-if="previewDoc" :artifact="previewDoc" @close="previewDoc = null" />
</template>

<script setup lang="ts">
import { ref } from 'vue'
import DocumentPreviewDialog from './DocumentPreviewDialog.vue'
import { downloadDocument, type AgentDocumentArtifact } from '@/api/client'
import { documentTypeLabel } from '@/utils/document-artifacts'
import { useToastStore } from '@/stores/toast'

defineProps<{ artifacts: AgentDocumentArtifact[] }>()

const toast = useToastStore()
const previewDoc = ref<AgentDocumentArtifact | null>(null)

function formatSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 KB'
  if (bytes < 1024) return `${bytes} B`
  return `${(bytes / 1024).toFixed(1)} KB`
}
async function handleDownload(docId: string): Promise<void> {
  try {
    await downloadDocument(docId)
  } catch (e: unknown) {
    toast.error(`文档下载失败：${e instanceof Error ? e.message : '未知错误'}`)
  }
}
</script>

<style scoped>
.doc-artifacts {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-6);
  width: 100%;
  max-width: 92%;
  margin-top: var(--spacing-8);
}
.doc-card {
  display: flex;
  align-items: center;
  gap: var(--spacing-10);
  padding: var(--spacing-8) var(--spacing-12);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-lg);
}
.doc-meta {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-2);
  min-width: 0;
  flex: 1;
}
.doc-name {
  padding: 0;
  border: 0;
  background: transparent;
  text-align: left;
  cursor: pointer;
  font-size: 0.9231rem;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.doc-name:hover {
  color: var(--accent-text);
}
.doc-actions {
  display: flex;
  align-items: center;
  gap: var(--spacing-6);
  flex: none;
}
.doc-tag {
  font-size: 0.8462rem;
  color: var(--text-secondary);
}
.doc-download {
  flex: none;
}
</style>
