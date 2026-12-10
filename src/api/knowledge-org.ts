/**
 * 知识库组织结构 API —— 文件夹 / 文档归属。
 *
 * 与 `@/api/knowledge` 的分工：那边是文档 CRUD 与入库，这边只管「怎么摆」。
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
}

export interface KnowledgeFolderListResponse {
  folders: KnowledgeFolder[]
  /** doc_id → folder_id：抽屉一次拿齐，不为每张卡片打一次请求 */
  doc_folders: Record<string, string>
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

  /** 删文件夹：里面的文档回顶层，不跟着删 */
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
}
