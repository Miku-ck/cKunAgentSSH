<template>
  <Teleport to="body">
    <div
      v-if="open"
      ref="menuRef"
      class="knm"
      role="menu"
      aria-label="新建"
      :style="style"
      @keydown="onKeydown"
    >
      <button
        v-for="item in ITEMS"
        :key="item.key"
        type="button"
        class="knm-row"
        role="menuitem"
        @click="emit('pick', item.key)"
      >
        <span class="knm-icon" aria-hidden="true" v-html="item.icon" />
        <span class="knm-label">{{ item.label }}</span>
      </button>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
/**
 * 头部「＋」点开的新建菜单。
 *
 * 图标是本项目「菜单项不配图标」规则的一处显式例外：这四项是**类型指示**
 * （笔记 / 画布 / 文件夹 / 导入），与目录面的文件夹图标同源，去掉图标后四项
 * 只剩文字，扫读时分辨不出谁是谁。例外登记在 DESIGN.md。
 */
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'

export type NewKind = 'note' | 'canvas' | 'folder' | 'import'

const props = defineProps<{
  open: boolean
  /** 锚点按钮：菜单挂在它下沿、右对齐 */
  anchor: HTMLElement | null
}>()

const emit = defineEmits<{
  pick: [kind: NewKind]
  close: []
}>()

const ICON = {
  note: '<svg viewBox="0 0 16 16"><path d="M4 2.5h5.5L12.5 5.5v8H4z"/><path d="M9.5 2.5v3h3M6 8.5h4.5M6 11h3"/></svg>',
  canvas: '<svg viewBox="0 0 16 16"><path d="M2.5 5.5v-3h3M10.5 2.5h3v3M13.5 10.5v3h-3M5.5 13.5h-3v-3"/><path d="M8 6v4M6 8h4"/></svg>',
  folder: '<svg viewBox="0 0 16 16"><path d="M2.5 4.5h4l1.5 1.5h5.5v7h-11z"/></svg>',
  upload: '<svg viewBox="0 0 16 16"><path d="M2.5 4.5h4l1.5 1.5h5.5v7h-11z"/><path d="M8 12V7.5M6.2 9.2L8 7.4l1.8 1.8"/></svg>',
}

const ITEMS: { key: NewKind; label: string; icon: string }[] = [
  { key: 'note', label: '新建笔记', icon: ICON.note },
  { key: 'canvas', label: '新建画布', icon: ICON.canvas },
  { key: 'folder', label: '新建文件夹', icon: ICON.folder },
  { key: 'import', label: '导入文件', icon: ICON.upload },
]

const menuRef = ref<HTMLElement | null>(null)
const pos = ref({ left: 0, top: 0 })

const style = computed(() => ({ left: `${pos.value.left}px`, top: `${pos.value.top}px` }))

function place(): void {
  const anchor = props.anchor
  const el = menuRef.value
  if (!anchor || !el) return
  const rect = anchor.getBoundingClientRect()
  const w = el.offsetWidth
  const h = el.offsetHeight
  const left = Math.min(rect.right - w, window.innerWidth - w - 8)
  let top = rect.bottom + 6
  if (top + h > window.innerHeight - 8) top = Math.max(8, rect.top - h - 6)
  pos.value = { left: Math.max(8, left), top }
}

function onPointerDown(e: PointerEvent): void {
  if (!props.open) return
  const target = e.target as Node | null
  if (!target) return
  if (menuRef.value?.contains(target) || props.anchor?.contains(target)) return
  emit('close')
}

function onKeydown(e: KeyboardEvent): void {
  const items = Array.from(menuRef.value?.querySelectorAll<HTMLButtonElement>('button') ?? [])
  if (!items.length) return
  const i = items.indexOf(document.activeElement as HTMLButtonElement)
  if (e.key === 'ArrowDown') {
    e.preventDefault()
    items[(i + 1) % items.length].focus()
  } else if (e.key === 'ArrowUp') {
    e.preventDefault()
    items[(i - 1 + items.length) % items.length].focus()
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
.knm {
  position: fixed;
  z-index: var(--z-menu);
  width: 15.5rem;
  padding: var(--spacing-4);
  background: var(--bg-elevated-solid);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-lg);
}

.knm-row {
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

.knm-row:hover { background: var(--bg-hover); color: var(--kb-zhu); }

.knm-icon { display: flex; flex: none; color: var(--text-tertiary); }
.knm-row:hover .knm-icon { color: var(--kb-zhu); }

.knm-icon :deep(svg) {
  width: 1rem;
  height: 1rem;
  stroke: currentColor;
  fill: none;
  stroke-width: 1.4;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.knm-label { flex: 1; min-width: 0; }
</style>
