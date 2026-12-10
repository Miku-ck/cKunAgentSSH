<template>
  <Teleport to="body">
    <div
      ref="menuRef"
      class="kgcm"
      :style="{ left: `${pos.x}px`, top: `${pos.y}px` }"
      role="menu"
      :aria-label="`${target.label} 的节点操作`"
    >
      <button
        v-for="item in items"
        :key="item.key"
        type="button"
        class="kgcm-item"
        role="menuitem"
        @click="run(item)"
      >{{ item.label }}</button>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
// 节点右键菜单 —— 非模态浮层（role=menu 而非 dialog，不进 modal-focus 清单）。
// 菜单项就是动作、不配图标（本仓硬规则）；按节点类型分档，动作全部走既有 API。
// z 用 --z-menu-top：必须盖住文档/实体详情弹窗（弹窗是 --z-modal）。
import { computed, onMounted, onUnmounted, ref } from 'vue'

export interface KgContextMenuTarget {
  id: string
  kind: 'doc' | 'folder' | 'entity'
  label: string
  /** 触发时的指针位置（client 坐标） */
  x: number
  y: number
  /** doc / folder 节点所属文件夹 id（按文件夹筛选用）；实体节点无 */
  folderId?: string
}

const props = defineProps<{ target: KgContextMenuTarget }>()

const emit = defineEmits<{
  close: []
  'open-doc': []
  'expand-doc': []
  'filter-folder': [folderId: string]
  'filter-name': [text: string]
  'open-entity': []
  'clear-filter': []
}>()

const menuRef = ref<HTMLElement | null>(null)

interface MenuItem {
  key: string
  label: string
  run: () => void
}

const items = computed<MenuItem[]>(() => {
  const t = props.target
  if (t.kind === 'doc') {
    return [
      { key: 'open', label: '打开这篇笔记', run: () => emit('open-doc') },
      { key: 'expand', label: '展开实体到图', run: () => emit('expand-doc') },
      ...(t.folderId ? [{ key: 'ffolder', label: '按文件夹筛选', run: () => emit('filter-folder', t.folderId as string) }] : []),
      { key: 'fname', label: '按名称筛选', run: () => emit('filter-name', t.label) },
    ]
  }
  if (t.kind === 'folder') {
    return [
      { key: 'ffolder', label: '筛选此文件夹的笔记', run: () => emit('filter-folder', t.id) },
      { key: 'clear', label: '清除筛选', run: () => emit('clear-filter') },
    ]
  }
  return [
    { key: 'detail', label: '查看实体详情', run: () => emit('open-entity') },
    { key: 'fname', label: '按名称筛选', run: () => emit('filter-name', t.label) },
  ]
})

/** 视口边缘翻转：菜单宽 200px 固定；高度按行数估算（行高 28 + 上下内边距 16） */
const MENU_WIDTH = 200
const pos = ref({ x: props.target.x, y: props.target.y })

function clampPosition() {
  const h = items.value.length * 28 + 16
  const x = props.target.x + MENU_WIDTH > window.innerWidth
    ? Math.max(8, window.innerWidth - MENU_WIDTH - 8)
    : props.target.x
  const y = props.target.y + h > window.innerHeight
    ? Math.max(8, window.innerHeight - h - 8)
    : props.target.y
  pos.value = { x, y }
}

function onKeydown(e: KeyboardEvent) {
  if (e.key !== 'Escape') return
  e.preventDefault()
  e.stopPropagation()
  emit('close')
}

function onPointerDown(e: PointerEvent) {
  const el = menuRef.value
  if (el && e.target instanceof Node && el.contains(e.target)) return
  emit('close')
}

function run(item: MenuItem) {
  item.run()
  emit('close')
}

onMounted(() => {
  clampPosition()
  window.addEventListener('keydown', onKeydown, true)
  window.addEventListener('pointerdown', onPointerDown, true)
  window.addEventListener('resize', clampPosition)
})

onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown, true)
  window.removeEventListener('pointerdown', onPointerDown, true)
  window.removeEventListener('resize', clampPosition)
})
</script>

<style scoped>
.kgcm {
  position: fixed;
  z-index: var(--z-menu-top);
  width: 200px;
  padding: var(--spacing-4) 0;
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-lg);
  display: flex;
  flex-direction: column;
}

.kgcm-item {
  height: 28px;
  padding: 0 var(--spacing-12);
  border: none;
  background: none;
  text-align: left;
  font-size: 0.7692rem;
  color: var(--text-primary);
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kgcm-item:hover {
  background: var(--bg-hover);
}
</style>
