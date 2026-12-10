<template>
  <Teleport to="body">
    <Transition name="kep-fade" @after-leave="onAfterLeave">
      <div v-if="visible" class="kep-overlay" @click.self="requestClose">
        <div
          ref="dialogRef"
          class="kep-dialog"
          role="dialog"
          aria-modal="true"
          aria-labelledby="kep-title"
          tabindex="-1"
        >
          <header class="kep-head">
            <h2 id="kep-title" class="kep-title">{{ title }}</h2>
            <span v-if="entity" class="kep-tag" :class="entity.status">{{ STATUS_TEXT[entity.status] }}</span>
            <span v-if="entity && entity.confidence < 0.5" class="kep-tag weak">待确认</span>
            <button type="button" class="kep-close" title="关闭" aria-label="关闭" @click="requestClose">×</button>
          </header>

          <div class="kep-body">
            <p v-if="loading" class="kep-hint">正在加载实体详情…</p>
            <p v-else-if="error" class="kep-hint err">{{ error }}</p>
            <template v-else-if="entity">
              <section class="kep-sec">
                <h3 class="kep-h">基本信息</h3>
                <template v-if="editing">
                  <label class="kep-field">
                    名称
                    <input v-model="draft.name" class="kep-input">
                  </label>
                  <label class="kep-field">
                    类型
                    <input v-model="draft.type" class="kep-input">
                  </label>
                  <label class="kep-field">
                    别名（用逗号分隔）
                    <input v-model="draft.aliases" class="kep-input">
                  </label>
                </template>
                <dl v-else class="kep-meta">
                  <div><dt>类型</dt><dd>{{ entity.type }}</dd></div>
                  <div><dt>提及</dt><dd>{{ entity.mention_count }}</dd></div>
                  <div><dt>置信度</dt><dd>{{ pct(entity.confidence) }}</dd></div>
                  <div><dt>向量</dt><dd>{{ entity.has_embedding ? '已生成' : '未生成' }}</dd></div>
                </dl>
              </section>

              <section class="kep-sec">
                <h3 class="kep-h">别名</h3>
                <p v-if="!entity.aliases.length" class="kep-hint">还没有登记别名</p>
                <p v-else class="kep-aliases">
                  <span v-for="a in entity.aliases" :key="a" class="kep-chip">{{ a }}</span>
                </p>
              </section>

              <section class="kep-sec">
                <h3 class="kep-h">证据（{{ mentions.length }}）</h3>
                <p v-if="!mentions.length" class="kep-hint">还没有证据片段</p>
                <template v-else>
                  <ul class="kep-list">
                    <li v-for="(m, i) in shownMentions" :key="`${m.chunk_id}:${i}`" class="kep-row">
                      <span class="kep-main">{{ m.surface }}</span>
                      <span class="kep-sub">{{ mentionWhere(m) }}</span>
                      <button
                        v-if="m.doc_id"
                        type="button"
                        class="kep-link"
                        @click="openDoc(m.doc_id)"
                      >打开笔记</button>
                    </li>
                  </ul>
                  <p v-if="mentions.length > shownMentions.length" class="kep-hint">
                    只列了前 {{ shownMentions.length }} 条，共 {{ mentions.length }} 条
                  </p>
                </template>
              </section>

              <section class="kep-sec">
                <h3 class="kep-h">邻居（{{ relations.length }}）</h3>
                <p v-if="!relations.length" class="kep-hint">还没有关联实体</p>
                <ul v-else class="kep-list">
                  <li v-for="r in shownRelations" :key="r.id" class="kep-row">
                    <span class="kep-rel">{{ r.rel_type }}</span>
                    <button type="button" class="kep-link" @click="emit('navigate', otherEnd(r))">
                      {{ labelOf(otherEnd(r)) }}
                    </button>
                    <span class="kep-sub">权重 {{ num(r.weight) }} · 证据 {{ r.evidence_count }}</span>
                    <span v-if="r.confidence < 0.5" class="kep-tag weak">待确认</span>
                    <button
                      v-if="r.status !== 'rejected'"
                      type="button"
                      class="btn btn-sm btn-danger"
                      :disabled="busy"
                      @click="askRejectRelation(r)"
                    >驳回</button>
                  </li>
                </ul>
              </section>

              <section class="kep-sec">
                <h3 class="kep-h">视角（{{ perspectives.length }}）</h3>
                <p v-if="!perspectives.length" class="kep-hint">还没有角色表达过观点</p>
                <ul v-else class="kep-list">
                  <li v-for="p in perspectives" :key="p.role_id" class="kep-row">
                    <span class="kep-rel">{{ p.role_name }}</span>
                    <span class="kep-sub">{{ p.stance || '（无立场）' }} · 权重 {{ num(p.weight) }}</span>
                    <button
                      type="button"
                      class="btn btn-sm btn-danger"
                      :disabled="busy"
                      @click="askDeletePerspective(p)"
                    >删除</button>
                  </li>
                </ul>
                <div class="kep-merge">
                  <select v-model="perspDraft.role_id" class="kep-input">
                    <option value="">选择角色</option>
                    <option v-for="r in roles" :key="r.id" :value="r.id">{{ r.name }}</option>
                  </select>
                  <input
                    v-model="perspDraft.stance"
                    class="kep-input"
                    placeholder="这个角色怎么看它"
                    @keydown.enter="savePerspective"
                  >
                  <button
                    type="button"
                    class="btn btn-sm"
                    :disabled="busy || !perspDraft.role_id"
                    @click="savePerspective"
                  >保存视角</button>
                </div>
                <p v-if="!roles.length" class="kep-hint">还没有知识角色，先到角色设置里建一个</p>
              </section>

              <section class="kep-sec">
                <h3 class="kep-h">合并到其他实体</h3>
                <div class="kep-merge">
                  <input
                    v-model="mergeQuery"
                    class="kep-input"
                    placeholder="搜索目标实体"
                    @keydown.enter="searchTargets"
                  >
                  <button type="button" class="btn btn-sm" :disabled="busy" @click="searchTargets">搜索</button>
                </div>
                <p v-if="mergeError" class="kep-hint err">{{ mergeError }}</p>
                <ul v-if="targets.length" class="kep-list">
                  <li v-for="t in targets" :key="t.id" class="kep-row">
                    <span class="kep-main">{{ t.name }}</span>
                    <span class="kep-sub">{{ t.type }}</span>
                    <button type="button" class="btn btn-sm btn-danger" :disabled="busy" @click="askMerge(t)">
                      合并到此
                    </button>
                  </li>
                </ul>
              </section>

              <section class="kep-sec">
                <h3 class="kep-h">操作记录</h3>
                <p v-if="!audit.length" class="kep-hint">还没有人工操作</p>
                <ul v-else class="kep-list">
                  <li v-for="(a, i) in audit" :key="`${a.created_at}:${i}`" class="kep-row">
                    <span class="kep-rel">{{ a.action }}</span>
                    <span class="kep-sub">{{ a.actor }} · {{ a.reason || '无理由' }} · {{ a.created_at }}</span>
                  </li>
                </ul>
              </section>
            </template>
          </div>

          <footer class="kep-foot">
            <button type="button" class="btn btn-outline" @click="requestClose">关闭</button>
            <button
              v-if="editing"
              type="button"
              class="btn btn-outline btn-primary"
              :disabled="busy"
              @click="save"
            >保存</button>
            <button v-else type="button" class="btn btn-outline" :disabled="busy || !entity" @click="startEdit">
              编辑
            </button>
            <button
              type="button"
              class="btn btn-outline btn-danger"
              :disabled="busy || !canReject"
              @click="askReject"
            >驳回实体</button>
          </footer>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup lang="ts">
// 实体详情 —— 居中弹窗（本项目不保留任何抽屉）。卡面材质由 global.css 的
// [role="dialog"] 语义选择器统一给，这里只管 role 与版式。
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useModalFocusTrap } from '../../composables/useModalFocusTrap'
import { useConfirm } from '../../composables/useConfirm'
import { useToastStore } from '@/stores/toast'
import { useKnowledgeDocFocusStore } from '@/stores/knowledge-doc-focus'
import { toFriendlyMessage } from '@/api/base'
import { logWarn } from '@/utils/logger'
import {
  knowledgeGraphApi,
  type KgAuditEntry,
  type KgEntity,
  type KgMention,
  type KgPerspective,
  type KgRelation,
  type KgRole,
  type KgStatus,
} from '@/api/knowledge-graph'
import { collectByRole, unionById, unionByKey } from '../../../shared/knowledge-graph-roles'

const props = defineProps<{ entityId: string; nameOf?: (id: string) => string }>()
const emit = defineEmits<{ close: []; changed: []; navigate: [id: string]; renamed: [entity: KgEntity] }>()

const STATUS_TEXT: Record<KgStatus, string> = {
  active: '生效中',
  pending: '待处理',
  merged: '已合并',
  rejected: '已驳回',
}
const MENTION_LIMIT = 30
const RELATION_LIMIT = 50

const dialogRef = ref<HTMLElement | null>(null)
const visible = ref(false)
const loading = ref(false)
const error = ref('')
const entity = ref<KgEntity | null>(null)
const mentions = ref<KgMention[]>([])
const relations = ref<KgRelation[]>([])
const perspectives = ref<KgPerspective[]>([])
const audit = ref<KgAuditEntry[]>([])
const editing = ref(false)
const draft = ref({ name: '', type: '', aliases: '' })
const busy = ref(false)
const confirming = ref(false)
const mergeQuery = ref('')
const mergeError = ref('')
const targets = ref<KgEntity[]>([])
const roles = ref<KgRole[]>([])
const perspDraft = ref({ role_id: '', stance: '' })

const toast = useToastStore()
const docFocus = useKnowledgeDocFocusStore()
const { confirm } = useConfirm()
const { activate, deactivate, suspend, resume } = useModalFocusTrap(dialogRef, { initialFocus: '.kep-close' })

const title = computed(() => entity.value?.name ?? '实体详情')
const canReject = computed(() => entity.value?.status === 'active' || entity.value?.status === 'pending')
const shownMentions = computed(() => mentions.value.slice(0, MENTION_LIMIT))
const shownRelations = computed(() => relations.value.slice(0, RELATION_LIMIT))

const labelOf = (id: string) => props.nameOf?.(id) ?? id
const otherEnd = (r: KgRelation) => (r.src_id === props.entityId ? r.dst_id : r.src_id)
const pct = (v: number) => `${Math.round((Number.isFinite(v) ? v : 0) * 100)}%`
const num = (v: number) => (Number.isFinite(v) ? v.toFixed(2) : '—')

/** 证据的出处行：文档标题优先，其次切片小标题，最后才退回内部 id。 */
function mentionWhere(m: KgMention): string {
  const doc = m.doc_title || m.doc_id || '未知文档'
  const parts = [doc]
  if (m.heading) parts.push(m.heading)
  parts.push(`第 ${m.char_start}–${m.char_end} 字`)
  return parts.join(' · ')
}

/** 跳到笺纸看原文：先关面板（它是 Teleport 到 body 的，切页后仍会盖在新页上）。 */
function openDoc(docId: string) {
  docFocus.focus(docId)
  requestClose()
}

async function fetchDetail() {
  loading.value = true
  error.value = ''
  editing.value = false
  targets.value = []
  mergeQuery.value = ''
  mergeError.value = ''
  perspDraft.value = { role_id: '', stance: '' }
  try {
    await loadRoles()
    const parts = await collectByRole(roles.value.map(r => r.id), roleId =>
      knowledgeGraphApi.entity(props.entityId, roleId))
    const first = parts[0]
    entity.value = first.entity
    mentions.value = unionByKey(parts.map(p => p.mentions ?? []),
      m => `${m.chunk_id}:${m.offset}:${m.surface}`)
    relations.value = unionById(parts.map(p => p.relations ?? []))
    perspectives.value = first.perspectives ?? []
    audit.value = unionByKey(parts.map(p => p.audit ?? []),
      a => `${a.entity_id}:${a.action}:${a.created_at}:${a.reason}`)
  } catch (e) {
    entity.value = null
    error.value = toFriendlyMessage(e, '实体详情加载失败')
  } finally {
    loading.value = false
  }
}

/** 角色列表只拉一次：视角下拉需要它，但每次开面板都重拉是白跑一趟。 */
async function loadRoles() {
  if (roles.value.length) return
  try {
    const res = await knowledgeGraphApi.roles()
    roles.value = res.roles
  } catch (e) {
    // 拉不到角色只让视角下拉为空，不挡实体详情本身
    roles.value = []
    logWarn('knowledge-graph', '角色列表加载失败', e)
  }
}

function startEdit() {
  if (!entity.value) return
  draft.value = { name: entity.value.name, type: entity.value.type, aliases: entity.value.aliases.join('，') }
  editing.value = true
}

function splitAliases(raw: string): string[] {
  return raw.split(/[,，]/).map(s => s.trim()).filter(Boolean)
}

async function save() {
  if (!entity.value) return
  busy.value = true
  try {
    await knowledgeGraphApi.updateEntity(entity.value.id, {
      name: draft.value.name.trim(),
      type: draft.value.type.trim(),
      aliases: splitAliases(draft.value.aliases),
    })
    toast.success('已保存')
    await fetchDetail()
    if (entity.value) emit('renamed', entity.value)
  } catch (e) {
    toast.error(`保存失败：${toFriendlyMessage(e)}`)
  } finally {
    busy.value = false
  }
}

async function searchTargets() {
  mergeError.value = ''
  try {
    const res = await knowledgeGraphApi.entities({ q: mergeQuery.value.trim(), status: 'active', limit: 20 })
    targets.value = res.entities.filter(t => t.id !== props.entityId)
  } catch (e) {
    targets.value = []
    mergeError.value = toFriendlyMessage(e, '搜索目标实体失败')
  }
}

/** 二次确认压在弹窗上时让出 Tab 环形，确认框关掉再接回来 */
async function ask(title: string, message: string, confirmText: string): Promise<boolean> {
  confirming.value = true
  suspend()
  try {
    return await confirm({ title, message, confirmText, danger: true })
  } finally {
    confirming.value = false
    resume()
  }
}

async function askMerge(target: KgEntity) {
  if (!entity.value) return
  const ok = await ask('合并实体', `把「${entity.value.name}」合并进「${target.name}」？当前实体会标为已合并，图上不再出现。`, '合并')
  if (!ok) return
  busy.value = true
  try {
    await knowledgeGraphApi.mergeEntity(entity.value.id, target.id)
    toast.success('已合并')
    emit('changed')
    requestClose()
  } catch (e) {
    toast.error(`合并失败：${toFriendlyMessage(e)}`)
  } finally {
    busy.value = false
  }
}

async function askReject() {
  if (!entity.value) return
  const ok = await ask('驳回实体', `驳回「${entity.value.name}」？实体不会被删除，只标为已驳回。`, '驳回')
  if (!ok) return
  busy.value = true
  try {
    await knowledgeGraphApi.rejectEntity(entity.value.id)
    toast.success('已驳回')
    await fetchDetail()
    emit('changed')
  } catch (e) {
    toast.error(`驳回失败：${toFriendlyMessage(e)}`)
  } finally {
    busy.value = false
  }
}

async function askRejectRelation(r: KgRelation) {
  const ok = await ask('驳回关系', `驳回这条「${r.rel_type}」关系？关系不会被删除，只标为已驳回。`, '驳回')
  if (!ok) return
  busy.value = true
  try {
    await knowledgeGraphApi.rejectRelation(r.id)
    toast.success('已驳回关系')
    await fetchDetail()
    emit('changed')
  } catch (e) {
    toast.error(`驳回失败：${toFriendlyMessage(e)}`)
  } finally {
    busy.value = false
  }
}

async function savePerspective() {
  if (!entity.value || !perspDraft.value.role_id) return
  busy.value = true
  try {
    const res = await knowledgeGraphApi.setPerspective(entity.value.id, {
      role_id: perspDraft.value.role_id,
      stance: perspDraft.value.stance.trim(),
    })
    perspectives.value = res.perspectives ?? []
    perspDraft.value = { role_id: '', stance: '' }
    toast.success('已保存视角')
  } catch (e) {
    toast.error(`保存视角失败：${toFriendlyMessage(e)}`)
  } finally {
    busy.value = false
  }
}

async function askDeletePerspective(p: KgPerspective) {
  if (!entity.value) return
  const ok = await ask('删除视角', `删除「${p.role_name}」对「${entity.value.name}」的视角？`, '删除')
  if (!ok) return
  busy.value = true
  try {
    await knowledgeGraphApi.deletePerspective(entity.value.id, p.role_id)
    perspectives.value = perspectives.value.filter(x => x.role_id !== p.role_id)
    toast.success('已删除视角')
  } catch (e) {
    toast.error(`删除视角失败：${toFriendlyMessage(e)}`)
  } finally {
    busy.value = false
  }
}

function requestClose() {
  visible.value = false
}

function onAfterLeave() {
  deactivate()
  emit('close')
}

function onKeydown(e: KeyboardEvent) {
  // 确认框压在上面时 Esc 归它；否则一次按键会连弹窗一起关掉
  if (!visible.value || confirming.value || e.key !== 'Escape') return
  e.preventDefault()
  e.stopPropagation()
  requestClose()
}

watch(() => props.entityId, () => { void fetchDetail() })

onMounted(() => {
  visible.value = true
  activate()
  window.addEventListener('keydown', onKeydown, true)
  void loadRoles()
  void fetchDetail()
})

onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown, true)
  deactivate()
})
</script>

<style scoped>
.kep-overlay {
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

.kep-dialog {
  width: min(640px, calc(100vw - 48px));
  max-height: min(720px, calc(100vh - 96px));
  display: flex;
  flex-direction: column;
  overflow: hidden;
  /* 卡面底色 / 描边 / 圆角 / 投影由 global.css 的 [role="dialog"] 统一给 */
  outline: none;
}

.kep-head {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  padding: var(--spacing-12) var(--spacing-16);
  border-bottom: 1px solid var(--divider-primary);
}

.kep-title {
  margin: 0;
  min-width: 0;
  font-size: 1rem;
  font-weight: 600;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kep-close {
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
  font-size: 1.3846rem;
  line-height: var(--line-height-none);
}

.kep-close:hover {
  background: var(--bg-hover);
  color: var(--text-primary);
}

.kep-tag {
  flex: 0 0 auto;
  font-size: 0.7692rem;
  line-height: var(--line-height-relaxed);
  padding: 0 var(--spacing-6);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-sm);
  color: var(--text-secondary);
  white-space: nowrap;
}

.kep-tag.weak {
  color: var(--status-warn-text);
  border-color: color-mix(in srgb, var(--status-warn-text) 45%, transparent);
}

.kep-tag.rejected {
  color: var(--danger-text);
  border-color: color-mix(in srgb, var(--danger-text) 45%, transparent);
}

.kep-tag.merged {
  color: var(--text-tertiary);
}

.kep-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: var(--spacing-12) var(--spacing-16);
}

.kep-sec {
  padding-bottom: var(--spacing-12);
  margin-bottom: var(--spacing-12);
  border-bottom: 1px solid var(--divider-primary);
}

.kep-sec:last-child {
  border-bottom: 0;
  margin-bottom: 0;
  padding-bottom: 0;
}

.kep-h {
  margin: 0 0 var(--spacing-8);
  font-size: 0.9231rem;
  font-weight: 600;
  color: var(--text-primary);
}

.kep-hint {
  margin: 0;
  font-size: 0.8462rem;
  color: var(--text-tertiary);
}

.kep-hint.err {
  color: var(--danger-text);
}

.kep-meta {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-8) var(--spacing-20);
  margin: 0;
}

.kep-meta div {
  display: flex;
  gap: var(--spacing-6);
  font-size: 0.9231rem;
}

.kep-meta dt {
  color: var(--text-tertiary);
}

.kep-meta dd {
  margin: 0;
  color: var(--text-primary);
}

.kep-field {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  margin-bottom: var(--spacing-6);
  font-size: 0.9231rem;
  color: var(--text-secondary);
}

.kep-input {
  flex: 1;
  min-width: 0;
  height: var(--control-h-sm);
  padding: 0 var(--spacing-8);
  border: 1px solid var(--border-input);
  border-radius: var(--radius-sm);
  background: var(--bg-input);
  color: var(--text-primary);
  font-family: var(--font-sans);
  font-size: 0.9231rem;
}

.kep-merge {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  margin-bottom: var(--spacing-8);
}

.kep-aliases {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-6);
  margin: 0;
}

.kep-chip {
  font-size: 0.8462rem;
  padding: 0 var(--spacing-8);
  line-height: var(--line-height-pill);
  border-radius: var(--radius-pill);
  background: var(--bg-input);
  color: var(--text-secondary);
}

.kep-list {
  list-style: none;
  margin: 0;
  padding: 0;
}

.kep-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--spacing-8);
  padding: var(--spacing-6) 0;
  border-bottom: 1px solid var(--divider-primary);
  font-size: 0.9231rem;
}

.kep-row:last-child {
  border-bottom: 0;
}

.kep-main {
  color: var(--text-primary);
  font-weight: 600;
}

.kep-rel {
  color: var(--accent-cyan);
  font-family: var(--font-mono);
  font-size: 0.8462rem;
}

.kep-sub {
  color: var(--text-tertiary);
  font-size: 0.8462rem;
}

.kep-link {
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--accent-text);
  font-family: var(--font-sans);
  font-size: 0.9231rem;
  cursor: pointer;
}

.kep-link:hover {
  text-decoration: underline;
}

.kep-foot {
  flex: 0 0 auto;
  display: flex;
  justify-content: flex-end;
  gap: var(--spacing-8);
  padding: var(--spacing-12) var(--spacing-16);
  border-top: 1px solid var(--divider-primary);
  background: color-mix(in srgb, var(--bg-base) 20%, transparent);
}

.kep-fade-enter-active,
.kep-fade-leave-active {
  transition: opacity 0.15s ease;
}

.kep-fade-enter-active .kep-dialog,
.kep-fade-leave-active .kep-dialog {
  transition: transform 0.15s ease, opacity 0.15s ease;
}

.kep-fade-enter-from,
.kep-fade-leave-to {
  opacity: 0;
}

.kep-fade-enter-from .kep-dialog,
.kep-fade-leave-to .kep-dialog {
  transform: scale(0.96);
  opacity: 0;
}
</style>
