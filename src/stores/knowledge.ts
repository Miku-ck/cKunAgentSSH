/**
 * 知识库 Store —— 全局角色视角 + 文档 / 队列 / 角色 / 画像的投影。
 *
 * currentRoleId 是全局视角：列表 / 检索 / 统计请求都带它，可见性由后端在 SQL 层
 * 过滤，前端不做二次过滤。`knowledge_scope='none'` 是显式「不读知识」，这里只把
 * role_id 原样发出去，绝不回落成「全部」。
 *
 * 错误不吞：每个动作失败都把可读文案留在 `error` 里给 UI 显示，同时 logError。
 */
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { toFriendlyMessage } from '@/api/base'
import {
  knowledgeApi,
  type KnowledgeDocCreatePayload,
  type KnowledgeDocDetail,
  type KnowledgeDocPatch,
  type KnowledgeDocRow,
  type KnowledgeDocStatus,
  type KnowledgeChunkContext,
  type KnowledgeJob,
  type KnowledgeJobStreamEvent,
  type KnowledgeProfileItem,
  type KnowledgeProfilePatch,
  type KnowledgeRole,
  type KnowledgeRoleCreatePayload,
  type KnowledgeRolePatch,
  type KnowledgeScope,
  type KnowledgeSearchHit,
  type KnowledgeSourceType,
  type KnowledgeStats,
  type KnowledgeVisibility,
} from '@/api/knowledge'
import { logError, logWarn } from '@/utils/logger'

const ROLE_KEY = 'ckun.knowledge.current-role'

export interface KnowledgeDocFilters {
  source_type: KnowledgeSourceType | ''
  status: KnowledgeDocStatus | ''
  q: string
}

function readRoleId(): string {
  try {
    if (typeof localStorage === 'undefined') return ''
    const raw = localStorage.getItem(ROLE_KEY)
    return typeof raw === 'string' ? raw : ''
  } catch {
    // 单测跑在 node 环境 / localStorage 被禁用：读不到就当没选过角色
    return ''
  }
}

function persistRoleId(id: string): void {
  try {
    if (typeof localStorage === 'undefined') return
    if (id) localStorage.setItem(ROLE_KEY, id)
    else localStorage.removeItem(ROLE_KEY)
  } catch {
    // 配额满 / 隐私模式：视角在本进程内仍生效，只是不跨重启保留
  }
}

export const useKnowledgeStore = defineStore('knowledge', () => {
  const currentRoleId = ref(readRoleId())
  const roles = ref<KnowledgeRole[]>([])
  const filters = ref<KnowledgeDocFilters>({ source_type: '', status: '', q: '' })
  const docs = ref<KnowledgeDocRow[]>([])
  const docsTotal = ref(0)
  const currentDoc = ref<KnowledgeDocDetail | null>(null)
  const query = ref('')
  const hits = ref<KnowledgeSearchHit[]>([])
  const jobStatus = ref('')
  const jobs = ref<KnowledgeJob[]>([])
  const jobsTotal = ref(0)
  const jobProgress = ref<KnowledgeJobStreamEvent | null>(null)
  const streamError = ref('')
  const profile = ref<KnowledgeProfileItem[]>([])
  const stats = ref<KnowledgeStats | null>(null)
  const loading = ref(false)
  const error = ref('')

  const currentRole = computed<KnowledgeRole | null>(
    () => roles.value.find(r => r.id === currentRoleId.value) ?? null,
  )
  /** scope='none' 照实返回，由 UI 解释成「该角色不读知识」 */
  const roleScope = computed<KnowledgeScope | ''>(() => currentRole.value?.knowledge_scope ?? '')

  // 过期响应守卫：切角色 / 连打检索时，晚到的旧响应不得覆盖新结果
  let viewSeq = 0
  let docsSeq = 0
  let searchSeq = 0

  function clearError(): void {
    error.value = ''
  }

  async function run<T>(label: string, fn: () => Promise<T>): Promise<T | null> {
    error.value = ''
    try {
      return await fn()
    } catch (e) {
      error.value = toFriendlyMessage(e, `${label}失败，请稍后重试`)
      logError('knowledge', `${label}失败:`, e)
      return null
    }
  }

  // ── 角色视角 ──

  async function loadRoles(): Promise<void> {
    const res = await run('加载角色', () => knowledgeApi.listRoles())
    if (!res) return
    roles.value = res.roles
    if (currentRoleId.value && !roles.value.some(r => r.id === currentRoleId.value)) {
      // 持久化的角色已被删除：留着会让每个请求都静默空返回
      logWarn('knowledge', `持久化的角色 ${currentRoleId.value} 已不存在，回落到未选择角色`)
      currentRoleId.value = ''
      persistRoleId('')
    }
  }

  /** 切角色：列表 / 检索 / 统计全部按新视角重拉，详情作废 */
  async function setRole(id: string): Promise<void> {
    if (id === currentRoleId.value) return
    viewSeq += 1
    currentRoleId.value = id
    persistRoleId(id)
    currentDoc.value = null
    await Promise.all([loadDocs(), loadStats(), search(query.value)])
  }

  // ── 文档 ──

  async function loadDocs(): Promise<void> {
    const view = viewSeq
    const mine = ++docsSeq
    loading.value = true
    const res = await run('加载文档列表', () => knowledgeApi.listDocs({
      role_id: currentRoleId.value,
      source_type: filters.value.source_type || undefined,
      status: filters.value.status || undefined,
      q: filters.value.q || undefined,
    }))
    if (view !== viewSeq || mine !== docsSeq) return
    loading.value = false
    if (res) {
      docs.value = res.items
      docsTotal.value = res.total
    }
  }

  async function setFilters(patch: Partial<KnowledgeDocFilters>): Promise<void> {
    filters.value = { ...filters.value, ...patch }
    await loadDocs()
  }

  async function loadDoc(id: string): Promise<void> {
    const res = await run('加载文档详情', () => knowledgeApi.getDoc(id))
    if (res) currentDoc.value = res
  }

  /** 切片在原文里的落点，编辑器据此高亮 [char_start, char_end) */
  async function loadChunkContext(docId: string, chunkId: string): Promise<KnowledgeChunkContext | null> {
    return run('加载切片出处', () => knowledgeApi.getChunkContext(docId, chunkId))
  }

  async function createManualDoc(payload: KnowledgeDocCreatePayload): Promise<KnowledgeDocRow | null> {
    const created = await run('新建文档', () => knowledgeApi.createDoc(payload))
    if (created) await Promise.all([loadDocs(), loadStats()])
    return created
  }

  async function updateDoc(id: string, patch: KnowledgeDocPatch): Promise<boolean> {
    const res = await run('保存文档', () => knowledgeApi.updateDoc(id, patch))
    if (!res) return false
    await Promise.all([loadDoc(id), loadDocs()])
    return true
  }

  async function deleteDoc(id: string): Promise<boolean> {
    const res = await run('删除文档', () => knowledgeApi.deleteDoc(id))
    if (!res) return false
    if (currentDoc.value?.id === id) currentDoc.value = null
    await Promise.all([loadDocs(), loadStats()])
    return true
  }

  async function reindexDoc(id: string): Promise<boolean> {
    const res = await run('重建索引', () => knowledgeApi.reindexDoc(id))
    if (!res) return false
    await Promise.all([loadDocs(), loadJobs()])
    return true
  }

  // ── 入库 ──

  async function uploadDoc(
    file: File, visibility: KnowledgeVisibility, authorRoleId: string,
  ): Promise<boolean> {
    const res = await run('上传文档', () => knowledgeApi.uploadDoc(file, visibility, authorRoleId))
    if (!res) return false
    await Promise.all([loadDocs(), loadStats(), loadJobs()])
    return true
  }

  /** 批量上传：逐个顺序入库 —— 服务端的同内容去重按落库先后生效，并发会撞去重窗口。
   *  失败明细只返回不写 store.error：部分成功时由调用方（导入对话框）就近展示。 */
  async function uploadDocs(
    files: File[], visibility: KnowledgeVisibility, authorRoleId: string,
  ): Promise<{ ok: number; failed: string[] }> {
    const failed: string[] = []
    let ok = 0
    for (const f of files) {
      try {
        await knowledgeApi.uploadDoc(f, visibility, authorRoleId)
        ok += 1
      } catch (e) {
        failed.push(`${f.name}：${toFriendlyMessage(e, '导入失败')}`)
      }
    }
    if (ok > 0) await Promise.all([loadDocs(), loadStats(), loadJobs()])
    return { ok, failed }
  }

  async function importFromUrl(
    url: string, visibility: KnowledgeVisibility, authorRoleId: string,
  ): Promise<boolean> {
    const res = await run('从网页导入', () =>
      knowledgeApi.createDocFromUrl({ url, visibility, author_role_id: authorRoleId }))
    if (!res) return false
    await Promise.all([loadDocs(), loadStats(), loadJobs()])
    return true
  }

  async function importFromSession(
    conversationId: string, visibility: KnowledgeVisibility, authorRoleId: string,
  ): Promise<boolean> {
    const res = await run('从会话抽取', () =>
      knowledgeApi.createDocFromSession({
        conversation_id: conversationId, visibility, author_role_id: authorRoleId,
      }))
    if (!res) return false
    await Promise.all([loadDocs(), loadStats(), loadJobs()])
    return true
  }

  // ── 检索 / 统计 ──

  async function search(q: string): Promise<void> {
    const view = viewSeq
    const mine = ++searchSeq
    const trimmed = q.trim()
    query.value = trimmed
    if (!trimmed) {
      hits.value = []
      return
    }
    const res = await run('检索知识', () =>
      knowledgeApi.search({ role_id: currentRoleId.value, q: trimmed }))
    if (view !== viewSeq || mine !== searchSeq) return
    if (res) hits.value = res.hits
  }

  async function loadStats(): Promise<void> {
    const view = viewSeq
    const res = await run('加载统计', () => knowledgeApi.stats(currentRoleId.value))
    if (view !== viewSeq) return
    if (res) stats.value = res
  }

  // ── 队列 ──

  async function loadJobs(status = jobStatus.value): Promise<void> {
    jobStatus.value = status
    const res = await run('加载队列', () => knowledgeApi.listJobs({ status: status || undefined }))
    if (res) {
      jobs.value = res.items
      jobsTotal.value = res.total
    }
  }

  /** 只有 failed 可重试；其它状态后端返回 404，UI 不给入口 */
  async function retryJob(id: string): Promise<boolean> {
    const res = await run('重试任务', () => knowledgeApi.retryJob(id))
    if (!res) return false
    await loadJobs()
    return true
  }

  async function runWorker(): Promise<boolean> {
    const res = await run('触发消费', () => knowledgeApi.runWorker())
    if (!res) return false
    await loadJobs()
    return true
  }

  /** SSE 进度归并：未知 job（刚投的）触发一次重拉，已知的就地更新 */
  function applyJobEvent(event: KnowledgeJobStreamEvent): void {
    jobProgress.value = event
    if (!event.job_id) return
    const job = jobs.value.find(j => j.id === event.job_id)
    if (!job) {
      void loadJobs()
      return
    }
    if (event.status) job.status = event.status
    if (event.error) job.last_error = event.error
  }

  function setStreamError(message: string): void {
    streamError.value = message
  }

  // ── 角色 CRUD ──

  async function createRole(payload: KnowledgeRoleCreatePayload): Promise<KnowledgeRole | null> {
    const created = await run('新建角色', () => knowledgeApi.createRole(payload))
    if (created) await loadRoles()
    return created
  }

  async function createRoleFromPersona(personaId: string): Promise<KnowledgeRole | null> {
    const created = await run('从人格复制角色', () => knowledgeApi.createRoleFromPersona(personaId))
    if (created) await loadRoles()
    return created
  }

  async function updateRole(id: string, patch: KnowledgeRolePatch): Promise<boolean> {
    const res = await run('保存角色', () => knowledgeApi.updateRole(id, patch))
    if (!res) return false
    await loadRoles()
    return true
  }

  async function deleteRole(id: string): Promise<boolean> {
    const res = await run('删除角色', () => knowledgeApi.deleteRole(id))
    if (!res) return false
    if (currentRoleId.value === id) {
      currentRoleId.value = ''
      persistRoleId('')
    }
    await loadRoles()
    return true
  }

  async function loadRoleDocs(id: string): Promise<string[]> {
    const res = await run('加载角色白名单', () => knowledgeApi.getRoleDocs(id))
    return res?.doc_ids ?? []
  }

  async function saveRoleDocs(id: string, docIds: string[]): Promise<boolean> {
    const res = await run('保存角色白名单', () => knowledgeApi.setRoleDocs(id, docIds))
    if (!res) return false
    await loadDocs()
    return true
  }

  // ── 用户画像 ──

  async function loadProfile(): Promise<void> {
    const res = await run('加载用户画像', () => knowledgeApi.getProfile())
    if (res) profile.value = res.items
  }

  async function updateProfile(id: string, patch: KnowledgeProfilePatch): Promise<boolean> {
    const res = await run('更新画像', () => knowledgeApi.updateProfile(id, patch))
    if (!res) return false
    await loadProfile()
    return true
  }

  return {
    currentRoleId,
    currentRole,
    roleScope,
    roles,
    filters,
    docs,
    docsTotal,
    currentDoc,
    query,
    hits,
    jobStatus,
    jobs,
    jobsTotal,
    jobProgress,
    streamError,
    profile,
    stats,
    loading,
    error,
    clearError,
    loadRoles,
    setRole,
    loadDocs,
    setFilters,
    loadDoc,
    loadChunkContext,
    createManualDoc,
    updateDoc,
    deleteDoc,
    reindexDoc,
    uploadDoc,
    uploadDocs,
    importFromUrl,
    importFromSession,
    search,
    loadStats,
    loadJobs,
    retryJob,
    runWorker,
    applyJobEvent,
    setStreamError,
    createRole,
    createRoleFromPersona,
    updateRole,
    deleteRole,
    loadRoleDocs,
    saveRoleDocs,
    loadProfile,
    updateProfile,
  }
})
