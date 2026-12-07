<template>
  <div class="kgp">
    <header class="kgp-head">
      <span class="kgp-mark" aria-hidden="true"></span>
      <h2 class="kgp-name">知识图谱</h2>
      <span class="kgp-count">{{ countLabel }}</span>
    </header>

    <KnowledgeGraphView />
  </div>
</template>

<script setup lang="ts">
/**
 * 知识图谱页（顶级页签）。
 *
 * 图谱是**跨笔记的全局视图**：它回答的是「这些笔记合起来讲了什么」，而知识库页
 * 回答的是「这一篇写什么」。两者混在一页里时，页内视图切换会把「我现在在看什么」
 * 变成一个需要读状态才知道的问题，所以拆成并列的两个顶级入口。
 *
 * 这里只做页头与整页骨架；筛选、图例、布局、交互全在 KnowledgeGraphView 里，
 * 本文件不复制它的任何判据。
 */
import { computed, onMounted } from 'vue'
import { useKnowledgeStore } from '@/stores/knowledge'
import KnowledgeGraphView from './KnowledgeGraphView.vue'

const store = useKnowledgeStore()

const countLabel = computed(() => {
  const s = store.stats
  if (!s) return ''
  return `实体 ${s.entity_count} · 关系 ${s.relation_count}`
})

onMounted(() => {
  // 图谱本体自己会拉实体与关系；这里只补页头的计数
  void store.loadStats()
})
</script>

<style scoped>
.kgp {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  background: var(--bg-base);
}

.kgp-head {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  padding: var(--spacing-12) var(--spacing-16);
  border-bottom: 1px solid var(--border-subtle);
}

/* 与知识库抽屉同一枚「朱丝栏缩影」：一根朱线 + 三道横格 —— 两页共用一个身份标记 */
.kgp-mark {
  position: relative;
  flex: none;
  width: 0.875rem;
  height: 1.125rem;
}
.kgp-mark::before {
  content: '';
  position: absolute;
  left: 0;
  top: 0;
  bottom: 0;
  width: 2px;
  background: var(--kb-zhu);
}
.kgp-mark::after {
  content: '';
  position: absolute;
  left: 5px;
  right: 0;
  top: 0;
  bottom: 0;
  background:
    linear-gradient(var(--border-default), var(--border-default)) 0 20% / 100% 1px no-repeat,
    linear-gradient(var(--border-default), var(--border-default)) 0 60% / 100% 1px no-repeat,
    linear-gradient(var(--border-default), var(--border-default)) 0 100% / 100% 1px no-repeat;
}

.kgp-name {
  margin: 0;
  font-size: 1.0769rem;
  font-weight: 600;
  color: var(--text-primary);
}

.kgp-count {
  margin-left: auto;
  font-size: 0.7692rem;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}
</style>
