<template>
  <Teleport to="body">
    <div v-if="visible" class="zip-overlay" @click.self="cancel">
      <div ref="dialogRef" class="zip-dialog" role="dialog" aria-modal="true" aria-label="压缩为 zip" tabindex="-1">
        <div class="zip-title">压缩为 zip</div>
        <input
          ref="inputRef"
          v-model="nameDraft"
          class="zip-input"
          @keydown.enter.prevent="confirm"
        />
        <div class="zip-actions">
          <button class="btn btn-sm btn-ghost" @click="cancel">取消</button>
          <button class="btn btn-sm btn-new" @click="confirm">确定</button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
/**
 * 压缩包命名弹窗（从 SftpView 拆出，与 SftpChmodDialog 同款边界）。
 *
 * 弹窗只负责「名字怎么输」：打开即聚焦并预选主文件名部分（不含 .zip），
 * Esc / 取消 / 点遮罩都算关闭。确定时把最终名字交给父级 —— 存在性检查、
 * 覆盖确认与真正的压缩执行仍收在 SftpView，保持「store 写操作只有一个入口」。
 */
import { nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useModalFocusTrap } from '../../composables/useModalFocusTrap'

const props = defineProps<{
  visible: boolean
  /** 默认文件名（来自 entry.name + '.zip'） */
  name: string
}>()

const emit = defineEmits<{
  (e: 'confirm', name: string): void
  (e: 'close'): void
}>()

const dialogRef = ref<HTMLElement | null>(null)
const inputRef = ref<HTMLInputElement | null>(null)
const nameDraft = ref(props.name)

const { activate, deactivate } = useModalFocusTrap(dialogRef, { initialFocus: '.zip-input' })

watch(() => props.visible, async (v) => {
  if (!v) { deactivate(); return }
  nameDraft.value = props.name
  activate()
  await nextTick()
  inputRef.value?.focus()
  // 预选主文件名部分（不含扩展名）；无点或无主名时不选，与原实现一致
  const dot = props.name.lastIndexOf('.')
  if (dot > 0) inputRef.value?.setSelectionRange(0, dot)
})

function onKeydown(e: KeyboardEvent): void {
  if (e.key === 'Escape') emit('close')
}
onMounted(() => window.addEventListener('keydown', onKeydown))
// 组件卸载时若弹窗仍开着：trap 的 window 捕获监听与 Esc 监听一起收
onUnmounted(() => { window.removeEventListener('keydown', onKeydown); deactivate() })

function confirm(): void {
  const finalName = nameDraft.value.trim()
  if (!finalName) return
  emit('confirm', finalName)
}

function cancel(): void {
  emit('close')
}
</script>

<style scoped>
.zip-overlay {
  position: fixed; inset: 0;
  background: var(--scrim);
  backdrop-filter: blur(2px);
  display: flex; align-items: center; justify-content: center;
  z-index: var(--z-dialog-pop);
}
.zip-dialog {
  background: var(--bg-elevated-solid);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  padding: var(--spacing-20);
  /* 弹性宽度：窗口下限 960 不触发，窄窗口/未来放宽下限时不被裁切 */
  width: min(320px, 92vw);
  box-shadow: var(--shadow-lg);
  /* 容器只是初始焦点落点（tabindex=-1），描边交给里面的输入框 */
  outline: none;
}
.zip-title {
  font-size: 1.0769rem; font-weight: 600;
  color: var(--text-primary); margin-bottom: var(--spacing-12);
}
.zip-input {
  width: 100%; height: var(--control-h); padding: 0 var(--spacing-10);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  background: var(--bg-input);
  color: var(--text-primary);
  font-size: 1rem; outline: none;
  font-family: var(--font-sans);
}
.zip-input:focus { border-color: var(--accent-primary); }
.zip-actions {
  display: flex; justify-content: flex-end;
  gap: var(--spacing-8); margin-top: var(--spacing-16);
}
</style>
