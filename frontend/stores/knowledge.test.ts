/**
 * 知识库 store 回归 —— 文档列表 / 检索 / 详情加载 / 错误不吞。
 *
 * 无组件测试环境（未装 @vue/test-utils），直接驱动 store（仓库先例：
 * sftp-sort-filter.test.ts / goal-plan.test.ts）。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import type { KnowledgeDocRow, KnowledgeSearchHit } from '@/api/knowledge'

vi.mock('@/api/knowledge', () => ({
  knowledgeApi: {
    listDocs: vi.fn(),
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
    getProfile: vi.fn(),
    updateProfile: vi.fn(),
  },
  subscribeKnowledgeJobs: vi.fn(() => () => {}),
}))

import { knowledgeApi } from '@/api/knowledge'
import { useKnowledgeStore } from './knowledge'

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

function hit(over: Partial<KnowledgeSearchHit> = {}): KnowledgeSearchHit {
  return {
    chunk_id: 'c1',
    doc_id: 'd1',
    doc_title: 'nginx 502 排查',
    heading: '排查',
    char_start: 0,
    char_end: 10,
    snippet: '先看 upstream',
    score: 0.9,
    via: 'fts',
    has_embedding: true,
    ...over,
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.mocked(knowledgeApi.listDocs).mockReset().mockResolvedValue({ items: [], total: 0 })
  vi.mocked(knowledgeApi.stats).mockReset().mockResolvedValue({
    doc_count: 0, chunk_count: 0, entity_count: 0, relation_count: 0, embedded_count: 0, job_count: 0,
  })
  vi.mocked(knowledgeApi.search).mockReset().mockResolvedValue({ hits: [] })
  vi.mocked(knowledgeApi.listJobs).mockReset().mockResolvedValue({ items: [], total: 0 })
  vi.mocked(knowledgeApi.getDoc).mockReset()
})

describe('不做角色绑定：请求不带 role_id', () => {
  it('列表 / 检索 / 统计都不发 role_id', async () => {
    const store = useKnowledgeStore()
    await store.loadDocs()
    await store.search('502 排查')
    await store.loadStats()

    expect(vi.mocked(knowledgeApi.listDocs).mock.calls.at(-1)?.[0])
      .not.toHaveProperty('role_id')
    expect(vi.mocked(knowledgeApi.search).mock.calls.at(-1)?.[0])
      .toEqual({ q: '502 排查' })
    expect(vi.mocked(knowledgeApi.stats).mock.calls.at(-1)).toEqual([])
    expect(store).not.toHaveProperty('currentRoleId')
  })

  it('筛选条件照旧随列表请求发出', async () => {
    const store = useKnowledgeStore()
    await store.setFilters({ status: 'failed', q: 'nginx' })

    expect(vi.mocked(knowledgeApi.listDocs).mock.calls.at(-1)?.[0]).toMatchObject({
      status: 'failed', q: 'nginx',
    })
  })
})

describe('检索', () => {
  it('命中结果写入 hits，清空查询时一并清零', async () => {
    vi.mocked(knowledgeApi.search).mockResolvedValue({ hits: [hit()] })
    const store = useKnowledgeStore()

    await store.search('  upstream  ')
    expect(store.query).toBe('upstream')
    expect(store.hits).toHaveLength(1)
    expect(store.searching).toBe(false)

    await store.search('   ')
    expect(store.query).toBe('')
    expect(store.hits).toEqual([])
  })

  it('晚到的旧检索响应不覆盖新检索结果', async () => {
    let release!: (() => void) | undefined
    vi.mocked(knowledgeApi.search)
      .mockImplementationOnce(() => new Promise((resolve) => {
        release = () => resolve({ hits: [hit({ chunk_id: 'stale' })] })
      }))
      .mockResolvedValue({ hits: [hit({ chunk_id: 'fresh' })] })

    const store = useKnowledgeStore()
    const pending = store.search('旧词')
    await store.search('新词')
    release?.()
    await pending

    expect(store.hits.map(h => h.chunk_id)).toEqual(['fresh'])
    expect(store.query).toBe('新词')
  })
})

describe('文档详情加载', () => {
  it('切到另一篇时先清空上一篇；加载失败不回落到旧文档', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    vi.mocked(knowledgeApi.getDoc).mockResolvedValueOnce({
      ...docRow({ id: 'd1' }), content: '第一篇正文',
    })
    const store = useKnowledgeStore()
    await store.loadDoc('d1')
    expect(store.currentDoc?.id).toBe('d1')

    vi.mocked(knowledgeApi.getDoc).mockRejectedValueOnce(new Error('文档不存在'))
    const ok = await store.loadDoc('d2')

    expect(ok).toBe(false)
    expect(store.currentDoc).toBeNull()
    errSpy.mockRestore()
  })

  it('重新加载同一篇失败时保留已有内容', async () => {
    const errSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    vi.mocked(knowledgeApi.getDoc).mockResolvedValueOnce({
      ...docRow({ id: 'd1' }), content: '第一篇正文',
    })
    const store = useKnowledgeStore()
    await store.loadDoc('d1')

    vi.mocked(knowledgeApi.getDoc).mockRejectedValueOnce(new Error('服务暂不可用'))
    await store.loadDoc('d1')

    expect(store.currentDoc?.id).toBe('d1')
    errSpy.mockRestore()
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
