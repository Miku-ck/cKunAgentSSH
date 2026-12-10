<template>
  <div class="setting-row">
    <div class="setting-label">
      <span class="label-text">{{ label }}</span>
      <InfoTip v-if="desc" :text="desc" />
    </div>
    <div class="setting-control">
      <slot />
    </div>
  </div>
</template>

<script setup lang="ts">
import InfoTip from '@/components/common/InfoTip.vue'

defineProps<{
  label: string
  desc?: string
}>()
</script>

<style scoped>
.setting-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 36px;
  padding: var(--spacing-8) 0;
  border-bottom: 1px solid var(--divider-primary);
}
.setting-row:last-child {
  border-bottom: none;
}
.setting-label {
  flex: 1;
  /* max-content 下限：标签再挤也不逐字竖排（窄弹窗下「强调色」曾竖成三行）。
     空间真不够时由 .setting-control 收缩（色板组 flex-wrap 换行），而不是压 label。 */
  min-width: max-content;
  margin-right: var(--spacing-16);
  display: flex;
  align-items: center;
  gap: var(--spacing-6);
}
.label-text {
  font-size: 1rem;
  color: var(--text-primary);
  line-height: var(--line-height-snug);
}
.setting-control {
  /* 默认 min-width:auto（=min-content）仍在：固定宽控件（开关 36px）不会被压变形，
     可换行的控件（色板组）在窄栏自行折行。 */
  flex-shrink: 1;
}
</style>
