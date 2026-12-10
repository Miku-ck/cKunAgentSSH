<template>
  <Teleport to="body">
    <Transition name="kdp-fade" @after-leave="onAfterLeave">
      <div v-if="visible" class="kdp-overlay" @click.self="requestClose">
        <div
          ref="dialogRef"
          class="kdp-dialog"
          role="dialog"
          aria-modal="true"
          aria-labelledby="kdp-title"
          tabindex="-1"
        >
          <header class="kdp-head">
            <h2 id="kdp-title" class="kdp-title">{{ panelTitle }}</h2>
            <button type="button" class="kdp-close" title="关闭" aria-label="关闭" @click="requestClose">×</button>
          </header>

          <div class="kdp-body">
            <!-- 文件夹档：从属笔记清单（数据全在前端 containById，零请求） -->
            <template v-if="isFolder">
              <section class="kdp-sec">
                <h3 class="kdp-h">从属笔记（{{ folder?.docs.length ?? 0 }}）</h3>
                <p v-if="!folder?.docs.length" class="kdp-hint">该文件夹暂无可见笔记</p>
                <ul v-else class="kdp-list">
                  <li v-for="d in folder.docs" :key="d.id" class="kdp-row">
                    <button type="button" class="kdp-link" @click="emit('navigate-doc', d.id)">
                      {{ d.title || '未命名笔记' }}
                    </button>
                    <span class="kdp-tag">笔记</span>
                  </li>
                </ul>
                <p class="kdp-hint">点笔记名定位到图中的节点</p>
              </section>
            </template>

            <!-- 笔记档：元信息 + 提到的实体 -->
            <template v-else>
              <section class="kdp-sec">
                <dl class="kdp-meta">
                  <div><dt>文件夹</dt><dd>{{ doc?.folder_name || '（未归档）' }}</dd></div>
                  <div><dt>切片</dt><dd>{{ doc?.chunk_count }}</dd></div>
                  <div><dt>更新</dt><dd>{{ doc?.updated_at || '—' }}</dd></div>
                </dl>
              </section>

              <section class="kdp-sec">
                <h3 class="kdp-h">提到的实体（{{ entities.length }}）</h3>
                <p v-if="loading" class="kdp-hint">正在加载实体…</p>
                <p v-else-if="error" class="kdp-hint err">{{ error }}</p>
                <p v-else-if="!entities.length" class="kdp-hint">这篇笔记还没有可展示的实体</p>
                <ul v-else class="kdp-list">
                  <li v-for="e in entities" :key="e.id" class="kdp-row">
                    <button type="button" class="kdp-link" @click="emit('navigate', e.id)">{{ e.name }}</button>
                    <span class="kdp-tag">{{ typeLabel(e.type) }}</span>
                    <span v-if="e.surfaces.length" class="kdp-sub">{{ e.surfaces.join('、') }}</span>
                  </li>
                </ul>
                <p v-if="!loading && !error && truncated" class="kdp-hint">
                  只列了前 {{ MAX_DOC_ENTITIES }} 个实体，点节点可在图里展开全部
                </p>
              </section>
            </template>
          </div>

          <footer v-if="!isFolder" class="kdp-foot">
            <button type="button" class="btn btn-outline" @click="openDoc">打开这篇笔记</button>
            <button
              type="button"
              class="btn btn-outline btn-primary"
              :disabled="loading || !entities.length"
              @click="expandToGraph"
            >展开实体到图</button>
          </footer>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup lang="ts">
// 文档信息面板 —— 点图谱里的笔记节点弹出，回答「这篇笔记提到了哪些实体」；
// 文件夹档（props.folder）回答「这个文件夹里有哪些可见笔记」，壳层与焦点逻辑共用。
// 弹窗骨架与 KnowledgeEntityPanel 同一范式：Teleport + Transition + 共享焦点陷阱。
// 「展开实体到图」是显式动作 —— 点选节点本身不再往图里灌实体（2026-12-08 口径）。
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useModalFocusTrap } from '../../composables/useModalFocusTrap'
import { useKnowledgeDocFocusStore } from '@/stores/knowledge-doc-focus'
import { toFriendlyMessage } from '@/api/base'
import { KG_TYPE_LABEL, knowledgeGraphApi, type KgDocEntity, type KgDocNode } from '@/api/knowledge-graph'
import { collectByRole, unionById } from '../../../shared/knowledge-graph-roles'
import { logWarn } from '@/utils/logger'
import { MAX_DOC_ENTITIES } from '../../composables/knowledge-graph/limits'

const props = defineProps<{
  /** 笔记档（点笔记节点）：二选一必传 */
  doc?: KgDocNode | null
  /** 文件夹档（点文件夹节点）：从属笔记清单由视图从 containById 推导 */
  folder?: { id: string; name: string; docs: KgDocNode[] } | null
}>()
const emit = defineEmits<{ close: []; navigate: [id: string]; 'navigate-doc': [id: string]; expand: [] }>()

const isFolder = computed(() => !props.doc && !!props.folder)
const panelTitle = computed(() =>
  isFolder.value ? (props.folder?.name || '未命名文件夹') : (props.doc?.title || '未命名笔记'))

const dialogRef = ref<HTMLElement | null>(null)
const visible = ref(false)
const loading = ref(false)
const error = ref('')
const entities = ref<KgDocEntity[]>([])
const truncated = ref(false)

const docFocus = useKnowledgeDocFocusStore()
const { activate, deactivate } = useModalFocusTrap(dialogRef, { initialFocus: '.kdp-close' })

const typeLabel = (type: string) => KG_TYPE_LABEL[type] ?? type

/** 角色列表只拉一次：实体要按角色各取一份再合并（文档可能只对部分角色可见）。 */
let roleIds: string[] | null = null
async function loadRoleIds(): Promise<string[]> {
  if (roleIds) return roleIds
  try {
    roleIds = (await knowledgeGraphApi.roles()).roles.map(r => r.id)
  } catch (e) {
    // 拉不到角色就退化成「只放行 global」，与不给 role_id 的后端口径一致
    logWarn('knowledge-graph', '角色列表加载失败', e)
    roleIds = []
  }
  return roleIds
}

async function fetchEntities() {
  if (isFolder.value) return
  loading.value = true
  error.value = ''
  try {
    const ids = await loadRoleIds()
    // limit 多要一个：只有真超出后端上限才知道该不该提示「未列全」
    const parts = await collectByRole(ids, roleId =>
      knowledgeGraphApi.docEntities(props.doc!.id, { role_id: roleId, limit: MAX_DOC_ENTITIES + 1 }))
    const all = unionById(parts.map(p => p.entities))
    truncated.value = all.length > MAX_DOC_ENTITIES
    entities.value = all.slice(0, MAX_DOC_ENTITIES)
  } catch (e) {
    entities.value = []
    error.value = toFriendlyMessage(e, '实体列表加载失败')
  } finally {
    loading.value = false
  }
}

/** 跳到笺纸看原文：先关面板（Teleport 到 body，切页后仍会盖在新页上）。
 * 只在笔记档可达（footer 已按 isFolder 隐藏），id 断言与非空兜底一致。 */
function openDoc() {
  if (!props.doc) return
  docFocus.focus(props.doc.id)
  requestClose()
}

function expandToGraph() {
  emit('expand')
  requestClose()
}

function requestClose() {
  visible.value = false
}

function onAfterLeave() {
  deactivate()
  emit('close')
}

function onKeydown(e: KeyboardEvent) {
  if (!visible.value || e.key !== 'Escape') return
  e.preventDefault()
  e.stopPropagation()
  requestClose()
}

onMounted(() => {
  visible.value = true
  activate()
  window.addEventListener('keydown', onKeydown, true)
  void fetchEntities()
})

onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown, true)
  deactivate()
})
</script>

<style scoped>
.kdp-overlay {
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

.kdp-dialog {
  width: min(560px, calc(100vw - 48px));
  max-height: min(640px, calc(100vh - 96px));
  display: flex;
  flex-direction: column;
  overflow: hidden;
  /* 卡面底色 / 描边 / 圆角 / 投影由 global.css 的 [role="dialog"] 统一给 */
  outline: none;
}

.kdp-head {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  padding: var(--spacing-12) var(--spacing-16);
  border-bottom: 1px solid var(--divider-primary);
}

.kdp-title {
  margin: 0;
  min-width: 0;
  font-size: 1rem;
  font-weight: 600;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kdp-close {
  margin-left: auto;
  flex: 0 0 auto;
  width: 26px;
  height: 26px;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-secondary);
  cursor: pointer;
}

.kdp-close:hover {
  background: var(--bg-hover);
  color: var(--text-primary);
}

.kdp-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  padding: var(--spacing-16);
  display: flex;
  flex-direction: column;
  gap: var(--spacing-16);
}

.kdp-sec {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-8);
}

.kdp-meta {
  margin: 0;
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: var(--spacing-8) var(--spacing-12);
}

.kdp-meta dt {
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}

.kdp-meta dd {
  margin: 0;
  font-size: 0.8462rem;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kdp-h {
  margin: 0;
  font-size: 0.8462rem;
  font-weight: 600;
  color: var(--text-secondary);
}

.kdp-hint {
  margin: 0;
  font-size: 0.8462rem;
  color: var(--text-tertiary);
}

.kdp-hint.err {
  color: var(--status-error-text);
}

.kdp-list {
  margin: 0;
  padding: 0;
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-4);
}

.kdp-row {
  display: flex;
  align-items: baseline;
  gap: var(--spacing-8);
  min-width: 0;
}

.kdp-link {
  flex: 0 1 auto;
  padding: 0;
  border: none;
  background: none;
  font-size: 0.9231rem;
  color: var(--accent-text);
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kdp-link:hover {
  text-decoration: underline;
}

.kdp-tag {
  flex: none;
  padding: 0 var(--spacing-8);
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-subtle);
  font-size: 0.6923rem;
  color: var(--text-secondary);
}

.kdp-sub {
  min-width: 0;
  font-size: 0.7692rem;
  color: var(--text-tertiary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kdp-foot {
  flex: 0 0 auto;
  display: flex;
  justify-content: flex-end;
  gap: var(--spacing-8);
  padding: var(--spacing-12) var(--spacing-16);
  border-top: 1px solid var(--divider-primary);
}

.kdp-fade-enter-active,
.kdp-fade-leave-active {
  transition: opacity 0.18s ease;
}

.kdp-fade-enter-from,
.kdp-fade-leave-to {
  opacity: 0;
}
</style>
