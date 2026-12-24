/**
 * 笺纸 → 图谱的跨页聚焦请求。
 *
 * 图谱的选中态原本住在 useKnowledgeGraph 的组件级 ref 里，知识库页够不着；
 * 这里只传「要聚焦哪个实体」和一次导航序号，不搬图谱状态：
 * - navSeq 给 SshView 监听，负责把图谱页切到前台（只开不 toggle）；
 * - focusEntityId 给图谱页读取，负责选中并展开邻居。
 */
import { ref } from 'vue'
import { defineStore } from 'pinia'

export const useKnowledgeGraphFocusStore = defineStore('knowledgeGraphFocus', () => {
  const focusEntityId = ref('')
  const navSeq = ref(0)

  function focus(id: string): void {
    if (!id) return
    focusEntityId.value = id
    navSeq.value += 1
  }

  function clear(): void {
    focusEntityId.value = ''
  }

  return { focusEntityId, navSeq, focus, clear }
})
