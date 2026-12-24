<script setup lang="ts">
/**
 * 长列表渲染上限提示 —— 与 SftpPane 的 .pane-list-limit 同口径。
 *
 * Docker/K8s 各页签与 SFTP 一样是全量 v-for：上千行 DOM 会把 Electron
 * 渲染进程拖住，滚动明显掉帧。截到 RENDER_LIMIT 条，超出在此说明总量，
 * 用户知道数据没丢、只是没全画。计数一律取「筛选后总量」，不是截断后的。
 */
defineProps<{
  /** 实际渲染的条数（即 RENDER_LIMIT） */
  shown: number
  /** 筛选后的总条数（截断前） */
  total: number
}>()
</script>

<template>
  <div class="list-render-limit">仅显示前 {{ shown }} 个条目，共 {{ total }} 个（请用搜索缩小范围）</div>
</template>

<style scoped>
.list-render-limit {
  flex-shrink: 0;
  padding: var(--spacing-10) var(--spacing-12);
  font-size: 0.8462rem;
  color: var(--text-tertiary);
  text-align: center;
  border-top: 1px dashed var(--divider-primary);
}
</style>
