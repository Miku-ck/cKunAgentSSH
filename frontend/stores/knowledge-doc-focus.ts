/**
 * 图谱 → 笺纸的跨页打开请求（与 knowledge-graph-focus.ts 对称，方向相反）。
 *
 * 笺纸当前打开哪篇笔记原本是 KnowledgeView 的组件级 ref，图谱页够不着；这里只传
 * 「要打开哪篇」和一次导航序号，不搬知识库状态：
 * - navSeq 给 SshView 监听，负责把知识库页切到前台（只开不 toggle）；
 * - focusDocId 给 KnowledgeView 读取，负责把笺纸切到这篇。
 *
 * 文档对当前角色不可见时后端照常 404 / 空，笺纸自己会显示错误 —— 这里不做前端可见性
 * 判断，可见性只有后端 SQL 一处口径。
 */
import { ref } from 'vue'
import { defineStore } from 'pinia'

export const useKnowledgeDocFocusStore = defineStore('knowledgeDocFocus', () => {
  const focusDocId = ref('')
  const navSeq = ref(0)

  function focus(id: string): void {
    if (!id) return
    focusDocId.value = id
    navSeq.value += 1
  }

  function clear(): void {
    focusDocId.value = ''
  }

  return { focusDocId, navSeq, focus, clear }
})
