<template>
  <span class="tw-iv" :title="isLong ? fullText : undefined">
    <span class="tw-iv-text">{{ displayText }}</span>
    <span v-if="isLong && !expanded" class="tw-iv-more">…</span>
    <span v-if="isLong && !expanded" class="tw-iv-kb">({{ kbText }} KB)</span>
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { twPlainText } from './tw-model'

const props = withDefaults(defineProps<{
  value: unknown
  limit?: number
  forceExpanded?: boolean
}>(), { limit: 110, forceExpanded: false })

const expanded = computed(() => props.forceExpanded)

const fullText = computed(() => twPlainText(props.value))
const isLong = computed(() => fullText.value.length > props.limit)
const displayText = computed(() =>
  isLong.value && !expanded.value ? fullText.value.slice(0, props.limit) : fullText.value,
)
const kbText = computed(() => (fullText.value.length / 1024).toFixed(1))
</script>

<style scoped>
.tw-iv { word-break: break-word; white-space: pre-wrap; }
.tw-iv-more { color: var(--text-tertiary); }
.tw-iv-kb { color: var(--text-tertiary); font-size: 0.7692rem; margin-left: var(--spacing-4); }
</style>
