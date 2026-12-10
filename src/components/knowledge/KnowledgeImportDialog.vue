<template>
  <Teleport to="body">
    <Transition name="kid-fade" appear @after-leave="emit('close')">
      <div v-if="visible" class="kid-overlay" @mousedown.self="onRequestClose">
        <div
          ref="dialogRef"
          class="kid-dialog"
          role="dialog"
          aria-modal="true"
          :aria-labelledby="titleId"
          tabindex="-1"
        >
          <div class="kid-head">
            <h2 :id="titleId" class="kid-title">导入文档</h2>
            <button type="button" class="kid-close" title="关闭" aria-label="关闭" @click="onRequestClose">×</button>
          </div>

          <div class="kid-tabs" role="tablist">
            <button
              v-for="tab in TABS"
              :key="tab.key"
              type="button"
              role="tab"
              class="seg-btn"
              :class="{ on: kind === tab.key }"
              :aria-selected="kind === tab.key"
              @click="kind = tab.key"
            >{{ tab.label }}</button>
          </div>

          <div class="kid-body">
            <div v-if="kind === 'file'" class="kid-pane">
              <input
                class="kid-file"
                type="file"
                multiple
                accept=".pdf,.docx,.md,.markdown,.txt,.rst,.log,.text,.html,.htm,.xhtml,.json,.yaml,.yml,.toml,.csv,.tsv,.xml"
                aria-label="选择要上传的文件（可多选）"
                @change="onFile"
              />
              <p class="kid-hint">
                支持 PDF、Word(.docx)、Markdown、纯文本、HTML、JSON/YAML、CSV 等，可一次多选。
                文本 10MB、二进制 20MB 以内；解析失败的文件会单独写明原因，不会静默产出空文档。
              </p>
              <p v-if="pickedLabel" class="kid-picked">{{ pickedLabel }}</p>
            </div>

            <div v-else-if="kind === 'url'" class="kid-pane">
              <label class="kid-field" :for="urlId">
                <span class="kid-field-label">网页地址</span>
                <input
                  :id="urlId"
                  v-model="url"
                  class="kid-input"
                  type="url"
                  placeholder="https://example.com/docs/page"
                />
              </label>
              <p class="kid-hint">后端抓取正文并切成切片；抓不到正文时文档会标成失败并写明原因。</p>
            </div>

            <div v-else class="kid-pane">
              <label class="kid-field" :for="convId">
                <span class="kid-field-label">历史会话</span>
                <select :id="convId" v-model="conversationId" class="kid-input">
                  <option value="">{{ loadingConvs ? '正在加载会话…' : '选择一条会话' }}</option>
                  <option v-for="c in conversations" :key="c.id" :value="c.id">{{ c.title || c.id }}</option>
                </select>
              </label>
              <p class="kid-hint">把这条会话的对话内容抽成一篇文档，切片后进入队列。</p>
            </div>

            <div class="kid-shared">
              <label class="kid-field" :for="visId">
                <span class="kid-field-label">可见性</span>
                <select :id="visId" v-model="visibility" class="kid-input">
                  <option value="global">全部角色</option>
                  <option value="role">仅本角色</option>
                  <option value="private">仅自己</option>
                </select>
              </label>
              <label class="kid-field" :for="authorId">
                <span class="kid-field-label">作者角色</span>
                <select :id="authorId" v-model="authorRoleId" class="kid-input">
                  <option value="">未指定</option>
                  <option v-for="role in store.roles" :key="role.id" :value="role.id">{{ role.name }}</option>
                </select>
              </label>
            </div>

            <p v-if="localError || store.error" class="kid-error">{{ localError || store.error }}</p>
          </div>

          <div class="kid-foot">
            <button type="button" class="btn btn-outline" @click="onRequestClose">取消</button>
            <button
              type="button"
              class="btn btn-outline btn-primary"
              :disabled="submitting"
              @click="onSubmit"
            >导入</button>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, useId } from 'vue'
import type { Conversation } from '@/api/core'
import { api } from '@/api/core'
import { toFriendlyMessage } from '@/api/base'
import type { KnowledgeVisibility } from '@/api/knowledge'
import { useKnowledgeStore } from '@/stores/knowledge'
import { useModalFocusTrap } from '@/composables/useModalFocusTrap'

const emit = defineEmits<{
  close: []
  imported: []
}>()

const store = useKnowledgeStore()
const dialogRef = ref<HTMLElement | null>(null)
const trap = useModalFocusTrap(dialogRef, { initialFocus: '.kid-close' })

const titleId = useId()
const urlId = useId()
const convId = useId()
const visId = useId()
const authorId = useId()

type ImportKind = 'file' | 'url' | 'session'
const TABS: { key: ImportKind; label: string }[] = [
  { key: 'file', label: '文件' },
  { key: 'url', label: '网页' },
  { key: 'session', label: '会话' },
]

const visible = ref(true)
const kind = ref<ImportKind>('file')
const files = ref<File[]>([])
const url = ref('')
const conversationId = ref('')
const conversations = ref<Conversation[]>([])
const loadingConvs = ref(false)
const visibility = ref<KnowledgeVisibility>('global')
const authorRoleId = ref('')
const submitting = ref(false)
const localError = ref('')

function onFile(e: Event): void {
  files.value = Array.from((e.target as HTMLInputElement).files ?? [])
  localError.value = ''
}

const pickedLabel = computed(() => {
  const list = files.value
  if (!list.length) return ''
  return list.length === 1 ? `已选择：${list[0].name}` : `已选择 ${list.length} 个文件`
})

function isHttpUrl(value: string): boolean {
  try {
    const parsed = new URL(value)
    return parsed.protocol === 'http:' || parsed.protocol === 'https:'
  } catch {
    return false
  }
}

async function onSubmit(): Promise<void> {
  if (submitting.value) return
  localError.value = ''
  if (!authorRoleId.value) {
    localError.value = '导入要指定作者角色'
    return
  }
  let ok = false
  if (kind.value === 'file') {
    if (!files.value.length) {
      localError.value = '先选一个文件'
      return
    }
    submitting.value = true
    const res = await store.uploadDocs(files.value, visibility.value, authorRoleId.value)
    submitting.value = false
    if (res.failed.length) {
      // 部分成功也留在对话框里：失败明细要连着「已入库 N 篇」一起看才明白
      localError.value = res.ok > 0
        ? `已入库 ${res.ok} 篇，${res.failed.length} 篇失败：${res.failed.join('；')}`
        : res.failed.join('；')
      return
    }
    emit('imported')
    visible.value = false
  } else if (kind.value === 'url') {
    const trimmed = url.value.trim()
    if (!isHttpUrl(trimmed)) {
      localError.value = '网页地址要写成 http:// 或 https:// 开头的完整地址'
      return
    }
    submitting.value = true
    ok = await store.importFromUrl(trimmed, visibility.value, authorRoleId.value)
  } else {
    if (!conversationId.value) {
      localError.value = '先选一条会话'
      return
    }
    submitting.value = true
    ok = await store.importFromSession(conversationId.value, visibility.value, authorRoleId.value)
  }
  submitting.value = false
  if (!ok) return
  emit('imported')
  visible.value = false
}

function onRequestClose(): void {
  visible.value = false
}

function onKeydown(e: KeyboardEvent): void {
  if (e.key !== 'Escape' || !visible.value) return
  e.preventDefault()
  onRequestClose()
}

onMounted(async () => {
  window.addEventListener('keydown', onKeydown)
  trap.activate()
  store.clearError()
  authorRoleId.value = store.currentRoleId
  loadingConvs.value = true
  try {
    conversations.value = await api.listConversations(50, 0)
  } catch (e) {
    localError.value = toFriendlyMessage(e, '加载历史会话失败，请稍后重试')
  } finally {
    loadingConvs.value = false
  }
})

onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown)
  trap.deactivate()
})
</script>

<style scoped>
.kid-overlay {
  position: fixed;
  inset: 0;
  z-index: var(--z-modal);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: var(--spacing-24);
  background: var(--scrim);
  backdrop-filter: blur(2px);
}

.kid-dialog {
  display: flex;
  flex-direction: column;
  width: min(560px, 100%);
  max-height: min(86vh, 640px);
  outline: none;
}

.kid-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--spacing-12);
  padding: var(--spacing-12) var(--spacing-16);
  border-bottom: 1px solid var(--divider-primary);
}

.kid-title {
  margin: 0;
  font-size: 1.0769rem;
  font-weight: 600;
  color: var(--text-primary);
}

.kid-close {
  width: var(--control-h-sm);
  height: var(--control-h-sm);
  border: none;
  background: transparent;
  color: var(--text-tertiary);
  font-size: 1.2308rem;
  line-height: var(--line-height-none);
  border-radius: var(--radius-sm);
  cursor: pointer;
}

.kid-close:hover { color: var(--text-primary); background: var(--bg-hover); }

.kid-tabs {
  display: flex;
  gap: var(--spacing-4);
  padding: var(--spacing-8) var(--spacing-16);
  border-bottom: 1px solid var(--divider-primary);
}

.kid-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-12);
  padding: var(--spacing-16);
}

.kid-pane {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-8);
}

.kid-shared {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-12);
  padding-top: var(--spacing-12);
  border-top: 1px solid var(--divider-primary);
}

.kid-field {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-4);
  min-width: 200px;
  flex: 1;
}

.kid-field-label {
  font-size: 0.8077rem;
  color: var(--text-tertiary);
}

.kid-input {
  height: var(--control-h-sm);
  padding: 0 var(--spacing-8);
  background: var(--bg-input);
  border: 1px solid var(--border-input);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font-family: var(--font-sans);
  font-size: 0.9231rem;
}

.kid-input:focus-visible { border-color: var(--accent-primary); }

.kid-file {
  font-family: var(--font-sans);
  font-size: 0.8846rem;
  color: var(--text-secondary);
}

.kid-hint {
  margin: 0;
  font-size: 0.8077rem;
  line-height: var(--line-height-relaxed);
  color: var(--text-tertiary);
}

.kid-picked {
  margin: 0;
  font-size: 0.8462rem;
  color: var(--text-secondary);
}

.kid-error {
  margin: 0;
  font-size: 0.8462rem;
  color: var(--status-error-text);
}

.kid-foot {
  display: flex;
  justify-content: flex-end;
  gap: var(--spacing-8);
  padding: var(--spacing-12) var(--spacing-16);
  border-top: 1px solid var(--divider-primary);
}

.kid-fade-enter-active,
.kid-fade-leave-active { transition: opacity 0.18s ease; }
.kid-fade-enter-from,
.kid-fade-leave-to { opacity: 0; }
</style>
