/**
 * 知识库 Store —— 文档 / 检索 / 队列 / 画像的投影。
 *
 * 当前版本知识库不做角色绑定：请求不带 role_id，列表与检索由后端给全量
 * global 文档。错误不吞：每个动作失败都把可读文案留在 `error` 里给 UI 显示，
 * 同时 logError。
 */
import { ref } from 'vue'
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
  type KnowledgeSearchHit,
  type KnowledgeSourceType,
  type KnowledgeStats,
} from '@/api/knowledge'
import { logError } from '@/utils/logger'

export interface KnowledgeDocFilters {
  source_type: KnowledgeSourceType | ''
  status: KnowledgeDocStatus | ''
  q: string
}

export const useKnowledgeStore = defineStore('knowledge', () => {
  const filters = ref<KnowledgeDocFilters>({ source_type: '', status: '', q: '' })
  const docs = ref<KnowledgeDocRow[]>([])
  const docsTotal = ref(0)
  const currentDoc = ref<KnowledgeDocDetail | null>(null)
  const query = ref('')
  const hits = ref<KnowledgeSearchHit[]>([])
  const searching = ref(false)
  const jobStatus = ref('')
  const jobs = ref<KnowledgeJob[]>([])
  const jobsTotal = ref(0)
  const jobProgress = ref<KnowledgeJobStreamEvent | null>(null)
  const streamError = ref('')
  const profile = ref<KnowledgeProfileItem[]>([])
  const stats = ref<KnowledgeStats | null>(null)
  const loading = ref(false)
  const error = ref('')

  // 过期响应守卫：连打检索 / 连切文档时，晚到的旧响应不得覆盖新结果
  let docsSeq = 0
  let searchSeq = 0
  let docSeq = 0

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

  // ── 文档 ──

  async function loadDocs(): Promise<void> {
    const mine = ++docsSeq
    loading.value = true
    const res = await run('加载文档列表', () => knowledgeApi.listDocs({
      source_type: filters.value.source_type || undefined,
      status: filters.value.status || undefined,
      q: filters.value.q || undefined,
    }))
    if (mine !== docsSeq) return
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

  async function loadDoc(id: string): Promise<boolean> {
    const mine = ++docSeq
    // 切到另一篇时先清空：加载失败也不会把上一篇留在 currentDoc 里冒充新文档
    if (currentDoc.value?.id !== id) currentDoc.value = null
    const res = await run('加载文档详情', () => knowledgeApi.getDoc(id))
    if (mine !== docSeq) return false
    if (res) {
      currentDoc.value = res
      return true
    }
    return false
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

  async function uploadDoc(file: File): Promise<boolean> {
    const res = await run('上传文档', () => knowledgeApi.uploadDoc(file))
    if (!res) return false
    await Promise.all([loadDocs(), loadStats(), loadJobs()])
    return true
  }

  /** 批量上传：逐个顺序入库 —— 服务端的同内容去重按落库先后生效，并发会撞去重窗口。
   *  失败明细只返回不写 store.error：部分成功时由调用方（导入对话框）就近展示。 */
  async function uploadDocs(files: File[]): Promise<{ ok: number; failed: string[] }> {
    const failed: string[] = []
    let ok = 0
    for (const f of files) {
      try {
        await knowledgeApi.uploadDoc(f)
        ok += 1
      } catch (e) {
        failed.push(`${f.name}：${toFriendlyMessage(e, '导入失败')}`)
      }
    }
    if (ok > 0) await Promise.all([loadDocs(), loadStats(), loadJobs()])
    return { ok, failed }
  }

  async function importFromUrl(url: string): Promise<boolean> {
    const res = await run('从网页导入', () => knowledgeApi.createDocFromUrl({ url }))
    if (!res) return false
    await Promise.all([loadDocs(), loadStats(), loadJobs()])
    return true
  }

  async function importFromSession(conversationId: string): Promise<boolean> {
    const res = await run('从会话抽取', () =>
      knowledgeApi.createDocFromSession({ conversation_id: conversationId }))
    if (!res) return false
    await Promise.all([loadDocs(), loadStats(), loadJobs()])
    return true
  }

  // ── 检索 / 统计 ──

  async function search(q: string): Promise<void> {
    const mine = ++searchSeq
    const trimmed = q.trim()
    query.value = trimmed
    if (!trimmed) {
      hits.value = []
      searching.value = false
      return
    }
    searching.value = true
    const res = await run('检索知识', () => knowledgeApi.search({ q: trimmed }))
    if (mine !== searchSeq) return
    searching.value = false
    if (res) hits.value = res.hits
  }

  async function loadStats(): Promise<void> {
    const res = await run('加载统计', () => knowledgeApi.stats())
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
    filters,
    docs,
    docsTotal,
    currentDoc,
    query,
    hits,
    searching,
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
    loadProfile,
    updateProfile,
  }
})
