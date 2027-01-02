<template>
  <div class="hit-list" aria-label="检索结果">
    <p v-if="searching" class="hit-state">正在检索…</p>
    <p v-else-if="!hits.length" class="hit-state">没有匹配的内容</p>
    <button
      v-for="h in hits"
      :key="h.chunk_id"
      type="button"
      class="hit-card"
      @click="emit('pick', h)"
    >
      <span class="hit-head">
        <span class="hit-title">{{ h.doc_title || '未命名文档' }}</span>
        <span class="hit-via">{{ viaLabel(h.via) }}</span>
      </span>
      <span v-if="h.heading" class="hit-heading">{{ h.heading }}</span>
      <span class="hit-snippet">{{ h.snippet }}</span>
    </button>
  </div>
</template>

<script setup lang="ts">
import type { KnowledgeSearchHit, KnowledgeSearchVia } from '@/api/knowledge'

defineProps<{
  hits: KnowledgeSearchHit[]
  searching: boolean
}>()

const emit = defineEmits<{
  pick: [hit: KnowledgeSearchHit]
}>()

const VIA_LABEL: Record<KnowledgeSearchVia, string> = {
  fts: '全文',
  vec: '语义',
  'graph:1': '图谱 1 跳',
  'graph:2': '图谱 2 跳',
}

function viaLabel(via: KnowledgeSearchVia): string {
  return VIA_LABEL[via] ?? via
}
</script>

<style scoped>
.hit-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-8);
  padding: var(--spacing-4) var(--spacing-12) var(--spacing-16);
}
.hit-state {
  margin: 0;
  padding: var(--spacing-8) var(--spacing-6);
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}
.hit-card {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  gap: var(--spacing-4);
  width: 100%;
  padding: var(--spacing-8) var(--spacing-10);
  text-align: left;
  background: var(--kbd-card);
  border: none;
  border-radius: var(--radius-xl);
  box-shadow: var(--kbd-shadow);
  cursor: pointer;
  transition: background-color 0.15s;
}
.hit-card:hover { background: var(--kbd-tint-hover); }
.hit-card:focus-visible { outline: 1.5px solid var(--kbd-accent); outline-offset: -1.5px; }
.hit-head {
  display: flex;
  align-items: center;
  gap: var(--spacing-6);
  min-width: 0;
}
.hit-title {
  flex: 1;
  min-width: 0;
  font-size: 0.9231rem;
  font-weight: 600;
  color: var(--text-primary);
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.hit-via {
  flex: none;
  padding: 0 var(--spacing-6);
  font-size: 0.7692rem;
  line-height: var(--line-height-normal);
  color: var(--kbd-accent);
  border: 1px solid color-mix(in srgb, var(--kbd-accent) 40%, transparent);
  border-radius: var(--radius-pill);
}
.hit-heading {
  font-size: 0.7692rem;
  color: var(--text-secondary);
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}
.hit-snippet {
  font-size: 0.7692rem;
  line-height: var(--line-height-normal);
  color: var(--text-tertiary);
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
</style>
