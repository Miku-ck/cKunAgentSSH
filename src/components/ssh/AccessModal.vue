<template>
  <Teleport to="body" :disabled="embedded">
  <div :class="embedded ? 'embed-root' : 'overlay show'" @click.self="tryClose">
    <div
      ref="dialogRef"
      class="dialog"
      :class="{ embedded }"
      tabindex="-1"
      :role="embedded ? undefined : 'dialog'"
      :aria-modal="embedded ? undefined : 'true'"
      :aria-labelledby="embedded ? undefined : 'acc-dialog-title'"
    >
      <div v-if="!embedded" class="dlg-head">
        <h2 id="acc-dialog-title">{{ isNew ? '新增连接' : '修改连接' }}</h2>
        <button class="dlg-x" aria-label="关闭" :disabled="saving" @click="tryClose">×</button>
      </div>
      <div class="dlg-body">
        <div class="form-row">
          <div class="form-group flex-1">
            <label for="acc-name">连接名称</label>
            <input id="acc-name" v-model.trim="form.name" placeholder="留空则用地址">
          </div>
        </div>
        <div class="form-row">
          <div class="form-group flex-2">
            <label for="acc-host">服务器</label>
            <input id="acc-host" v-model.trim="form.host" placeholder="sg-lab.example.net">
          </div>
          <div class="form-group flex-1">
            <label for="acc-port">端口</label>
            <input id="acc-port" v-model.number="form.port" inputmode="numeric">
          </div>
        </div>
        <div v-if="bad.port" class="form-error">{{ portErrText }}</div>
        <div class="form-row">
          <div class="form-group flex-1">
            <label for="acc-user">用户名</label>
            <input id="acc-user" v-model.trim="form.user">
          </div>
        </div>
        <div class="form-row">
          <div class="form-group flex-1">
            <label for="acc-pass">口令</label>
            <input id="acc-pass" v-model="form.password" type="password" :placeholder="isNew ? '' : '留空 = 保留已存口令'">
          </div>
        </div>

        <div class="advanced-section">
          <button class="advanced-toggle" type="button" @click="advOpen = !advOpen">
            <svg class="toggle-arrow" :class="{ expanded: advOpen }" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" width="12" height="12"><polyline points="9 18 15 12 9 6"/></svg>
            高级配置
          </button>
          <div v-if="advOpen" class="advanced-body">
            <div class="form-row">
              <div class="form-group flex-1">
                <label for="acc-ca">CA 证书</label>
                <textarea id="acc-ca" v-model.trim="form.caPem" rows="3" placeholder="粘贴 .crt（PEM）。留空则只按下面的指纹信任"></textarea>
              </div>
            </div>
            <div class="form-row">
              <div class="form-group flex-1">
                <label>SPKI 指纹</label>
                <span class="form-value mono">{{ spkiDisplay || '  ' }}</span>
              </div>
            </div>
          </div>
        </div>
      </div>
      <div class="modal-footer">
        <button class="btn btn-ghost" :disabled="saving" @click="tryClose">取消</button>
        <button class="btn btn-new" :disabled="!canSave || saving" @click="save">{{ isNew ? '新增' : '保存' }}</button>
      </div>
    </div>
  </div>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, reactive, ref, onMounted, onUnmounted } from 'vue'
import { useModalFocusTrap } from '../../composables/useModalFocusTrap'
import { useAccessStore } from '@/stores/access'
import { useToastStore } from '@/stores/toast'
import { toFriendlyMessage } from '@/api/client'
import { isPort, portRangeError } from '../../../shared/port-core'

/** 越界提示与主进程 gateway-store 同一句话（判据源 shared/port-core.ts） */
const portErrText = portRangeError()

const props = defineProps<{
  rec?: GatewayRecord
  /** 嵌入统一新增弹窗：不渲染遮罩/标题栏与类型页签，Esc 交给宿主 */
  embedded?: boolean
}>()
const emit = defineEmits<{ close: []; saved: [rec: GatewayRecord, submittedPassword: boolean] }>()

const accessStore = useAccessStore()
const toast = useToastStore()
const advOpen = ref(false)
const saving = ref(false)
const isNew = computed(() => !props.rec?.id)

/** 指纹由主进程的 TOFU 确认写入，表单只读展示；父组件关掉弹窗要等在途保存落地 */
const spkiDisplay = computed(() => props.rec?.trustedSpki || '')
function tryClose(): void {
  if (!saving.value) emit('close')
}

// Escape 关闭（在途保存时不关，见 tryClose）
function handleKeydown(e: KeyboardEvent) {
  if (e.key === 'Escape') tryClose()
}
// 嵌入宿主时（无遮罩、无标题栏）焦点与 Esc 都归宿主弹窗管
const dialogRef = ref<HTMLElement | null>(null)
const { activate, deactivate } = useModalFocusTrap(dialogRef)
onMounted(() => {
  if (props.embedded) return
  activate()
  window.addEventListener('keydown', handleKeydown)
})
onUnmounted(() => {
  window.removeEventListener('keydown', handleKeydown)
  deactivate()
})

// 宿主关闭入口仍走 saving 闸门
defineExpose({ requestClose: tryClose })

const form = reactive({
  id: props.rec?.id || '',
  name: props.rec?.name || '',
  host: props.rec?.host || '',
  port: props.rec?.port || 4433,
  caPem: props.rec?.caPem || '',
  user: props.rec?.user || '',
  // 编辑时留空 = 保留原口令（store 侧同一口径），所以初值必须是空而不是解密后的口令
  password: '',
})

const bad = computed(() => ({
  port: !isPort(form.port),
}))
const canSave = computed(() => !!form.host && !!form.user && !bad.value.port)

async function save(): Promise<void> {
  if (!canSave.value || saving.value) return
  const payload: Partial<GatewayRecord> & { password?: string } = {
    ...form,
    id: form.id,
    name: form.name || form.host,
  }
  if (!payload.password) delete payload.password
  if (!payload.caPem) delete payload.caPem
  const submittedPassword = !!form.password
  saving.value = true
  try {
    const saved = await accessStore.save(payload as GatewayRecord)
    emit('saved', saved, submittedPassword)
  } catch (err) {
    toast.error(toFriendlyMessage(err, '保存失败'))
  } finally {
    saving.value = false
  }
}
</script>

<style scoped>
/* 表单排布与 ConnectionModal 对齐：标签在上、32px 输入框、同一套高级选项与页脚。
   z-index 跟同目录的 ConnectionModal 同层：Teleport 到 body 后它已不在页面容器里。 */
.overlay {
  position: fixed;
  inset: 0;
  background: var(--scrim);
  backdrop-filter: blur(2px);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: var(--z-dialog);
}
.dialog {
  display: flex;
  flex-direction: column;
  /* 弹性宽度：窗口下限 960 不触发，窄窗口/未来放宽下限时不被裁切 */
  width: min(560px, 92vw);
  max-height: 85vh;
  overflow: hidden;
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg);
}

/* 嵌入统一新增弹窗：骨架交给宿主，正文滚动、页脚固定 */
.embed-root {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
}

.dialog.embedded {
  flex: 1;
  width: 100%;
  max-height: none;
  min-height: 0;
  background: transparent;
  border: none;
  border-radius: 0;
  box-shadow: none;
}

.dialog.embedded .dlg-body {
  flex: 1;
  min-height: 0;
}

.dlg-head {
  height: 44px;
  display: flex;
  align-items: center;
  padding: 0 var(--spacing-16);
  border-bottom: 1px solid var(--divider-primary);
  flex-shrink: 0;
}
.dlg-head h2 { font-size: 1rem; font-weight: 600; color: var(--text-primary); }
.dlg-x {
  width: 24px;
  height: 24px;
  margin-left: auto;
  display: flex;
  align-items: center;
  justify-content: center;
  border: none;
  border-radius: var(--radius-sm);
  font-size: 1.2308rem;
  line-height: var(--line-height-none);
  background: transparent;
  color: var(--text-tertiary);
  cursor: pointer;
}
.dlg-x:hover { background: var(--bg-hover); color: var(--text-secondary); }

.dlg-body {
  padding: var(--spacing-8) var(--spacing-16) var(--spacing-16);
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-12);
  min-height: 0;
}

.form-row { display: flex; gap: var(--spacing-12); }
.form-group { display: flex; flex-direction: column; gap: var(--spacing-4); min-width: 0; }
.form-group.flex-1 { flex: 1; }
.form-group.flex-2 { flex: 2; }

.form-group label {
  font-size: 0.8462rem;
  font-weight: 600;
  color: var(--text-secondary);
  text-transform: uppercase;
  letter-spacing: 0.3px;
}

.form-group input,
.form-group textarea {
  width: 100%;
  box-sizing: border-box;
  background: var(--bg-input);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font-size: 1rem;
  font-family: var(--font-sans);
  outline: none;
  transition: border-color var(--transition-fast);
}

.form-group input {
  height: var(--control-h);
  padding: 0 var(--spacing-10);
}

.form-group textarea {
  padding: var(--spacing-6) var(--spacing-10);
  resize: vertical;
}

.form-group input:focus,
.form-group textarea:focus { border-color: var(--accent-primary); }

.form-group input::placeholder,
.form-group textarea::placeholder { color: var(--text-tertiary); }

.form-value { font-size: 0.9231rem; color: var(--text-secondary); word-break: break-all; line-height: var(--line-height-normal); }

.form-error {
  padding: var(--spacing-8) var(--spacing-12);
  border-radius: var(--radius-sm);
  font-size: 0.9231rem;
  color: var(--danger-text);
  background: color-mix(in srgb, var(--accent-red) 8%, transparent);
  border: 1px solid color-mix(in srgb, var(--accent-red) 20%, transparent);
}

.advanced-section {
  border-top: 1px solid var(--divider-primary);
  padding-top: var(--spacing-8);
}
.advanced-toggle {
  display: flex;
  align-items: center;
  gap: var(--spacing-6);
  padding: var(--spacing-4) 0;
  border: none;
  background: transparent;
  color: var(--text-secondary);
  font-family: var(--font-sans);
  font-size: 0.9231rem;
  cursor: pointer;
}
.advanced-toggle:hover { color: var(--text-primary); }
.toggle-arrow { transition: transform var(--transition-fast); }
.toggle-arrow.expanded { transform: rotate(90deg); }
.advanced-body { display: flex; flex-direction: column; gap: var(--spacing-12); margin-top: var(--spacing-8); }

.modal-footer {
  height: 52px;
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: var(--spacing-8);
  padding: 0 var(--spacing-16);
  border-top: 1px solid var(--divider-primary);
  flex-shrink: 0;
}
</style>
