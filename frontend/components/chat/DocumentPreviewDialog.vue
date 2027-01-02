<template>
  <BaseModal wide :title="displayFilename" @close="emit('close')">
    <div class="dp-meta">
      <span class="dp-tag">{{ documentTypeLabel(activeFormat) }}</span>
      <span v-if="displaySize > 0">{{ formatSize(displaySize) }}</span>
      <span v-if="(displayVersion ?? 1) > 1">第 {{ displayVersion }} 版</span>
    </div>
    <div v-if="versions.length > 1" class="dp-versions" data-testid="document-versions">
      <span class="dp-versions-label">版本历史</span>
      <button
        v-for="ver in versions"
        :key="ver.id"
        type="button"
        class="dp-version-chip"
        :class="{ active: ver.id === activeId }"
        :title="ver.filename"
        @click="selectVersion(ver.id)"
      >
        第 {{ ver.version ?? 1 }} 版 · {{ documentTypeLabel(ver.format) }}
      </button>
    </div>
    <div v-if="outline.length" class="dp-outline" data-testid="document-outline">
      <span v-for="(item, idx) in outline" :key="idx" class="dp-outline-item">{{ item }}</span>
    </div>
    <div v-if="loading" class="dp-state">正在读取文档预览…</div>
    <div v-else-if="error && !isPdf" class="dp-state dp-error">
      <span>{{ error }}</span>
      <button type="button" class="btn btn-sm btn-ghost" @click="loadPreview">重试</button>
    </div>
    <div v-else-if="isPdf" class="dp-pdf">
      <div v-if="pdfLoading" class="dp-state">正在加载 PDF 预览…</div>
      <iframe v-else-if="pdfUrl" :src="pdfUrl" class="dp-pdf-frame" title="PDF 预览"></iframe>
      <div v-else class="dp-state dp-error">
        <span>无法内嵌预览 PDF（{{ pdfError || '加载失败' }}），请下载查看。</span>
        <button type="button" class="btn btn-sm btn-ghost" @click="handleDownload">下载查看</button>
      </div>
    </div>
    <div v-else class="dp-content">
      <div
        v-if="activeFormat === 'md'"
        class="markdown-body dp-markdown"
        v-html="renderedMarkdown"
      ></div>
      <pre v-else class="dp-plain">{{ preview?.content || '' }}</pre>
      <p v-if="preview?.truncated" class="dp-truncated">
        预览已截断，仅展示前 {{ preview.content.length }} 字符；下载后可查看完整内容。
      </p>
      <p v-if="isOffice" class="dp-hint">
        Office 文档预览为提取后的纯文本，排版效果请下载后查看。
      </p>
    </div>
    <template #actions>
      <input
        v-model="editInstruction"
        type="text"
        class="dp-edit-input"
        placeholder="告诉 AI 要怎么修改，例如：加一节预算明细 / 转成 Word"
        :disabled="sending || agentStore.isRunning"
        @keydown.enter.prevent="handleEdit"
      />
      <button
        type="button"
        class="btn btn-sm btn-primary"
        :disabled="sending || agentStore.isRunning"
        @click="handleEdit"
      >
        {{ sending ? '发送中…' : '让 AI 修改' }}
      </button>
      <button
        type="button"
        class="btn btn-sm btn-ghost"
        :disabled="downloading"
        @click="handleDownload"
      >
        {{ downloading ? '下载中…' : '下载' }}
      </button>
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import BaseModal from '@/components/common/BaseModal.vue'
import {
  downloadDocument,
  ensureApiToken,
  getBaseUrl,
  previewDocument,
  withApiToken,
  type AgentDocumentArtifact,
  type DocumentPreview,
} from '@/api/client'
import { useAgentStore } from '@/stores/agent'
import { useSshAiStore } from '@/stores/ssh-ai'
import { useToastStore } from '@/stores/toast'
import { documentTypeLabel } from '@/utils/document-artifacts'
import { renderMarkdown } from '@/utils/markdown'

interface DocumentVersionItem {
  id: string
  title: string
  format: string
  filename: string
  size_bytes: number
  download_url: string
  created_at?: number
  version?: number
  parent_id?: string
}

interface StructuredBlock {
  type: string
  text: string
  level?: number
}

interface StructuredPreview {
  format?: string
  outline?: string[]
  blocks?: StructuredBlock[]
  truncated?: boolean
}

interface DocumentPreviewData extends DocumentPreview {
  versions?: DocumentVersionItem[]
  structured?: StructuredPreview
  content_error?: string
}

const props = defineProps<{ artifact: AgentDocumentArtifact }>()
const emit = defineEmits<{ close: [] }>()

const toast = useToastStore()
const agentStore = useAgentStore()
const sshAi = useSshAiStore()

const loading = ref(true)
const error = ref('')
const preview = ref<DocumentPreviewData | null>(null)
const activeId = ref(props.artifact.id)
const editInstruction = ref('')
const sending = ref(false)
const downloading = ref(false)
const pdfUrl = ref('')
const pdfLoading = ref(false)
const pdfError = ref('')

function formatSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 KB'
  if (bytes < 1024) return `${bytes} B`
  return `${(bytes / 1024).toFixed(1)} KB`
}

const versions = computed<DocumentVersionItem[]>(() => preview.value?.versions ?? [])
const activeFormat = computed(() => {
  const data = preview.value
  if (data && data.id === activeId.value) return (data.format || 'md').toLowerCase()
  const ver = versions.value.find((item) => item.id === activeId.value)
  if (ver) return (ver.format || 'md').toLowerCase()
  return (props.artifact.format || 'md').toLowerCase()
})
const isPdf = computed(() => activeFormat.value === 'pdf')
const isOffice = computed(() =>
  ['docx', 'xlsx', 'pptx'].includes(activeFormat.value))
const outline = computed<string[]>(() => preview.value?.structured?.outline ?? [])
const displayFilename = computed(() => preview.value?.filename || props.artifact.filename)
const displaySize = computed(() => preview.value?.size_bytes ?? props.artifact.size_bytes ?? 0)
const displayVersion = computed(() => preview.value?.version ?? props.artifact.version ?? 1)
const renderedMarkdown = computed(() => renderMarkdown(preview.value?.content || ''))

function revokePdfUrl(): void {
  if (!pdfUrl.value) return
  URL.revokeObjectURL(pdfUrl.value)
  pdfUrl.value = ''
}

async function loadPdfBlob(): Promise<void> {
  pdfLoading.value = true
  pdfError.value = ''
  revokePdfUrl()
  try {
    await ensureApiToken()
    const res = await fetch(`${getBaseUrl()}/documents/${encodeURIComponent(activeId.value)}/download`, {
      headers: withApiToken({}),
    })
    if (res.status === 404) throw new Error('文档不存在或已失效')
    if (!res.ok) throw new Error(`HTTP ${res.status} ${res.statusText}`.trim())
    pdfUrl.value = URL.createObjectURL(await res.blob())
  } catch (e: unknown) {
    pdfError.value = e instanceof Error ? e.message : 'PDF 预览加载失败'
  } finally {
    pdfLoading.value = false
  }
}

async function loadPreview(): Promise<void> {
  loading.value = true
  error.value = ''
  pdfError.value = ''
  if (!isPdf.value) revokePdfUrl()
  try {
    if (isPdf.value) {
      await loadPdfBlob()
      try {
        preview.value = await previewDocument(activeId.value) as DocumentPreviewData
      } catch {
        // PDF 内嵌预览已由 blob 承担；元数据/版本历史缺失不阻断查看
      }
    } else {
      preview.value = await previewDocument(activeId.value) as DocumentPreviewData
    }
  } catch (e: unknown) {
    error.value = e instanceof Error ? e.message : '文档预览加载失败'
  } finally {
    loading.value = false
  }
}

function selectVersion(docId: string): void {
  if (activeId.value === docId) return
  activeId.value = docId
  preview.value = null
  void loadPreview()
}

async function handleDownload(): Promise<void> {
  downloading.value = true
  try {
    await downloadDocument(activeId.value)
  } catch (e: unknown) {
    toast.error(`文档下载失败：${e instanceof Error ? e.message : '未知错误'}`)
  } finally {
    downloading.value = false
  }
}

async function handleEdit(): Promise<void> {
  if (sending.value || agentStore.isRunning) return
  const instruction = editInstruction.value.trim()
  const request = instruction
    ? `请修改刚才的文档 ${activeId.value}（${displayFilename.value}）：${instruction}`
    : `请修改刚才的文档 ${activeId.value}（${displayFilename.value}），优化内容与结构。`
  sending.value = true
  try {
    const accepted = await sshAi.sendMessage(request)
    if (accepted) emit('close')
  } catch (e: unknown) {
    toast.error(`发送修改请求失败：${e instanceof Error ? e.message : '未知错误'}`)
  } finally {
    sending.value = false
  }
}

onMounted(() => { void loadPreview() })
onBeforeUnmount(revokePdfUrl)
</script>

<style scoped>
.dp-meta {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  color: var(--text-secondary);
  font-size: 0.8462rem;
}
.dp-tag {
  padding: 2px var(--spacing-6);
  border-radius: var(--radius-sm);
  background: var(--bg-input);
  color: var(--text-secondary);
}
.dp-versions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--spacing-6);
}
.dp-versions-label {
  color: var(--text-secondary);
  font-size: 0.8462rem;
}
.dp-version-chip {
  padding: 2px var(--spacing-8);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  background: var(--bg-input);
  color: var(--text-secondary);
  font-size: 0.8462rem;
  cursor: pointer;
}
.dp-version-chip.active {
  border-color: var(--accent-primary);
  color: var(--accent-text);
}
.dp-outline {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-6);
}
.dp-outline-item {
  padding: 1px var(--spacing-6);
  border-radius: var(--radius-sm);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  color: var(--text-secondary);
  font-size: 0.7692rem;
}
.dp-state {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-8);
  min-height: 120px;
  color: var(--text-secondary);
  font-size: 0.9231rem;
}
.dp-error {
  color: var(--status-error-text);
}
.dp-pdf {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-8);
}
.dp-pdf-frame {
  width: 100%;
  height: 60vh;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  background: var(--bg-input);
}
.dp-content {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-8);
  min-height: 0;
}
.dp-markdown {
  max-height: 52vh;
  overflow: auto;
  padding: var(--spacing-10);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  background: var(--bg-input);
  font-size: 0.9231rem;
  line-height: var(--line-height-relaxed);
}
.dp-plain {
  margin: 0;
  max-height: 52vh;
  overflow: auto;
  padding: var(--spacing-10);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  background: var(--bg-input);
  color: var(--text-primary);
  font-family: var(--font-mono);
  font-size: 0.8462rem;
  line-height: var(--line-height-relaxed);
  white-space: pre-wrap;
  word-break: break-word;
}
.dp-truncated,
.dp-hint {
  margin: 0;
  color: var(--text-tertiary);
  font-size: 0.8462rem;
}
.dp-edit-input {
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
.dp-edit-input:focus {
  outline: none;
  border-color: var(--accent-primary);
}
</style>
