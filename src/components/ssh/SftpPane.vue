<template>
  <div
    class="sftp-pane"
    :class="[`side-${side}`, { 'drag-target': isDragOver }]"
    @dragover.prevent="onDragOver"
    @dragleave.prevent="onDragLeave"
    @drop.prevent="onDrop"
    @contextmenu.prevent="onPaneContextMenu"
  >
    <!-- 拖拽悬停提示（仅在 isDragOver 时显示） -->
    <div v-if="isDragOver" class="drag-hint">
      {{ dragHintText }}
    </div>
    <!-- 标题栏 -->
    <div class="pane-header">
      <div class="pane-title">
        <span>{{ side === 'local' ? '本地' : '远程' }}</span>
        <span v-if="side === 'remote'" class="badge" :class="store.online ? 'online' : 'offline'">
          {{ store.online ? 'online' : '未连接' }}
        </span>
      </div>
      <div class="pane-actions">
        <button class="pane-btn" title="上一级" :disabled="!canUp" @click="goUp">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="15 18 9 12 15 6"/></svg>
        </button>
        <!-- S5-30 / S5-32：筛选的图标与输入框同一排 —— 点图标就地展开，不另起一行。
             原实现是常驻在列头上方的独立横条（约 30px 高，两栏各一条），屏幕上半
             部被「标题/面包屑/筛选/列头」四根横条吃掉近 120px。收进按钮行后默认
             只多一个 22px 图标；展开时输入框插在图标与路径收藏之间，视觉上仍是
             「一组按钮」而不是「多出来的一条」。 -->
        <div v-if="filterOpen" class="filter-inline">
          <input
            ref="filterInputRef"
            :value="filterText"
            class="filter-input"
            type="text"
            placeholder="筛选名称…"
            spellcheck="false"
            @input="onFilterInput"
            @keydown.esc="clearFilter"
          />
          <button v-if="filterText" class="filter-clear" title="清除筛选" @click="clearFilter">×</button>
          <!-- S5-28：计数取 filteredEntries（筛选后的真实总数），不是 displayEntries
               （已被 RENDER_LIMIT 截断）。原实现在筛选结果超过 2000 条时显示
               「2000 / 5000」，而下方提示条又写「共 5000 个」—— 同一屏里两个数字
               打架，用户无法判断到底是筛选没生效还是渲染被截断。 -->
          <span v-if="filterText" class="filter-count">{{ filteredEntries.length }} / {{ entries.length }}</span>
        </div>
        <button
          class="pane-btn"
          :class="{ active: filterText }"
          :title="filterText ? `筛选: ${filterText}` : '筛选'"
          @click="toggleFilter"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
        </button>
        <SftpBookmarkMenu :side="side" :cwd="cwd" :online="store.online" :host-key="store.connectionHost" />
        <button class="pane-btn" title="刷新" @click="refresh">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>
        </button>
        <button class="pane-btn" title="新增文件夹" @click="openMkdirDialog">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/><line x1="12" y1="11" x2="12" y2="17"/><line x1="9" y1="14" x2="15" y2="14"/></svg>
        </button>
      </div>
    </div>

    <!-- 面包屑 / 路径编辑栏 -->
    <div class="breadcrumb-bar">
      <!-- 盘符切换按钮（仅本地侧 + Windows） -->
      <button
        v-if="side === 'local' && isWindows"
        class="drive-switcher"
        :class="{ active: showDriveDropdown }"
        title="切换磁盘"
        @click.stop="toggleDriveDropdown"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg>
      </button>
      <!-- 盘符下拉面板 -->
      <div v-if="showDriveDropdown" class="drive-dropdown" @click.stop>
        <div class="drive-dropdown-title">选择磁盘</div>
        <div
          v-for="drive in drives"
          :key="drive"
          class="drive-option"
          :class="{ active: isCurrentDrive(drive) }"
          @click="navigateToDrive(drive)"
        >
          <span>{{drive}}</span>
        </div>
      </div>
      <div
        v-if="!editingPath"
        class="breadcrumb"
        @click="onBreadcrumbClick"
      >
        <span
          v-for="(seg, i) in breadcrumbs"
          :key="i"
          class="crumb-group"
        >
          <span v-if="i > 0" class="crumb-sep">›</span>
          <span class="crumb" :class="{ current: i === breadcrumbs.length - 1 }" @click.stop="navigateTo(i)">{{ seg || '/' }}</span>
        </span>
      </div>
      <div v-else class="breadcrumb breadcrumb-edit">
        <input
          ref="pathInputRef"
          v-model="pathInput"
          class="path-input"
          type="text"
          spellcheck="false"
          @keydown.enter="commitPath"
          @keydown.esc="cancelPath"
          @blur="onPathInputBlur"
        />
      </div>
    </div>

    <!-- 文件列表 -->
    <!-- S5-31：导航中保留上一目录的内容并压暗，而不是整个列表消失换成「加载中...」。
         原实现在 loading 时用 v-if 把 v-for 整个换掉 —— 双击文件夹后列表瞬
         间清空、中心浮一行字、再整批冒出来，目录一大就是一次明显的闪。保留
         旧内容既让导航「有反馈但不闪」，也能在加载失败时看出刚才在看哪里。
         顶部加一条 2px 的进度条，比居中的文字更早给出「正在加载」的信号。 -->
    <div class="file-list" :class="{ 'is-loading': loading }">
      <div v-if="loading" class="pane-loading-bar"></div>
      <div class="file-list-head">
        <div
          class="col-sortable"
          :class="{ sorted: sortState.key === 'name' }"
          title="点击排序"
          @click="onSortClick('name')"
        >
          名称
          <svg v-if="sortState.key === 'name'" class="th-arrow" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <polyline v-if="sortState.dir === 'asc'" points="6 9 12 3 18 9" />
            <polyline v-else points="6 15 12 21 18 15" />
          </svg>
        </div>
        <div
          class="col-sortable"
          :class="{ sorted: sortState.key === 'size' }"
          title="点击排序"
          @click="onSortClick('size')"
        >
          大小
          <svg v-if="sortState.key === 'size'" class="th-arrow" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <polyline v-if="sortState.dir === 'asc'" points="6 9 12 3 18 9" />
            <polyline v-else points="6 15 12 21 18 15" />
          </svg>
        </div>
        <div
          class="col-sortable"
          :class="{ sorted: sortState.key === 'modified' }"
          title="点击排序"
          @click="onSortClick('modified')"
        >
          修改时间
          <svg v-if="sortState.key === 'modified'" class="th-arrow" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
            <polyline v-if="sortState.dir === 'asc'" points="6 9 12 3 18 9" />
            <polyline v-else points="6 15 12 21 18 15" />
          </svg>
        </div>
        <div>权限</div>
      </div>
      <!-- 未连接占位移进列表区：列头（名称/大小/修改时间/权限）与面包屑保持可见，
           两侧面板结构逐行对齐；断开时 store 已清空 remoteEntries，不会有残行 -->
      <div v-if="side === 'remote' && !store.online" class="pane-empty-overlay">
        <div class="empty-title">未连接远程服务器</div>
      </div>
      <!-- S5-31：错误是「这一屏读不出来」，与压暗的旧列表并排显示会又挤又矛盾。
           错误态独占列表区（同原实现的 v-else-if 语义），压暗只服务导航中。 -->
      <div v-if="error" class="pane-error">{{ error }}</div>
      <template v-else>
      <div
        v-for="entry in displayEntries"
        :key="entry.path"
        class="file-row"
        :class="{ selected: isSelected(entry.path) }"
        draggable="true"
        @click="onRowClick(entry, $event)"
        @dblclick="onRowDblClick(entry)"
        @dragstart="onDragStart($event, entry)"
        @contextmenu.prevent.stop="onRowContextMenu($event, entry)"
      >
        <div class="file-name">
          <FileTypeIcon :name="entry.name" :is-directory="entry.isDirectory" />
          <span>{{ entry.name }}</span>
        </div>
        <div class="file-size">{{ entry.isDirectory ? '—' : formatBytes(entry.size) }}</div>
        <div class="file-time">{{ formatTime(entry.modified) }}</div>
        <!-- permText 的两个分支都已自带类型位（远端 modeToString 的 "drwxr-xr-x"、
             本地兜底的 'drwx'/'-rw'），这里再拼一个 'd' 会显示成 ddrwxr-xr-x -->
        <div class="file-perm">{{ permText(entry) || '-' }}</div>
      </div>
      <!-- B16 修复：全量 v-for 无虚拟化 — 超大目录只渲染前 2000 行，超出给提示。
           计数取筛选后的总量（S5-24），否则筛选生效时提示里的分母与实际可见集不符 -->
      <div v-if="filteredEntries.length > RENDER_LIMIT" class="pane-list-limit">
        仅显示前 {{ RENDER_LIMIT }} 个条目，共 {{ filteredEntries.length }} 个（请用筛选或进入子目录）
      </div>
      </template>
    </div>

    <!-- 新增文件夹对话框（F-2 修复：替代 Electron 下恒返回 null 的 window.prompt）。
         role / aria / tabindex 与焦点陷阱按项目弹窗标准补齐，对齐 SftpView 的 rename 弹窗 -->
    <div v-if="showMkdirDialog" class="mkdir-overlay" @click.self="cancelMkdir">
      <div ref="mkdirDialogRef" class="mkdir-dialog" role="dialog" aria-modal="true" aria-labelledby="sftp-mkdir-title" tabindex="-1">
        <div class="mkdir-title" id="sftp-mkdir-title">新增文件夹</div>
        <input
          ref="mkdirInputRef"
          v-model="mkdirName"
          class="mkdir-input"
          placeholder="请输入文件夹名称"
          @keydown.enter="confirmMkdir"
        />
        <div class="mkdir-actions">
          <button class="btn btn-sm btn-ghost" :disabled="mkdirBusy" @click="cancelMkdir">取消</button>
          <button class="btn btn-sm btn-new" :disabled="mkdirBusy || !mkdirName.trim()" @click="confirmMkdir">
            {{ mkdirBusy ? '创建中…' : '确定' }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { formatBytes } from '@/utils/format'
import { ref, computed, nextTick, onMounted, onUnmounted, watch } from 'vue'
import { useSftpStore } from '@/stores/sftp'
import { useToastStore } from '@/stores/toast'
import { toFriendlyMessage } from '@/api/client'
import { useModalFocusTrap } from '@/composables/useModalFocusTrap'
import SftpBookmarkMenu from './SftpBookmarkMenu.vue'
import FileTypeIcon from '@/components/icons/FileTypeIcon.vue'

/** 双栏条目公共形状：本地 FileEntry 与远程 SftpEntry 的字段并集（mode 仅远端有） */
interface PaneEntry {
  name: string
  path: string
  isDirectory: boolean
  size: number
  modified: number
  mode?: string
}

const props = defineProps<{ side: 'local' | 'remote' }>()
const store = useSftpStore()
const toast = useToastStore()

const isDragOver = ref(false)
const isOsFileDrag = ref(false)  // 是否为 OS 原生文件拖拽（外部文件管理器拖入）
const editingPath = ref(false)
const pathInput = ref('')
const pathInputRef = ref<HTMLInputElement | null>(null)

// ─── 盘符切换 ─────────────────────────
const isWindows = computed(() => {
  // 通过 userAgent 判断 Windows 平台（Electron 渲染进程）
  return typeof navigator !== 'undefined' && /Windows/i.test(navigator.userAgent)
})
const drives = ref<string[]>([])
const showDriveDropdown = ref(false)

async function toggleDriveDropdown(): Promise<void> {
  // C31 修复：先同步翻转可见性 — 原实现 await getDrives 在途时
  // showDriveDropdown 仍为 false，第二下"关闭"点击走不到同步关闭分支
  if (showDriveDropdown.value) {
    showDriveDropdown.value = false
    return
  }
  showDriveDropdown.value = true
  drives.value = await store.getDrives()
}

function isCurrentDrive(drive: string): boolean {
  return store.localCwd.toUpperCase().startsWith(drive.toUpperCase())
}

async function navigateToDrive(drive: string): Promise<void> {
  showDriveDropdown.value = false
  await store.loadLocal(drive)
}

function closeDriveDropdown(): void {
  showDriveDropdown.value = false
}

// 点击外部关闭盘符下拉
onMounted(() => {
  document.addEventListener('click', closeDriveDropdown)
  document.addEventListener('keydown', onGlobalKeydown)
})
onUnmounted(() => {
  document.removeEventListener('click', closeDriveDropdown)
  document.removeEventListener('keydown', onGlobalKeydown)
})

// 拖拽悬停提示文案
const dragHintText = computed(() => {
  if (isOsFileDrag.value) {
    // OS 原生文件拖入：只在远程侧有意义（上传到远程）
    return props.side === 'remote' ? '松开以上传到当前远程目录' : '请拖到远程侧以上传'
  }
  // 应用内跨栏拖拽
  return props.side === 'local' ? '松开以下载到本地' : '松开以上传到远程'
})

const entries = computed<PaneEntry[]>(() =>
  props.side === 'local' ? store.localEntries : store.remoteEntries
)

// ─── 排序 / 筛选（S5-23 / S5-24） ────────────
// 管线固定为 筛选 → 排序 → 截断：先缩小集合再排序（省掉对筛掉项的排序），
// 截断放最后，保证「前 2000」是排序后的前 2000 而非原始序的前 2000。
// S5-29：兜底默认值。sortState 的 getter 读 store.localSort / remoteSort，
// 这两个 ref 在 Pinia setup store 里会被自动解包成对象。但模板首次求值若早于
// store 完成初始化（或 HMR 热更期间拿到半初始化实例），getter 会返回
// undefined，模板里的 sortState.key 直接崩在 "Cannot read properties of
// undefined (reading 'key')"。排序是纯展示状态，缺省落到与 store 初始值同
// 一份的 { name, asc }，既不让 UI 崩，也不会与用户已选的方向不一致。
const DEFAULT_SORT = { key: 'name' as const, dir: 'asc' as const }
const sortState = computed(() =>
  (props.side === 'local' ? store.localSort : store.remoteSort) ?? DEFAULT_SORT
)
const filterText = computed(() =>
  props.side === 'local' ? store.localFilter : store.remoteFilter
)

// S5-30：筛选栏的展开态。独立于 filterText —— 清空关键字后输入框仍开着，
// 用户可能还要继续输入；只有再点一次图标或 Esc 才收。有筛选关键字时图标
// 亮起（pane-btn.active），让收起的栏也能看出「这一栏正在筛」。
const filterOpen = ref(false)
const filterInputRef = ref<HTMLInputElement | null>(null)

function toggleFilter(): void {
  filterOpen.value = !filterOpen.value
  if (filterOpen.value) {
    nextTick(() => filterInputRef.value?.focus())
  }
}

function onSortClick(key: 'name' | 'size' | 'modified'): void {
  store.setSort(props.side, key)
}

function onFilterInput(e: Event): void {
  const v = (e.target as HTMLInputElement).value
  if (props.side === 'local') store.localFilter = v
  else store.remoteFilter = v
}

function clearFilter(): void {
  if (props.side === 'local') store.localFilter = ''
  else store.remoteFilter = ''
  // Esc 的语义是「退出筛选」：清空关键字后把输入框也收起来，否则用户按 Esc
  // 只是让计数消失，输入框还占着一条横带，得再按一次才收。
  filterOpen.value = false
}

// B16 修复：渲染上限（不引第三方虚拟滚动库），超大目录只显示前 N 行
const RENDER_LIMIT = 2000
const filteredEntries = computed<PaneEntry[]>(() =>
  store.filterEntries(entries.value, filterText.value)
)
const displayEntries = computed<PaneEntry[]>(() => {
  const sorted = store.sortEntries(filteredEntries.value, sortState.value.key, sortState.value.dir)
  return sorted.slice(0, RENDER_LIMIT)
})
/** 当前可见项的路径序列 —— Shift 区间选与 Ctrl+A 的口径基准（与渲染行逐一对齐） */
const visiblePaths = computed<string[]>(() => displayEntries.value.map(e => e.path))
const loading = computed(() =>
  props.side === 'local' ? store.loadingLocal : store.loadingRemote
)
const error = computed(() =>
  props.side === 'local' ? store.localError : store.remoteError
)
const cwd = computed(() =>
  props.side === 'local' ? store.localCwd : store.remoteCwd
)

const canUp = computed(() => {
  // 与 store 里 parent 计算同口径：parent(cwd) === cwd 即已在根（Windows 盘符根
  // C:\、POSIX /），按钮灰掉 —— 原先只判 !== '/'，Windows 上 C:\ 仍可点但空转。
  if (props.side === 'remote') return store.online && !!store.remoteCwd && store.remoteParent() !== store.remoteCwd
  return !!store.localCwd && store.localParent() !== store.localCwd
})

const breadcrumbs = computed(() => {
  const path = cwd.value
  if (!path) return []
  if (props.side === 'remote') {
    // posix 路径
    if (path === '/') return ['/']
    const parts = path.split('/').filter(Boolean)
    return ['/'].concat(parts)
  } else {
    // win32 路径
    if (/^[a-z]:\\$/i.test(path)) return [path]
    return path.split(/[\\/]/).filter(Boolean)
  }
})

function isSelected(path: string): boolean {
  return props.side === 'local'
    ? store.selectedLocal.has(path)
    : store.selectedRemote.has(path)
}

function permText(entry: PaneEntry): string {
  if (props.side === 'remote' && entry.mode) return entry.mode
  return entry.isDirectory ? 'drwx' : '-rw'
}

function formatTime(ms: number): string {
  if (!ms) return '—'
  const d = new Date(ms)
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  return `${m}-${day} ${hh}:${mm}`
}

// ─── 操作 ─────────────────────────────
function goUp(): void {
  if (props.side === 'local') store.localUp()
  else store.remoteUp()
}

function refresh(): void {
  if (props.side === 'local') store.localRefresh()
  else store.remoteRefresh()
}

async function navigateTo(idx: number): Promise<void> {
  if (props.side === 'remote') {
    const segs = breadcrumbs.value.slice(0, idx + 1)
    if (idx === 0) await store.loadRemote('/')
    else await store.loadRemote('/' + segs.slice(1).join('/'))
  } else {
    const sep = store.localCwd.includes('\\') ? '\\' : '/'
    const parts = store.localCwd.split(/[\\/]/).filter(Boolean)
    // 审查R2修复：split+filter(Boolean) 丢掉 POSIX 绝对路径的前导 /，
    // 面包屑点「home」会导航到相对路径 'home'（与 sftp.ts localParent 同款问题）。
    // 绝对路径（以根分隔符开头）导航时必须补回根分隔符；Windows 盘符路径不带。
    const root = store.localCwd.startsWith(sep) ? sep : ''
    const target = root + parts.slice(0, idx + 1).join(sep)
    // Windows 盘符根目录补反斜杠
    const finalPath = /^[a-z]:$/i.test(target) ? target + '\\' : target
    await store.loadLocal(finalPath || '/')
  }
}

// 点击面包屑空白处进入路径编辑模式（远程未连接时不允许）
function onBreadcrumbClick(): void {
  if (props.side === 'remote' && !store.online) {
    toast.info('请先连接远程服务器')
    return
  }
  pathInput.value = cwd.value || ''
  editingPath.value = true
  nextTick(() => {
    pathInputRef.value?.focus()
    pathInputRef.value?.select()
  })
}

function cancelPath(): void {
  editingPath.value = false
  pathInput.value = ''
}

async function commitPath(): Promise<void> {
  const target = pathInput.value.trim()
  if (!target) {
    cancelPath()
    return
  }

  editingPath.value = false
  pathInput.value = ''

  if (props.side === 'local') {
    await store.loadLocal(target)
    if (store.localError) {
      toast.error(toFriendlyMessage(store.localError, `路径不存在或无法访问: ${target}`))
    }
  } else {
    await store.loadRemote(target)
    if (store.remoteError) {
      toast.error(toFriendlyMessage(store.remoteError, `路径不存在或无法访问: ${target}`))
    }
  }
}

// 失焦时：如果用户按了 Enter，commitPath 会先执行并把 editingPath 设为 false；
// 其他原因失焦（如点击外部）直接退出编辑，不提交，避免误跳转。
function onPathInputBlur(): void {
  if (editingPath.value) {
    cancelPath()
  }
}

// ─── 新增文件夹对话框（F-2 修复） ──────────────────
// Electron 的 window.prompt() 恒返回 null，"新增文件夹"按钮完全无反应；
// 改为组件内小模态输入框（Enter 确认 / Esc 取消）
const showMkdirDialog = ref(false)
const mkdirName = ref('')
const mkdirBusy = ref(false)
const mkdirInputRef = ref<HTMLInputElement | null>(null)
// 容器带 tabindex="-1" 接住初始焦点；Tab 环形与关闭后还原给触发按钮都走共享件
const mkdirDialogRef = ref<HTMLElement | null>(null)
const mkdirTrap = useModalFocusTrap(mkdirDialogRef, { initialFocus: '.mkdir-input' })
watch(showMkdirDialog, (v) => { if (v) mkdirTrap.activate(); else mkdirTrap.deactivate() })
// Esc 原先只绑在输入框上：焦点一旦落到取消/确定就失效。统一收到 window
function onMkdirEsc(e: KeyboardEvent): void {
  if (e.key !== 'Escape' || !showMkdirDialog.value) return
  cancelMkdir()
}
onMounted(() => window.addEventListener('keydown', onMkdirEsc))
onUnmounted(() => window.removeEventListener('keydown', onMkdirEsc))

function openMkdirDialog(): void {
  if (props.side === 'remote' && !store.online) {
    toast.info('请先连接远程服务器')
    return
  }
  mkdirName.value = ''
  showMkdirDialog.value = true
  nextTick(() => {
    mkdirInputRef.value?.focus()
  })
}

async function confirmMkdir(): Promise<void> {
  const name = mkdirName.value.trim()
  if (!name || mkdirBusy.value) return
  mkdirBusy.value = true
  try {
    if (props.side === 'local') await store.localMkdir(name)
    else await store.remoteMkdir(name)
    toast.success('已创建')
    showMkdirDialog.value = false
  } catch (err) {
    toast.error(toFriendlyMessage(err, '创建失败'))
  } finally {
    mkdirBusy.value = false
  }
}

function cancelMkdir(): void {
  if (mkdirBusy.value) return
  showMkdirDialog.value = false
}

function onRowClick(entry: PaneEntry, e: MouseEvent): void {
  // S5-23：Shift 优先于 Ctrl —— 按住 Shift 再点即区间选择，此时 Ctrl 不改变语义
  if (e.shiftKey) {
    store.selectRange(props.side, entry.path, visiblePaths.value)
    return
  }
  if (e.ctrlKey || e.metaKey) {
    if (props.side === 'local') store.toggleSelectLocal(entry.path)
    else store.toggleSelectRemote(entry.path)
  } else {
    // 只清理当前栏：不带参数会连带清掉另一栏的选中（与下方 onDragStart 的 Bug 5 修复不一致），
    // 之后右键的删除/上传/压缩就只作用在单行上而非整批
    store.clearSelection(props.side)
    if (props.side === 'local') store.toggleSelectLocal(entry.path)
    else store.toggleSelectRemote(entry.path)
  }
}

// Ctrl/Cmd+A 全选（S5-23）：焦点在筛选框里时不劫持 —— 那里全选的是文本
function onGlobalKeydown(e: KeyboardEvent): void {
  if (!(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== 'a') return
  const el = document.activeElement
  if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA')) return
  // 只有本栏有内容才接管：两栏都空时不该拦掉浏览器默认行为
  if (visiblePaths.value.length === 0) return
  e.preventDefault()
  store.selectAll(props.side, visiblePaths.value)
}

async function onRowDblClick(entry: PaneEntry): Promise<void> {
  if (entry.isDirectory) {
    if (props.side === 'local') await store.loadLocal(entry.path)
    else await store.loadRemote(entry.path)
  } else {
    emit('open-file', { side: props.side, entry })
  }
}

// ─── 拖拽 ─────────────────────────────
function onDragStart(e: DragEvent, entry: PaneEntry): void {
  let paths: string[]
  if (isSelected(entry.path)) {
    paths = props.side === 'local'
      ? Array.from(store.selectedLocal)
      : Array.from(store.selectedRemote)
  } else {
    paths = [entry.path]
    // Bug 5 修复：只清理当前栏，不影响另一栏的选中状态
    store.clearSelection(props.side)
    if (props.side === 'local') store.toggleSelectLocal(entry.path)
    else store.toggleSelectRemote(entry.path)
  }
  const payload = JSON.stringify({ side: props.side, paths })
  e.dataTransfer?.setData('application/x-sftp-payload', payload)
  e.dataTransfer!.effectAllowed = 'copy'
}

function onDragOver(e: DragEvent): void {
  const types = e.dataTransfer?.types || []
  const hasSftpPayload = types.includes('application/x-sftp-payload')
  // Bug 4：支持 OS 原生文件拖拽（仅远程侧接受，意义为上传）
  const hasOsFiles = types.includes('Files') && props.side === 'remote' && store.online
  if (!hasSftpPayload && !hasOsFiles) return
  // 远程未连接时不接受
  if (props.side === 'remote' && !store.online) return
  e.dataTransfer!.dropEffect = 'copy'
  isOsFileDrag.value = hasOsFiles && !hasSftpPayload
  isDragOver.value = true
}

function onDragLeave(e: DragEvent): void {
  const related = e.relatedTarget as Node | null
  const pane = e.currentTarget as HTMLElement
  if (!related || !pane.contains(related)) {
    isDragOver.value = false
    isOsFileDrag.value = false
  }
}

function onDrop(e: DragEvent): void {
  isDragOver.value = false
  isOsFileDrag.value = false

  // 1. 优先处理应用内 sftp payload
  const raw = e.dataTransfer?.getData('application/x-sftp-payload')
  if (raw) {
    let payload: { side: 'local' | 'remote'; paths: string[] }
    try { payload = JSON.parse(raw) } catch { return }
    if (payload.side === props.side) return  // 同侧忽略
    emit('transfer', payload)
    return
  }

  // 2. Bug 4：处理 OS 原生文件拖拽（仅远程侧 + 在线时）
  if (props.side !== 'remote' || !store.online) return
  const files = e.dataTransfer?.files
  if (!files || files.length === 0) return
  // S5-07 修复：Electron 32 起 File.path 被移除，原实现读到的恒为 undefined
  // —— 拖任意文件进远程面板都只弹「无法获取拖入文件的本地路径」，这个功能从
  // 升级那天起就是死的。改用 preload 暴露的 webUtils.getPathForFile（必须在
  // drop 事件同步上下文里取，返回值空串表示拿不到路径）
  const getter = window.electronAPI?.getPathForFile
  if (!getter) {
    toast.warning('当前版本不支持读取拖入文件的本地路径')
    return
  }
  const localPaths: string[] = []
  for (let i = 0; i < files.length; i++) {
    const fp = getter(files[i])
    if (fp) localPaths.push(fp)
  }
  if (localPaths.length === 0) {
    toast.warning('无法获取拖入文件的本地路径')
    return
  }
  emit('transfer', { side: 'local', paths: localPaths })
}

// ─── 右键菜单 ─────────────────────────
const emit = defineEmits<{
  transfer: [payload: { side: 'local' | 'remote'; paths: string[] }]
  'context-menu': [e: MouseEvent, entry: PaneEntry | null, side: 'local' | 'remote']
  'open-file': [payload: { side: 'local' | 'remote'; entry: PaneEntry }]
}>()

function onPaneContextMenu(e: MouseEvent): void {
  emit('context-menu', e, null, props.side)
}

function onRowContextMenu(e: MouseEvent, entry: PaneEntry): void {
  emit('context-menu', e, entry, props.side)
}
</script>

<style scoped>
.sftp-pane {
  display: flex;
  flex-direction: column;
  min-width: 0;
  overflow: hidden;
  position: relative;
  /* 与 global.css 的 ::-webkit-scrollbar 同宽；列头要按它跨过滚动条槽，故显式取一份 */
  --pane-scrollbar-w: 6px;
  /* 结构面统一走 --canvas-bg（默认=--bg-base，所有非卡片背景一致；见 DashboardView 同注） */
  background: var(--canvas-bg);
}
.sftp-pane.side-local { border-right: 1px solid var(--divider-primary); }

.pane-header {
  height: 32px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 var(--spacing-10);
  background: var(--canvas-bg);
  border-bottom: 1px solid var(--divider-primary);
  flex-shrink: 0;
}
.pane-title {
  display: flex; align-items: center; gap: var(--spacing-6);
  font-size: 0.9231rem; color: var(--text-secondary); font-weight: 500;
}
.badge {
  padding: 1px var(--spacing-6); font-size: 0.7692rem; border-radius: var(--radius-lg);
  background: var(--bg-active); color: var(--text-tertiary);
}
.badge.online { color: var(--accent-green); background: color-mix(in srgb, var(--accent-green) 12%, transparent); }
.badge.offline { color: var(--text-tertiary); background: var(--bg-hover); }

.pane-actions { display: flex; gap: 1px; }
.breadcrumb-bar {
  display: flex;
  align-items: center;
  flex-shrink: 0;
  border-bottom: 1px solid var(--divider-primary);
  position: relative;
}
.drive-switcher {
  width: 28px; height: 28px;
  display: flex; align-items: center; justify-content: center;
  background: var(--bg-base);
  border: none;
  border-right: 1px solid var(--divider-primary);
  color: var(--text-tertiary);
  cursor: pointer;
  flex-shrink: 0;
}
.drive-switcher:hover { background: var(--bg-hover); color: var(--text-secondary); }
.drive-switcher.active { background: var(--bg-hover); color: var(--accent-cyan); }
.drive-switcher svg { width: 14px; height: 14px; }

.drive-dropdown {
  position: absolute;
  top: 29px;
  left: 0;
  background: var(--bg-elevated-solid);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-lg);
  padding: var(--spacing-4);
  min-width: 120px;
  z-index: var(--z-menu);
  animation: ctx-fade-in 0.1s ease-out;
}
.drive-dropdown-title {
  font-size: 0.7692rem;
  color: var(--text-tertiary);
  padding: var(--spacing-4) var(--spacing-8);
  font-weight: 600;
}
.drive-option {
  display: flex; align-items: center;
  padding: var(--spacing-6) var(--spacing-8);
  font-size: 0.9231rem;
  color: var(--text-secondary);
  cursor: pointer;
  border-radius: var(--radius-sm);
}
.drive-option:hover { background: var(--bg-hover); color: var(--text-primary); }
.drive-option.active { color: var(--accent-cyan); background: color-mix(in srgb, var(--accent-primary) 10%, transparent); }

.breadcrumb {
  height: 28px;
  display: flex;
  align-items: center;
  padding: 0 var(--spacing-10); gap: var(--spacing-2);
  background: var(--canvas-bg);
  overflow-x: auto; flex: 1;
  font-family: var(--font-mono); font-size: 0.8462rem;
  cursor: text;
}
.breadcrumb::-webkit-scrollbar { display: none; }
.breadcrumb-edit { cursor: default; padding: 0 var(--spacing-6); }
.crumb-group { display: flex; align-items: center; gap: var(--spacing-2); }
.crumb { color: var(--text-tertiary); cursor: pointer; white-space: nowrap; padding: var(--spacing-2) var(--spacing-4); border-radius: var(--radius-sm); }
.crumb:hover { color: var(--text-secondary); background: var(--bg-hover); }
.crumb.current { color: var(--accent-cyan); }
.crumb-sep { color: var(--text-tertiary); }
.path-input {
  width: 100%;
  height: 22px;
  padding: 0 var(--spacing-6);
  background: var(--bg-input);
  border: 1px solid var(--accent-primary);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font-family: var(--font-mono);
  font-size: 0.9231rem;
  outline: none;
}

.file-list {
  flex: 1; overflow-x: hidden; overflow-y: auto; font-size: 0.9231rem;
  /* 两侧栏的滚动条只在各自内容溢出时出现，会吃掉 6px 让 1fr 名称列变窄，
     固定列（大小/修改时间/权限）就跟着左右错位 —— 恒定预留滚动条槽位 */
  scrollbar-gutter: stable;
  /* 纵向 flex：加载/错误/空目录提示撑满剩余空间双向居中 */
  display: flex; flex-direction: column;
}
.file-list::-webkit-scrollbar { width: var(--pane-scrollbar-w); }
/* S5-31：导航中的压暗层。旧列表仍在 DOM 里（v-for 不被 v-if 换掉），
   用 opacity 表达「这一屏暂时只读」—— 比整批清空再冒出更跟手 */
.file-list.is-loading .file-list-head,
.file-list.is-loading .file-row,
.file-list.is-loading .pane-list-limit {
  opacity: 0.45;
}
/* 顶部 2px 进度条：横向扫光，表示目录正在拉取 */
.pane-loading-bar {
  position: sticky;
  top: 0;
  left: 0;
  right: 0;
  height: 2px;
  z-index: 3;
  background: linear-gradient(90deg, transparent, var(--accent-cyan), transparent);
  background-size: 200% 100%;
  animation: pane-loading-sweep 1.1s linear infinite;
}
@keyframes pane-loading-sweep {
  from { background-position: 200% 0; }
  to   { background-position: -200% 0; }
}
/* 列头与行都是 flex 子项，默认 flex-shrink:1 会在条目溢出时被压到行盒高度
   （26→18、28→18），而未连接的另一侧仍是标称高度 —— 两栏的横线逐行错位 */
.file-list-head, .file-row, .pane-list-limit { flex-shrink: 0; }
/* 列宽只写一份：两栏逐列对齐的前提就是列头与行永远同值，分两处写是等着被改歪 */
.file-list-head, .file-row {
  display: grid;
  grid-template-columns: 1fr 80px 130px 90px;
  align-items: center;
  padding: 0 var(--spacing-10);
}
.file-list-head {
  height: 26px;
  background: var(--bg-base);
  border-bottom: 1px solid var(--divider-primary);
  color: var(--text-tertiary);
  font-size: 0.8462rem; font-weight: 500;
  position: sticky; top: 0; z-index: 1;
  /* 槽位在 padding box 之内，列头不铺过去右上角就会缺一块底色和分隔线；
     多铺的宽度用 padding-right 补回，保证列位置仍与 .file-row 逐列相同 */
  margin-right: calc(-1 * var(--pane-scrollbar-w));
  padding-right: calc(var(--spacing-10) + var(--pane-scrollbar-w));
}
.file-row {
  height: 28px;
  cursor: default;
  border-bottom: 1px solid transparent;
}
.file-row:hover { background: var(--bg-hover); }
.file-row.selected { background: color-mix(in srgb, var(--accent-primary) 15%, transparent); border-color: color-mix(in srgb, var(--accent-primary) 30%, transparent); }

/* 筛选内联行（S5-24 / S5-32）：与按钮同排，展开时插在图标与路径收藏之间。
   宽度钳在 60~100px —— 太宽会把右侧的刷新/新建按钮挤出可视区，
   太窄则输入一两个词就开始横向撑。 */
.filter-inline {
  display: flex; align-items: center; gap: var(--spacing-4);
  width: clamp(60px, 11vw, 100px);
}
.filter-input {
  flex: 1; min-width: 0;
  padding: var(--spacing-2) var(--spacing-6);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  background: var(--bg-input);
  color: var(--text-primary);
  font-size: 0.8462rem;
  outline: none;
}
.filter-input::placeholder { color: var(--text-tertiary); }
.filter-input:focus { border-color: var(--accent-primary); }
.filter-clear {
  width: 1.25rem; height: 1.25rem; line-height: var(--line-height-none);
  border: none; border-radius: var(--radius-sm);
  background: transparent; color: var(--text-tertiary);
  cursor: pointer; font-size: 1rem;
}
.filter-clear:hover { color: var(--text-primary); background: var(--bg-hover); }
.filter-count { font-size: 0.7692rem; color: var(--text-tertiary); white-space: nowrap; }

/* 可点击列头（S5-23） */
.col-sortable {
  display: flex; align-items: center; gap: var(--spacing-4);
  cursor: pointer; user-select: none;
}
.col-sortable:hover { color: var(--text-primary); }
.col-sortable.sorted { color: var(--text-primary); }
.th-arrow { width: 10px; height: 10px; flex: none; }

.file-name { display: flex; align-items: center; gap: var(--spacing-8); overflow: hidden; }
.file-name span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.file-size, .file-time, .file-perm {
  color: var(--text-tertiary); font-family: var(--font-mono); font-size: 0.8462rem;
}

.pane-loading, .pane-error {
  flex: 1;
  display: flex; align-items: center; justify-content: center;
  padding: var(--spacing-16); text-align: center;
  font-size: 0.9231rem; color: var(--text-tertiary);
}
.pane-error { color: var(--accent-red); }

/* 未连接占位：列表内的普通 flex 子项（不再整面绝对定位覆盖），
   列头/面包屑保持可见，与本地侧结构对齐 */
.pane-empty-overlay {
  flex: 1;
  display: flex; flex-direction: column;
  align-items: center; justify-content: center;
  padding: var(--spacing-24); text-align: center;
  color: var(--text-tertiary); gap: var(--spacing-10);
}
.pane-empty-overlay .empty-title { font-size: 1rem; color: var(--text-secondary); }

/* 文件列表渲染上限提示 */
.pane-list-limit {
  padding: var(--spacing-10) var(--spacing-12);
  font-size: 0.8462rem;
  color: var(--text-tertiary);
  text-align: center;
  border-top: 1px dashed var(--divider-primary);
}

/* 新增文件夹对话框（风格与 SftpView 的 rename 对话框一致） */
.mkdir-overlay {
  position: fixed; inset: 0;
  background: var(--scrim);
  backdrop-filter: blur(2px);
  display: flex; align-items: center; justify-content: center;
  z-index: var(--z-dialog-pop);
}
.mkdir-dialog {
  background: var(--bg-elevated-solid);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  padding: var(--spacing-20);
  width: 320px;
  box-shadow: var(--shadow-lg);
}
.mkdir-title {
  font-size: 1.0769rem; font-weight: 600;
  color: var(--text-primary); margin-bottom: var(--spacing-12);
}
.mkdir-input {
  width: 100%; height: var(--control-h); padding: 0 var(--spacing-10);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  background: var(--bg-input);
  color: var(--text-primary);
  font-size: 1rem; outline: none;
  font-family: var(--font-sans);
}
.mkdir-input:focus { border-color: var(--accent-primary); }
.mkdir-actions {
  display: flex; justify-content: flex-end;
  gap: var(--spacing-8); margin-top: var(--spacing-16);
}
/* 拖拽目标视觉反馈 */
.sftp-pane.drag-target::after {
  content: '';
  position: absolute; inset: 0;
  background: color-mix(in srgb, var(--accent-green) 8%, transparent);
  border: 2px dashed var(--accent-green);
  pointer-events: none; z-index: 5;
}
.sftp-pane.drag-target .drag-hint {
  position: absolute; top: 50%; left: 50%;
  transform: translate(-50%, -50%);
  background: var(--bg-active);
  border: 1px solid var(--accent-green);
  color: var(--accent-green);
  padding: var(--spacing-8) var(--spacing-14); border-radius: var(--radius-md);
  font-size: 0.9231rem; font-weight: 500;
  z-index: 6; pointer-events: none;
  box-shadow: var(--shadow-lg);
}

@keyframes ctx-fade-in {
  from { opacity: 0; transform: scale(0.95); }
  to { opacity: 1; transform: scale(1); }
}
</style>
