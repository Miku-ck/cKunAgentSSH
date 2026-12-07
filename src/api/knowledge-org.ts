/**
 * 知识库组织结构 API —— 文件夹 / 文档归属 / 画布。
 *
 * 与 `@/api/knowledge` 的分工：那边是文档 CRUD 与入库，这边只管「怎么摆」。
 * 画布卡片是自由文本，**后端不切片、不向量化、不进检索** —— 这里只存取，不投 job。
 */
import { request } from '@/api/base'

// ── 取值域 ──

export interface KnowledgeFolder {
  id: string
  name: string
  /** 后端存 0/1；这里原样带出，UI 只判断真值 */
  open: number
  sort_order: number
  created_at: string
  updated_at: string
  /** 当前角色可见的文档数（后端在 SQL 层按可见性裁剪，不是全量计数） */
  doc_count: number
  canvas_count: number
}

export interface KnowledgeFolderListResponse {
  folders: KnowledgeFolder[]
  /** doc_id → folder_id：抽屉一次拿齐，不为每张卡片打一次请求 */
  doc_folders: Record<string, string>
}

export interface KnowledgeCanvasNode {
  id: string
  x: number
  y: number
  text: string
  /** 只有 'teng'（AI 参与）一种；缺省即朱丝 */
  tone?: 'teng'
}

export interface KnowledgeCanvasSummary {
  id: string
  title: string
  folder_id: string | null
  node_count: number
  created_at: string
  updated_at: string
}

export interface KnowledgeCanvas extends Omit<KnowledgeCanvasSummary, 'node_count'> {
  nodes: KnowledgeCanvasNode[]
}

export interface KnowledgeCanvasListResponse {
  items: KnowledgeCanvasSummary[]
}

export const knowledgeOrgApi = {
  // ── 文件夹 ──
  listFolders: (roleId?: string) => {
    const qs = new URLSearchParams()
    if (roleId) qs.set('role_id', roleId)
    const suffix = qs.toString()
    return request<KnowledgeFolderListResponse>(`/knowledge/folders${suffix ? `?${suffix}` : ''}`)
  },

  createFolder: (name: string) =>
    request<KnowledgeFolder>('/knowledge/folders', {
      method: 'POST', body: JSON.stringify({ name }),
    }),

  updateFolder: (id: string, patch: { name?: string; open?: boolean }) =>
    request<KnowledgeFolder>(`/knowledge/folders/${encodeURIComponent(id)}`, {
      method: 'PATCH', body: JSON.stringify(patch),
    }),

  /** 删文件夹：里面的文档与画布回顶层，不跟着删 */
  deleteFolder: (id: string) =>
    request<{ deleted: boolean; id: string }>(`/knowledge/folders/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    }),

  /** folder_id 传 null = 移回顶层 */
  setDocFolder: (docId: string, folderId: string | null) =>
    request<{ doc_id: string; folder_id: string | null }>(
      `/knowledge/docs/${encodeURIComponent(docId)}/folder`,
      { method: 'PUT', body: JSON.stringify({ folder_id: folderId }) },
    ),

  // ── 画布 ──
  listCanvases: () => request<KnowledgeCanvasListResponse>('/knowledge/canvases'),

  createCanvas: (payload: { title: string; folder_id?: string | null; nodes?: KnowledgeCanvasNode[] }) =>
    request<KnowledgeCanvas>('/knowledge/canvases', {
      method: 'POST', body: JSON.stringify(payload),
    }),

  getCanvas: (id: string) => request<KnowledgeCanvas>(`/knowledge/canvases/${encodeURIComponent(id)}`),

  updateCanvas: (
    id: string,
    patch: { title?: string; nodes?: KnowledgeCanvasNode[]; folder_id?: string | null; move_to_top?: boolean },
  ) =>
    request<KnowledgeCanvas>(`/knowledge/canvases/${encodeURIComponent(id)}`, {
      method: 'PATCH', body: JSON.stringify(patch),
    }),

  deleteCanvas: (id: string) =>
    request<{ deleted: boolean; id: string }>(`/knowledge/canvases/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    }),
}
