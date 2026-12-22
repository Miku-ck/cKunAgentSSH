<template>
  <Teleport to="body">
  <div v-if="visible" class="editor-overlay" @click.self="handleClose">
    <div ref="editorRef" class="editor-dialog" role="dialog" aria-modal="true" :aria-label="'编辑文件：' + name" tabindex="-1">
      <!-- 头部 -->
      <div class="editor-header">
        <div class="header-left">
          <span class="file-name">{{ name }}</span>
          <span class="file-path">{{ path }}</span>
          <span v-if="dirty" class="dirty-dot" title="未保存">●</span>
          <span v-if="readOnly && !loading && !error" class="readonly-badge">只读</span>
        </div>
        <div class="header-right">
          <button
            class="btn btn-sm btn-new"
            :disabled="!dirty || readOnly || saving || loading || !!error"
            @click="save"
          >
            保存
          </button>
          <button class="modal-close" @click="handleClose" title="关闭">×</button>
        </div>
      </div>

      <!-- 加载态 -->
      <div v-if="loading" class="editor-state">
        <svg class="spinner" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
          <circle cx="12" cy="12" r="10" stroke-opacity="0.25"/>
          <path d="M12 2a10 10 0 0 1 10 10" stroke-linecap="round"/>
        </svg>
        <span>加载中...</span>
      </div>
      <!-- 错误态 -->
      <div v-else-if="error" class="editor-state error">
        <span class="error-msg">{{ error }}</span>
        <button class="btn btn-outline btn-sm error-close" @click="emit('close')">关闭</button>
      </div>
      <!-- 编辑器 -->
      <div v-else class="editor-body">
        <div ref="container" class="monaco-container"></div>
      </div>

      <!-- 状态栏 -->
      <div class="editor-footer">
        <span class="footer-item">{{ language }}</span>
        <span class="footer-sep">|</span>
        <span class="footer-item">UTF-8</span>
        <span class="footer-sep">|</span>
        <span class="footer-item">{{ formatBytes(size) }}</span>
        <template v-if="!loading && !error">
          <span class="footer-sep">|</span>
          <span class="footer-item">行 {{ cursorPos.line }}, 列 {{ cursorPos.col }}</span>
        </template>
        <span v-if="readOnly && !loading && !error" class="footer-item readonly-hint">
          {{ readOnlyReason }}
        </span>
        <span v-if="side === 'remote' && !loading && !error" class="footer-item remote-tag">
          远程
        </span>
      </div>
    </div>

    <!-- 未保存关闭确认 -->
    <div v-if="unsavedDialog.visible" class="unsaved-overlay" @click.self="dismissUnsavedDialog">
      <div ref="unsavedRef" class="unsaved-dialog" role="dialog" aria-modal="true" aria-label="未保存的更改" tabindex="-1">
        <div class="unsaved-header">
          <span class="unsaved-title">未保存的更改</span>
        </div>
        <div class="unsaved-body">
          <p>「{{ name }}」已修改，是否保存？</p>
        </div>
        <div class="unsaved-footer">
          <button class="btn btn-sm btn-ghost" @click="dismissUnsavedDialog">取消</button>
          <button class="btn btn-sm btn-danger" @click="discardAndClose">不保存</button>
          <button class="btn btn-sm btn-new unsaved-save" :disabled="saving" @click="saveAndClose">
            {{ saving ? '保存中...' : '保存' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 远端写入权限诊断 + sudo 提权 -->
    <SftpPermissionDialog
      :visible="permDialog.visible"
      :path="permDialog.path"
      :ssh-session-id="permDialog.sessionId"
      :content="content"
      :message="permDialog.message"
      @retry="retryAfterPerm"
      @saved="onPermSaved"
      @close="closePermDialog"
    />
  </div>
  </Teleport>
</template>

<script setup lang="ts">
import { formatBytes } from '@/utils/format'
import { ref, computed, watch, onMounted, onUnmounted, nextTick, markRaw } from 'vue'
// 启动性能优化：monaco 本体不再静态 import（曾占主包 ~10MB、拖慢冷启动），
// 经 monaco-setup.loadMonaco() 在首次打开编辑器时动态加载；此处仅类型引用（编译期擦除）
import type * as MonacoNs from 'monaco-editor/esm/vs/editor/editor.api.js'
import { loadMonaco } from '@/monaco-setup'
import { useModalFocusTrap } from '../../composables/useModalFocusTrap'
import SftpPermissionDialog from './SftpPermissionDialog.vue'
import { getLanguage } from '@/utils/language'
import { useToastStore } from '@/stores/toast'
import { toFriendlyMessage } from '@/api/client'

const props = defineProps<{
  visible: boolean
  side: 'local' | 'remote'
  path: string
  name: string
  sshSessionId: string
}>()

const emit = defineEmits<{
  close: []
  saved: []
}>()

const toast = useToastStore()

const loading = ref(false)
const error = ref('')
const content = ref('')
const originalContent = ref('')
const size = ref(0)
const readOnly = ref(false)
const language = ref('plaintext')
const dirty = ref(false)
const saving = ref(false)
const cursorPos = ref({ line: 1, col: 1 })

// P3 修复：只读脚注按实际原因显示（原固定"文件较大"）。
// 读取接口（main.ts fs:readFileForEditor / ssh-manager.ts sftpReadFile）仅在
// size > 5MB 时返回 readOnly=true；>10MB 与二进制/无权限都以 error 抛出、
// 不会进入只读分支，故只读分支的原因恒为"文件过大（超过 5MB）"。
const readOnlyReason = computed(() => {
  if (!readOnly.value) return ''
  return `文件较大（${formatBytes(size.value)}，超过 5MB），以只读模式打开`
})

const container = ref<HTMLElement | null>(null)
let editor: MonacoNs.editor.IStandaloneCodeEditor | null = null
let model: MonacoNs.editor.ITextModel | null = null

// 未保存关闭确认
const unsavedDialog = ref({
  visible: false,
})

// 两层弹窗：编辑器本体一层，「未保存的更改」压在自己上面又一层。
// 上层开了就让下层 suspend —— 两份 window 监听同时拦 Tab，焦点会互相踢。
const editorRef = ref<HTMLElement | null>(null)
const unsavedRef = ref<HTMLElement | null>(null)
const editorTrap = useModalFocusTrap(editorRef)
const unsavedTrap = useModalFocusTrap(unsavedRef, { initialFocus: '.unsaved-save' })
watch(
  () => unsavedDialog.value.visible,
  (v) => {
    if (v) {
      editorTrap.suspend()
      unsavedTrap.activate()
    } else {
      unsavedTrap.deactivate()
      editorTrap.resume()
    }
  },
)

// 第三层：远端写入权限诊断（sudo 提权）。自管焦点陷阱，这里只负责让底层挂起。
const permDialog = ref({ visible: false, path: '', sessionId: '', message: '' })
watch(
  () => permDialog.value.visible,
  (v) => {
    if (v) editorTrap.suspend()
    else if (!unsavedDialog.value.visible) editorTrap.resume()
  },
)

// visible 变 true 时加载文件
watch(
  () => props.visible,
  async (v) => {
    if (v) {
      editorTrap.activate()
      await loadFile()
    } else {
      editorTrap.deactivate()
      disposeEditor()
    }
  },
)

// 竞态守卫：加载期间用户可能关闭编辑器、或换到另一个文件/另一侧（visible 快速
// false→true）。原实现只守 props.visible，慢请求后到时把上一个文件的内容灌进
// 当前 path 的编辑器 —— 用户点保存即覆盖目标文件（数据丢失）。
let loadSeq = 0

function isFreshLoad(seq: number, path: string, side: typeof props.side): boolean {
  return seq === loadSeq && props.visible && props.path === path && props.side === side
}

// S5-16：保存落回「显示的那一份」。载入钉住 (path, side, sessionId) 三元组，
// 而原 save() 用**实时 props** 重推同一个三元组 —— props 在编辑器打开期间变化时
// （换会话、切侧、切文件），用户看到的内容来自 A，写进去的是 B，等于静默覆盖另一个
// 文件。今天这被编辑器的全屏蒙皮挡住（切不动页），但守卫缺口是潜伏的：编辑器一旦
// 改成非模态就立刻成立。null = 本轮没有成功载入过，不许保存。
let loadedTarget: { path: string; side: typeof props.side; sessionId: string } | null = null

async function loadFile(): Promise<void> {
  const seq = ++loadSeq
  const path = props.path
  const side = props.side
  // 整个载入用同一份会话 id：原先「未连接」守卫读一次 props、请求再读一次，
  // 中间变化时校验的是新会话、读的是旧会话
  const sessionId = props.sshSessionId ?? ''
  loadedTarget = null
  loading.value = true
  error.value = ''
  dirty.value = false
  disposeEditor()
  try {
    // B9 修复：浏览器（非 Electron）下原 `window.electronAPI!` 非空断言
    // 在打开编辑器时即 TypeError — 显式守卫并给出环境提示
    const api = window.electronAPI
    if (!api) {
      error.value = '文件编辑仅 Electron 环境可用'
      return
    }
    let result: EditorFileContent
    if (side === 'local') {
      result = await api.fsReadFileForEditor(path)
    } else {
      if (!sessionId) throw new Error('SSH 会话未连接')
      result = await api.sftpReadFile(sessionId, path)
    }
    if (!isFreshLoad(seq, path, side)) return
    // 内容已经落定 ⇒ 这一份的落点也钉住（save 只认它，不认实时 props）
    loadedTarget = { path, side, sessionId }
    content.value = result.content
    originalContent.value = result.content
    size.value = result.size
    readOnly.value = result.readOnly
    language.value = getLanguage(props.name)
    loading.value = false
    await nextTick()
    if (!isFreshLoad(seq, path, side)) return
    // 必须 await：initEditor 内 loadMonaco 失败要落进本函数的 catch 显示错误，
    // 用 void 会让拒绝变成 unhandled rejection，编辑器区静默空白
    await initEditor(seq, path, side)
  } catch (err) {
    if (!isFreshLoad(seq, path, side)) return
    error.value = toFriendlyMessage(err, '打开失败')
  } finally {
    // 仅最新一次请求负责收口，过期请求不得复位当前加载态
    if (seq === loadSeq) loading.value = false
  }
}

async function initEditor(seq: number, path: string, side: 'local' | 'remote'): Promise<void> {
  if (!container.value) return
  // 动态块首开时这里 await 一次 monaco 加载（后续命中同一 promise，即时返回）；
  // loadMonaco 返回 any，断言回模块命名空间类型以恢复 editor/model 的非空窄化
  const monaco = await loadMonaco() as typeof import('monaco-editor/esm/vs/editor/editor.api.js')
  // 慢加载期间用户可能已关闭/切换文件 — 复用加载路径的竞态守卫
  if (!isFreshLoad(seq, path, side)) return
  // 组件已卸载（isFreshLoad 查不到这个维度）时 container 已被模板 ref 置空
  if (!container.value) return
  disposeEditor()
  model = markRaw(monaco.editor.createModel(content.value, language.value))
  editor = monaco.editor.create(container.value, {
    model,
    // H13 修复：不传 theme，跟随全局 setTheme（由 useAppearance → applyMonacoTheme 控制）
    fontSize: 13,
    // 字族读主题令牌，不抄字面量栈：切主题/手记字族时编辑器跟着变（同 DESIGN.md 字体规则）
    fontFamily: getComputedStyle(document.documentElement).getPropertyValue('--font-mono').trim(),
    fontLigatures: true,
    minimap: { enabled: true },
    lineNumbers: 'on',
    renderLineHighlight: 'all',
    scrollBeyondLastLine: false,
    tabSize: 2,
    readOnly: readOnly.value,
    automaticLayout: true,
    padding: { top: 6 },
  })
  model.onDidChangeContent(() => {
    content.value = model!.getValue()
    dirty.value = content.value !== originalContent.value
  })
  editor.onDidChangeCursorPosition((e) => {
    cursorPos.value = { line: e.position.lineNumber, col: e.position.column }
  })
  editor.addAction({
    id: 'sftp-editor-save',
    label: '保存',
    keybindings: [monaco.KeyMod.CtrlCmd | monaco.KeyCode.KeyS],
    run: () => {
      save()
    },
  })
  // Optimization 修复：保存 timerId，组件卸载时清理，避免 dispose 后仍回调
  _layoutTimers.push(window.setTimeout(() => editor?.layout(), 50))
  _layoutTimers.push(window.setTimeout(() => editor?.layout(), 200))
  editor.focus()
}

/** Monaco 布局延时的定时器引用（组件卸载时清理） */
const _layoutTimers: number[] = []

function disposeEditor(): void {
  // C29 修复：清理所有未触发的 layout 定时器（原实现只靠组件卸载时清理，
  // 关闭后重开/多次 dispose 会让旧定时器回调到已释放的编辑器）
  for (const t of _layoutTimers) clearTimeout(t)
  _layoutTimers.length = 0
  if (editor) {
    editor.dispose()
    editor = null
  }
  if (model) {
    model.dispose()
    model = null
  }
}

/** 远端写入被判无权限的错误面：SFTP 的 Permission denied/EACCES 与主进程归一后的中文 */
const PERM_ERROR_RE = /permission denied|eacces|eperm|权限不足|无法修改|没有写入权限/i

async function save(): Promise<void> {
  if (!dirty.value || readOnly.value || saving.value) return
  // S5-16：只往「我显示的那一份」写。实时 props 此刻可能已经指向另一个文件/会话
  const target = loadedTarget
  if (!target) {
    toast.error('文件尚未成功载入，未写入任何内容')
    return
  }
  saving.value = true
  try {
    // B9 修复：浏览器（非 Electron）下显式守卫，不再用非空断言
    const api = window.electronAPI
    if (!api) {
      toast.error('文件编辑仅 Electron 环境可用')
      saving.value = false
      return
    }
    if (target.side === 'local') {
      await api.fsWriteFile(target.path, content.value)
    } else {
      await api.sftpWriteFile(target.sessionId, target.path, content.value)
    }
    originalContent.value = content.value
    dirty.value = false
    toast.success('已保存')
    emit('saved')
  } catch (err) {
    const message = toFriendlyMessage(err, '保存失败')
    // 远端权限不足不再只弹一句 toast：打开诊断面板，让用户选 chmod / sudo 兜底
    if (target.side === 'remote' && PERM_ERROR_RE.test(message)) {
      permDialog.value = { visible: true, path: target.path, sessionId: target.sessionId, message }
    } else {
      toast.error(message)
    }
  } finally {
    saving.value = false
  }
}

// ── 权限诊断面板回调 ─────────────────────────────
function closePermDialog(): void {
  permDialog.value.visible = false
}

function retryAfterPerm(): void {
  permDialog.value.visible = false
  void save()
}

// sudo 提权由面板直接写回目标文件（绕过 .part+rename），成功后按保存成功收口
function onPermSaved(): void {
  permDialog.value.visible = false
  originalContent.value = content.value
  dirty.value = false
  toast.success('已通过 sudo 保存')
  emit('saved')
}

async function handleClose(): Promise<void> {
  if (dirty.value) {
    unsavedDialog.value.visible = true
    return
  }
  emit('close')
}

function dismissUnsavedDialog(): void {
  unsavedDialog.value.visible = false
}

// Escape：先关权限面板，再关未保存确认框，最后走正常关闭
function handleKeydown(e: KeyboardEvent): void {
  if (e.key !== 'Escape') return
  if (permDialog.value.visible) permDialog.value.visible = false
  else if (unsavedDialog.value.visible) dismissUnsavedDialog()
  else void handleClose()
}
onMounted(() => window.addEventListener('keydown', handleKeydown))

function discardAndClose(): void {
  unsavedDialog.value.visible = false
  emit('close')
}

async function saveAndClose(): Promise<void> {
  await save()
  if (!dirty.value) {
    unsavedDialog.value.visible = false
    emit('close')
  }
}

onUnmounted(() => {
  window.removeEventListener('keydown', handleKeydown)
  editorTrap.deactivate()
  // Optimization 修复：清理未触发的布局定时器
  _layoutTimers.forEach(t => clearTimeout(t))
  disposeEditor()
})
</script>

<style scoped>
.editor-overlay {
  position: fixed;
  inset: 0;
  background: var(--scrim);
  backdrop-filter: blur(2px);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: var(--z-dialog-pop);
}

.editor-dialog {
  width: 80vw;
  height: 85vh;
  max-width: 1400px;
  background: var(--bg-elevated-solid);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  display: flex;
  flex-direction: column;
  overflow: hidden;
  box-shadow: var(--shadow-lg);
  /* 容器只是初始焦点落点（tabindex=-1），描边交给里面的按钮 */
  outline: none;
}

/* 头部 */
.editor-header {
  height: 42px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 var(--spacing-12);
  background: var(--bg-elevated);
  border-bottom: 1px solid var(--divider-primary);
  flex-shrink: 0;
}
.header-left {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  min-width: 0;
  flex: 1;
}
.file-name {
  font-size: 1rem;
  font-weight: 500;
  color: var(--text-primary);
  white-space: nowrap;
  flex-shrink: 0;
}
.file-path {
  font-size: 0.8462rem;
  color: var(--text-tertiary);
  font-family: var(--font-mono);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}
.dirty-dot {
  color: var(--accent-yellow);
  font-size: 0.7692rem;
  flex-shrink: 0;
}
.readonly-badge {
  padding: 1px var(--spacing-6);
  font-size: 0.7692rem;
  border-radius: var(--radius-lg);
  background: color-mix(in srgb, var(--accent-yellow) 12%, transparent);
  color: var(--accent-yellow);
  flex-shrink: 0;
}
.header-right {
  display: flex;
  align-items: center;
  gap: var(--spacing-6);
  flex-shrink: 0;
}

/* 加载/错误态 */
.editor-state {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-12);
  color: var(--text-tertiary);
  font-size: 1rem;
}
.editor-state.error {
  color: var(--accent-red);
}
.editor-state .spinner {
  width: 24px;
  height: 24px;
  animation: spin 0.8s linear infinite;
}
@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
.error-msg {
  max-width: 500px;
  text-align: center;
  line-height: var(--line-height-relaxed);
}
/* 关闭钮：视觉走公共 .btn-outline.btn-sm，这里只留与错误文案的间距 */
.error-close {
  margin-top: var(--spacing-8);
}

/* 编辑器主体 */
.editor-body {
  flex: 1;
  min-height: 0;
  position: relative;
  background: var(--bg-base);
}
.monaco-container {
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
}

/* 状态栏 */
.editor-footer {
  height: 26px;
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  padding: 0 var(--spacing-12);
  background: var(--bg-elevated);
  border-top: 1px solid var(--divider-primary);
  font-size: 0.8462rem;
  color: var(--text-tertiary);
  font-family: var(--font-mono);
  flex-shrink: 0;
}
.footer-item {
  white-space: nowrap;
}
.footer-sep {
  color: var(--text-tertiary);
}
.readonly-hint {
  color: var(--accent-yellow);
  margin-left: auto;
}
.remote-tag {
  color: var(--accent-green);
  margin-left: auto;
}

/* 未保存关闭确认弹窗 */
.unsaved-overlay {
  position: fixed;
  inset: 0;
  background: var(--scrim);
  backdrop-filter: blur(2px);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: var(--z-alert);
}
.unsaved-dialog {
  width: 360px;
  max-width: 90vw;
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg);
  overflow: hidden;
  /* 容器只是初始焦点落点（tabindex=-1），描边交给里面的按钮 */
  outline: none;
}
.unsaved-header {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  padding: var(--spacing-14) var(--spacing-16);
  font-size: 1rem;
  font-weight: 500;
  color: var(--text-primary);
  border-bottom: 1px solid var(--divider-primary);
}
.unsaved-body {
  padding: var(--spacing-16);
  font-size: 1rem;
  color: var(--text-secondary);
  line-height: var(--line-height-relaxed);
}
.unsaved-footer {
  display: flex;
  justify-content: flex-end;
  gap: var(--spacing-8);
  padding: var(--spacing-12) var(--spacing-16);
  border-top: 1px solid var(--divider-primary);
}
</style>
