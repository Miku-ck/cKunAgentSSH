/**
 * 知识库组织结构 store 回归 —— 文件夹 / 文档归属。
 *
 * 无组件测试环境（未装 @vue/test-utils），直接驱动 store（仓库先例：knowledge.test.ts）。
 * 钉住两件事：
 * 1. 文件夹列表请求带当前角色（计数由后端按可见性裁剪，前端不做二次过滤）；
 * 2. 移动文档时本地映射先更新，移回顶层要**删键**而不是写 null。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('@/api/knowledge-org', () => ({
  knowledgeOrgApi: {
    listFolders: vi.fn(),
    createFolder: vi.fn(),
    updateFolder: vi.fn(),
    deleteFolder: vi.fn(),
    setDocFolder: vi.fn(),
  },
}))

vi.mock('@/api/knowledge', () => ({
  knowledgeApi: {
    listDocs: vi.fn(async () => ({ items: [], total: 0 })),
    listRoles: vi.fn(async () => ({ roles: [] })),
    stats: vi.fn(async () => ({
      doc_count: 0, chunk_count: 0, entity_count: 0, relation_count: 0, embedded_count: 0, job_count: 0,
    })),
    search: vi.fn(async () => ({ hits: [] })),
    listJobs: vi.fn(async () => ({ items: [], total: 0 })),
  },
  subscribeKnowledgeJobs: vi.fn(() => () => {}),
}))

import { knowledgeOrgApi } from '@/api/knowledge-org'
import { useKnowledgeStore } from './knowledge'
import { useKnowledgeOrgStore } from './knowledge-org'

const g = globalThis as unknown as Record<string, unknown>

function installStorage(): void {
  const mem = new Map<string, string>()
  g.localStorage = {
    getItem: (k: string) => (mem.has(k) ? mem.get(k) as string : null),
    setItem: (k: string, v: string) => { mem.set(k, String(v)) },
    removeItem: (k: string) => { mem.delete(k) },
  }
}

function folder(over: Record<string, unknown> = {}) {
  return {
    id: 'f1', name: '归档', open: 1, sort_order: 1,
    created_at: '', updated_at: '', doc_count: 0, ...over,
  }
}

beforeEach(() => {
  installStorage()
  setActivePinia(createPinia())
  vi.mocked(knowledgeOrgApi.listFolders).mockReset().mockResolvedValue({
    folders: [folder()], doc_folders: { d1: 'f1' },
  })
  vi.mocked(knowledgeOrgApi.setDocFolder).mockReset().mockResolvedValue({ doc_id: 'd1', folder_id: 'f1' })
})

describe('文件夹', () => {
  it('列表请求带当前角色', async () => {
    const knowledge = useKnowledgeStore()
    knowledge.currentRoleId = 'r2'
    const org = useKnowledgeOrgStore()

    await org.loadFolders()

    expect(vi.mocked(knowledgeOrgApi.listFolders).mock.calls.at(-1)?.[0]).toBe('r2')
    expect(org.folders).toHaveLength(1)
    expect(org.docFolders).toEqual({ d1: 'f1' })
  })

  it('移动文档：请求带目标文件夹，映射以服务端重拉为准', async () => {
    const org = useKnowledgeOrgStore()
    await org.loadFolders()

    vi.mocked(knowledgeOrgApi.listFolders).mockResolvedValue({
      folders: [folder()], doc_folders: { d1: 'f1', d2: 'f1' },
    })
    await org.fileDoc('d2', 'f1')
    expect(vi.mocked(knowledgeOrgApi.setDocFolder).mock.calls.at(-1)).toEqual(['d2', 'f1'])
    expect(org.docFolders).toEqual({ d1: 'f1', d2: 'f1' })

    // 移回顶层：本地先删键，再被服务端重拉覆盖 —— 两者都不该留下 null 值
    vi.mocked(knowledgeOrgApi.listFolders).mockResolvedValue({ folders: [folder()], doc_folders: { d1: 'f1' } })
    await org.fileDoc('d2', null)
    expect(vi.mocked(knowledgeOrgApi.setDocFolder).mock.calls.at(-1)).toEqual(['d2', null])
    expect('d2' in org.docFolders).toBe(false)
  })

  it('折叠只改本地 open，不重拉整张列表', async () => {
    vi.mocked(knowledgeOrgApi.updateFolder).mockResolvedValue(folder({ open: 0 }))
    const org = useKnowledgeOrgStore()
    await org.loadFolders()
    vi.mocked(knowledgeOrgApi.listFolders).mockClear()

    await org.toggleFolder('f1', false)

    expect(org.folders[0].open).toBe(0)
    expect(knowledgeOrgApi.listFolders).not.toHaveBeenCalled()
  })

  it('接口失败时错误留在 error 里，不吞', async () => {
    vi.mocked(knowledgeOrgApi.createFolder).mockRejectedValue(new Error('boom'))
    const org = useKnowledgeOrgStore()

    const created = await org.createFolder('归档')

    expect(created).toBeNull()
    expect(org.error).not.toBe('')
  })
})

