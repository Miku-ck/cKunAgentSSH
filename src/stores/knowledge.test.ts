/**
 * 知识库 store 回归 —— 全局角色视角联动请求参数、currentRoleId 持久化、错误不吞。
 *
 * 无组件测试环境（未装 @vue/test-utils），直接驱动 store（仓库先例：
 * sftp-sort-filter.test.ts / goal-plan.test.ts）。测试跑在 node 环境，故补一个
 * 最小 localStorage 垫片。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { KnowledgeDocRow, KnowledgeRole } from '@/api/knowledge'

vi.mock('@/api/knowledge', () => ({
  knowledgeApi: {
    listDocs: vi.fn(),
    listRoles: vi.fn(),
    stats: vi.fn(),
    search: vi.fn(),
    listJobs: vi.fn(),
    retryJob: vi.fn(),
    runWorker: vi.fn(),
    getDoc: vi.fn(),
    getChunkContext: vi.fn(),
    createDoc: vi.fn(),
    updateDoc: vi.fn(),
    deleteDoc: vi.fn(),
    reindexDoc: vi.fn(),
    uploadDoc: vi.fn(),
    createDocFromUrl: vi.fn(),
    createDocFromSession: vi.fn(),
    createRole: vi.fn(),
    updateRole: vi.fn(),
    deleteRole: vi.fn(),
    createRoleFromPersona: vi.fn(),
    getRoleDocs: vi.fn(),
    setRoleDocs: vi.fn(),
    getProfile: vi.fn(),
    updateProfile: vi.fn(),
  },
  subscribeKnowledgeJobs: vi.fn(() => () => {}),
}))

import { knowledgeApi } from '@/api/knowledge'
import { useKnowledgeStore } from './knowledge'

const g = globalThis as unknown as Record<string, unknown>
const ROLE_KEY = 'ckun.knowledge.current-role'

interface StorageShim {
  getItem(k: string): string | null
  setItem(k: string, v: string): void
  removeItem(k: string): void
}

function installStorage(): StorageShim {
  const mem = new Map<string, string>()
  const shim: StorageShim = {
    getItem: (k) => (mem.has(k) ? mem.get(k) as string : null),
    setItem: (k, v) => { mem.set(k, String(v)) },
    removeItem: (k) => { mem.delete(k) },
  }
  g.localStorage = shim
  return shim
}

function role(over: Partial<KnowledgeRole> = {}): KnowledgeRole {
  return {
    id: 'r1',
    name: '运维老手',
    identity: '',
    tone: '',
    values_text: '',
    style: '',
    knowledge_scope: 'all',
    source_persona_id: null,
    ...over,
  }
}

function docRow(over: Partial<KnowledgeDocRow> = {}): KnowledgeDocRow {
  return {
    id: 'd1',
    title: 'nginx 502 排查',
    summary: '',
    source_type: 'manual',
    source_ref: null,
    status: 'ready',
    error: null,
    visibility: 'global',
    author_role_id: null,
    author_role_name: null,
    content_hash: 'h',
    chunk_count: 3,
    has_embedding_count: 3,
    created_at: '',
    updated_at: '',
    ...over,
  }
}

beforeEach(() => {
  installStorage()
  setActivePinia(createPinia())
  vi.mocked(knowledgeApi.listDocs).mockReset().mockResolvedValue({ items: [], total: 0 })
  vi.mocked(knowledgeApi.stats).mockReset().mockResolvedValue({
    doc_count: 0, chunk_count: 0, entity_count: 0, relation_count: 0, embedded_count: 0, job_count: 0,
  })
  vi.mocked(knowledgeApi.search).mockReset().mockResolvedValue({ hits: [] })
  vi.mocked(knowledgeApi.listJobs).mockReset().mockResolvedValue({ items: [], total: 0 })
  vi.mocked(knowledgeApi.listRoles).mockReset().mockResolvedValue({ roles: [] })
})

describe('角色切换联动请求参数', () => {
  it('列表 / 检索 / 统计都带新的 role_id', async () => {
    const store = useKnowledgeStore()
    await store.search('502 排查')
    vi.mocked(knowledgeApi.listDocs).mockClear()
    vi.mocked(knowledgeApi.stats).mockClear()
    vi.mocked(knowledgeApi.search).mockClear()

    await store.setRole('r2')

    expect(store.currentRoleId).toBe('r2')
    expect(vi.mocked(knowledgeApi.listDocs).mock.calls.at(-1)?.[0])
      .toMatchObject({ role_id: 'r2' })
    expect(vi.mocked(knowledgeApi.stats).mock.calls.at(-1)?.[0]).toBe('r2')
    expect(vi.mocked(knowledgeApi.search).mock.calls.at(-1)?.[0])
      .toMatchObject({ role_id: 'r2', q: '502 排查' })
  })

  it('未选角色时 role_id 为空，API 层不会发出这个键', async () => {
    const store = useKnowledgeStore()
    await store.loadDocs()
    expect(vi.mocked(knowledgeApi.listDocs).mock.calls.at(-1)?.[0]?.role_id).toBe('')
  })

  it('scope=none 的角色照发 role_id，前端不回落成「全部」', async () => {
    vi.mocked(knowledgeApi.listRoles).mockResolvedValue({
      roles: [role({ id: 'r-none', name: '不读知识', knowledge_scope: 'none' })],
    })
    const store = useKnowledgeStore()
    await store.loadRoles()
    await store.setRole('r-none')

    expect(store.roleScope).toBe('none')
    expect(vi.mocked(knowledgeApi.listDocs).mock.calls.at(-1)?.[0])
      .toMatchObject({ role_id: 'r-none' })
  })

  it('同一个角色重复 setRole 不重发请求', async () => {
    const store = useKnowledgeStore()
    await store.setRole('r1')
    vi.mocked(knowledgeApi.listDocs).mockClear()
    await store.setRole('r1')
    expect(knowledgeApi.listDocs).not.toHaveBeenCalled()
  })

  it('筛选条件随角色一起重发，切换后列表结果跟着变', async () => {
    const store = useKnowledgeStore()
    await store.setFilters({ status: 'failed', q: 'nginx' })
    vi.mocked(knowledgeApi.listDocs).mockClear()

    await store.setRole('r2')

    expect(vi.mocked(knowledgeApi.listDocs).mock.calls.at(-1)?.[0]).toMatchObject({
      role_id: 'r2', status: 'failed', q: 'nginx',
    })
  })

  it('晚到的旧视角响应不覆盖新视角的列表', async () => {
    // 赋值发生在 Promise executor 回调里，TS 的控制流分析看不到它，会把 release 窄化成
    // null 让 release?.() 变成 never；确定赋值断言是这类场景的标准写法。
    let release!: (() => void) | undefined
    vi.mocked(knowledgeApi.listDocs)
      .mockImplementationOnce(() => new Promise((resolve) => {
        release = () => resolve({ items: [docRow({ id: 'stale' })], total: 1 })
      }))
      .mockResolvedValue({ items: [docRow({ id: 'fresh' })], total: 1 })

    const store = useKnowledgeStore()
    const pending = store.loadDocs()
    await store.setRole('r2')
    release?.()
    await pending

    expect(store.docs.map(d => d.id)).toEqual(['fresh'])
  })
})

describe('currentRoleId 持久化', () => {
  it('切换后落 localStorage，新 store 实例读回同一个角色', async () => {
    const store = useKnowledgeStore()
    await store.setRole('r2')
    expect((g.localStorage as StorageShim).getItem(ROLE_KEY)).toBe('r2')

    setActivePinia(createPinia())
    expect(useKnowledgeStore().currentRoleId).toBe('r2')
  })

  it('持久化的角色已被删除时回落成未选择，不留一个永远空返回的 id', async () => {
    const shim = installStorage()
    shim.setItem(ROLE_KEY, 'gone')
    setActivePinia(createPinia())
    vi.mocked(knowledgeApi.listRoles).mockResolvedValue({ roles: [role()] })

    const store = useKnowledgeStore()
    await store.loadRoles()

    expect(store.currentRoleId).toBe('')
    expect(shim.getItem(ROLE_KEY)).toBeNull()
  })
})

describe('错误不吞', () => {
  it('列表请求失败把可读文案留在 store.error 里', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    vi.mocked(knowledgeApi.listDocs).mockRejectedValue(new Error('知识库服务未启动'))

    const store = useKnowledgeStore()
    await store.loadDocs()

    expect(store.error).toBe('知识库服务未启动')
    errSpy.mockRestore()
  })

  it('删除失败时返回 false 且不清空现有列表', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    vi.mocked(knowledgeApi.listDocs).mockResolvedValue({ items: [docRow()], total: 1 })
    vi.mocked(knowledgeApi.deleteDoc).mockRejectedValue(new Error('文档正在被抽取'))

    const store = useKnowledgeStore()
    await store.loadDocs()
    const ok = await store.deleteDoc('d1')

    expect(ok).toBe(false)
    expect(store.error).toBe('文档正在被抽取')
    expect(store.docs.map(d => d.id)).toEqual(['d1'])
    errSpy.mockRestore()
  })

  it('技术性错误落成可读文案而不是原始堆栈', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    vi.mocked(knowledgeApi.stats).mockRejectedValue(new Error('sqlite3.OperationalError: no such table'))

    const store = useKnowledgeStore()
    await store.loadStats()

    expect(store.error).toBe('服务暂时不可用，请稍后重试')
    errSpy.mockRestore()
  })
})
