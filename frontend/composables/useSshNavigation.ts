// useSshNavigation.ts — 页面导航 + 终端生命周期 + 首页标签态 + 模态框 + 远程连接
import { ref, computed, watch, onUnmounted } from 'vue'
import { useSSHStore, type SSHConnection } from '@/stores/ssh'
import { useServerMonitorStore } from '@/stores/server-monitor'
import { useSftpStore } from '@/stores/sftp'
import { useToastStore } from '@/stores/toast'
import { toFriendlyMessage, unwrapIpcErrorEnvelope } from '@/api/client'
import { extractSSHError, isRetryable } from '@/types/ssh-error-types'
import { logError } from '@/utils/logger'
import { DEFAULT_LOCAL_SHELL } from '@/stores/exec-target'

/** 本地终端列表常量（供标签条 ＋ 菜单渲染，动作仍走本文件的 openLocalShell） */
export const LOCAL_SHELLS = ['PowerShell', 'CMD', 'Git Bash', 'WSL']

/**
 * 独立功能页的唯一清单。此前 TitleBar 的 activePage prop 手抄了同一份联合类型，
 * 加一页（Docker 就是最近一次）得同时改两处 —— 漏一处的表现是图标永远不亮，
 * 类型检查却过得去（多出来的字面量只是没人传）。现在两处共用这一个源头。
 */
export type NavPage =
  'home' | 'remote-mgr' | 'sftp' | 'audit' | 'schedules' | 'dashboard' | 'tunnels' | 'docker' | 'k8s' | 'git' | 'bot' | 'knowledge' | 'knowledge-graph'

/**
 * 标题条可高亮的页键（ARCH-008 收口）：独立页 + 首页任务台。
 * 'home' 表示当前无标题条高亮项（首页态由标签条自己点亮，任务台未在前台）。
 * App.vue 与 TitleBar.vue 必须共用这一份 —— 此前 App 内联手抄第二份联合，
 * 加一页两处都要改，漏一处的表现是图标永远不亮。
 */
export type TitlebarPage = Exclude<NavPage, 'home'> | 'ai' | 'terminal' | 'home'

/** 远程连接防抖间隔 */
const CONNECT_DEBOUNCE_MS = 2000

export function useSshNavigation(
  focusActiveTerminal: () => void,
  terminalRefs: Record<string, { focus?: () => void }>,
) {
  const store = useSSHStore()
  const sftpStore = useSftpStore()
  const monitorStore = useServerMonitorStore()
  const toast = useToastStore()

  // ─── 布局状态 ───
  /**
   * 首页是否处于活动态。首页现在是标签条第一个、不可关闭的标签，而实现上仍是
   * 一个盖在 term-content 之上的浮层：终端实例必须一直挂载（xterm 一卸载 buffer
   * 就没了），所以"看不见"只能靠这个标志表达。
   * 标签该不该点亮看 homeTabActive —— 独立页面盖上来时它仍为 true。
   */
  const showHome = ref(true)
  const activeNavPage = ref<NavPage>('home')
  const showModal = ref(false)
  const editingConnection = ref<SSHConnection | undefined>(undefined)

  /** 首页标签的点亮判定：独立页面（远程管理/SFTP/…）盖在上面时不该亮 */
  const homeTabActive = computed(() => showHome.value && activeNavPage.value === 'home')

  // ─── 运行记录（2026-10：执行过程归运维轨迹，AI 界面只留对话与审批） ───
  /**
   * 运行视图曾短暂作为第三态（首页 / 运行 / 终端）：打开时把 showHome 关掉、整屏
   * 换成运行过程。现在执行记录在运维轨迹页按 run 回放，消息上只留一个带 run_id
   * 的跳转，所以这里**没有 run 这一屏**：首页在不在，就只看 showHome。
   * 终端实例照样不能卸载 —— 任务台仍是盖在 term-content 之上的浮层，
   * "看不见"只能靠 showHome 表达。
   */
  const terminalVisible = computed(() => !showHome.value)

  /** 轨迹页的一次进入：带 run 号 = 消息直达；空 run 号 = 从 tab 正常进入（清掉直达筛选） */
  const auditEntry = ref<{ runId: string; seq: number } | null>(null)

  function openTrace(runId: string): void {
    auditEntry.value = { runId, seq: (auditEntry.value?.seq ?? 0) + 1 }
    showHome.value = true
    activeNavPage.value = 'audit'
  }

  // 快捷命令条只在终端态出现（故事 23）：首页与独立页面都不占那 30px
  const showCommandBar = computed(() =>
    store.activeSessionId !== '' && terminalVisible.value && activeNavPage.value === 'home'
  )

  // 延迟聚焦定时器 ID 列表，组件卸载时清理
  const focusTimers: ReturnType<typeof setTimeout>[] = []

  // ─── 页面切换 ───
  function goHome() {
    showHome.value = true
    activeNavPage.value = 'home'
  }

  /**
   * 独立页的统一开合。此前 remote-mgr / audit / schedules / dashboard / tunnels /
   * docker 各抄一份完全相同的九行，只差页名 —— 于是「切到独立页要收起什么」
   * 这类口径一旦改动就得同时改六处，漏一处就是页面之间行为不一致（新增第 7 页时
   * 照着第 6 份抄，抄的是它的偏差）。判据只留这一处。
   */
  function togglePage(page: Exclude<NavPage, 'home'>): void {
    if (activeNavPage.value === page) {
      goHome()
      return
    }
    showHome.value = true
    activeNavPage.value = page
  }

  function activateTerminal(sessionId: string) {
    showHome.value = false
    activeNavPage.value = 'home'
    store.switchSession(sessionId)
    // 等待 Vue 切换渲染后，让终端获取焦点，用户可立即输入
    // C28 修复：定时器触发后自摘除，focusTimers 数组不再无界增长
    const tid = setTimeout(() => {
      const i = focusTimers.indexOf(tid)
      if (i !== -1) focusTimers.splice(i, 1)
      focusActiveTerminal()
    }, 50)
    focusTimers.push(tid)
  }

  /**
   * 顶栏「终端」入口：有会话则回到活动会话 / 第一个会话；
   * 零会话时落到远程管理页（没有可恢复的终端，连接列表就是终端的默认页）。
   */
  function showTerminal() {
    const target = store.activeSessionId || store.sessions[0]?.id
    if (!target) {
      showHome.value = true
      activeNavPage.value = 'remote-mgr'
      return
    }
    activateTerminal(target)
  }

  const toggleRemoteManager = (): void => togglePage('remote-mgr')

  /** SFTP 页的开合同 togglePage，之后再多做一步「复用活动远程会话把 SFTP 拉起来」 */
  async function toggleSftp(): Promise<void> {
    const leaving = activeNavPage.value === 'sftp'
    togglePage('sftp')
    if (leaving) return

    // 已有 SFTP 连接时无需重复连接
    if (sftpStore.online) return

    // 检测当前活动终端是否为远程会话，是则复用其 SSH 连接打开 SFTP
    const activeId = store.activeSessionId
    if (!activeId) return
    const activeSession = store.sessions.find(s => s.id === activeId)
    if (!activeSession || activeSession.type !== 'remote') return

    try {
      await sftpStore.connectFromTerminal(
        activeSession.id,
        activeSession.name,
        activeSession.shell,
      )
      toast.success(`SFTP 已连接: ${activeSession.name}`)
    } catch (err) {
      toast.error(toFriendlyMessage(err, 'SFTP 连接失败，请手动连接'))
    }
  }

  /**
   * SFTP 右键「在此打开终端」：跳回终端视图，把落点目录定到右键选中的路径。
   *
   * 远端优先复用既有会话：SFTP 页本身就是从某条终端会话借来的（connectFromTerminal）
   * 时，那条会话就是用户眼中的「当前终端」，直接切过去并 cd；否则找同连接已开的
   * 远程会话；两条都没有才新建 SSH 连接（走 connectRemote 的防抖/loading/错误口径）。
   * 本地侧 PTY 原生支持 cwd，新开一条落在该目录的终端即可（与 Git 面板「打开终端」同口径）——
   * 本地 shell 命令语法各异（PowerShell/CMD/bash），不能像远端那样往任意会话写 cd。
   */
  async function openTerminalAt(side: 'local' | 'remote', path: string): Promise<void> {
    const target = (path || '').trim()
    if (!target) return

    if (side === 'local') {
      try {
        await store.createLocalTerminal(DEFAULT_LOCAL_SHELL, target)
        // 与 openLocalShell 同口径：独立导航页是盖在 term-content 上的浮层，只收 showHome 不够
        activeNavPage.value = 'home'
        showHome.value = false
      } catch (err) {
        logError('openTerminalAt', 'Failed:', err)
        toast.error(toFriendlyMessage(err, '打开终端失败'))
      }
      return
    }

    // 1. SFTP 借用的那条终端会话（sshSessionId 就在 sessions 里）——最贴近「当前终端」
    const reused = store.sessions.find(s => s.id === sftpStore.sshSessionId && s.type === 'remote')
    // 2. 同一连接已开着的远程会话
    const sameConn = reused ?? store.sessions.find(s =>
      s.type === 'remote' && !!s.connectionId && s.connectionId === sftpStore.activeConnectionId,
    )
    if (sameConn) {
      activateTerminal(sameConn.id)
      store.cdRemote(sameConn.id, target)
      return
    }

    // 3. 都没开过：按 SFTP 归属连接新建一条终端会话，建成即 cd
    const conn = store.connections.find(c => c.id === sftpStore.activeConnectionId)
    if (!conn) {
      toast.error('找不到该主机的连接配置，请先在远程管理里重新添加')
      return
    }
    const newId = await connectRemote(conn)
    if (!newId) return // 防抖拦截或连接失败：connectRemote 已提示过，这里不重复打扰
    store.cdRemote(newId, target)
  }

  /** 轨迹 tab：进入时视为全新浏览，把上一次直达留下的 run 号清掉 */
  function toggleAudit(): void {
    if (activeNavPage.value !== 'audit') {
      auditEntry.value = { runId: '', seq: (auditEntry.value?.seq ?? 0) + 1 }
    }
    togglePage('audit')
  }
  const toggleSchedules = (): void => togglePage('schedules')
  const toggleDashboard = (): void => togglePage('dashboard')
  const toggleTunnels = (): void => togglePage('tunnels')
  const toggleDocker = (): void => togglePage('docker')
  const toggleK8s = (): void => togglePage('k8s')
  const toggleGit = (): void => togglePage('git')
  const toggleBot = (): void => togglePage('bot')
  const toggleKnowledge = (): void => togglePage('knowledge')
  const toggleKnowledgeGraph = (): void => togglePage('knowledge-graph')

  // 「安全接入」已并入远程管理页（RemoteManager 的 TLS 网关分段），不再有独立导航页

  // ─── 本地终端 ───
  async function openLocalShell(shellName: string) {
    try {
      await store.createLocalTerminal(shellName)
      // 与 connectRemote 同口径：远程管理是盖在 term-content 上的绝对定位页，
      // 只收 showHome 不够，从管理页新建的终端会被管理页自己挡住。
      activeNavPage.value = 'home'
      showHome.value = false
    } catch (err) {
      logError('openLocalShell', 'Failed:', shellName, err)
      toast.error(toFriendlyMessage(err, `${shellName} 打开失败`))
    }
  }

  // 本地终端“启动即退出”判定阈值（毫秒）：进程刚 spawn 成功不久就退出，
  // 基本可断定是启动阶段失败（如 WSL 无发行版、pwsh/powershell 路径不可执行），
  // 此时不该静默移除会话，而应提示用户。
  const LOCAL_STARTUP_CRASH_MS = 2500

  // 各本地 shell 启动失败时的友好排查提示
  const LOCAL_SHELL_HINTS: Record<string, string> = {
    PowerShell: '请确认已安装 Windows PowerShell / PowerShell 7 (pwsh)，且路径可执行。',
    WSL: '请确认已通过 wsl --install 安装 WSL，并已安装至少一个发行版（wsl -l -v 可查看）。',
    'Git Bash': '请确认已安装 Git，且 Git Bash 可正常启动。',
    CMD: '',
  }

  function handleLocalExit(id: string, exitCode: number) {
    // 启动即退出（非零退出码 + 存活时间极短）：多半是终端打开即失败，给出友好提示。
    // 某些失败会带 0 退出码（如 WSL 未装发行版时 wsl.exe 可能以 0 退出），此时用更严的
    // 1s 阈值兜底（正常 `exit` 关闭不会在 1 秒内完成打开→输入→退出全流程）。
    const session = store.sessions.find(s => s.id === id)
    const age = (session && session.createdAt) ? Date.now() - session.createdAt : Number.POSITIVE_INFINITY
    const crashThresholdMs = exitCode !== 0 ? LOCAL_STARTUP_CRASH_MS : 1000
    if (age < crashThresholdMs) {
      const hint = LOCAL_SHELL_HINTS[session?.shell || ''] || ''
      const shellName = session?.shell || '终端'
      toast.error(
        exitCode !== 0
          ? `「${shellName}」打开失败（进程已退出，退出码 ${exitCode}）。${hint}`
          : `「${shellName}」打开异常（进程启动后立即退出）。${hint}`
      )
    }
    store.removeSession(id)
  }

  // ─── 远程连接 ───
  // 修复：按连接 ID 分别记录最后连接时间，避免不同服务器之间的防抖互相影响
  const lastConnectAtById: Record<string, number> = {}
  // 新增连接 loading 状态：显示转圈圈提示
  const connecting = ref(false)
  const pendingConnId = ref('')

  /**
   * 复位连接 loading：仅当状态仍归属本次连接时才清。
   * 另一次连接（pendingConnId 已指向它）在途时，本次的 finally 不得越权清除，
   * 否则「A 结束」会让仍在连接的 B 失去转圈，B 所在行重新可点导致重复会话。
   */
  function releaseConnectLock(connId: string): void {
    if (pendingConnId.value && pendingConnId.value !== connId) return
    connecting.value = false
    pendingConnId.value = ''
  }

  async function connectRemote(conn: SSHConnection) {
    // S4-05 修复：进入即判「本连接是否已有一笔在途」。防抖只是 2s 时间窗，
    // 挡不住握手/认证慢的主机（readyTimeout 默认 15s）——Quick Start 卡片不渲染
    // connecting 态、等待期毫无反馈，>2s 的第二次点击会真开第二条会话
    // （store.connectRemote 两次都 push，MAX_SESSIONS=20 也挡不住 2 条）。
    // pendingConnId 就是「哪笔连接在途」的唯一事实源，此前只在 releaseConnectLock
    // 里被读，入口根本没看过。同一判据顺带修掉 releaseConnectLock 的后半边：
    // debounce 分支过去会对自己这一笔在途的锁放行（pendingConnId===conn.id 时
    // 清掉 connecting/pending），仍在连接的那一行重新可点。
    if (pendingConnId.value === conn.id) {
      toast.info('该主机正在连接中，请稍候')
      return
    }
    const now = Date.now()
    const lastConnectAt = lastConnectAtById[conn.id] || 0
    if (now - lastConnectAt < CONNECT_DEBOUNCE_MS) {
      toast.info('连接请求过于频繁，请稍候')
      // debounce 路径也要重置 connecting 状态，避免 loading 永远不消失
      releaseConnectLock(conn.id)
      return
    }
    lastConnectAtById[conn.id] = now
    // loading 由本函数统一持有：＋ 菜单与失败「重试」按钮过去直接调用本
    // 函数而不经过 handleRmConnect，既没有转圈反馈，finally 又会清掉同期
    // 另一次连接的状态
    connecting.value = true
    pendingConnId.value = conn.id

    let newSessionId = ''
    try {
      newSessionId = await store.connectRemote(conn.id, 80, 24)
      // 与 activateTerminal 同口径：只收 showHome 不够，导航页是盖在 term-content
      // 之上的绝对定位浮层（SshView.vue .rm-page z-index:10）。从 Remote Manager
      // 列表点连接时浮层不消失，新终端已经在跑却被自己来的那一页挡住。
      showHome.value = false
      activeNavPage.value = 'home'
      // 等待 Vue 渲染 RemoteTerminal 组件后，让终端获取焦点
      // C28 修复：定时器触发后自摘除
      const tid = setTimeout(() => {
        const i = focusTimers.indexOf(tid)
        if (i !== -1) focusTimers.splice(i, 1)
        focusActiveTerminal()
      }, 100)
      focusTimers.push(tid)
    } catch (err) {
      logError('useSshNavigation', 'connectRemote failed:', err)
      // 失败即解除防抖：时间戳在发起前就写入了，而下方 toast 的「重试」按钮直接
      // 回调本函数 —— 秒级失败（拒绝连接/认证错误）时重试会撞进防抖窗口，
      // 只弹「连接请求过于频繁」，重试按钮形同虚设
      delete lastConnectAtById[conn.id]
      // v2 改进：结构化错误优先提取 SSHErrorTransport，带详情与重试按钮
      const sshTransport = extractSSHError(err)
      const friendlyMsg = toFriendlyMessage(err, 'SSH 连接失败')
      // S0-24：detail 与原始 message 属开发态诊断 —— transport 的字段契约写的就是
      // 「开发模式才显示给终端用户」，而此前这里没有任何门控：getaddrinfo /
      // Cannot parse privateKey 连同 Electron 信封（含内部通道名）一起进了可见区。
      const rawMsg = err instanceof Error ? unwrapIpcErrorEnvelope(err.message) : ''
      const details = import.meta.env.DEV
        ? sshTransport?.detail || (rawMsg && rawMsg !== friendlyMsg ? rawMsg : undefined)
        : undefined
      const actions = (sshTransport && isRetryable(sshTransport.code))
        ? [{ label: '重试', onClick: () => connectRemote(conn) }]
        : undefined
      toast.error(friendlyMsg, 8000, { details, actions })
    } finally {
      releaseConnectLock(conn.id)
    }
    // 新会话 id 回给调用方（SFTP 落点终端要用它写 cd）；失败/防抖路径为 ''
    return newSessionId
  }

  // RemoteManager 触发的连接
  function handleRmConnect(connId: string) {
    const conn = store.connections.find(c => c.id === connId)
    if (!conn) {
      logError('useSshNavigation', 'connection not found:', connId)
      toast.error('连接配置不存在')
      return
    }
    // connecting/pendingConnId 由 connectRemote 在首个 await 前同步置位，
    // 同一 tick 内即可渲染转圈
    void connectRemote(conn)
  }

  function handleRemoteClose(id: string) {
    store.removeSession(id)
  }

  // ─── 连接管理模态框 ───
  function editConnection(conn: SSHConnection) {
    editingConnection.value = { ...conn }
    showModal.value = true
  }

  function closeModal() {
    showModal.value = false
    editingConnection.value = undefined
  }

  async function handleSaved({ savedId, connectNow }: { savedId: string; connectNow: boolean }) {
    closeModal()
    if (connectNow) {
      const conn = store.connections.find(c => c.id === savedId)
      if (conn) await connectRemote(conn)
    }
  }

  // ─── 终端引用清理 + 自动回首页 ───
  // 当所有会话关闭时自动回到 Home，同时清理 terminalRefs 防止内存泄漏
  // M6 修复：watch id 数组而非 length，避免同一 tick 内关旧开新（长度不变）导致 terminalRefs 不清理
  watch(() => store.sessions.map(s => s.id), (ids) => {
    const activeIds = new Set(ids)
    for (const id of Object.keys(terminalRefs)) {
      if (!activeIds.has(id)) {
        delete terminalRefs[id]
      }
    }
  })
  // 独立 watch length 用于自动回首页（length 降为 0 时触发）
  watch(() => store.sessions.length, (len) => {
    if (len === 0) {
      goHome()
    }
  })

  // ─── 实时监控轮询生命周期（B 阶段） ───
  // 单一事实来源：monitoredTarget 同时依赖 sessions 与 activeSessionId，
  // 覆盖「切到远程会话 → start」「切到本地/会话全关 → stop」「关闭会话后校正目标」
  // 三种场景。监控数据在 store 层存活，视图切换不中断。
  const monitoredTarget = computed(() => {
    const remotes = store.sessions.filter(s => s.type === 'remote')
    if (!remotes.length) return ''
    const active = remotes.find(s => s.id === store.activeSessionId)
    return (active || remotes[0]).id
  })
  watch(monitoredTarget, (target) => {
    if (!target) {
      monitorStore.stop()
      return
    }
    if (monitorStore.polling && monitorStore.current?.sshId === target) return
    monitorStore.start(target)
  }, { immediate: true })

  // 组件卸载时清理延迟聚焦定时器
  onUnmounted(() => {
    focusTimers.forEach(t => clearTimeout(t))
  })

  return {
    showHome,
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
  }
}
