<template>
  <Teleport to="body">
    <div
      v-if="open"
      ref="menuRef"
      class="kdm"
      role="menu"
      aria-label="笔记操作"
      :style="style"
      @keydown="onKeydown"
      @contextmenu.prevent
    >
      <button
        v-for="item in items"
        :key="item.key"
        type="button"
        class="kdm-row"
        :class="{ 'kdm-danger': item.danger }"
        role="menuitem"
        @click="emit('pick', item.key)"
      >
        <span class="kdm-icon" aria-hidden="true" v-html="item.icon" />
        <span class="kdm-label">{{ item.label }}</span>
      </button>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
/**
 * 知识库左栏的右键菜单：文档（创建副本 / 重命名 / 删除）与文件夹（重命名 / 删除）。
 * 与 KnowledgeNewMenu 同一套浮层骨架（Teleport + fixed 定位 + 外点关闭 + Esc +
 * 方向键），但锚点是右键坐标而不是元素。
 * 「设置图标」没做：文档数据模型没有图标字段，做了也只是假功能。
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'

export type DocMenuAction = 'duplicate' | 'rename' | 'delete'

export interface DocMenuTarget {
  kind: 'doc' | 'folder'
  id: string
  name: string
}

const props = defineProps<{
  open: boolean
  x: number
  y: number
  target: DocMenuTarget | null
}>()

const emit = defineEmits<{
  pick: [action: DocMenuAction]
  close: []
}>()

const ICON = {
  duplicate: '<svg viewBox="0 0 16 16"><rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/><path d="M10.5 5.5v-2a1 1 0 0 0-1-1h-6a1 1 0 0 0-1 1v6a1 1 0 0 0 1 1h2"/></svg>',
  rename: '<svg viewBox="0 0 16 16"><path d="m8.6 3.2 4.2 4.2-5.4 5.4H3.2V8.6z"/><path d="M2.5 14.5h11"/></svg>',
  delete: '<svg viewBox="0 0 16 16"><path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5 5.2 13h5.6l.7-8.5"/><path d="M6.8 7v4M9.2 7v4"/></svg>',
}

interface MenuItem {
  key: DocMenuAction
  label: string
  icon: string
  danger?: boolean
}

const DOC_ITEMS: MenuItem[] = [
  { key: 'duplicate', label: '创建副本', icon: ICON.duplicate },
  { key: 'rename', label: '重命名', icon: ICON.rename },
  { key: 'delete', label: '删除', icon: ICON.delete, danger: true },
]

const FOLDER_ITEMS: MenuItem[] = [
  { key: 'rename', label: '重命名', icon: ICON.rename },
  { key: 'delete', label: '删除', icon: ICON.delete, danger: true },
]

const items = computed(() =>
  props.target?.kind === 'folder' ? FOLDER_ITEMS : DOC_ITEMS)

const menuRef = ref<HTMLElement | null>(null)
const pos = ref({ left: 0, top: 0 })

const style = computed(() => ({ left: `${pos.value.left}px`, top: `${pos.value.top}px` }))

function place(): void {
  const el = menuRef.value
  if (!el) return
  const w = el.offsetWidth
  const h = el.offsetHeight
  pos.value = {
    left: Math.max(8, Math.min(props.x, window.innerWidth - w - 8)),
    top: Math.max(8, Math.min(props.y, window.innerHeight - h - 8)),
  }
}

function onPointerDown(e: PointerEvent): void {
  if (!props.open) return
  if (menuRef.value?.contains(e.target as Node)) return
  emit('close')
}

function onKeydown(e: KeyboardEvent): void {
  const rows = Array.from(menuRef.value?.querySelectorAll<HTMLButtonElement>('button') ?? [])
  if (!rows.length) return
  const i = rows.indexOf(document.activeElement as HTMLButtonElement)
  if (e.key === 'ArrowDown') {
    e.preventDefault()
    rows[(i + 1) % rows.length].focus()
  } else if (e.key === 'ArrowUp') {
    e.preventDefault()
    rows[(i - 1 + rows.length) % rows.length].focus()
  } else if (e.key === 'Escape') {
    e.preventDefault()
    emit('close')
  }
}

watch(() => props.open, async (open) => {
  if (!open) return
  await nextTick()
  place()
  menuRef.value?.querySelector<HTMLButtonElement>('button')?.focus()
})

onMounted(() => {
  window.addEventListener('pointerdown', onPointerDown, true)
  window.addEventListener('resize', place)
  window.addEventListener('scroll', place, true)
})

onUnmounted(() => {
  window.removeEventListener('pointerdown', onPointerDown, true)
  window.removeEventListener('resize', place)
  window.removeEventListener('scroll', place, true)
})
</script>

<style scoped>
.kdm {
  position: fixed;
  z-index: var(--z-menu);
  min-width: 9.5rem;
  padding: var(--spacing-4);
  background: var(--bg-elevated-solid);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-lg);
}

.kdm-row {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  width: 100%;
  height: 2rem;
  padding: 0 var(--spacing-8);
  border-radius: var(--radius-xs);
  color: var(--text-primary);
  font-size: 0.9231rem;
  text-align: left;
}

.kdm-row:hover { background: var(--bg-hover); color: var(--kb-zhu); }
.kdm-row.kdm-danger:hover { color: var(--danger-text); }

.kdm-icon { display: flex; flex: none; color: var(--text-tertiary); }
.kdm-row:hover .kdm-icon { color: var(--kb-zhu); }
.kdm-row.kdm-danger:hover .kdm-icon { color: var(--danger-text); }

.kdm-icon :deep(svg) {
  width: 1rem;
  height: 1rem;
  stroke: currentColor;
  fill: none;
  stroke-width: 1.4;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.kdm-label { flex: 1; min-width: 0; }
</style>
