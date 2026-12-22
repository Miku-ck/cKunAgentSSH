<template>
  <Teleport to="body">
    <div v-if="visible" class="perm-overlay" @click.self="cancel">
      <div ref="dialogRef" class="perm-dialog" role="dialog" aria-modal="true" aria-label="没有写入权限" tabindex="-1">
        <div class="perm-head">
          <div class="perm-title">没有写入权限</div>
          <div class="perm-sub" :title="path">{{ path }}</div>
        </div>

        <p class="perm-msg">{{ message }}</p>

        <!-- 权限诊断：把「谁拥有目录、当前是谁、有没有 w」摆到台面上 -->
        <div class="perm-grid">
          <div class="perm-row">
            <span class="perm-key">所在目录</span>
            <code class="perm-val" :title="dirPath">{{ dirPath }}</code>
          </div>
          <div class="perm-row">
            <span class="perm-key">目录权限</span>
            <code class="perm-val">{{ dirModeText }}<span v-if="dirStat" class="perm-oct">{{ dirOctal }}</span></code>
          </div>
          <div class="perm-row">
            <span class="perm-key">目录属主</span>
            <code class="perm-val">{{ dirOwnerText }}</code>
          </div>
          <div class="perm-row">
            <span class="perm-key">当前用户</span>
            <code class="perm-val">{{ whoText }}</code>
          </div>
        </div>
        <div v-if="diagnosis" class="perm-hint">{{ diagnosis }}</div>
        <div v-if="actionError" class="perm-error">{{ actionError }}</div>

        <div class="perm-sudo">
          <div class="perm-input-wrap">
            <input
              v-model="password"
              class="perm-input"
              :type="showPassword ? 'text' : 'password'"
              :disabled="busy"
              placeholder="sudo 密码（仅本次提权使用）"
              aria-label="sudo 密码"
              @keydown.enter.prevent="confirmSudo"
            />
            <button
              class="perm-eye"
              type="button"
              :disabled="busy"
              :aria-label="showPassword ? '隐藏密码' : '显示密码'"
              :title="showPassword ? '隐藏密码' : '显示密码'"
              :aria-pressed="showPassword"
              @click="showPassword = !showPassword"
            >
              <svg v-if="!showPassword" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" width="16" height="16"><path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>
              <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" width="16" height="16"><path d="M9.88 9.88a3 3 0 1 0 4.24 4.24"/><path d="M10.73 5.08A10.43 10.43 0 0 1 12 5c7 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68"/><path d="M6.61 6.61A13.526 13.526 0 0 0 2 12s3 7 10 7a9.74 9.74 0 0 0 5.39-1.61"/><line x1="2" x2="22" y1="2" y2="22"/></svg>
            </button>
          </div>
        </div>

        <div class="perm-actions">
          <button class="btn btn-sm btn-ghost" :disabled="busy" @click="cancel">取消</button>
          <button class="btn btn-sm btn-outline" :disabled="busy" @click="emit('retry')">重试普通保存</button>
          <button class="btn btn-sm btn-outline" :disabled="busy || !canChmod" @click="chmodAndRetry">给目录加写权限</button>
          <button class="btn btn-sm btn-new" :disabled="busy || !password" @click="confirmSudo">sudo 提权写入</button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { modeToRwxString } from '../../../shared/mode-bits-core'
import { toFriendlyMessage } from '@/api/client'
import { useModalFocusTrap } from '../../composables/useModalFocusTrap'

const props = defineProps<{
  visible: boolean
  /** 完整远端路径（展示 + 定位所在目录） */
  path: string
  sshSessionId: string
  /** 编辑器当前内容：确认提权后由本弹窗直接写回，不再经过编辑器 save 的 .part+rename */
  content: string
  /** 触发本弹窗的原始错误文案 */
  message: string
}>()

const emit = defineEmits<{
  retry: []
  saved: []
  close: []
}>()

type Stat = { size: number; isDirectory: boolean; isSymbolicLink: boolean; modified: number; uid: number; gid: number; mode: number }

const dirStat = ref<Stat | null>(null)
const fileStat = ref<Stat | null>(null)
const currentUid = ref<number | null>(null)
const currentGid = ref<number | null>(null)
const password = ref('')
/** 密码明文切换只影响本框显示，与是否落盘无关（密码仍只走当次 IPC） */
const showPassword = ref(false)
const busy = ref(false)
const actionError = ref('')

const dialogRef = ref<HTMLElement | null>(null)
const { activate, deactivate } = useModalFocusTrap(dialogRef)
watch(() => props.visible, (v) => { if (v) activate(); else deactivate() })
function onKeydown(e: KeyboardEvent): void { if (e.key === 'Escape' && !busy.value) emit('close') }
onMounted(() => window.addEventListener('keydown', onKeydown))
onUnmounted(() => { window.removeEventListener('keydown', onKeydown); deactivate() })

const dirPath = computed(() => {
  const i = props.path.lastIndexOf('/')
  return i <= 0 ? '/' : props.path.slice(0, i)
})

const dirModeText = computed(() => (dirStat.value ? modeToRwxString(dirStat.value.mode) : '—'))
const dirOctal = computed(() => (dirStat.value ? dirStat.value.mode.toString(8).padStart(4, '0') : ''))
const dirOwnerText = computed(() => (dirStat.value ? `uid ${dirStat.value.uid} / gid ${dirStat.value.gid}` : '—'))
const whoText = computed(() => {
  if (currentUid.value === null) return '—'
  return `uid ${currentUid.value} / gid ${currentGid.value ?? '?'}`
})

/** 当前用户对目录是否已有写权（owner/group/other 三条判据，与内核同序） */
const dirWritableByMe = computed(() => {
  const st = dirStat.value
  if (!st || currentUid.value === null) return false
  if (st.uid === currentUid.value) return (st.mode & 0o200) !== 0
  if (currentGid.value !== null && st.gid === currentGid.value) return (st.mode & 0o020) !== 0
  return (st.mode & 0o002) !== 0
})

/** 只有「我是目录属主且缺 owner-w」时，图形化 chmod 才有意义 */
const canChmod = computed(() => {
  const st = dirStat.value
  return !!st && currentUid.value !== null && st.uid === currentUid.value && (st.mode & 0o200) === 0
})

const diagnosis = computed(() => {
  const st = dirStat.value
  if (!st) return '目录信息读取失败，可直接尝试 sudo 提权写入。'
  if (dirWritableByMe.value) {
    return '该目录当前已允许你写入，若仍失败可能是文件被占用或服务端策略限制，直接重试即可。'
  }
  if (st.uid === currentUid.value) {
    return '你是目录属主但缺少写位（w）。可以直接点「给目录加写权限」，无需 sudo。'
  }
  if (st.uid === 0) {
    return '目录属于 root，普通用户改不了权限 —— 用「sudo 提权写入」把本次内容写进去。'
  }
  return `目录属于 uid ${st.uid}，你（uid ${currentUid.value ?? '?'}）没有写权限；需要目录属主授权，或用 sudo 提权写入。`
})

watch(
  () => props.visible,
  async (v) => {
    if (!v) return
    password.value = ''
    showPassword.value = false
    actionError.value = ''
    busy.value = true
    dirStat.value = null
    fileStat.value = null
    currentUid.value = null
    currentGid.value = null
    try {
      const api = window.electronAPI
      if (!api) { actionError.value = '文件编辑仅 Electron 环境可用'; return }
      const [dir, file, id] = await Promise.allSettled([
        api.sftpStat(props.sshSessionId, dirPath.value),
        api.sftpStat(props.sshSessionId, props.path),
        api.sshExec(props.sshSessionId, 'id -u; id -g'),
      ])
      if (dir.status === 'fulfilled') dirStat.value = dir.value
      if (file.status === 'fulfilled') fileStat.value = file.value
      if (id.status === 'fulfilled') {
        const lines = (id.value.stdout || '').trim().split(/\r?\n/)
        const uid = Number(lines[0])
        const gid = Number(lines[1])
        if (Number.isInteger(uid)) currentUid.value = uid
        if (Number.isInteger(gid)) currentGid.value = gid
      }
      // 文件 stat 仅用于展示，失败不提示（新文件场景本就不存在）
    } finally {
      busy.value = false
    }
  },
)

async function chmodAndRetry(): Promise<void> {
  const st = dirStat.value
  if (!st || busy.value) return
  busy.value = true
  actionError.value = ''
  try {
    const api = window.electronAPI
    if (!api) throw new Error('文件编辑仅 Electron 环境可用')
    await api.sftpChmod(props.sshSessionId, dirPath.value, (st.mode | 0o700) & 0o7777)
    emit('retry')
  } catch (err) {
    actionError.value = toFriendlyMessage(err, '修改目录权限失败')
  } finally {
    busy.value = false
  }
}

async function confirmSudo(): Promise<void> {
  if (!password.value || busy.value) return
  busy.value = true
  actionError.value = ''
  try {
    const api = window.electronAPI
    if (!api) throw new Error('文件编辑仅 Electron 环境可用')
    await api.sftpSudoWriteFile(props.sshSessionId, props.path, props.content, password.value)
    password.value = ''
    emit('saved')
  } catch (err) {
    actionError.value = toFriendlyMessage(err, 'sudo 提权写入失败')
  } finally {
    busy.value = false
  }
}

function cancel(): void {
  if (busy.value) return
  emit('close')
}
</script>

<style scoped>
.perm-overlay {
  position: fixed; inset: 0;
  background: var(--scrim);
  backdrop-filter: blur(2px);
  display: flex; align-items: center; justify-content: center;
  z-index: var(--z-alert);
}
.perm-dialog {
  background: var(--bg-elevated-solid);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg);
  outline: none;
  padding: var(--spacing-20);
  width: 520px; max-width: 92vw;
  font-family: var(--font-sans);
  color: var(--text-primary);
}
.perm-head { margin-bottom: var(--spacing-12); }
.perm-title { font-size: 1.0769rem; font-weight: 600; }
.perm-sub {
  font-size: 0.8462rem; color: var(--text-secondary); margin-top: var(--spacing-4);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  font-family: var(--font-mono);
}
.perm-msg {
  font-size: 0.9231rem; color: var(--text-secondary);
  margin: 0 0 var(--spacing-12);
}
.perm-grid {
  display: grid; grid-template-columns: auto 1fr;
  gap: var(--spacing-6) var(--spacing-10);
  margin-bottom: var(--spacing-10);
  font-size: 0.9231rem;
}
.perm-row { display: contents; }
.perm-key { color: var(--text-tertiary); }
.perm-val {
  font-family: var(--font-mono);
  color: var(--text-primary);
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.perm-oct { color: var(--text-tertiary); margin-left: var(--spacing-6); }
.perm-hint {
  border: 1px solid var(--card-perm-border);
  color: var(--card-perm-text);
  background: color-mix(in srgb, var(--card-perm-border) 12%, transparent);
  border-radius: var(--radius-md);
  padding: var(--spacing-8) var(--spacing-10);
  font-size: 0.8462rem;
  line-height: var(--line-height-normal);
  margin-bottom: var(--spacing-10);
}
.perm-error {
  color: var(--danger-text);
  font-size: 0.8462rem;
  margin-bottom: var(--spacing-10);
  line-height: var(--line-height-normal);
  word-break: break-word;
}
.perm-sudo { margin-bottom: var(--spacing-12); }
.perm-input-wrap { position: relative; }
.perm-input {
  width: 100%;
  box-sizing: border-box;
  padding: var(--spacing-6) var(--spacing-24) var(--spacing-6) var(--spacing-8);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  background: var(--bg-input);
  color: var(--text-primary);
  font-size: 0.9231rem;
}
.perm-input:focus { outline: none; border-color: var(--accent-primary); }
.perm-eye {
  position: absolute; right: 2px; top: 50%; transform: translateY(-50%);
  width: 28px; height: 28px; padding: 0;
  display: flex; align-items: center; justify-content: center;
  border: none; border-radius: var(--radius-sm);
  background: transparent; color: var(--text-tertiary); cursor: pointer;
}
.perm-eye:hover:not(:disabled),
.perm-eye:focus-visible { color: var(--text-primary); outline: none; }
.perm-eye:disabled { color: var(--text-tertiary); opacity: 0.5; cursor: default; }
.perm-actions {
  display: flex; justify-content: flex-end; flex-wrap: wrap; gap: var(--spacing-8);
}
</style>
