<template>
  <div class="ssh-view">
    <!-- 主终端区域 -->
    <div class="ssh-main">
      <!-- 标签栏：终端会话标签条 + 固定的「远程管理」页签（合并方案 A：顶栏
           「终端 / 远程」两个入口并为一个「终端」，远程管理降级为标签条内
           钉住页签）。显示条件：终端视图有会话，或正停在远程管理页
           （零会话时页签也要能点开管理页）。其余独立页（SFTP/监控等）照旧不显示。 -->
      <div
        v-show="(terminalVisible && activeNavPage === 'home' && store.sessions.length > 0) || activeNavPage === 'remote-mgr'"
        class="term-tabs"
      >
        <!-- 远程管理固定页签：钉在会话标签左侧，不进滚动区、不可关、不参与
             拖拽排序；点击只开不关（openRemoteManager 幂等），离开走会话
             标签或顶栏「终端」 -->
        <button
          type="button"
          class="term-tab term-tab-mgr"
          :class="{ active: activeNavPage === 'remote-mgr' }"
          role="tab"
          :aria-selected="activeNavPage === 'remote-mgr'"
          :tabindex="activeNavPage === 'remote-mgr' ? 0 : -1"
          title="远程管理（固定页签）"
          aria-label="远程管理"
          @click="openRemoteManager()"
        >
          <IconMonitor :width="12" :height="12" :stroke-width="2" />
        </button>

        <div class="tabs-scroll" ref="tabsScrollRef" @wheel.prevent="onTabsWheel">
          <!-- role=tablist 只包会话标签；＋ 菜单不是 tab，留在外面 -->
          <div class="tabs-list" role="tablist" aria-label="终端会话" @keydown="onTabsKeydown">
            <!-- 终端标签：中键关闭 / 拖拽排序 / title 全名（截断后可看全） -->
            <div
              v-for="s in store.sessions"
              :key="s.id"
              class="term-tab"
              :class="{ active: s.id === store.activeSessionId && terminalVisible }"
              role="tab"
              :aria-selected="s.id === store.activeSessionId && terminalVisible"
              :tabindex="s.id === store.activeSessionId && terminalVisible ? 0 : -1"
              :title="s.name"
              draggable="true"
              @click="activateTerminal(s.id)"
              @auxclick.middle.prevent="requestCloseSession(s.id)"
              @contextmenu.prevent="showTabContextMenu($event, s.id)"
              @dragstart="onTabDragStart(s.id, $event)"
              @dragover.prevent
              @drop="onTabDrop(s.id, $event)"
              @dragend="dragTabId = ''"
            >
              <span
                v-if="tabStatusKind(s, store.activeSessionId)"
                class="tab-dot"
                :class="tabStatusKind(s, store.activeSessionId)"
                aria-hidden="true"
              />
              <IconMonitor v-if="s.type === 'remote'" :width="12" :height="12" :stroke-width="2" />
              <IconTerminal v-else :width="12" :height="12" :stroke-width="2" />
              <!-- AI 专属会话徽标：与用户终端 tab 区分（只读，运行中不可关） -->
              <span v-if="s.ai" class="tab-ai-badge">AI</span>
              <span class="tab-label">{{ s.name }}</span>
              <button class="tab-close" aria-label="关闭终端" @click.stop="requestCloseSession(s.id)">×</button>
            </div>
          </div>

          <!-- 运行过程不再有标签：它直接长在首页下面（指令卡与待放行队列之后）。
               标签那一版把首页整屏换掉，于是"看过程"和"下一条指令"变成互斥的两屏
               —— 而下达之后人两样都要。 -->

          <!-- 新增终端（本地 shell / 已配好的远程连接） -->
          <NewTerminalMenu @open-local="openLocalShell" @open-remote="connectRemote" />
        </div>

        <!-- 溢出入口：tabs-scroll 装不下时钉在标签条右缘（不跟内容滚动） -->
        <button
          v-if="tabsOverflow"
          ref="overflowBtnRef"
          type="button"
          class="tof-btn"
          :title="`全部终端（${store.sessions.length}）`"
          :aria-label="`全部终端（${store.sessions.length}）`"
          @click.stop="overflowMenuOpen = !overflowMenuOpen"
        >▾</button>
        <TabOverflowMenu
          v-if="overflowMenuOpen && tabsOverflow"
          :anchor="overflowBtnRef"
          @activate="activateTerminal"
          @close="overflowMenuOpen = false"
        />
      </div>

      <!-- 内容区包装器: flex:1 + position:relative 为内部绝对定位提供参照 -->
      <div class="content-area">
        <!-- 终端内容区 (始终渲染以保持终端实例, 首页活动时被盖住) -->
        <div class="term-content" v-if="store.sessions.length > 0" v-show="terminalVisible">
          <template v-for="s in store.sessions" :key="s.id">
<LocalTerminal
v-if="s.type === 'local'"
:ref="getTerminalRefHandler(s.id)"
:pty-id="s.id"
:shell="s.shell"
:visible="s.id === store.activeSessionId && terminalVisible"
v-show="s.id === store.activeSessionId"
@exit="handleLocalExit(s.id, $event)"
/>
<RemoteTerminal
v-if="s.type === 'remote'"
:ref="getTerminalRefHandler(s.id)"
:ssh-id="s.id"
:visible="s.id === store.activeSessionId && terminalVisible"
v-show="s.id === store.activeSessionId"
@close="handleRemoteClose(s.id)"
/>
          </template>
        </div>

        <!-- RemoteManager 页面 -->
        <div v-show="activeNavPage === 'remote-mgr'" class="rm-page">
          <RemoteManager v-if="pageMounted('remote-mgr')"
            @connect="handleRmConnect"
            @edit="editConnection"
            :connecting="connecting"
            :pending-conn-id="pendingConnId"
          />
        </div>

        <!-- SFTP 文件传输页面 -->
        <div v-show="activeNavPage === 'sftp'" class="sftp-page">
          <SftpView v-if="pageMounted('sftp')" @remote-mgr="openRemoteManager" @open-terminal="onOpenTerminal" />
        </div>

        <!-- 运维轨迹页面 -->
        <div v-show="activeNavPage === 'audit'" class="audit-page">
          <TraceWorkbench
            v-if="pageMounted('audit')"
            :active="activeNavPage === 'audit'"
            :focus-run-id="auditEntry?.runId"
            :focus-seq="auditEntry?.seq"
          />
        </div>

        <!-- 定时任务页面 -->
        <div v-show="activeNavPage === 'schedules'" class="schedules-page">
          <SchedulesView v-if="pageMounted('schedules')" :active="activeNavPage === 'schedules'" />
        </div>

        <!-- 监控仪表盘页面 -->
        <div v-show="activeNavPage === 'dashboard'" class="dashboard-page">
          <DashboardView
            v-if="pageMounted('dashboard')"
            @remote-mgr="openRemoteManager"
          />
        </div>

        <!-- SSH 隧道页面 -->
        <div v-show="activeNavPage === 'tunnels'" class="tunnel-page">
          <TunnelView v-if="pageMounted('tunnels')" />
        </div>

        <!-- Docker 管理页面（依附当前远程 SSH 会话） -->
        <div v-show="activeNavPage === 'docker'" class="docker-page">
          <DockerView v-if="pageMounted('docker')" :active="activeNavPage === 'docker'" @exec-terminal="activateTerminal($event)" @remote-mgr="openRemoteManager" />
        </div>

        <!-- K8s 集群页（同样依附远程 SSH 会话，经 kubectl 读数） -->
        <div v-show="activeNavPage === 'k8s'" class="k8s-page">
          <K8sView v-if="pageMounted('k8s')" :active="activeNavPage === 'k8s'" @remote-mgr="openRemoteManager" />
        </div>

        <!-- Git 页面（GitHub 加速 + 仓库管理，C 方案双子页） -->
        <div v-show="activeNavPage === 'git'" class="git-page">
          <GitView v-if="pageMounted('git')" :active="activeNavPage === 'git'" @exec-terminal="activateTerminal($event)" />
        </div>

        <!-- cKunBot：人格陪聊与 QQ 机器人 -->
        <div v-show="activeNavPage === 'bot'" class="bot-page">
          <CkunBotView v-if="pageMounted('bot')" />
        </div>

        <!-- 知识库：笺纸写作（卡片盒 + 笺纸），只有写作与检索预览，不是对话面 -->
        <div v-show="activeNavPage === 'knowledge'" class="knowledge-page">
          <KnowledgeView v-if="pageMounted('knowledge')" />
        </div>

        <!-- 知识图谱：跨笔记的全局视图，独立顶级页（原先是知识库页内的二级入口） -->
        <div v-show="activeNavPage === 'knowledge-graph'" class="knowledge-graph-page">
          <KnowledgeGraphPage v-if="pageMounted('knowledge-graph')" />
        </div>

        <!-- 首页：智能体任务台（消息区 + 常驻输入区，历史走右侧抽屉） -->
        <HomeWorkspace
          v-show="homeTabActive"
          @bulk="showBulk = true"
          @open-trace="openTrace"
        />
      </div>

      <!-- 快捷命令条 -->
      <QuickCommandBar v-if="showCommandBar" />

      <!-- MRU 切换浮层（Ctrl+Tab 按住期间） -->
      <MruSwitcher v-if="mruSwitcher.open" />
    </div>

    <!-- 多节点批量下发（首页目标主机的「全部 N 台」入口；远程管理页同一组件） -->
    <BulkCommandModal v-if="showBulk" @close="showBulk = false" />

    <!-- 命令面板（Ctrl+Shift+P）：页面 / 会话 / 连接 / 快捷命令统一入口 -->
    <CommandPalette
      v-if="paletteOpen"
      @close="paletteOpen = false"
      @navigate="onPaletteNavigate"
      @go-home="onPaletteGoHome"
      @activate-session="onPaletteActivateSession"
      @connect="onPaletteConnect"
    />

    <!-- 连接弹窗 -->
    <ConnectionModal
      v-if="showModal"
      :edit-data="editingConnection"
      @close="closeModal"
      @saved="handleSaved"
    />

    <!-- 标签右键菜单 -->
    <Teleport to="body">
      <div
        v-if="tabCtxMenu.visible"
        class="tab-ctx-menu"
        :style="{ left: tabCtxMenu.x + 'px', top: tabCtxMenu.y + 'px' }"
        @click="tabCtxMenu.visible = false"
        @contextmenu.prevent
      >
        <div class="tab-ctx-item" @click="handleTabCtxAction('duplicate')">
          复制终端
        </div>
        <div class="tab-ctx-sep"></div>
        <div class="tab-ctx-item" @click="handleTabCtxAction('closeCurrent')">
          关闭当前
        </div>
        <div class="tab-ctx-item" @click="handleTabCtxAction('closeLeft')">
          关闭左侧
        </div>
        <div class="tab-ctx-item" @click="handleTabCtxAction('closeRight')">
          关闭右侧
        </div>
        <div class="tab-ctx-sep"></div>
        <div class="tab-ctx-item danger" @click="handleTabCtxAction('closeAll')">
          关闭全部
        </div>
      </div>
    </Teleport>
  </div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch, nextTick, defineAsyncComponent } from 'vue'
import IconMonitor from '@/components/icons/IconMonitor.vue'
import IconTerminal from '@/components/icons/IconTerminal.vue'
// 首页是首屏要看到的东西，静态引入不走异步 chunk
import HomeWorkspace from '@/components/home/HomeWorkspace.vue'
// 启动性能优化：非首屏功能整体移出启动关键路径 —
// 原实现全部静态 import + v-show（组件启动即全部挂载），每加一条功能线主包
// 就长大一截（index.js 一度 10MB，Monaco 文件编辑器占大头）。现在：
//   1. defineAsyncComponent 拆包，chunk 只在首次访问该页面时下载；
//   2. v-show 改「sticky-visited」v-if — 访问过才挂载、之后保持挂载，
//      保留 v-show 的状态不丢语义（切换标签不重置 SFTP 树/审计列表等）。
//
// 终端栈（LocalTerminal / RemoteTerminal → xterm 全家桶）同样异步化：
// 两者都在 `v-if="store.sessions.length > 0"` 容器内按会话挂载，空态首屏
// 根本不渲染 —— 静态引入只是把 xterm + useXtermInstance 钉进入口图的额外税。
// chunk 推迟到第一条会话创建时加载（单次几十 ms，dev 侧已进 optimizeDeps
// 预构建，无二次 optimize 抖动）。NewTerminalMenu / MruSwitcher /
// TabOverflowMenu 同理：标签条空态不显示、菜单只在用户点开时渲染。
const LocalTerminal = defineAsyncComponent(() => import('@/components/ssh/LocalTerminal.vue'))
const RemoteTerminal = defineAsyncComponent(() => import('@/components/ssh/RemoteTerminal.vue'))
const NewTerminalMenu = defineAsyncComponent(() => import('@/components/ssh/NewTerminalMenu.vue'))
const MruSwitcher = defineAsyncComponent(() => import('@/components/ssh/MruSwitcher.vue'))
const TabOverflowMenu = defineAsyncComponent(() => import('@/components/ssh/TabOverflowMenu.vue'))
const ConnectionModal = defineAsyncComponent(() => import('@/components/ssh/ConnectionModal.vue'))
const BulkCommandModal = defineAsyncComponent(() => import('@/components/ssh/BulkCommandModal.vue'))
const SftpView = defineAsyncComponent(() => import('@/components/ssh/SftpView.vue'))
const RemoteManager = defineAsyncComponent(() => import('@/components/ssh/RemoteManager.vue'))
const QuickCommandBar = defineAsyncComponent(() => import('@/components/ssh/QuickCommandBar.vue'))
const TraceWorkbench = defineAsyncComponent(() => import('@/components/agent/trace-workbench/TraceWorkbench.vue'))
const SchedulesView = defineAsyncComponent(() => import('@/views/ssh/SchedulesView.vue'))
const DashboardView = defineAsyncComponent(() => import('@/views/ssh/DashboardView.vue'))
const TunnelView = defineAsyncComponent(() => import('@/components/ssh/TunnelView.vue'))
const DockerView = defineAsyncComponent(() => import('@/components/ssh/DockerView.vue'))
const K8sView = defineAsyncComponent(() => import('@/components/ssh/K8sView.vue'))
const GitView = defineAsyncComponent(() => import('@/components/ssh/git/GitView.vue'))
const CkunBotView = defineAsyncComponent(() => import('@/components/bot/CkunBotView.vue'))
const KnowledgeView = defineAsyncComponent(() => import('@/components/knowledge/KnowledgeView.vue'))
const KnowledgeGraphPage = defineAsyncComponent(() => import('@/components/knowledge/KnowledgeGraphPage.vue'))
const CommandPalette = defineAsyncComponent(() => import('@/components/common/CommandPalette.vue'))
import { useSSHStore } from '@/stores/ssh'
import { useSshAiStore } from '@/stores/ssh-ai'
import { useAgentStore } from '@/stores/agent'
import { useToastStore } from '@/stores/toast'
import { useTunnelStore } from '@/stores/tunnel'
import { useAccessStore } from '@/stores/access'
import { useKnowledgeGraphFocusStore } from '@/stores/knowledge-graph-focus'
import { useKnowledgeDocFocusStore } from '@/stores/knowledge-doc-focus'
import { useSettings } from '@/composables/useSettings'
import { useCommandDelivery } from '@/composables/useCommandDelivery'
import { useSshNavigation } from '@/composables/useSshNavigation'
import { useGlobalShortcuts } from '@/composables/useGlobalShortcuts'
import type { NavPage } from '@/composables/useSshNavigation'
import { useTabContextMenu } from '@/composables/useTabContextMenu'
import { useAlertTrigger } from '@/composables/useAlertTrigger'
import { tabStatusKind } from '@/utils/tab-status'

const store = useSSHStore()
const sshAiStore = useSshAiStore()
const agent = useAgentStore()
const toast = useToastStore()
const { openSettings } = useSettings()

// 终端组件引用映射（key: sessionId, value: 组件实例，供 focus 用）
const terminalRefs: Record<string, { focus?: () => void }> = {}
// P2 修复：为每个会话 id 缓存一个【稳定身份】的 ref 回调，避免模板里内联箭头函数
// 每次渲染都换身份 → Vue 对全部终端重复触发 detach/attach（终端实例虽不被重建，但 ref 回调被无谓调用）。
// 模板 :ref 的回调由 Vue 注入（Element | 组件实例 | null），先接 unknown 再收窄到 focus，
// 避免把 Vue 的 VNodeRef 具体形状抄死在业务里（也避免 Element 与 { focus? } 的结构不兼容）。
const terminalRefHandlers = new Map<string, (el: unknown) => void>()
function getTerminalRefHandler(id: string): (el: unknown) => void {
  let h = terminalRefHandlers.get(id)
  if (!h) {
    h = (el) => {
      const inst = el as { focus?: () => void } | null
      if (inst && typeof inst.focus === 'function') terminalRefs[id] = inst
      else delete terminalRefs[id]
    }
    terminalRefHandlers.set(id, h)
  }
  return h
}

// useSshNavigation 清理的是 terminalRefs，这张按 sessionId 缓存的回调表它管不到。
// 「复制终端」/开关标签每次都是新 id，不摘就是每个关掉的会话留一个闭包到应用退出。
watch(() => store.sessions.map(s => s.id), (ids) => {
  const active = new Set(ids)
  for (const id of [...terminalRefHandlers.keys()]) {
    if (!active.has(id)) terminalRefHandlers.delete(id)
  }
})

// 终端聚焦（useCommandDelivery 内部只注册 ssh:focus-terminal 监听；命令投递见其文件头的退役说明）
const { focusActiveTerminal } = useCommandDelivery(terminalRefs)

// 页面导航 + 终端生命周期 + 模态框 + 远程连接 + 首页/终端两态（运行过程已并入首页）
const {
  homeTabActive,
  terminalVisible,
  activeNavPage,
  auditEntry,
  openTrace,
  showModal,
  editingConnection,
  showCommandBar,
  goHome,
  activateTerminal,
  showTerminal,
  toggleRemoteManager,
  toggleSftp,
  openTerminalAt,
  toggleAudit,
  toggleSchedules,
  toggleDashboard,
  toggleTunnels,
  toggleDocker,
  toggleK8s,
  toggleGit,
  toggleBot,
  toggleKnowledge,
  toggleKnowledgeGraph,
  openLocalShell,
  handleLocalExit,
  connectRemote,
  connecting,
  pendingConnId,
  handleRmConnect,
  handleRemoteClose,
  editConnection,
  closeModal,
  handleSaved,
} = useSshNavigation(focusActiveTerminal, terminalRefs)

// 指标告警触发（功能 A）：只读 server-monitor store 导出的状态，自身不 start/stop
// 轮询；组件卸载自停（onScopeDispose），无需手动清理
useAlertTrigger()

/** 首页目标菜单里「全部 N 台」拉起的批量下发弹窗 */
const showBulk = ref(false)

/** 「问 AI」预填：终端选区、批量下发结果、监控指标都汇到任务台。
 *  HomeComposer 消费 pendingPrefill 并置 null —— 本 watch 必须在它之前同步
 *  完成导航，否则预填被消费掉时还停在上一页/弹窗后面（sync 与前缀顺序双保险）。 */
watch(() => sshAiStore.pendingPrefill, (req) => {
  if (!req) return
  showBulk.value = false
  goHome()
}, { flush: 'sync' })

/** 任务台可见即「看见」：清未读。历史抽屉的开合由 HomeWorkspace 自持。 */
watch(homeTabActive, (active) => {
  sshAiStore.setHomeVisible(active)
}, { immediate: true })

// ── 全局快捷键 + 命令面板（M1-P0）──
// 独立页统一开关表：快捷键与命令面板共用，避免八个 toggle 各写一遍分发
const PAGE_TOGGLES: Record<Exclude<NavPage, 'home'>, () => void> = {
  'remote-mgr': toggleRemoteManager,
  sftp: () => void toggleSftp(),
  audit: toggleAudit,
  schedules: toggleSchedules,
  dashboard: toggleDashboard,
  tunnels: toggleTunnels,
  docker: toggleDocker,
  k8s: toggleK8s,
  git: toggleGit,
  bot: toggleBot,
  knowledge: toggleKnowledge,
  'knowledge-graph': toggleKnowledgeGraph,
}

/** 首页 ＋ 菜单 SSH 面板的「连接远程服务器」：只开不关 —— toggle 语义在页面
 *  已开时会把远程管理页关掉，与「去连接」的意图相反。 */
function openRemoteManager() {
  if (activeNavPage.value !== 'remote-mgr') toggleRemoteManager()
}

/** SFTP 右键「在此打开终端」的落点请求：导航与 cd 都由 useSshNavigation 决定 */
function onOpenTerminal(payload: { side: 'local' | 'remote'; path: string }) {
  void openTerminalAt(payload.side, payload.path)
}

/** 笺纸正文点实体 → 只开图谱页（已开着时 toggle 会关掉，所以先判状态） */
const kbFocus = useKnowledgeGraphFocusStore()
watch(() => kbFocus.navSeq, () => {
  if (activeNavPage.value !== 'knowledge-graph') toggleKnowledgeGraph()
})

/** 图谱证据里点文档 → 只开知识库页；同上的 toggle 陷阱 */
const kbDocFocus = useKnowledgeDocFocusStore()
watch(() => kbDocFocus.navSeq, () => {
  if (activeNavPage.value !== 'knowledge') toggleKnowledge()
})

const paletteOpen = ref(false)

/** AI 专属 tab 运行中不许关：关了等于抽走 AI 正在用的终端。与首页 disconnectTarget
 *  同一姿态（运行中不关），这里把原因说出来；其余会话照常关。守卫放在 UI 层而非
 *  store.closeSession —— 后者还被 exec-target 切换目标时程序化调用，不该被运行态拦下。 */
function requestCloseSession(id: string): void {
  const s = store.sessions.find(x => x.id === id)
  if (s?.ai && agent.isRunning) {
    toast.warning('AI 正在使用这条连接')
    return
  }
  void store.closeSession(id)
}

/** 这次右键关闭动作会不会波及 AI 专属 tab（运行中要拦）。与 store.handleTabContextAction
 *  的切片口径一致：closeLeft/Right 按目标标签的位置切，closeAll 全收。 */
function ctxCloseHitsAi(action: TabCtxAction, targetId: string): boolean {
  const aiIdx = store.sessions.findIndex(s => s.ai)
  if (aiIdx === -1) return false
  const idx = store.sessions.findIndex(s => s.id === targetId)
  switch (action) {
    case 'closeCurrent': return aiIdx === idx
    case 'closeLeft': return aiIdx < idx
    case 'closeRight': return aiIdx > idx
    case 'closeAll': return true
    default: return false
  }
}

function closeActiveSession(): void {
  if (store.activeSessionId) requestCloseSession(store.activeSessionId)
}

const { mruSwitcher } = useGlobalShortcuts({
  activateTerminal,
  closeActiveSession,
  goAiHome: goHome,
  toggleNavPage: (page) => PAGE_TOGGLES[page](),
  togglePalette: () => { paletteOpen.value = !paletteOpen.value },
  isPaletteOpen: () => paletteOpen.value,
  openSettings,
})

// 标签溢出：tabs-scroll 装不下时在标签条右侧给「▾」入口
const tabsScrollRef = ref<HTMLElement | null>(null)
const overflowBtnRef = ref<HTMLElement | null>(null)
const tabsOverflow = ref(false)
const overflowMenuOpen = ref(false)
let tabsObserver: ResizeObserver | null = null

function measureTabsOverflow(): void {
  const el = tabsScrollRef.value
  tabsOverflow.value = !!el && el.scrollWidth > el.clientWidth + 1
}

onMounted(() => {
  const el = tabsScrollRef.value
  if (el) {
    tabsObserver = new ResizeObserver(measureTabsOverflow)
    tabsObserver.observe(el)
  }
})

onUnmounted(() => {
  tabsObserver?.disconnect()
  tabsObserver = null
})

watch(() => store.sessions.length, () => nextTick(measureTabsOverflow))

// 命令面板动作：先收面板再执行，避免面板遮挡后续页面的转场反馈
function onPaletteNavigate(page: Exclude<NavPage, 'home'>) {
  paletteOpen.value = false
  PAGE_TOGGLES[page]()
}
function onPaletteGoHome() {
  paletteOpen.value = false
  goHome()
}
function onPaletteActivateSession(id: string) {
  paletteOpen.value = false
  activateTerminal(id)
}
function onPaletteConnect(connId: string) {
  paletteOpen.value = false
  handleRmConnect(connId)
}

// ── 标签条增强：滚轮横滚 + 拖拽排序 ──
// tabs-scroll 的滚动条是 display:none 的，滚轮 delta 默认不产生横向位移，这里手工转接
function onTabsWheel(e: WheelEvent): void {
  const el = e.currentTarget as HTMLElement
  el.scrollLeft += e.deltaY + e.deltaX
}

const dragTabId = ref('')
function onTabDragStart(id: string, e: DragEvent): void {
  dragTabId.value = id
  if (e.dataTransfer) {
    e.dataTransfer.setData('text/plain', id)
    e.dataTransfer.effectAllowed = 'move'
  }
}
function onTabDrop(id: string, e: DragEvent): void {
  e.preventDefault()
  if (dragTabId.value && dragTabId.value !== id) {
    store.reorderSessions(dragTabId.value, id)
  }
  dragTabId.value = ''
}

/** ARIA tabs 的键盘约定：左右箭头在标签间移动并激活，Home/End 跳首尾 */
function onTabsKeydown(e: KeyboardEvent): void {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return
  const tabs = Array.from(
    (e.currentTarget as HTMLElement).querySelectorAll<HTMLElement>('[role="tab"]'),
  )
  const current = tabs.indexOf(document.activeElement as HTMLElement)
  if (current === -1) return
  let next = current
  if (e.key === 'ArrowLeft') next = (current - 1 + tabs.length) % tabs.length
  else if (e.key === 'ArrowRight') next = (current + 1) % tabs.length
  else if (e.key === 'Home') next = 0
  else next = tabs.length - 1
  e.preventDefault()
  const target = tabs[next]
  nextTick(() => { target.focus() })
  const id = store.sessions[next]?.id
  if (id) activateTerminal(id)
}

// ── sticky-visited 页面挂载闸门（配合上方 defineAsyncComponent）──
type PageKey = typeof activeNavPage.value
const visitedPages = ref<Partial<Record<PageKey, boolean>>>({})
// immediate：恢复场景下 activeNavPage 可能已不是 home，首帧即放行该页挂载
watch(activeNavPage, (p) => { if (p !== 'home') visitedPages.value[p] = true }, { immediate: true })
const pageMounted = (p: PageKey): boolean => !!visitedPages.value[p]

// 标签右键菜单（内部注册全局 click 关闭监听）
const { tabCtxMenu, showTabContextMenu } = useTabContextMenu()

// 标签菜单动作桥接：连接菜单状态 → store 方法
/** 标签右键菜单动作 —— 与 stores/ssh.ts handleTabContextAction 认同一组字面量，
 *  裸 string 会让模板里的拼写错误静默落入 store 的 switch 之外（什么都不发生）。 */
type TabCtxAction = 'duplicate' | 'closeCurrent' | 'closeLeft' | 'closeRight' | 'closeAll'
function handleTabCtxAction(action: TabCtxAction) {
  const targetId = tabCtxMenu.value.targetId
  tabCtxMenu.value.visible = false
  // 运行中批量关闭也不许波及 AI 专属 tab（closeAll / closeLeft / closeRight 都可能带上它）
  if (action !== 'duplicate' && agent.isRunning && ctxCloseHitsAi(action, targetId)) {
    toast.warning('AI 正在使用这条连接')
    return
  }
  store.handleTabContextAction(action, targetId)
}

onMounted(() => {
  store.init()
  // 隧道状态订阅全局存活（不挂在 TunnelView 上）：规则列表 + 运行状态推送
  // 在应用会话内持续更新，切到隧道页时数据已就绪
  void useTunnelStore().init()
  // 网关会话的订阅同样挂在这里（组件常驻）：网关卡片已并入远程管理页的 TLS 网关分段，
  // 「在线」徽标不能只在那个分段挂载后才活着
  void useAccessStore().init()
})

// 暴露方法给父组件（TitleBar 事件）
defineExpose({
  goHome,
  homeTabActive,
  terminalVisible,
  showTerminal,
  toggleSftp,
  toggleAudit,
  toggleSchedules,
  toggleDashboard,
  toggleTunnels,
  toggleDocker,
  toggleK8s,
  toggleGit,
  toggleBot,
  toggleKnowledge,
  toggleKnowledgeGraph,
  openSettings,
  activeNavPage,
})
</script>

<style scoped src="./ssh-view.css"></style>
