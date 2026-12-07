/**
 * 知识库组织结构 Store —— 文件夹 / 文档归属 / 画布。
 *
 * 与 `stores/knowledge.ts` 的分工：那边是文档与检索，这边是「怎么摆」。
 * 文件夹的文档计数由后端按当前角色可见性裁剪好再下发，这里不做二次过滤
 * （前端后过滤会让计数与列表对不上，且会把不可见文档的存在泄露给 UI）。
 */
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { toFriendlyMessage } from '@/api/base'
import {
  knowledgeOrgApi,
  type KnowledgeCanvas,
  type KnowledgeCanvasNode,
  type KnowledgeCanvasSummary,
  type KnowledgeFolder,
} from '@/api/knowledge-org'
import { useKnowledgeStore } from '@/stores/knowledge'
import { logError } from '@/utils/logger'

export const useKnowledgeOrgStore = defineStore('knowledge-org', () => {
  const folders = ref<KnowledgeFolder[]>([])
  /** doc_id → folder_id */
  const docFolders = ref<Record<string, string>>({})
  const canvases = ref<KnowledgeCanvasSummary[]>([])
  const currentCanvas = ref<KnowledgeCanvas | null>(null)
  const loading = ref(false)
  const error = ref('')

  const knowledge = useKnowledgeStore()

  const folderById = computed(() => {
    const map = new Map<string, KnowledgeFolder>()
    for (const f of folders.value) map.set(f.id, f)
    return map
  })

  function clearError(): void {
    error.value = ''
  }

  async function run<T>(label: string, fn: () => Promise<T>): Promise<T | null> {
    error.value = ''
    try {
      return await fn()
    } catch (e) {
      error.value = toFriendlyMessage(e, `${label}失败，请稍后重试`)
      logError('knowledge-org', `${label}失败:`, e)
      return null
    }
  }

  // ── 文件夹 ──

  async function loadFolders(): Promise<void> {
    loading.value = true
    const res = await run('加载文件夹', () => knowledgeOrgApi.listFolders(knowledge.currentRoleId))
    loading.value = false
    if (!res) return
    folders.value = res.folders
    docFolders.value = res.doc_folders
  }

  async function createFolder(name: string): Promise<KnowledgeFolder | null> {
    const created = await run('新建文件夹', () => knowledgeOrgApi.createFolder(name))
    if (created) await loadFolders()
    return created
  }

  async function renameFolder(id: string, name: string): Promise<boolean> {
    const res = await run('重命名文件夹', () => knowledgeOrgApi.updateFolder(id, { name }))
    if (!res) return false
    await loadFolders()
    return true
  }

  async function toggleFolder(id: string, open: boolean): Promise<boolean> {
    // 折叠是纯界面状态，也落库：换设备/重启后抽屉还是原来的样子
    const res = await run('折叠文件夹', () => knowledgeOrgApi.updateFolder(id, { open }))
    if (!res) return false
    const local = folderById.value.get(id)
    if (local) local.open = open ? 1 : 0
    return true
  }

  async function deleteFolder(id: string): Promise<boolean> {
    const res = await run('删除文件夹', () => knowledgeOrgApi.deleteFolder(id))
    if (!res) return false
    await loadFolders()
    return true
  }

  async function fileDoc(docId: string, folderId: string | null): Promise<boolean> {
    const res = await run('移动文档', () => knowledgeOrgApi.setDocFolder(docId, folderId))
    if (!res) return false
    if (folderId) docFolders.value = { ...docFolders.value, [docId]: folderId }
    else {
      const next = { ...docFolders.value }
      delete next[docId]
      docFolders.value = next
    }
    await loadFolders()
    return true
  }

  /** 画布的归属直接写在画布行上（folder_id），与文档的映射表不是一回事 */
  async function fileCanvas(canvasId: string, folderId: string | null): Promise<boolean> {
    const res = await run('移动画布', () => knowledgeOrgApi.updateCanvas(canvasId, {
      ...(folderId ? { folder_id: folderId } : { move_to_top: true }),
    }))
    if (!res) return false
    if (currentCanvas.value?.id === canvasId) currentCanvas.value = res
    await Promise.all([loadCanvases(), loadFolders()])
    return true
  }

  // ── 画布 ──

  async function loadCanvases(): Promise<void> {
    const res = await run('加载画布', () => knowledgeOrgApi.listCanvases())
    if (res) canvases.value = res.items
  }

  async function loadCanvas(id: string): Promise<void> {
    const res = await run('加载画布', () => knowledgeOrgApi.getCanvas(id))
    if (res) currentCanvas.value = res
  }

  async function createCanvas(title: string, folderId?: string | null): Promise<KnowledgeCanvas | null> {
    const created = await run('新建画布', () => knowledgeOrgApi.createCanvas({
      title,
      folder_id: folderId ?? null,
      nodes: [{ id: `k${Date.now()}`, x: 24, y: 24, text: '' }],
    }))
    if (!created) return null
    currentCanvas.value = created
    await Promise.all([loadCanvases(), loadFolders()])
    return created
  }

  async function saveCanvas(
    id: string,
    patch: { title?: string; nodes?: KnowledgeCanvasNode[] },
  ): Promise<boolean> {
    const res = await run('保存画布', () => knowledgeOrgApi.updateCanvas(id, patch))
    if (!res) return false
    currentCanvas.value = res
    await loadCanvases()
    return true
  }

  async function deleteCanvas(id: string): Promise<boolean> {
    const res = await run('删除画布', () => knowledgeOrgApi.deleteCanvas(id))
    if (!res) return false
    if (currentCanvas.value?.id === id) currentCanvas.value = null
    await Promise.all([loadCanvases(), loadFolders()])
    return true
  }

  function resetCurrentCanvas(): void {
    currentCanvas.value = null
  }

  return {
    folders,
    folderById,
    docFolders,
    canvases,
    currentCanvas,
    loading,
    error,
    clearError,
    loadFolders,
    createFolder,
    renameFolder,
    toggleFolder,
    deleteFolder,
    fileDoc,
    fileCanvas,
    loadCanvases,
    loadCanvas,
    createCanvas,
    saveCanvas,
    deleteCanvas,
    resetCurrentCanvas,
  }
})
