<template>
  <div class="sftp-view">
    <!-- 会话状态栏 -->
    <div class="sftp-session-bar">
      <div class="session-left">
        <div class="session-dot" :class="store.online ? 'online' : 'offline'"></div>
        <span class="session-name">SFTP</span>
        <span v-if="store.online" class="session-host">{{ store.connectionHost }}</span>
        
      </div>
      <div class="session-right">
        <!-- 有任务时入口只说明「有传输任务」这件事：文字固定，不带任何数字；
             底边那条 2px 是传输总进度，随秒级 tick 走 -->
        <div
          v-if="queueLiveCount > 0"
          class="live-transfer"
          :class="{ active: showTransferList }"
          role="button"
          tabindex="0"
          :aria-pressed="showTransferList"
          title="传输任务"
          @click="showTransferList = !showTransferList"
          @keydown.enter.prevent="showTransferList = !showTransferList"
          @keydown.space.prevent="showTransferList = !showTransferList"
        >
          <span class="lt-line">传输任务</span>
          <span class="lt-bar" :style="{ width: store.queueStats.percent + '%' }" />
        </div>
        <button v-else class="btn transfer" @click="showTransferList = true">
          传输任务
        </button>
        <button v-if="!store.online" class="btn btn-new" @click="showConnPicker = true">
          连接远程
        </button>
        <template v-else>
          <button class="btn btn-danger" @click="handleDisconnect">
            断开远程
          </button>
        </template>
      </div>
    </div>

    <!-- 双栏 -->
    <div class="sftp-panes">
      <SftpPane
        side="local"
        @transfer="onTransfer"
        @context-menu="onContextMenu"
        @open-file="onOpenFile"
      />
      <SftpPane
        side="remote"
        @transfer="onTransfer"
        @context-menu="onContextMenu"
        @open-file="onOpenFile"
      />
    </div>

    <!-- 传输中心（传输汇总 / 目录分组 / 行内动作）—— 见 SftpTransferDialog.vue -->
    <SftpTransferDialog
      :visible="showTransferList"
      :now="now"
      @close="showTransferList = false"
    />

    <!-- 连接选择模态 -->
    <Teleport to="body">
    <div v-if="showConnPicker" class="conn-overlay" @click.self="showConnPicker = false">
      <div ref="connRef" class="conn-dialog" role="dialog" aria-modal="true" aria-label="选择 SSH 连接" tabindex="-1">
        <div class="conn-dialog-header">
          <span>选择 SSH 连接</span>
          <button class="modal-close" title="关闭" aria-label="关闭" @click="showConnPicker = false">×</button>
        </div>
        <div class="conn-list">
          <div v-if="sshStore.connections.length === 0" class="conn-empty">
            <p>暂无 SSH 连接配置</p>
            <button class="btn btn-new" type="button" @click="showConnPicker = false; emit('remote-mgr')">新增连接</button>
          </div>
          <div
            v-for="conn in sshStore.connections"
            :key="conn.id"
            class="conn-item"
            :class="{ disabled: connecting }"
            role="button"
            tabindex="0"
            @click="handleConnect(conn)"
            @keydown.enter.prevent="handleConnect(conn)"
            @keydown.space.prevent="handleConnect(conn)"
          >
            <div class="conn-item-info">
              <div class="conn-item-name">{{ conn.name }}</div>
              <div class="conn-item-host">{{ conn.username }}@{{ conn.host }}:{{ conn.port }}</div>
            </div>
            <svg v-if="connecting && pendingConnId === conn.id" class="spinner" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10" stroke-opacity="0.25"/><path d="M12 2a10 10 0 0 1 10 10" stroke-linecap="round"/></svg>
          </div>
        </div>
      </div>
    </div>
    </Teleport>

    <!-- 右键菜单 -->
    <div
      v-if="ctxMenu.visible"
      class="ctx-menu"
      :style="{ left: ctxMenu.x + 'px', top: ctxMenu.y + 'px' }"
      @click="ctxMenu.visible = false"
      @contextmenu.prevent
    >
      <div v-if="ctxMenu.entry" class="ctx-item" @click="handleCtxAction('open')">
        打开
      </div>
      <div v-if="ctxMenu.entry?.isDirectory" class="ctx-item" @click="handleCtxAction('openTerminal')">
        在此打开终端
      </div>
      <div v-if="ctxMenu.entry && ctxMenu.side === 'local'" class="ctx-item" @click="handleCtxAction('transfer')">上传</div>
      <template v-else-if="ctxMenu.entry">
        <div class="ctx-item" @click="handleCtxAction('downloadChoose')">下载到…</div>
        <div class="ctx-item" @click="handleCtxAction('transfer')">下载到本地当前目录</div>
      </template>
      <div v-if="ctxMenu.entry" class="ctx-item" @click="handleCtxAction('copy')">
        复制
      </div>
      <!-- 空白处=对当前目录本身的操作 -->
      <div v-if="!ctxMenu.entry" class="ctx-item" @click="handleCtxAction('openTerminal')">在此打开终端</div>
      <div v-if="!ctxMenu.entry" class="ctx-item" @click="handleCtxAction('refresh')">刷新</div>
      <div v-if="!ctxMenu.entry" class="ctx-item" @click="handleCtxAction('copyPath')">复制路径</div>
      <div v-if="canPaste" class="ctx-item" @click="handleCtxAction('paste')">
        粘贴
      </div>
      <div v-if="ctxMenu.entry" class="ctx-sep"></div>
      <div class="ctx-item" @click="handleCtxAction('newFolder')">
        新增文件夹
      </div>
      <template v-if="ctxMenu.entry">
        <div class="ctx-sep"></div>
        <div class="ctx-item" @click="handleCtxAction('zip')">
          压缩
        </div>
        <div v-if="isZipFile(ctxMenu.entry)" class="ctx-item" @click="handleCtxAction('unzip')">
          解压
        </div>
        <div class="ctx-sep"></div>
        <div class="ctx-item" @click="handleCtxAction('copyPath')">
          复制路径
        </div>
        <div v-if="ctxMenu.side === 'remote'" class="ctx-item" @click="handleCtxAction('chmod')">
          修改权限
        </div>
        <div class="ctx-item" @click="handleCtxAction('rename')">
          重命名
        </div>
        <div class="ctx-item danger" @click="handleCtxAction('delete')">
          删除
        </div>
      </template>
    </div>

    <!-- 重命名/新增对话框 -->
    <Teleport to="body">
    <div v-if="renameDialog.visible" class="rename-overlay" @click.self="renameDialog.visible = false">
      <div ref="renameRef" class="rename-dialog" role="dialog" aria-modal="true" aria-labelledby="sftp-rename-title" tabindex="-1">
        <div id="sftp-rename-title" class="rename-title">{{ renameDialog.isNew ? '新增文件夹' : '重命名' }}</div>
        <input
          ref="renameInput"
          v-model="renameDialog.name"
          class="rename-input"
          @keydown.enter="confirmRename"
        />
        <div class="rename-actions">
          <button class="btn btn-sm btn-ghost" @click="renameDialog.visible = false">取消</button>
          <button class="btn btn-sm btn-new" @click="confirmRename">确定</button>
        </div>
      </div>
    </div>
    </Teleport>

    <!-- 压缩包文件名弹窗（命名交互见 SftpZipDialog.vue，执行仍在本组件） -->
    <SftpZipDialog
      :visible="zipDialog.visible"
      :name="zipName"
      @confirm="confirmZip"
      @close="zipDialog.visible = false"
    />

    <!-- 弹窗文件编辑器 -->
    <SftpFileEditor
      :visible="fileEditor.visible"
      :side="fileEditor.side"
      :path="fileEditor.path"
      :name="fileEditor.name"
      :ssh-session-id="store.sshSessionId"
      @close="fileEditor.visible = false"
      @saved="onFileSaved"
    />

    <!-- 传输冲突处理弹窗 -->
    <SftpConflictDialog
      :visible="conflict.visible"
      :items="conflict.items"
      @resolve="resolveConflicts"
      @cancel="cancelConflicts"
    />

    <!-- 图片预览浮层（本地/远程共用，按 side 分流二进制通道） -->
    <SftpImagePreview
      :visible="imagePreview.visible"
      :side="imagePreview.side"
      :path="imagePreview.path"
      :name="imagePreview.name"
      :ssh-session-id="store.sshSessionId"
      @close="imagePreview.visible = false"
    />

    <!-- 权限修改（S5-22：仅远端可用） -->
    <SftpChmodDialog
      :visible="chmodDialog.visible"
      :name="chmodDialog.name"
      :path="chmodDialog.path"
      :current-bits="chmodDialog.currentBits"
      @apply="onChmodApply"
      @cancel="chmodDialog.visible = false"
    />
  </div>
</template>

<script setup lang="ts">
import { menuTop } from '@/utils/menu'
import { ref, reactive, computed, onMounted, onUnmounted, nextTick, watch } from 'vue'
import SftpPane from './SftpPane.vue'
import SftpFileEditor from './SftpFileEditor.vue'
import SftpTransferDialog from './SftpTransferDialog.vue'
import SftpConflictDialog from './SftpConflictDialog.vue'
import SftpImagePreview from './SftpImagePreview.vue'
import SftpChmodDialog from './SftpChmodDialog.vue'
import SftpZipDialog from './SftpZipDialog.vue'
import { useSftpStore } from '@/stores/sftp'
import { useSSHStore } from '@/stores/ssh'
import { useToastStore } from '@/stores/toast'
import { useConfirm } from '@/composables/useConfirm'
import { useModalFocusTrap } from '@/composables/useModalFocusTrap'
import { isPreviewable, isImagePreviewable } from '@/utils/language'
import { rwxStringToMode } from '../../../shared/mode-bits-core'
import { toFriendlyMessage } from '@/api/client'
import { buildTransferPlan, type ConflictDecision, type ConflictItem, type ConflictMeta } from '@/utils/transfer-conflict'
import { resolveDownloadDir, resolveConflictTargetPath, isLocalTarget, type TransferPayload } from '@/utils/sftp-download-target'
import { logWarn } from '@/utils/logger'

const store = useSftpStore()
const sshStore = useSSHStore()
const toast = useToastStore()
const { confirm } = useConfirm()
type OpenTerminalPayload = { side: 'local' | 'remote'; path: string }
const emit = defineEmits<{ 'remote-mgr': []; 'open-terminal': [payload: OpenTerminalPayload] }>()

const showConnPicker = ref(false)
const connecting = ref(false)
const pendingConnId = ref('')
const showTransferList = ref(false)

// ─── 秒级 tick ─────────────────────────
// 每行的「剩余」与速率是时间的函数。原实现在渲染期现读 Date.now() 却没有 tick：
// 被暂停的行、以及远端复制这类 total===0 的行收不到进度事件，数字
// 就永久停在最后一次更新上 —— 看起来像卡死。
//
// 时钟放在本组件而不是弹窗内部：会话栏徽标与弹窗里每一行必须读同一个 now，
// 否则同一屏上两处数字各跳各的。没有活动任务时停表，不让空页面白跑定时器。
const now = ref(Date.now())
let tickTimer: ReturnType<typeof setInterval> | null = null
function syncTick(): void {
  // running 与 paused 都要走秒：续传会重置 startTime（见 resumeTransfer），若时钟
  // 在「全部暂停」时停表、恢复后 now 仍停在旧值，平均速率会除出负数/零 —— 行里
  // 显示「0 B/s」仿佛没在传。done/error/cancelled 历史行仍是「—」，不入条件。
  const shouldRun = store.queueStats.running + store.queueStats.paused > 0
  if (shouldRun && !tickTimer) {
    now.value = Date.now()
    tickTimer = setInterval(() => { now.value = Date.now() }, 1000)
  } else if (!shouldRun && tickTimer) {
    clearInterval(tickTimer)
    tickTimer = null
  }
}
watch(() => store.queueStats.running + store.queueStats.paused, syncTick, { immediate: true })
onUnmounted(() => {
  if (tickTimer) { clearInterval(tickTimer); tickTimer = null }
  connTrap.deactivate(); renameTrap.deactivate()
})

const queueActiveCount = computed(() => store.activeTransfers.length)

/** 会话栏徽标只代表「还有没结束的事」：排队中也算，纯历史记录（done/error）不算，
 *  否则永远显示「0 个 · 0%」。 */
const queueLiveCount = computed(() => queueActiveCount.value + store.queueStats.pending)

// ─── 进度订阅 ─────────────────────────
let unsubProgress: (() => void) | null = null
let unsubStalled: (() => void) | null = null
let unsubClosed: (() => void) | null = null
let unsubSshClose: (() => void) | null = null

onMounted(() => {
  // B9 修复：浏览器（非 Electron）环境无 electronAPI —
  // 原 `window.electronAPI!` 非空断言在此处 onMounted 即 TypeError
  const api = window.electronAPI
  if (!api) {
    logWarn('SftpView', '非 Electron 环境，SFTP 功能不可用')
    return
  }
  unsubProgress = api.onSftpProgress((data) => {
    store.applyProgress(data)
  })
  unsubStalled = api.onSftpStalled((data) => {
    const item = store.transfers.find(t => t.id === data.id)
    const name = item?.name || '文件'
    toast.warning(`"${name}" 传输停滞，正在尝试自动续传…`)
  })
  // 同一次掉线主进程会同时发 sftp:closed 与 ssh:close 两条事件，两个回调都会
  // 命中这里的 sshSessionId 比对（disconnect 要 await 两次 IPC 才清空会话），
  // 于是断线提示弹两遍、disconnect() 重入。用一个「本次已提示过」的会话标记去重。
  let lostNotifiedFor = ''
  function onConnectionLost(data: { id: string }) {
    if (data.id !== store.sshSessionId || lostNotifiedFor === data.id) return
    lostNotifiedFor = data.id
    store.disconnect()
    toast.warning('远程 SFTP 连接已断开')
  }
  // 重新连接（含连回同一个 id）后解除标记，否则下一次真实掉线不再提示
  watch(() => store.sshSessionId, id => { if (id && id !== lostNotifiedFor) lostNotifiedFor = '' })
  unsubClosed = api.onSftpClosed(onConnectionLost)
  unsubSshClose = api.onSshClose(onConnectionLost)
  document.addEventListener('click', dismissCtxMenu)
  if (!store.localCwd) store.initLocalHome()
})

onUnmounted(() => {
  unsubProgress?.()
  unsubStalled?.()
  unsubClosed?.()
  unsubSshClose?.()
  document.removeEventListener('click', dismissCtxMenu)
  showConnPicker.value = false
  ctxMenu.visible = false
  renameDialog.visible = false
  // Q-F7：卸载时冲突对话框的 Promise 若未决（transferQueue 里的 doTransfer 还
  // 卡在 askConflicts 等用户裁决），组件没了就永远等不到 resolve —— 以 null
  // 放行（等价用户取消），让在途传输意图正常收尾，transferQueue 不永久 pending。
  cancelConflicts()
})

// ─── 连接管理 ─────────────────────────
async function handleConnect(conn: SSHConnectionRecord): Promise<void> {
  if (connecting.value) return
  connecting.value = true
  pendingConnId.value = conn.id
  try {
    await store.connect(conn)
    showConnPicker.value = false
    toast.success(`已连接 ${conn.name}`)
  } catch (err) {
    toast.error(toFriendlyMessage(err, '连接失败'))
  } finally {
    connecting.value = false
    pendingConnId.value = ''
  }
}

async function handleDisconnect(): Promise<void> {
  const ok = await confirm({
    title: '断开 SFTP 连接',
    message: `确认断开与「${store.connectionName}」的 SFTP 连接?`,
    confirmText: '断开',
    danger: true,
  })
  if (ok) {
    await store.disconnect()
    toast.success('已断开')
  }
}

// ─── 跨栏传输(由 SftpPane drop 触发) ───
// 审查修复（P2）：拖拽串行化 — 原实现 onTransfer 无并发守卫，快速连续拖拽
// 两份目录时，第二份在确认对话框出现前到达会直接走 upload/download，
// 第一份的确认被静默丢弃（用户以为取消了，实际第二份已在传；或反之），
// 且两批传输交叉时覆盖检查基于陈旧 cwd。用 Promise 链把所有拖拽请求
// 排队执行，保证"确认 → 传输"原子串行。
let transferQueue: Promise<unknown> = Promise.resolve()
function onTransfer(payload: TransferPayload): Promise<void> {
  const run = transferQueue.then(() => doTransfer(payload))
  // 队列链吞掉单个失败，避免一次失败阻塞后续拖拽
  transferQueue = run.then(() => undefined, () => undefined)
  return run
}

// ─── 冲突处理弹窗（覆盖 / 跳过 / 重命名，逐行 + 应用到全部） ───
const conflict = reactive({
  visible: false,
  items: [] as ConflictItem[],
})
// 弹窗与 doTransfer 之间用 promise 握手：transferQueue 已保证同一时刻只有一个
// 拖拽意图在跑，这里的 resolver 单值不会被并发覆盖。
let conflictResolve: ((d: ConflictDecision[] | null) => void) | null = null
function askConflicts(items: ConflictItem[]): Promise<ConflictDecision[] | null> {
  conflict.items = items
  conflict.visible = true
  return new Promise(res => { conflictResolve = res })
}
function resolveConflicts(decisions: ConflictDecision[]): void {
  conflict.visible = false
  conflictResolve?.(decisions)
  conflictResolve = null
}
function cancelConflicts(): void {
  conflict.visible = false
  conflictResolve?.(null)
  conflictResolve = null
}

function baseName(p: string): string {
  return p.split(/[\\/]/).pop() || p
}
/** 源侧元信息：优先命中已加载目录条目缓存，未命中再 stat 一次（OS 拖拽时不在缓存） */
async function sourceMeta(lpOrRp: string, isRemote: boolean): Promise<ConflictMeta> {
  const cache = isRemote ? store.remoteEntries : store.localEntries
  const hit = cache.find(e => e.path === lpOrRp)
  if (hit) return { size: hit.size || 0, modified: hit.modified || 0 }
  const st = isRemote ? await store.statRemote(lpOrRp) : await store.statLocal(lpOrRp)
  return { size: st?.size || 0, modified: st?.modified || 0 }
}

async function doTransfer(payload: TransferPayload): Promise<void> {
  // 下载：chooseDir 先弹系统目录选择器，取消则整批中止；未指定落点回退本地 cwd。
  // 冲突检查与最终 downloadFiles 必须用同一个 targetDir，不能查 A 目录下到 B 目录。
  const isDownload = payload.side === 'remote' && !payload.copy
  const dl = await resolveDownloadDir({
    isDownload,
    chooseDir: payload.chooseDir,
    targetDir: payload.targetDir,
    localCwd: store.localCwd,
    pickDir: (def) => window.electronAPI?.fsSelectDirectory(def, '选择下载保存位置') ?? Promise.resolve(null),
  })
  if (isDownload && dl.dir === null) { toast.info('已取消下载'); return }
  const targetDir = dl.dir || undefined
  // 逐顶层项检查目标目录是否撞名；目标不存在（stat 返回 null）即无冲突，不进列表。
  const items: ConflictItem[] = []
  for (const p of payload.paths) {
    const name = baseName(p)
    const targetPath = await resolveConflictTargetPath({
      name, side: payload.side, copy: payload.copy, targetDir,
      joinLocal: (n, d) => store.joinLocalPath(n, d),
      joinRemote: (n, d) => store.joinRemotePath(n, d),
    })
    const target = isLocalTarget(payload.side, payload.copy)
      ? await store.statLocal(targetPath)
      : await store.statRemote(targetPath)
    if (!target) continue
    items.push({ id: targetPath, path: p, name, targetPath, source: await sourceMeta(p, payload.side === 'remote'), target })
  }

  let paths = payload.paths
  let renameMap: Record<string, string> | undefined
  if (items.length > 0) {
    const decisions = await askConflicts(items)
    if (!decisions) return // 用户取消，整批不传
    // taken 初值给所有已占用目标名，保证自动重命名不撞车
    const plan = buildTransferPlan(payload.paths, decisions, new Set(items.map(i => i.name)))
    paths = plan.paths
    renameMap = Object.keys(plan.renameMap).length ? plan.renameMap : undefined
    if (paths.length === 0) { toast.info('已全部跳过，没有需要传输的文件'); return }
  }

  if (payload.copy) {
    // S5-21：同侧复制与跨栏传输共用同一条冲突确认路径（粘贴不直调 localCopy/remoteCopy）
    if (payload.side === 'local') store.localCopy(paths, payload.targetDir!, renameMap)
    else store.remoteCopy(paths, payload.targetDir!, renameMap)
    return
  }

  if (payload.side === 'local') {
    store.uploadFiles(paths, undefined, renameMap)
  } else {
    // 自选落点后左侧本地栏切过去：用户直接看到下载去向，批次收尾 localRefresh 也刷这里
    if (dl.explicit && targetDir) { await store.loadLocal(targetDir); toast.info(`保存到：${targetDir}`) }
    store.downloadFiles(paths, targetDir, renameMap)
  }
}

// ─── 权限修改（S5-22） ─────────────────────
const chmodDialog = reactive({
  visible: false,
  path: '',
  name: '',
  currentBits: 0,
})

/**
 * 远端 mode 字符串（如 "drwxr-xr-x" / "-rwsr-xr-x"）→ 权限位。
 * 实现已抽到 shared/mode-bits-core.ts（S5-27）：必须与主进程的渲染同源，
 * 否则高位权限（SUID/SGID/sticky）会在编辑权限时被静默清零。
 */
function modeTextToBits(modeText: string): number {
  return rwxStringToMode(modeText)
}

// ─── 右键菜单 ─────────────────────────
interface AnyEntry { name: string; path: string; isDirectory: boolean; mode?: string }
const ctxMenu = reactive({
  visible: false,
  x: 0, y: 0,
  side: '' as 'local' | 'remote',
  entry: null as AnyEntry | null,
})

function onContextMenu(e: MouseEvent, entry: AnyEntry | null, side: 'local' | 'remote'): void {
  // C32（两个右键菜单互不 dismiss）现在由结构保证：传输菜单只活在传输中心那层
  // 遮罩里，浮层在场时点不到底下的文件行，关浮层时它随组件一起收起。
  ctxMenu.visible = true
  ctxMenu.x = e.clientX
  ctxMenu.y = menuTop(e.clientY, 240)
  ctxMenu.entry = entry
  ctxMenu.side = side
}

/** 剪贴板中有来自同侧的数据时才可粘贴 */
const canPaste = computed(() => {
  if (!store.clipboard) return false
  return store.clipboard.side === ctxMenu.side
})

async function handleCtxAction(action: string): Promise<void> {
  const entry = ctxMenu.entry
  const side = ctxMenu.side
  ctxMenu.visible = false

  if (action === 'open') {
    if (entry?.isDirectory) {
      if (side === 'local') await store.loadLocal(entry.path)
      else await store.loadRemote(entry.path)
    } else if (entry && isImagePreviewable(entry.name)) {
      openImagePreview(side, entry)
    } else if (entry && isPreviewable(entry.name)) {
      openFileEditor(side, entry)
    }
    return
  }

  if (action === 'openTerminal' && (!entry || entry.isDirectory)) {
    // 导航与 cd 都收在 useSshNavigation.openTerminalAt；空白处落点是当前目录
    const dir = entry ? entry.path : (side === 'local' ? store.localCwd : store.remoteCwd)
    emit('open-terminal', { side, path: dir })
    return
  }

  if (action === 'refresh' && !entry) {
    void (side === 'local' ? store.localRefresh() : store.remoteRefresh()); return
  }

  if ((action === 'transfer' || action === 'downloadChoose') && entry) {
    // 与拖拽走同一入口：目录选择 → 覆盖确认/重命名 → 串行派发（不直调 store 上传/下载）
    const paths = getCtxPaths(side, entry)
    await onTransfer({ side, paths, chooseDir: action === 'downloadChoose' })
    return
  }

  if (action === 'copy' && entry) {
    const paths = getCtxPaths(side, entry)
    store.copyToClipboard(side, paths)
    toast.success(`已复制 ${paths.length} 项`)
    return
  }

  if (action === 'paste') {
    const cb = store.clipboard
    if (!cb) return
    // 确定目标目录：右键在目录上则粘贴到该目录，否则粘贴到当前 cwd
    const targetDir = entry?.isDirectory
      ? entry.path
      : (side === 'local' ? store.localCwd : store.remoteCwd)
    // S5-21：同侧复制并入 doTransfer 的冲突确认路径（此前直调 localCopy/remoteCopy，
    // 同名项被静默覆盖）。与跨栏传输共用同一个串行队列。
    await onTransfer({ side, paths: cb.paths, targetDir, copy: true })
    return
  }

  if (action === 'newFolder') {
    openRenameDialog(true, '', side)
    return
  }

  if (action === 'zip' && entry) {
    const paths = getCtxPaths(side, entry)
    const defaultName = paths.length === 1
      ? entry.name + '.zip'
      : 'archive.zip'
    openZipDialog(paths, defaultName, side)
    return
  }

  if (action === 'unzip' && entry) {
    const destName = entry.name.replace(/\.zip$/i, '') || 'unzipped'
    // Bug 1 修复：检查解压目标目录是否已存在，提示用户是否继续（内部同名文件会被覆盖）
    const targetPath = side === 'local'
      ? await store.joinLocalPath(destName)
      : store.joinRemotePath(destName)
    const exists = side === 'local'
      ? await store.localPathExists(targetPath)
      : await store.remotePathExists(targetPath)
    if (exists) {
      const ok = await confirm({
        title: '目录已存在',
        message: `解压目标「${destName}」已存在，内部同名文件将被覆盖，是否继续？`,
        confirmText: '继续',
        danger: true,
      })
      if (!ok) return
    }
    try {
      if (side === 'local') await store.unzipLocal(entry.path, destName)
      else await store.unzipRemote(entry.path, destName)
    } catch { /* toast 已在 store 内弹出 */ }
    return
  }

  if (action === 'copyPath') {
    // 空白处=复制当前目录路径，省一次手打
    const target = entry?.path || (side === 'local' ? store.localCwd : store.remoteCwd)
    try {
      await navigator.clipboard.writeText(target)
      toast.success('已复制路径')
    } catch {
      toast.error('复制失败')
    }
    return
  }

  if (action === 'chmod' && entry && side === 'remote') {
    // S5-22：权限位取自列表里现成的 mode 字符串，不必再 stat 一次
    chmodDialog.path = entry.path
    chmodDialog.name = entry.name
    chmodDialog.currentBits = modeTextToBits(entry.mode || '')
    chmodDialog.visible = true
    return
  }

  if (action === 'rename' && entry) {
    openRenameDialog(false, entry.name, side, entry.path)
    return
  }

  if (action === 'delete' && entry) {
    const paths = getCtxPaths(side, entry)
    // S5-26：远端目录走递归删除（rm -rf），本地目录进回收站 —— 两者的可逆性
    // 完全不同，确认文案必须分开说，否则「此操作不可撤销」对本地是句假话，
    // 对远端又低估了后果（用户以为只是删一个空目录）。
    const hasDir = paths.some(p => {
      const list = side === 'local' ? store.localEntries : store.remoteEntries
      return list.find(e => e.path === p)?.isDirectory
    })
    const message = side === 'local'
      ? (paths.length === 1
        ? `确认删除「${entry.name}」?\n将移入回收站，可恢复。`
        : `确认删除 ${paths.length} 项?\n将移入回收站，可恢复。`)
      : hasDir
        ? (paths.length === 1
          ? `确认删除「${entry.name}」?\n目录将连同其全部内容一并删除，此操作不可撤销。`
          : `确认删除 ${paths.length} 项?\n其中包含目录，将连同全部内容一并删除，此操作不可撤销。`)
        : (paths.length === 1
          ? `确认删除「${entry.name}」?\n此操作不可撤销。`
          : `确认删除 ${paths.length} 项?\n此操作不可撤销。`)
    const ok = await confirm({
      title: '删除',
      message,
      confirmText: '删除',
      danger: true,
    })
    if (!ok) return
    // Q-F7：逐项容错 —— 原实现整批 try/catch，第 1 项失败即中断，剩余项被
    // 静默跳过（用户以为全删了）。单项失败记录首个原因并继续删剩余项，
    // 结束按成功/失败数汇总。循环期间抑制每项内部的全量刷新
    // （localDelete/remoteDelete 的 skipRefresh），结束统一刷新一次。
    let succeeded = 0
    let firstError: string | null = null
    for (const p of paths) {
      try {
        if (side === 'local') await store.localDelete(p, { skipRefresh: true })
        else await store.remoteDelete(p, { skipRefresh: true })
        succeeded++
      } catch (err) {
        firstError ??= toFriendlyMessage(err, '删除失败')
      }
    }
    if (side === 'local') await store.localRefresh()
    else await store.remoteRefresh()
    if (succeeded === paths.length) {
      toast.success(paths.length === 1 ? '已删除' : `已删除 ${succeeded} 项`)
    } else if (succeeded === 0) {
      toast.error(`删除失败：${firstError ?? '未知错误'}`)
    } else {
      toast.warning(`删除完成：成功 ${succeeded} 项 / 失败 ${paths.length - succeeded} 项（${firstError ?? '未知错误'}）`)
    }
  }
}

/** 判断是否为 zip 文件（用于右键菜单显示"解压"选项） */
function isZipFile(entry: AnyEntry): boolean {
  return !entry.isDirectory && /\.zip$/i.test(entry.name)
}

/**
 * 获取右键菜单作用对象路径列表：
 * - 若 entry 已被选中，则返回该栏所有选中项路径（支持批量操作）
 * - 否则只返回 entry 自身路径
 */
function getCtxPaths(side: 'local' | 'remote', entry: AnyEntry): string[] {
  const selected = side === 'local' ? store.selectedLocal : store.selectedRemote
  if (selected.has(entry.path)) {
    return Array.from(selected)
  }
  return [entry.path]
}

// ─── 重命名/新增 ──────────────────────
const renameDialog = reactive({
  visible: false,
  name: '',
  isNew: false,
  side: '' as 'local' | 'remote',
  oldPath: '',
})
const renameInput = ref<HTMLInputElement | null>(null)

// ─── 压缩 zip（命名弹窗已拆到 SftpZipDialog.vue） ──────────
const zipDialog = reactive({
  visible: false,
  side: '' as 'local' | 'remote',
  paths: [] as string[],
})
const zipName = ref('')

// ─── 焦点陷阱：连接选择 / 重命名·新建 两个自绘弹窗 ──────
// 容器带 tabindex="-1" 接住初始焦点，打开时圈 Tab、关闭后还给触发的那一行
// （连接按钮 / 右键菜单所在行）；zip 命名弹窗自带一份（见 SftpZipDialog.vue）
const connRef = ref<HTMLElement | null>(null)
const renameRef = ref<HTMLElement | null>(null)
const connTrap = useModalFocusTrap(connRef)
// 两个命名单框本来就自己聚焦输入框；这里给 initialFocus 只是为了别让环形从容器起步
const renameTrap = useModalFocusTrap(renameRef, { initialFocus: '.rename-input' })
watch(showConnPicker, (v) => { if (v) connTrap.activate(); else connTrap.deactivate() })
watch(() => renameDialog.visible, (v) => { if (v) renameTrap.activate(); else renameTrap.deactivate() })
// Esc：原先只写在两个输入框上（@keydown.escape），焦点一旦落到取消按钮就失效；
// 统一收到 window，按「后开的先关」排优先级。zip 的 Esc 由它自己的弹窗处理。
function onDialogKey(e: KeyboardEvent): void {
  if (e.key !== 'Escape') return
  if (renameDialog.visible) renameDialog.visible = false
  else if (showConnPicker.value) showConnPicker.value = false
}
onMounted(() => window.addEventListener('keydown', onDialogKey))
onUnmounted(() => window.removeEventListener('keydown', onDialogKey))

function openZipDialog(paths: string[], defaultName: string, side: 'local' | 'remote'): void {
  zipDialog.paths = paths
  zipDialog.side = side
  zipName.value = defaultName
  zipDialog.visible = true
}

async function confirmZip(finalName: string): Promise<void> {
  const { side, paths } = zipDialog
  zipDialog.visible = false
  // 检查目标 zip 是否已存在，提示用户是否覆盖
  const targetPath = side === 'local'
    ? await store.joinLocalPath(finalName)
    : store.joinRemotePath(finalName)
  const exists = side === 'local'
    ? await store.localPathExists(targetPath)
    : await store.remotePathExists(targetPath)
  if (exists) {
    const ok = await confirm({
      title: '文件已存在',
      message: `「${finalName}」已存在，是否覆盖？`,
      confirmText: '覆盖',
      danger: true,
    })
    if (!ok) return
  }
  try {
    if (side === 'local') await store.zipLocal(paths, finalName)
    else await store.zipRemote(paths, finalName)
  } catch { /* toast 已在 store 内弹出 */ }
}

function openRenameDialog(isNew: boolean, name: string, side: 'local' | 'remote', oldPath = ''): void {
  renameDialog.isNew = isNew
  renameDialog.name = name
  renameDialog.side = side
  renameDialog.oldPath = oldPath
  renameDialog.visible = true
  nextTick(() => {
    renameInput.value?.focus()
    if (!isNew) {
      const dot = name.lastIndexOf('.')
      renameInput.value?.setSelectionRange(0, dot > 0 ? dot : name.length)
    }
  })
}

async function confirmRename(): Promise<void> {
  const name = renameDialog.name.trim()
  if (!name) return
  // 先关窗再执行：确定按钮随弹窗销毁，连点不会再触发第二次 mkdir/rename
  // （原实现在 await 之后才置 visible=false，慢盘/远端抖动时双击会建两个目录，
  //  第二个报「已存在」—— 用户看到的是自己没点过的错误）
  renameDialog.visible = false
  try {
    if (renameDialog.isNew) {
      if (renameDialog.side === 'local') await store.localMkdir(name)
      else await store.remoteMkdir(name)
    } else {
      if (renameDialog.side === 'local') await store.localRename(renameDialog.oldPath, name)
      else await store.remoteRename(renameDialog.oldPath, name)
    }
    toast.success(renameDialog.isNew ? '已创建' : '已重命名')
  } catch (err) {
    toast.error(toFriendlyMessage(err, '操作失败'))
  }
}

// ─── 关闭右键菜单 ─────────────────────
function dismissCtxMenu(): void {
  ctxMenu.visible = false
}

// ─── 弹窗编辑器 ───────────────────────
const fileEditor = reactive({
  visible: false,
  side: 'local' as 'local' | 'remote',
  path: '',
  name: '',
})

// ─── 远程图片预览浮层 ──────────────────
// 双栏图片预览：本地走 fs:readBinary、远程走 sftp:readBinary（两侧二进制通道对称）。
const imagePreview = reactive({
  visible: false,
  side: 'remote' as 'local' | 'remote',
  path: '',
  name: '',
})

function openFileEditor(side: 'local' | 'remote', entry: AnyEntry): void {
  fileEditor.side = side
  fileEditor.path = entry.path
  fileEditor.name = entry.name
  fileEditor.visible = true
}

function openImagePreview(side: 'local' | 'remote', entry: AnyEntry): void {
  imagePreview.side = side
  imagePreview.path = entry.path
  imagePreview.name = entry.name
  imagePreview.visible = true
}

function onOpenFile(payload: { side: 'local' | 'remote'; entry: AnyEntry }): void {
  // 白名单图片（png/jpg/jpeg/gif/webp）优先走图片预览；其余保持原样进编辑器
  if (isImagePreviewable(payload.entry.name)) {
    openImagePreview(payload.side, payload.entry)
    return
  }
  openFileEditor(payload.side, payload.entry)
}

async function onFileSaved(): Promise<void> {
  if (fileEditor.side === 'local') await store.localRefresh()
  else await store.remoteRefresh()
}

async function onChmodApply(mode: number): Promise<void> {
  const path = chmodDialog.path
  chmodDialog.visible = false
  try {
    await store.remoteChmod(path, mode)
    toast.success('权限已修改')
  } catch (err) {
    toast.error(toFriendlyMessage(err, '修改权限失败'))
  }
}
</script>

<style scoped>
.sftp-view {
  position: absolute;
  top: 0; left: 0; right: 0; bottom: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  /* 整页结构画布：走 --canvas-bg（默认=--bg-base；详见 DashboardView 同注）。 */
  background: var(--canvas-bg);
}

/* 会话状态栏：头部几何与 RemoteManager .rm-header 对齐（44px + 16px 侧距） */
.sftp-session-bar {
  height: var(--page-head-h);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 var(--spacing-16);
  /* 结构工具条：走 --canvas-bg 与整页统一 */
  background: var(--canvas-bg);
  border-bottom: 1px solid var(--divider-primary);
  flex-shrink: 0;
}
.session-left { display: flex; align-items: center; gap: var(--spacing-8); }
.session-dot {
  width: 8px; height: 8px; border-radius: 50%;
}
.session-dot.online { background: var(--accent-green); box-shadow: 0 0 6px color-mix(in srgb, var(--accent-green) 60%, transparent); }
.session-dot.offline { background: var(--text-tertiary); }
.session-name { color: var(--text-primary); font-size: var(--page-title-size); font-weight: 600; font-family: var(--font-sans); }
.session-host { color: var(--text-tertiary); font-family: var(--font-mono); font-size: 0.8462rem; }
.session-right { display: flex; gap: var(--spacing-8); }
/* 按钮本体交给全局 .btn / .btn-primary / .btn-danger，这里只补角标锚点与图标尺寸 */
.session-right .btn { position: relative; }
/* 会话栏实时传输徽标：有任务时入口本身就是读数，底边 2px 是传输总进度。
   刻意不铺 accent 底 —— DESIGN.md 禁实心 CTA，语义只走字色与描边。 */
.live-transfer {
  display: flex; align-items: center; gap: var(--spacing-8); position: relative; overflow: hidden;
  height: 30px; padding: 0 var(--spacing-10); cursor: pointer; user-select: none;
  border: 1px solid var(--border-default); border-radius: var(--radius-md);
  background: var(--bg-input); color: var(--text-secondary);
  font-family: var(--font-mono); font-size: 0.7692rem; line-height: var(--line-height-none);
  transition: background var(--transition-fast), border-color var(--transition-fast);
}
.live-transfer:hover { background: var(--bg-hover); border-color: var(--accent-primary); }
.live-transfer.active { border-color: var(--accent-primary); }
.live-transfer .lt-line { font-family: var(--font-mono); font-size: 0.7692rem; color: var(--text-tertiary); white-space: nowrap; }
.live-transfer .lt-bar {
  position: absolute; left: 0; bottom: 0; height: 2px;
  background: var(--accent-primary); transition: width var(--transition-fast);
}

/* 双栏 */
.sftp-panes {
  flex: 1;
  display: grid;
  grid-template-columns: 1fr 1fr;
  min-height: 0;
}

/* 连接选择模态 */
.conn-overlay {
  position: fixed; inset: 0;
  background: var(--scrim);
  backdrop-filter: blur(2px);
  display: flex; align-items: center; justify-content: center;
  z-index: var(--z-dialog);
}
.conn-dialog {
  background: var(--bg-elevated-solid);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  /* 弹性宽度：窗口下限 960 不触发，窄窗口/未来放宽下限时不被裁切 */
  width: min(420px, 92vw);
  max-height: 60vh;
  display: flex;
  flex-direction: column;
  box-shadow: var(--shadow-lg);
  /* 容器只是初始焦点落点（tabindex=-1），描边交给里面的连接项 */
  outline: none;
}
.conn-dialog-header {
  display: flex; align-items: center; justify-content: space-between;
  padding: var(--spacing-12) var(--spacing-16);
  border-bottom: 1px solid var(--divider-primary);
  font-size: 1rem; font-weight: 500; color: var(--text-primary);
}
.conn-list { padding: var(--spacing-6); overflow-y: auto; }
.conn-empty {
  padding: var(--spacing-24) var(--spacing-16); display: flex; flex-direction: column; align-items: center; gap: var(--spacing-12);
  text-align: center; font-size: 0.9231rem; color: var(--text-tertiary);
}
.conn-empty p { margin: 0; }
.conn-item {
  display: flex; align-items: center; gap: var(--spacing-10);
  padding: var(--spacing-8) var(--spacing-10); border-radius: var(--radius-sm); cursor: pointer;
  color: var(--text-tertiary);
}
.conn-item:hover { background: var(--bg-hover); color: var(--text-secondary); }
.conn-item.disabled { opacity: 0.5; cursor: not-allowed; }
.conn-item-info { flex: 1; min-width: 0; }
.conn-item-name { font-size: 1rem; color: var(--text-primary); }
.conn-item-host { font-size: 0.8462rem; color: var(--text-tertiary); font-family: var(--font-mono); }
.conn-item .spinner {
  width: 12px; height: 12px;
  animation: spin 0.8s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }

/* 右键菜单 */
.ctx-menu {
  position: fixed;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-lg);
  padding: var(--spacing-4);
  min-width: 160px;
  z-index: var(--z-menu-top);
  background: var(--bg-elevated-solid);
}
.ctx-item {
  display: flex; align-items: center; gap: var(--spacing-8);
  padding: var(--spacing-6) var(--spacing-12);
  font-size: 0.9231rem; color: var(--text-secondary);
  cursor: pointer; border-radius: var(--radius-sm);
}
.ctx-item:hover { background: var(--bg-hover); color: var(--text-primary); }
.ctx-item.danger:hover { background: color-mix(in srgb, var(--accent-red) 15%, transparent); color: var(--accent-red); }
.ctx-sep { height: 1px; margin: var(--spacing-4) 0; background: var(--border-subtle); }

/* 重命名/新增对话框 */
.rename-overlay {
  position: fixed; inset: 0;
  background: var(--scrim);
  backdrop-filter: blur(2px);
  display: flex; align-items: center; justify-content: center;
  z-index: var(--z-dialog-pop);
}
.rename-dialog {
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
.rename-title {
  font-size: 1.0769rem; font-weight: 600;
  color: var(--text-primary); margin-bottom: var(--spacing-12);
}
.rename-input {
  width: 100%; height: var(--control-h); padding: 0 var(--spacing-10);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  background: var(--bg-input);
  color: var(--text-primary);
  font-size: 1rem; outline: none;
  font-family: var(--font-sans);
}
.rename-input:focus { border-color: var(--accent-primary); }
.rename-actions {
  display: flex; justify-content: flex-end;
  gap: var(--spacing-8); margin-top: var(--spacing-16);
}

/* 全局 .modal-close 的组件内定位覆写（几何与悬停以 button.css 为准） */
.modal-close { padding: 0; }
</style>
