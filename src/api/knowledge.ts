/**
 * 知识库域 API —— 文档 / 队列 / 角色 / 用户画像。
 *
 * 图谱端点不在这里（在 knowledge-graph.ts）。可见性由后端在 SQL 层按 role_id
 * 过滤：这里只负责把 role_id 原样带上，不做二次过滤（后过滤会让 top_k 缩水、
 * 排名失真），`knowledge_scope='none'` 的角色也照发 role_id，不回落成「全部」。
 */
import { ensureApiToken, getBaseUrl, request, toFriendlyMessage, withApiToken } from '@/api/base'
import { logError } from '@/utils/logger'

// ── 取值域 ──

export type KnowledgeSourceType = 'manual' | 'file' | 'session' | 'url'
export type KnowledgeDocStatus =
  | 'pending' | 'parsing' | 'chunked' | 'extracting' | 'ready' | 'failed' | 'archived'
export type KnowledgeVisibility = 'global' | 'role' | 'private'
export type KnowledgeJobKind = 'parse' | 'chunk' | 'embed' | 'extract' | 'normalize' | 'reindex'
export type KnowledgeScope = 'all' | 'whitelist' | 'none'
export type KnowledgeProfileKind = 'lexicon' | 'preference' | 'domain' | 'style'
export type KnowledgeSearchVia = 'fts' | 'vec' | 'graph:1' | 'graph:2'

// ── 文档 ──

/**
 * 文档行。列表与详情同源：详情多一个 content。
 * error 可能是 null（后端未失败）、失败原因文本，或 ready 态下的「已截断」。
 */
export interface KnowledgeDocRow {
  id: string
  title: string
  source_type: KnowledgeSourceType
  source_ref: string | null
  status: KnowledgeDocStatus
  error: string | null
  visibility: KnowledgeVisibility
  author_role_id: string | null
  author_role_name: string | null
  content_hash: string
  chunk_count: number
  has_embedding_count: number
  /** 头部导读摘要（单行纯文本，可空） */
  summary: string
  created_at: string
  updated_at: string
}

export interface KnowledgeDocDetail extends KnowledgeDocRow {
  content: string
}

export interface KnowledgeDocListResponse {
  items: KnowledgeDocRow[]
  total: number
}

export interface KnowledgeDocListParams {
  role_id?: string
  source_type?: KnowledgeSourceType
  status?: KnowledgeDocStatus
  q?: string
  limit?: number
  offset?: number
}

export interface KnowledgeDocCreatePayload {
  title: string
  content: string
  visibility: KnowledgeVisibility
  author_role_id: string
  /** 「创建副本」专用：显式落第二篇，跳过服务端同内容去重 */
  allow_duplicate?: boolean
}

export interface KnowledgeDocPatch {
  title?: string
  content?: string
  summary?: string
  visibility?: KnowledgeVisibility
  author_role_id?: string
}

export interface KnowledgeDocFromUrlPayload {
  url: string
  visibility: KnowledgeVisibility
  author_role_id: string
}

export interface KnowledgeDocFromSessionPayload {
  conversation_id: string
  visibility: KnowledgeVisibility
  author_role_id: string
}

/** 切片在原文里的落点：前端据此高亮 [char_start, char_end) 区间 */
export interface KnowledgeChunkContext {
  chunk_id: string
  heading: string
  char_start: number
  char_end: number
  snippet: string
}

// ── 检索 / 统计 ──

export interface KnowledgeSearchHit {
  chunk_id: string
  doc_id: string
  doc_title: string
  heading: string
  char_start: number
  char_end: number
  snippet: string
  score: number
  via: KnowledgeSearchVia
  has_embedding: boolean
}

export interface KnowledgeSearchResponse {
  hits: KnowledgeSearchHit[]
}

export interface KnowledgeStats {
  doc_count: number
  chunk_count: number
  entity_count: number
  relation_count: number
  embedded_count: number
  job_count: number
}

// ── 队列 ──

export interface KnowledgeJob {
  id: string
  kind: KnowledgeJobKind
  doc_id: string | null
  /** 取值域契约未枚举（只钉了 failed 可重试），按字符串透传 */
  status: string
  attempts: number
  max_attempts: number
  last_error: string | null
  next_run_at: string | null
  created_at: string
}

export interface KnowledgeJobListResponse {
  items: KnowledgeJob[]
  total: number
}

/** SSE 事件形状契约未枚举：type 必填，其余字段按存在与否透传 */
export interface KnowledgeJobStreamEvent {
  type: string
  job_id?: string
  doc_id?: string
  kind?: string
  status?: string
  progress?: number
  message?: string
  error?: string
}

// ── 角色 / 用户画像 ──

export interface KnowledgeRole {
  id: string
  name: string
  identity: string
  tone: string
  values_text: string
  style: string
  knowledge_scope: KnowledgeScope
  source_persona_id: string | null
}

export interface KnowledgeRoleCreatePayload {
  name: string
  identity?: string
  tone?: string
  values_text?: string
  style?: string
  knowledge_scope?: KnowledgeScope
}

export type KnowledgeRolePatch = Partial<KnowledgeRoleCreatePayload>

export interface KnowledgeProfileItem {
  id: string
  kind: KnowledgeProfileKind
  key: string
  value: string
  score: number
  evidence_count: number
  /** pinned=1 永不衰减、不被覆盖 */
  pinned: number
}

export interface KnowledgeProfilePatch {
  value?: string
  pinned?: number
}

/** 分页 limit 夹取：与后端 `Query(50, ge=1, le=500)` 同口径 */
function clampLimit(limit?: number): number {
  const n = typeof limit === 'number' && Number.isFinite(limit) ? Math.floor(limit) : 50
  return Math.max(1, Math.min(n, 500))
}

function str(v: unknown): string | undefined {
  return typeof v === 'string' ? v : undefined
}

/** SSE 的一行 data → 事件对象；不是对象 / 没有 type 的行（心跳、注释）返回 null */
function asJobStreamEvent(raw: unknown): KnowledgeJobStreamEvent | null {
  if (!raw || typeof raw !== 'object') return null
  const o = raw as Record<string, unknown>
  const type = str(o.type)
  if (!type) return null
  return {
    type,
    job_id: str(o.job_id),
    doc_id: str(o.doc_id),
    kind: str(o.kind),
    status: str(o.status),
    progress: typeof o.progress === 'number' ? o.progress : undefined,
    message: str(o.message),
    error: str(o.error),
  }
}

export const knowledgeApi = {
  // ── 文档 ──
  listDocs: (params: KnowledgeDocListParams = {}) => {
    const qs = new URLSearchParams()
    if (params.role_id) qs.set('role_id', params.role_id)
    if (params.source_type) qs.set('source_type', params.source_type)
    if (params.status) qs.set('status', params.status)
    if (params.q) qs.set('q', params.q)
    qs.set('limit', String(clampLimit(params.limit)))
    if (params.offset !== undefined) qs.set('offset', String(params.offset))
    return request<KnowledgeDocListResponse>(`/knowledge/docs?${qs.toString()}`)
  },

  /** 手动 Markdown：小文档同步切片，大文档后端投 chunk job */
  createDoc: (payload: KnowledgeDocCreatePayload) =>
    request<KnowledgeDocRow>('/knowledge/docs', { method: 'POST', body: JSON.stringify(payload) }),

  /** 上限：文本 10MB、二进制 20MB（后端校验） */
  uploadDoc: (file: File, visibility: KnowledgeVisibility, authorRoleId: string) => {
    const fd = new FormData()
    fd.append('file', file)
    fd.append('visibility', visibility)
    fd.append('author_role_id', authorRoleId)
    return request<KnowledgeDocRow>('/knowledge/docs/upload', { method: 'POST', body: fd })
  },

  createDocFromUrl: (payload: KnowledgeDocFromUrlPayload) =>
    request<KnowledgeDocRow>('/knowledge/docs/from-url', { method: 'POST', body: JSON.stringify(payload) }),

  createDocFromSession: (payload: KnowledgeDocFromSessionPayload) =>
    request<KnowledgeDocRow>('/knowledge/docs/from-session', { method: 'POST', body: JSON.stringify(payload) }),

  getDoc: (id: string) =>
    request<KnowledgeDocDetail>(`/knowledge/docs/${encodeURIComponent(id)}`),

  updateDoc: (id: string, patch: KnowledgeDocPatch) =>
    request<KnowledgeDocRow>(`/knowledge/docs/${encodeURIComponent(id)}`, {
      method: 'PATCH', body: JSON.stringify(patch),
    }),

  deleteDoc: (id: string) =>
    request<{ ok: boolean }>(`/knowledge/docs/${encodeURIComponent(id)}`, { method: 'DELETE' }),

  /** 重新切片 + 向量化 + 抽取 */
  reindexDoc: (id: string) =>
    request<KnowledgeDocRow>(`/knowledge/docs/${encodeURIComponent(id)}/reindex`, { method: 'POST' }),

  getChunkContext: (docId: string, chunkId: string) =>
    request<KnowledgeChunkContext>(
      `/knowledge/docs/${encodeURIComponent(docId)}/context?chunk_id=${encodeURIComponent(chunkId)}`,
    ),

  /** 段落级 AI 续写（纯推理，不落库不切片；草稿由编辑器插入后随自动保存走正常入库） */
  continueWrite: (docId: string, payload: { text: string; heading?: string }) =>
    request<{ text: string }>(`/knowledge/docs/${encodeURIComponent(docId)}/continue`, {
      method: 'POST', body: JSON.stringify(payload),
    }),

  // ── 检索 / 统计 ──
  search: (params: { role_id?: string; q: string; limit?: number }) => {
    const qs = new URLSearchParams()
    if (params.role_id) qs.set('role_id', params.role_id)
    qs.set('q', params.q)
    qs.set('limit', String(clampLimit(params.limit)))
    return request<KnowledgeSearchResponse>(`/knowledge/search?${qs.toString()}`)
  },

  stats: (roleId?: string) => {
    const qs = new URLSearchParams()
    if (roleId) qs.set('role_id', roleId)
    const suffix = qs.toString()
    return request<KnowledgeStats>(`/knowledge/stats${suffix ? `?${suffix}` : ''}`)
  },

  // ── 队列 ──
  listJobs: (params: { status?: string; limit?: number } = {}) => {
    const qs = new URLSearchParams()
    if (params.status) qs.set('status', params.status)
    qs.set('limit', String(clampLimit(params.limit)))
    return request<KnowledgeJobListResponse>(`/knowledge/jobs?${qs.toString()}`)
  },

  /** 只有 status='failed' 有效，其它状态后端返回 404 */
  retryJob: (id: string) =>
    request<{ ok: boolean }>(`/knowledge/jobs/${encodeURIComponent(id)}/retry`, { method: 'POST' }),

  /** 手动触发一次消费 */
  runWorker: () =>
    request<{ ok: boolean }>('/knowledge/worker/run', { method: 'POST' }),

  // ── 角色 ──
  listRoles: () => request<{ roles: KnowledgeRole[] }>('/knowledge/roles'),

  createRole: (payload: KnowledgeRoleCreatePayload) =>
    request<KnowledgeRole>('/knowledge/roles', { method: 'POST', body: JSON.stringify(payload) }),

  updateRole: (id: string, patch: KnowledgeRolePatch) =>
    request<KnowledgeRole>(`/knowledge/roles/${encodeURIComponent(id)}`, {
      method: 'PATCH', body: JSON.stringify(patch),
    }),

  deleteRole: (id: string) =>
    request<{ ok: boolean }>(`/knowledge/roles/${encodeURIComponent(id)}`, { method: 'DELETE' }),

  /** 一次性从 cKunBot 人格复制为知识角色（只记 source_persona_id，运行时不建依赖） */
  createRoleFromPersona: (personaId: string) =>
    request<KnowledgeRole>(`/knowledge/roles/from-persona/${encodeURIComponent(personaId)}`, { method: 'POST' }),

  /** 白名单文档 id 列表 */
  getRoleDocs: (id: string) =>
    request<{ doc_ids: string[] }>(`/knowledge/roles/${encodeURIComponent(id)}/docs`),

  setRoleDocs: (id: string, docIds: string[]) =>
    request<{ ok: boolean }>(`/knowledge/roles/${encodeURIComponent(id)}/docs`, {
      method: 'PUT', body: JSON.stringify({ doc_ids: docIds }),
    }),

  // ── 用户画像 ──
  getProfile: () => request<{ items: KnowledgeProfileItem[] }>('/knowledge/profile'),

  updateProfile: (id: string, patch: KnowledgeProfilePatch) =>
    request<KnowledgeProfileItem>(`/knowledge/profile/${encodeURIComponent(id)}`, {
      method: 'PATCH', body: JSON.stringify(patch),
    }),
}

/**
 * 订阅队列进度（SSE，全项目只此一处用）。
 *
 * 返回 abort 函数；调用方必须在卸载时调用它 —— 服务端不主动结束这条流。
 * 事件形状契约未枚举，这里只做「type 是字符串」的最小守卫，其余字段透传。
 */
export function subscribeKnowledgeJobs(
  onEvent: (event: KnowledgeJobStreamEvent) => void,
  onError: (message: string) => void,
): () => void {
  const controller = new AbortController()
  const guard = (fn: () => void): void => {
    try {
      fn()
    } catch (e) {
      logError('knowledge', 'SSE 回调异常:', e)
    }
  }

  const dispatch = (line: string): void => {
    if (!line.startsWith('data:')) return
    const payload = line.slice(5).trim()
    if (!payload || payload === '[DONE]') return
    let parsed: unknown
    try {
      parsed = JSON.parse(payload)
    } catch {
      // 心跳注释行不是 JSON，忽略
      return
    }
    const event = asJobStreamEvent(parsed)
    if (event) guard(() => onEvent(event))
  }

  void (async () => {
    try {
      await ensureApiToken()
      const res = await fetch(`${getBaseUrl()}/knowledge/jobs/stream`, {
        headers: withApiToken({ Accept: 'text/event-stream' }),
        signal: controller.signal,
      })
      if (!res.ok) {
        guard(() => onError(`队列进度连接失败（HTTP ${res.status}）`))
        return
      }
      if (!res.body) {
        guard(() => onError('队列进度连接没有响应体'))
        return
      }
      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      try {
        for (;;) {
          const { done, value } = await reader.read()
          if (done) break
          buffer += decoder.decode(value, { stream: true })
          const lines = buffer.split('\n')
          buffer = lines.pop() ?? ''
          for (const line of lines) dispatch(line)
        }
        for (const line of buffer.split('\n')) dispatch(line)
      } finally {
        try {
          reader.releaseLock()
        } catch {
          // 已释放
        }
      }
    } catch (e) {
      if (e instanceof Error && e.name === 'AbortError') return
      guard(() => onError(toFriendlyMessage(e, '队列进度连接失败')))
    }
  })()

  return () => controller.abort()
}
