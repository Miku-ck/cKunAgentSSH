/**
 * agent store SSE 事件回填测试
 *
 * 覆盖 _handleEvent 的两处历史缺陷（本轮修复，防回归）：
 * - tool_call_result 用 `!t.result` 判"未回填"：shell_exec 执行无输出命令时
 *   result 就是空串，空串条目被当成未回填 → 后来的结果盖到它头上（张冠李戴）。
 * - clarification_done 的 800ms 延时清理无条件置 null：期间若已开新 run 并弹出
 *   新向导，新向导会被一起抹掉，用户再也答不了题。
 * 另验证 tool_call_id 优先配对（同名多调用时唯一可靠的归属依据）。
 *
 * 只驱动事件入口（streamAgentRun 被 mock），不触碰网络与真实终端。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'

interface RunHandlers {
  onEvent: (e: unknown) => void
  onError: (e: string) => void
  onDone: () => void
}

const runs: RunHandlers[] = []

vi.mock('@/api/client', () => ({
  streamAgentRun: (opts: RunHandlers) => {
    runs.push(opts)
    return () => {}
  },
  agentApi: {
    denyCommand: vi.fn(async () => ({ ok: true })),
    grantPermission: vi.fn(async () => ({ ok: true })),
    submitClarification: vi.fn(async () => ({ run_id: '', status: 'ok', steps: 0 })),
    cancelRun: vi.fn(async () => ({ run_id: '', status: 'cancelled', cancelled: true })),
    releaseRunPermissions: vi.fn(async () => ({ ok: true })),
  },
  postToolResult: vi.fn(async () => ({})),
}))

vi.mock('@/stores/ssh', () => ({
  useSSHStore: () => ({ sessions: [], currentSessionId: '', activeSession: null }),
}))

const { useAgentStore } = await import('@/stores/agent')
const { agentApi } = await import('@/api/client')
const { useToastStore } = await import('@/stores/toast')
// 档位表是纯函数（无 store 依赖），可以直接静态导入
import { grantScopesForRisk } from '@/utils/approval-scopes'

/** 只暴露测试需要的 mock 面（denyCommand 在工厂里已是 vi.fn） */
const denyMock = agentApi.denyCommand as unknown as ReturnType<typeof vi.fn>

/** 起一次 run，返回该 run 的事件注入器（句柄即时捕获，不受后续 run 影响） */
function startRun() {
  const store = useAgentStore()
  store.runAgent({ task: 't', conversationId: 'c1', modelId: 'm1' })
  const handlers = runs[runs.length - 1]
  expect(handlers).toBeTruthy()
  return { store, push: (e: unknown) => handlers.onEvent(e) }
}

describe('tool_call_result 回填匹配', () => {
  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
  })

  it('已回填的空串条目不会被后续结果改写', () => {
    const { store, push } = startRun()
    push({ type: 'state', state: 'acting', iteration: 0, run_id: 'r1' })
    push({ type: 'tool_call_start', tool: 'shell_exec', args: { command: 'touch /tmp/a' }, iteration: 0, tool_call_id: 'c1' })
    // 无输出命令：result 就是空串 —— 曾经被当成"未回填"
    push({ type: 'tool_call_result', tool: 'shell_exec', result: '', success: true, iteration: 0, tool_call_id: 'c1' })
    // 无配对条目的游离结果（如同迭代被拦截器补发的结果）：只能丢弃，不能盖到 c1 上
    push({ type: 'tool_call_result', tool: 'shell_exec', result: 'stray', success: false, iteration: 0 })

    expect(store.toolCalls).toHaveLength(1)
    expect(store.toolCalls[0].result).toBe('')
    expect(store.toolCalls[0].success).toBe(true)
  })

  it('事件缺 result 字段时也记为已回填（空串），不招来后来的结果', () => {
    const { store, push } = startRun()
    push({ type: 'state', state: 'acting', iteration: 0, run_id: 'r3' })
    push({ type: 'tool_call_start', tool: 'shell_exec', args: {}, iteration: 0, tool_call_id: 'c1' })
    push({ type: 'tool_call_result', tool: 'shell_exec', success: true, iteration: 0, tool_call_id: 'c1' })
    expect(store.toolCalls[0].result).toBe('')

    push({ type: 'tool_call_result', tool: 'shell_exec', result: 'stray', success: false, iteration: 0 })
    expect(store.toolCalls[0].result).toBe('')
  })

  it('优先按 tool_call_id 配对（同名多调用的归属契约）', () => {
    const { store, push } = startRun()
    push({ type: 'state', state: 'acting', iteration: 0, run_id: 'r2' })
    push({ type: 'tool_call_start', tool: 'file_write', args: { path: '/a' }, iteration: 0, tool_call_id: 'call-a' })
    push({ type: 'tool_call_start', tool: 'file_write', args: { path: '/b' }, iteration: 0, tool_call_id: 'call-b' })
    // 结果到达顺序与 start 顺序相反：只能靠 id 对齐，不能依赖名称 + 反向搜索的运气
    push({ type: 'tool_call_result', tool: 'file_write', result: 'ok-b', success: true, tool_call_id: 'call-b' })
    push({ type: 'tool_call_result', tool: 'file_write', result: 'ok-a', success: true, tool_call_id: 'call-a' })

    expect(store.toolCalls.map(t => [t.args.path, t.result])).toEqual([
      ['/a', 'ok-a'],
      ['/b', 'ok-b'],
    ])
  })
})

describe('clarification_done 延时清理', () => {
  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  function wizard(runId: string) {
    return {
      type: 'clarification_needed',
      run_id: runId,
      tool: 'shell_exec',
      tool_call_id: `tc-${runId}`,
      args: {},
      reason: '命令含通配符',
      question: '确认目标文件？',
      options: [{ id: 'a', label: 'A' }],
      current_step: 0,
      total_steps: 1,
    }
  }

  it('旧 run 的延时清理不会抹掉新 run 的向导', async () => {
    const { store, push } = startRun()
    push(wizard('r-first'))
    expect(store.clarificationWizard?.runId).toBe('r-first')

    push({ type: 'clarification_done', run_id: 'r-first' })
    expect(store.clarificationWizard?.submitted).toBe(true)

    // done 的 800ms 关闭定时器还在跑时，用户已经开新 run 并再次弹卡
    const second = startRun()
    second.push(wizard('r-second'))
    vi.advanceTimersByTime(1000)
    await nextTick()

    expect(store.clarificationWizard?.runId).toBe('r-second')
  })

  it('没有新向导时 done 正常关闭', () => {
    const { store, push } = startRun()
    push(wizard('r1'))
    push({ type: 'clarification_done', run_id: 'r1' })
    vi.advanceTimersByTime(900)
    expect(store.clarificationWizard).toBeNull()
  })

  it('超时关闭（expired）必须提示答案未送达', () => {
    const { store, push } = startRun()
    const toast = useToastStore()
    push(wizard('r1'))
    const before = toast.items.length

    // 后端等满 TTL 后按未答继续：向导同样关闭，但用户的作答没有被采用
    push({ type: 'clarification_done', run_id: 'r1', expired: true })

    expect(store.clarificationWizard?.submitted).toBe(true)
    const added = toast.items.slice(before)
    expect(added.some(t => t.type === 'warning' && t.message.includes('超时'))).toBe(true)
  })

  it('正常作答的 done 不弹超时提示', () => {
    const { store, push } = startRun()
    const toast = useToastStore()
    push(wizard('r1'))
    const before = toast.items.length

    push({ type: 'clarification_done', run_id: 'r1' })

    expect(store.clarificationWizard?.submitted).toBe(true)
    expect(toast.items.slice(before).some(t => t.message.includes('超时'))).toBe(false)
  })

  it('run 收尾（done）时未作答的向导一起关掉', () => {
    const { store, push } = startRun()
    push(wizard('r1'))
    expect(store.clarificationWizard?.submitted).toBe(false)
    // 用户离席期间模型放弃重试、迭代数耗尽 → 流以 done 收尾。
    // error 分支早就清了向导，done 分支漏清：卡片继续挂着，答完 POST 到
    // 一个后端不再等待的 run_id，clarification_done 永不回来。
    push({ type: 'done', state: 'max_reached', iterations: 3, run_id: 'r1' })
    expect(store.clarificationWizard).toBeNull()
  })

  it('用户中止（abort）时未作答的向导一起关掉', () => {
    const { store, push } = startRun()
    push(wizard('r1'))
    expect(store.clarificationWizard?.submitted).toBe(false)
    // 同 done 分支的坑：中止后 run 已终止，向导继续挂着就是让用户答一张没人收
    // 的题——答完 POST 到已中止的 run_id 永远等不到 clarification_done。
    store.abort()
    expect(store.clarificationWizard).toBeNull()
  })
})

/**
 * 澄清待答期间 UI 必须知道"AI 没有在输出"。
 *
 * 用户报的现象：意图模糊、用户在向导上确认时，AI 看起来还在继续输出。后端
 * driver 的澄清等待闸早已把 run 真正挂住（见 backend/tests/test_clarification_blocking.py
 * 钉的五件事），剩下的一半在前端：run 状态仍是 running，消息流照旧把最后一条
 * temp 消息画成"正在输出"（呼吸点 / 「正在思考」）。awaitingClarification 就是
 * 给 UI 的那句实话 —— 向导开着且未提交，就是"在等人，不在生成"。
 */
describe('澄清待答状态 awaitingClarification', () => {
  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
  })

  function wizardEvent(runId: string) {
    return {
      type: 'clarification_needed',
      run_id: runId,
      tool: 'shell_exec',
      tool_call_id: `tc-${runId}`,
      args: { command: 'rm -rf *' },
      reason: '命令含通配符',
      question: '确认目标文件？',
      options: [{ id: 'a', label: 'A' }],
      current_step: 0,
      total_steps: 1,
    }
  }

  it('向导弹出后为真；提交关闭后回落为假', () => {
    const { store, push } = startRun()
    expect(store.awaitingClarification).toBe(false)

    push(wizardEvent('r1'))
    expect(store.awaitingClarification).toBe(true)

    // ClarifyingWizard 提交成功后立即 clearClarification（不等 SSE 回执）
    store.clearClarification()
    expect(store.awaitingClarification).toBe(false)
  })

  it('run 收尾（done）后不再算等待 —— 终态出口已清向导', () => {
    const { store, push } = startRun()
    push(wizardEvent('r1'))
    expect(store.awaitingClarification).toBe(true)

    push({ type: 'done', state: 'completed', iterations: 2, run_id: 'r1' })
    expect(store.awaitingClarification).toBe(false)
  })

  it('答案已提交（submitted）的那一瞬不算等待 —— run 随即恢复', () => {
    const { store, push } = startRun()
    push(wizardEvent('r1'))
    push({ type: 'clarification_done', run_id: 'r1' })
    expect(store.clarificationWizard?.submitted).toBe(true)
    expect(store.awaitingClarification).toBe(false)
  })
})

describe('权限卡片决策在途互斥', () => {
  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
    denyMock.mockReset()
    denyMock.mockResolvedValue({ ok: true })
  })

  /** 弹一张命令绑定的授权卡片，返回卡片对象 */
  function addCard(store: ReturnType<typeof useAgentStore>, push: (e: unknown) => void) {
    push({
      type: 'permission_needed',
      tool: 'shell_exec',
      command: 'rm -rf /tmp/x',
      run_id: 'r1',
      risk: 'dangerous',
    })
    const req = store.permissionRequests[0]
    expect(req).toBeTruthy()
    return req
  }

  it('新一轮 run 把上一轮的待放行整批清掉 —— 队列里不会同时躺着两条 run 的卡', () => {
    const { store, push } = startRun()
    addCard(store, push)
    expect(store.pendingPermissions).toHaveLength(1)
    // 故事 14 写的"看出各条来自哪个 run"在单 run 模型下是**恒等**的：_reset() 连着
    // 清 permissionRequests 与 lastRunId。所以归属只在队头说一次，不每张卡印一遍
    // —— 印了就是把同一条 run 号重复 N 次，而 run 号一变这句才会开始承载信息。
    store.runAgent({ task: '换一条', conversationId: 'c1', modelId: 'm1' })
    expect(store.pendingPermissions).toHaveLength(0)
    expect(store.lastRunId).toBe('')
  })

  it('只剩待放行卡片时不挂运行通知区 —— 决策位只有消息流里的内联审批卡', () => {
    const { store, push } = startRun()
    addCard(store, push)
    expect(store.permissionRequests).toHaveLength(1)
    // 审批卡内联在那一轮回答的消息气泡里，首页任务台本身就把消息流摊在眼前；
    // 通知区再为它挂一块容器等于同一件事说两遍。顶栏徽章与首页状态点才是
    // 「有东西在等」的告警信道（useAgentPresence 读 pendingPermissions）。
    expect(store.hasRunNotice).toBe(false)
  })

  it('拒绝请求在途期间卡片置为 settling', async () => {
    const { store, push } = startRun()
    const req = addCard(store, push)
    let release: () => void = () => {}
    denyMock.mockImplementation(
      () => new Promise(r => { release = () => r({ ok: true }) }),
    )

    const pending = store.denyPermission(req.id)
    expect(req.settling).toBe(true)

    release()
    expect(await pending).toBe(true)
    expect(store.permissionRequests).toHaveLength(0)
  })

  it('已有决策在途时拒绝调用被忽略', async () => {
    const { store, push } = startRun()
    const req = addCard(store, push)
    req.settling = true   // 授权请求已发出、尚未返回

    expect(await store.denyPermission(req.id)).toBe(false)
    expect(denyMock).not.toHaveBeenCalled()
  })

  it('拒绝失败后 settling 复位，卡片保留可重试', async () => {
    const { store, push } = startRun()
    const req = addCard(store, push)
    denyMock.mockRejectedValueOnce(new Error('network down'))

    expect(await store.denyPermission(req.id)).toBe(false)
    expect(req.settling).toBe(false)
    expect(store.permissionRequests).toHaveLength(1)

    expect(await store.denyPermission(req.id)).toBe(true)
    expect(denyMock).toHaveBeenCalledTimes(2)
  })

  it('拒绝登记的命令与卡片授权命令同源', async () => {
    const { store, push } = startRun()
    const req = addCard(store, push)
    await store.denyPermission(req.id)
    expect(denyMock).toHaveBeenCalledWith('shell_exec', 'rm -rf /tmp/x', 'r1')
  })
})

describe('新 run 清空上一轮可见终端交付', () => {
  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
  })

  it('上一轮的交付徽章不会串进新一轮面板', () => {
    const { store, push } = startRun()
    push({
      type: 'tool_deliver',
      tool_id: 'td-1',
      command: 'rm -rf /tmp/x',
      session_id: 's1',
      requires_confirm: true,
      run_id: 'r1',
    })
    expect(store.deliveries).toHaveLength(1)

    startRun()
    expect(store.deliveries).toHaveLength(0)
  })

  it('交付事件携带的后果说明透传到交付条目，LLM 补发按 tool_id 回填', () => {
    const { store, push } = startRun()
    push({
      type: 'tool_deliver',
      tool_id: 'td-2',
      command: 'rm /etc/nginx/nginx.conf',
      session_id: 's1',
      requires_confirm: true,
      run_id: 'r1',
      explain: '删除系统关键路径下的文件，可能造成软件损坏。',
      explain_source: 'static',
    })
    expect(store.deliveries[0].explain).toContain('删除系统关键路径')

    // 未知命令族：LLM 解释后补，前端按 tool_id 精确找回交付条目
    push({
      type: 'permission_explain',
      tool: 'shell_exec',
      command: 'mycohortool --run',
      explanation: '运行 mycohortool 工具并输出结果。',
      tool_id: 'td-2',
    })
    expect(store.deliveries[0].explain).toBe('运行 mycohortool 工具并输出结果。')
    expect(store.deliveries[0].explain_source).toBe('llm')
  })

  it('permission_explain 不带 tool_id 时走审批卡回填，不误伤交付条目', () => {
    const { store, push } = startRun()
    push({
      type: 'tool_deliver',
      tool_id: 'td-3',
      command: 'systemctl restart nginx',
      session_id: 's1',
      requires_confirm: true,
      run_id: 'r1',
      explain: '重启 nginx 服务。',
      explain_source: 'static',
    })
    push({
      type: 'permission_needed',
      tool: 'shell_exec',
      command: 'systemctl restart nginx',
      risk: 'dangerous',
      scopes: [{ id: 'once', label: '仅本次' }],
      run_id: 'r1',
    })
    push({
      type: 'permission_explain',
      tool: 'shell_exec',
      command: 'systemctl restart nginx',
      explanation: '重启 nginx 进程，Web 服务会短暂中断。',
    })
    // 审批卡拿到回填，交付条目保留 tool_deliver 自带的静态说明
    expect(store.permissionRequests[0].explain).toBe('重启 nginx 进程，Web 服务会短暂中断。')
    expect(store.deliveries[0].explain).toBe('重启 nginx 服务。')
    expect(store.deliveries[0].explain_source).toBe('static')
  })
})

describe('运行结束时的快照读数', () => {
  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
  })

  it('中止的运行固化为 failed，而不是「已完成」', () => {
    const { store, push } = startRun()
    push({ type: 'tool_call_start', tool: 'shell_exec', args: {}, iteration: 0, tool_call_id: 'c1' })
    store.abort()
    // 原实现只认 status==='failed'，中止后固化的轨迹卡片写「已完成」，
    // 而消息正文是「(已中止)」——同一条消息自相矛盾
    expect(store.snapshot().status).toBe('failed')
  })

  it('迭代耗尽（max_reached）不报「完成」，快照里保留原始终态', () => {
    const { store, push } = startRun()
    // S9-13：done 事件带的是后端原始终态，原分支只列了 failed / human_help，
    // max_reached 落到 else ⇒ 面板与固化记录都说「完成」。
    push({ type: 'done', state: 'max_reached', iterations: 12, run_id: 'r1' })
    expect(store.status).toBe('failed')
    expect(store.snapshot().status).toBe('max_reached')
  })

  it('需要人工介入（human_help）在快照里不再被折成 failed', () => {
    const { store, push } = startRun()
    push({ type: 'done', state: 'human_help', iterations: 4, run_id: 'r1' })
    expect(store.status).toBe('failed')
    // 折叠是「为了兼容两值类型」的产物；类型补全后原样落库，
    // 卡片才分得清「请求人工介入」与「失败」
    expect(store.snapshot().status).toBe('human_help')
  })

  it('human_help_needed 的 suggestion（失败诊断建议）透传到求助卡，缺省存空串', () => {
    const { store, push } = startRun()
    push({ type: 'human_help_needed', reason: '执行通道不可用', suggestion: '检查 SSH 会话后重试' })
    expect(store.humanHelpRequests[0].suggestion).toBe('检查 SSH 会话后重试')
    const h2 = startRun()
    h2.push({ type: 'human_help_needed', reason: '仅低置信度，无诊断' })
    expect(h2.store.humanHelpRequests[0].suggestion).toBe('')
  })

  it('正常完成仍记 completed', () => {
    const { store, push } = startRun()
    push({ type: 'done', state: 'completed', iterations: 2, run_id: 'r1' })
    expect(store.status).toBe('completed')
    expect(store.snapshot().status).toBe('completed')
  })

  it('快照固化文档交付物 artifact，供历史消息渲染下载卡片', () => {
    const { store, push } = startRun()
    const artifact = {
      id: '542e3a6942a8', title: '杭州三日游方案', format: 'md',
      filename: '杭州三日游方案.md', size_bytes: 3955,
      download_url: '/api/documents/542e3a6942a8/download',
    }
    push({ type: 'tool_call_start', tool: 'document_generate', args: {}, iteration: 0, tool_call_id: 'd1' })
    push({
      type: 'tool_call_result', tool: 'document_generate', result: '文档已生成',
      success: true, tool_call_id: 'd1', artifact,
    })
    expect(store.snapshot().toolCalls[0].artifact).toEqual(artifact)
  })

  it('未回填的调用在快照里保持双 undefined（判据留给固化侧收敛）', () => {
    const { store, push } = startRun()
    push({ type: 'tool_call_start', tool: 'shell_exec', args: {}, iteration: 0, tool_call_id: 'c1' })
    const tc = store.snapshot().toolCalls[0]
    // finalizeAgentMessage 按「result/success 都缺失」识别未回写；这里若提前落成
    // 空串或 false，运行中的实时轨迹就会把在途调用显示成失败
    expect(tc.result).toBeUndefined()
    expect(tc.success).toBeUndefined()
  })
})

describe('授权卡片去重只认未处理的卡片', () => {
  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
  })

  const CARD = {
    type: 'permission_needed',
    tool: 'shell_exec',
    command: 'systemctl restart nginx',
    run_id: 'r1',
    risk: 'dangerous',
  }

  it('同一请求在处理中重发时不产生第二张卡（去重仍然生效）', () => {
    const { store, push } = startRun()
    push(CARD)
    push(CARD)
    expect(store.permissionRequests).toHaveLength(1)
  })

  it('已授权后同一命令再次请求会出新卡片 —— 后端执行成功即撤下等待标记', () => {
    const { store, push } = startRun()
    push(CARD)
    store.resolvePermission(store.permissionRequests[0].id, true)

    push(CARD)
    expect(store.permissionRequests).toHaveLength(2)
    const latest = store.permissionRequests[1]
    expect(latest.resolved).toBeFalsy()
    // 老卡片必须留在列表里（面板靠它显示「已授权」），但它不再吞掉新请求
    expect(store.permissionRequests[0].granted).toBe(true)
  })

  it('审批超时后保留在队列打 expired 标，重发复用同一张卡（不再建新卡）', () => {
    const { store, push } = startRun()
    push(CARD)
    push({ type: 'permission_expired', tool: 'shell_exec', command: 'systemctl restart nginx' })
    // 裁决A：到期不删卡、不置 resolved，仅打 expired 标——卡片留在可操作队列，
    // 后端签名仍在等待集，用户点「允许」即可恢复执行
    expect(store.permissionRequests[0].expired).toBe(true)
    expect(store.permissionRequests[0].resolved).toBeFalsy()
    expect(store.pendingPermissions).toHaveLength(1)
    // 超时提示走面板角标，不再往 message 里追加
    expect(store.permissionRequests[0].message).not.toContain('审批超时')

    // 后端到期仍将签名保留在等待集 → 同一命令重发复用该卡，不再重复建卡
    push(CARD)
    expect(store.permissionRequests).toHaveLength(1)

    // expired 卡仍可结算：授权后出队
    store.resolvePermission(store.permissionRequests[0].id, true)
    expect(store.pendingPermissions).toHaveLength(0)
  })

  it('不同命令各自一张卡（批了 A 不放行 B）', () => {
    const { store, push } = startRun()
    push(CARD)
    push({ ...CARD, command: 'systemctl restart sshd' })
    expect(store.permissionRequests).toHaveLength(2)
  })

  it('后果解释只回填到未处理的那张卡', () => {
    const { store, push } = startRun()
    push(CARD)
    store.resolvePermission(store.permissionRequests[0].id, true)
    push(CARD)
    push({
      type: 'permission_explain',
      tool: 'shell_exec',
      command: 'systemctl restart nginx',
      explanation: '重启 nginx 进程',
    })
    expect(store.permissionRequests[0].explain).toBeUndefined()
    expect(store.permissionRequests[1].explain).toBe('重启 nginx 进程')
  })
})

// ── 审批结算下沉到 store（spec 2026-09-29-home-command-panel · 接缝 S3）──
// 授权/拒绝原先写在 AgentRunPanel.vue:77-102 里，首页队列要复用就得整段抄一份：
// 而那段里每一条都是踩出来的口径（命令取 payload 原文、settling 守卫、失败留卡
// 可重试）。抄一份就是第二条会各自漂移的通路，故提进 store 供两处调用。
describe('审批结算 approvePermission', () => {
  const grantMock = agentApi.grantPermission as unknown as ReturnType<typeof vi.fn>

  function pendingCard() {
    const h = startRun()
    h.push({
      type: 'permission_needed',
      tool: 'shell_exec',
      command: 'nginx -s reload',
      args: { command: 'nginx -s reload' },
      risk: 'dangerous',
      reversible: false,
      run_id: 'r1',
    })
    const req = h.store.permissionRequests[0]
    expect(req).toBeTruthy()
    return { ...h, req }
  }

  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
    grantMock.mockClear()
  })

  it('回传 run_id 与会话 id，命令取 payload 原文而非 args.command', async () => {
    const { store, req } = pendingCard()
    await store.approvePermission(req.id, 'once')
    expect(grantMock).toHaveBeenCalledWith(
      'shell_exec', 'once', 'nginx -s reload', 'r1', req.conversationId)
  })

  it('成功后卡片保留在数组里（面板要显示「已授权」），但离开待审批队列', async () => {
    const { store, req } = pendingCard()
    await store.approvePermission(req.id, 'once')
    expect(store.permissionRequests).toHaveLength(1)
    expect(req.resolved).toBe(true)
    expect(req.granted).toBe(true)
    expect(store.pendingPermissions).toHaveLength(0)
  })

  it('结算中或已结算的卡片不再重复发授权请求', async () => {
    const { store, req } = pendingCard()
    req.settling = true
    await store.approvePermission(req.id, 'once')
    expect(grantMock).not.toHaveBeenCalled()

    req.settling = false
    req.resolved = true
    await store.approvePermission(req.id, 'once')
    expect(grantMock).not.toHaveBeenCalled()
  })

  it('后端授权失败时卡片留在待审批队列、settling 复位以便重试', async () => {
    const { store, req } = pendingCard()
    grantMock.mockRejectedValueOnce(new Error('500'))
    await store.approvePermission(req.id, 'once')
    expect(req.resolved).toBeFalsy()
    expect(req.settling).toBe(false)
    expect(store.pendingPermissions).toHaveLength(1)
  })

  it('队列里多张卡时只结算指定的那一张', async () => {
    const { store, push, req } = pendingCard()
    push({ type: 'permission_needed', tool: 'file_write', command: '/etc/hosts', risk: 'dangerous', run_id: 'r1' })
    expect(store.pendingPermissions).toHaveLength(2)

    await store.approvePermission(req.id, 'once')
    const other = store.permissionRequests.find(r => r.id !== req.id)
    expect(req.resolved).toBe(true)
    expect(other?.resolved).toBeFalsy()
    expect(store.pendingPermissions).toHaveLength(1)
  })

  it('重复点击是 skipped、后端失败才是 failed —— 调用方据此决定要不要弹错', async () => {
    const { store, req, push } = pendingCard()
    expect(await store.approvePermission(req.id, 'once')).toBe('granted')
    // 同一张卡再点一次：已结算，静默跳过而非报「授权失败」
    expect(await store.approvePermission(req.id, 'once')).toBe('skipped')

    push({ type: 'permission_needed', tool: 'shell_exec', command: 'systemctl restart nginx', risk: 'dangerous', run_id: 'r1' })
    grantMock.mockRejectedValueOnce(new Error('500'))
    expect(await store.approvePermission(store.pendingPermissions[0].id, 'once')).toBe('failed')
  })
})

describe('风险等级缺失时不得替用户判成宽松档', () => {
  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
    denyMock.mockResolvedValue({ ok: true })
  })

  it('事件没带 risk → 卡片按「后端没说过」处理，档位回落到 fail-closed', () => {
    const { store, push } = startRun()
    // telemetry.to_sse_dict 对缺字段发的是**空串**（`payload.get("risk", "")`），
    // 所以线上真实形态就是 risk:''。曾写成 `event.risk || 'moderate'`：空串被换成
    // 中风险档、卡片多出「本会话允许」—— 正是 approval-scopes 头部写明的"假承诺"
    // （后端对 dangerous 刻意忽略 session 缓存，按钮点了也不兑现）。
    push({ type: 'permission_needed', tool: 'shell_exec', command: 'kill -9 1234', risk: '', run_id: 'r1' })
    const req = store.permissionRequests[0]
    expect(req).toBeTruthy()
    expect(req.risk).toBe('')
    expect(grantScopesForRisk(req.risk)).toEqual(['once', 'always'])
  })

  it('显式 moderate 仍给 session 档（上一条不是一刀切掉档位）', () => {
    const { store, push } = startRun()
    push({ type: 'permission_needed', tool: 'service_manage', command: '', risk: 'moderate', run_id: 'r1' })
    const req = store.permissionRequests[0]
    expect(req.risk).toBe('moderate')
    expect(grantScopesForRisk(req.risk)).toEqual(['once', 'session', 'always'])
  })
})

describe('整程计时与每步耗时', () => {
  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
  })

  it('runAgent 记下整程起点，固化快照的 duration 口径不变', () => {
    const nowSpy = vi.spyOn(Date, 'now').mockReturnValue(1_000)
    const { store } = startRun()
    nowSpy.mockReturnValue(4_600)
    expect(store.runStartedAt).toBe(1_000)
    // 运行视图按这一个数自己 tick；snapshot 仍走同一算式，两处不会量出两个时长
    expect(store.snapshot().duration).toBe(3.6)
    nowSpy.mockRestore()
  })

  it('新一轮 run 重置起点，整程计时不从上一轮接着走', () => {
    const nowSpy = vi.spyOn(Date, 'now').mockReturnValue(1_000)
    startRun()
    nowSpy.mockReturnValue(9_000)
    const { store } = startRun()
    expect(store.runStartedAt).toBe(9_000)
    expect(store.snapshot().duration).toBe(0)
    nowSpy.mockRestore()
  })

  it('tool_call_result 带的 duration_ms 落到该次调用上', () => {
    const { store, push } = startRun()
    push({ type: 'state', state: 'acting', iteration: 0, run_id: 'r1' })
    push({ type: 'tool_call_start', tool: 'shell_exec', args: { command: 'df -h' }, iteration: 0, tool_call_id: 'c1' })
    push({ type: 'tool_call_result', tool: 'shell_exec', result: 'ok', success: true, iteration: 0, tool_call_id: 'c1', duration_ms: 420 })
    expect(store.toolCalls[0].durationMs).toBe(420)
  })

  it('事件里没有 duration_ms 时不写值 —— 不能拿 0 冒充「量过、量到 0」', () => {
    const { store, push } = startRun()
    push({ type: 'tool_call_start', tool: 'shell_exec', args: {}, iteration: 0, tool_call_id: 'c1' })
    push({ type: 'tool_call_result', tool: 'shell_exec', result: 'ok', success: true, iteration: 0, tool_call_id: 'c1' })
    expect(store.toolCalls[0].durationMs).toBeUndefined()
  })

  it('后端量到 0 就如实记 0，怎么标是显示侧的事', () => {
    const { store, push } = startRun()
    push({ type: 'tool_call_start', tool: 'shell_exec', args: {}, iteration: 0, tool_call_id: 'c1' })
    push({ type: 'tool_call_result', tool: 'shell_exec', result: '', success: false, iteration: 0, tool_call_id: 'c1', duration_ms: 0 })
    expect(store.toolCalls[0].durationMs).toBe(0)
  })

  it('时长按 tool_call_id 配对回填，不落进同名的另一条调用', () => {
    const { store, push } = startRun()
    push({ type: 'tool_call_start', tool: 'shell_exec', args: { command: 'a' }, iteration: 0, tool_call_id: 'c1' })
    push({ type: 'tool_call_start', tool: 'shell_exec', args: { command: 'b' }, iteration: 0, tool_call_id: 'c2' })
    push({ type: 'tool_call_result', tool: 'shell_exec', result: 'b 的输出', success: true, iteration: 0, tool_call_id: 'c2', duration_ms: 50 })
    expect(store.toolCalls[0].durationMs).toBeUndefined()
    expect(store.toolCalls[1].durationMs).toBe(50)
    expect(store.toolCalls[1].result).toBe('b 的输出')
  })
})

describe('run 终态的四处清理必须一致（S1-02）', () => {
  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
  })

  const releaseMock = (agentApi as any).releaseRunPermissions as ReturnType<typeof vi.fn>

  /** 铺好「澄清向导开着 + 一条待确认交付」的现场 */
  function armedRun() {
    const h = startRun()
    h.push({ type: 'state', state: 'thinking', run_id: 'r1' })
    h.push({
      type: 'clarification_needed',
      run_id: 'r1',
      tool: 'shell_exec',
      tool_call_id: 'tc-r1',
      args: {},
      reason: '命令含通配符',
      question: '确认目标文件？',
      options: [{ id: 'a', label: 'A' }],
      current_step: 0,
      total_steps: 1,
    })
    h.push({
      type: 'tool_deliver',
      tool_id: 'td-1',
      command: 'rm -rf /tmp/x',
      session_id: 's1',
      requires_confirm: true,
      run_id: 'r1',
    })
    expect(h.store.clarificationWizard).not.toBeNull()
    expect(h.store.deliveries[0].status).toBe('pending_confirm')
    return h
  }

  it('流被截断（onError）也要关向导、并让待确认交付失去派发能力', () => {
    const h = armedRun()
    releaseMock.mockClear()

    runs[runs.length - 1].onError('stream cut')

    expect(h.store.clarificationWizard).toBeNull()
    expect(h.store.deliveries[0].status).toBe('aborted')
    // 流是被截断的：服务端未必走过终态清理，这一次释放要带上 run_id 试一次
    expect(releaseMock).toHaveBeenCalledWith('r1')
  })

  it('done 终态事件关向导、夺走派发能力，但不再 POST 释放', () => {
    const h = armedRun()
    releaseMock.mockClear()

    h.push({ type: 'done', iterations: 2, run_id: 'r1', state: 'completed' })

    expect(h.store.clarificationWizard).toBeNull()
    expect(h.store.deliveries[0].status).toBe('aborted')
    expect(releaseMock).not.toHaveBeenCalled()
  })

  it('error 终态事件同口径', () => {
    const h = armedRun()
    releaseMock.mockClear()

    h.push({ type: 'error', message: 'boom', run_id: 'r1' })

    expect(h.store.clarificationWizard).toBeNull()
    expect(h.store.deliveries[0].status).toBe('aborted')
    expect(releaseMock).not.toHaveBeenCalled()
  })
})

/**
 * 上一轮 run 的黄色告警不能跟到空白任务上：离开会话（新建/切换/删除）时
 * 必须整块清掉运行通知，否则首页「今天想让助手替你做什么？」下面还挂着
 * 「[生产强化] …拒绝执行: sudo command」，看起来像这一轮刚发生的事。
 */
describe('clearRunNotice', () => {
  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
  })

  /** 铺好一堆运行通知，再把 run 收尾成非运行态 */
  function endedRunWithNotice() {
    const h = startRun()
    h.push({ type: 'warning', message: '[生产强化] 危险命令在 prod 环境仅接受预授权 allowlist 放行。拒绝执行: sudo command' })
    h.push({
      type: 'intention',
      intention: {
        level: 'simple', task_type: 'query', reasoning_budget: null,
        allow_planning_phase: false, confidence: 0.9,
      },
    })
    h.push({ type: 'human_help_needed', reason: '请人工确认目标机' })
    h.store.status = 'completed'
    return h.store
  }

  it('清空警告/错误/规划/求助/审批卡/向导', () => {
    const store = endedRunWithNotice()
    store.errorMessage = 'boom'
    store.permissionRequests.push({
      id: 'p1', tool: 'shell_exec', args: {}, risk: 'dangerous',
      reversible: false, message: '需要授权', timestamp: 1,
    })
    expect(store.hasRunNotice).toBe(true)

    store.clearRunNotice()

    expect(store.warnings).toEqual([])
    expect(store.errorMessage).toBe('')
    expect(store.intentionInfo).toBeNull()
    expect(store.humanHelpRequests).toEqual([])
    expect(store.permissionRequests).toEqual([])
    expect(store.clarificationWizard).toBeNull()
    expect(store.hasRunNotice).toBe(false)
  })

  it('运行中不清 —— 那是正在跑的这一轮要看的通知', () => {
    const h = startRun()
    h.push({ type: 'warning', message: '正在进行中的告警' })

    h.store.clearRunNotice()

    expect(h.store.warnings).toEqual(['正在进行中的告警'])
  })

  it('切会话清掉上一轮残留的执行失败结果卡（不再钉在新会话输入框上方）', async () => {
    const { useAgentDeliver } = await import('@/composables/useAgentDeliver')
    const store = endedRunWithNotice()
    const deliver = useAgentDeliver()
    deliver.handleDeliver({
      tool_id: 'del-failed-1', command: 'rm -rf /tmp/x', session_id: 's1',
      requires_confirm: true, runId: 'r1',
    })
    const card = deliver.deliveries.value.find(d => d.tool_id === 'del-failed-1')
    if (card) card.status = 'failed'
    expect(store.deliveries).toHaveLength(1)

    store.clearRunNotice()
    expect(store.deliveries).toHaveLength(0)
  })
})

/**
 * 迟到事件守卫（Q-F2）：四条终态路径（SSE error 事件 / SSE done 事件 /
 * onError 回调 / abort）对称 —— run 已终局（completed/failed，或 abort 后的
 * idle+aborted）时，流尾迟到的 error/done 不得把终态翻转。
 */
describe('迟到事件守卫', () => {
  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
  })

  it('done → 迟到 error：状态保持 completed，错误不落 errorMessage', () => {
    const { store, push } = startRun()
    push({ type: 'done', state: 'completed', iterations: 1, run_id: 'r1' })
    expect(store.status).toBe('completed')

    push({ type: 'error', message: 'late boom' })

    expect(store.status).toBe('completed')
    expect(store.errorMessage).toBe('')
  })

  it('abort → 迟到 error：idle+aborted 不得被翻成 failed', () => {
    const { store, push } = startRun()
    store.abort()
    expect(store.status).toBe('idle')
    expect(store.aborted).toBe(true)

    push({ type: 'error', message: 'late boom' })

    // 中止判据（idle && aborted）不补的话，这里会翻成 failed 并留下假错误
    expect(store.status).toBe('idle')
    expect(store.aborted).toBe(true)
    expect(store.errorMessage).toBe('')
  })

  it('abort → 迟到 done：idle 不得被翻成 completed', () => {
    const { store, push } = startRun()
    store.abort()

    push({ type: 'done', state: 'completed', iterations: 9, run_id: 'r1' })

    expect(store.status).toBe('idle')
    expect(store.aborted).toBe(true)
  })

  it('completed → 迟到 onError 回调：被守卫吸收', () => {
    const { store, push } = startRun()
    push({ type: 'done', state: 'completed', iterations: 1, run_id: 'r1' })

    runs[runs.length - 1]!.onError('late network')

    expect(store.status).toBe('completed')
    expect(store.errorMessage).toBe('')
  })

  it('aborted → 迟到 onError 回调：中止判据补齐后同样被吸收', () => {
    const { store } = startRun()
    store.abort()
    expect(store.status).toBe('idle')

    runs[runs.length - 1]!.onError('late network')

    expect(store.status).toBe('idle')
    expect(store.errorMessage).toBe('')
  })

  it('运行中的 error 事件照常生效 —— 守卫不误伤正常失败路径', () => {
    const { store, push } = startRun()
    push({ type: 'error', message: 'boom' })
    expect(store.status).toBe('failed')
    expect(store.errorMessage).toBe('boom')
  })

  it('运行中的 done 事件照常生效 —— 守卫不误伤正常收尾路径', () => {
    const { store, push } = startRun()
    push({ type: 'done', state: 'completed', iterations: 2, run_id: 'r1' })
    expect(store.status).toBe('completed')
  })
})

describe('expert_suggestion 事件', () => {
  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
  })

  it('回填建议态（slug/name/reason/task）', () => {
    const { store, push } = startRun()
    push({ type: 'expert_suggestion', slug: 'general_ops', name: '运维专家', reason: '检测到运维任务', task: '重启 nginx' })
    expect(store.expertSuggestion).toEqual({
      slug: 'general_ops', name: '运维专家', reason: '检测到运维任务', task: '重启 nginx',
    })
  })

  it('dismiss 清空建议态', () => {
    const { store, push } = startRun()
    push({ type: 'expert_suggestion', slug: 'general_ops', name: '运维专家', task: 't' })
    store.dismissExpertSuggestion()
    expect(store.expertSuggestion).toBeNull()
  })

  it('run 结束（done）自动清空建议态（不再挂在输入框上方）', () => {
    const { store, push } = startRun()
    push({ type: 'expert_suggestion', slug: 'general_ops', name: '运维专家', task: 't' })
    expect(store.expertSuggestion).not.toBeNull()
    push({ type: 'done', state: 'completed', iterations: 1, run_id: 'r1' })
    expect(store.expertSuggestion).toBeNull()
  })

  it('run 挂起（waiting_confirmation）不清空建议态', () => {
    const { store, push } = startRun()
    push({ type: 'expert_suggestion', slug: 'general_ops', name: '运维专家', task: 't' })
    push({ type: 'done', state: 'waiting_confirmation', iterations: 1, run_id: 'r1' })
    expect(store.expertSuggestion).not.toBeNull()
  })

  it('error 事件自动清空建议态', () => {
    const { store, push } = startRun()
    push({ type: 'expert_suggestion', slug: 'general_ops', name: '运维专家', task: 't' })
    push({ type: 'error', message: 'boom' })
    expect(store.expertSuggestion).toBeNull()
  })

  it('中止（abort）自动清空建议态', () => {
    const { store, push } = startRun()
    push({ type: 'expert_suggestion', slug: 'general_ops', name: '运维专家', task: 't' })
    store.abort()
    expect(store.expertSuggestion).toBeNull()
  })


  it('新 run 清空上一轮建议（_reset）', () => {
    const h = startRun()
    h.push({ type: 'expert_suggestion', slug: 'general_ops', name: '运维专家', task: 't' })
    expect(h.store.expertSuggestion).not.toBeNull()
    h.store.runAgent({ task: 't2', conversationId: 'c2', modelId: 'm1' })
    expect(h.store.expertSuggestion).toBeNull()
  })

  it('缺 slug 不回填（防御脏事件）', () => {
    const { store, push } = startRun()
    push({ type: 'expert_suggestion', name: '运维专家' })
    expect(store.expertSuggestion).toBeNull()
  })
})

describe('三种此前被静默丢弃的 SSE 事件', () => {
  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
  })

  it('budget_extended 同步步数上限并给出说明', () => {
    const { store, push } = startRun()
    push({ type: 'budget_extended', initial: 20, extended_to: 30, added: 10, run_id: 'r1' })
    expect(store.totalIterations).toBe(30)
    expect(store.budgetExtension).toMatchObject({ initial: 20, extendedTo: 30, added: 10 })
    expect(store.warnings.some((w: string) => w.includes('扩展到 30 步'))).toBe(true)
  })

  it('plan_mode_block 转成可见 warning（带工具名与原因）', () => {
    const { store, push } = startRun()
    push({ type: 'plan_mode_block', tool: 'shell_exec', block_reason: '计划模式禁止写入', run_id: 'r1' })
    expect(store.warnings.some((w: string) => w.includes('shell_exec') && w.includes('计划模式'))).toBe(true)
  })

  it('reflection_request 留档但不弹提示', () => {
    const { store, push } = startRun()
    push({ type: 'reflection_request', final_state: 'completed', iterations: 5, tool_calls_count: 3, run_id: 'r1' })
    expect(store.lastReflection).toMatchObject({ finalState: 'completed', iterations: 5, toolCalls: 3 })
    expect(store.warnings).toHaveLength(0)
  })

  it('新 run 清空预算扩展与反思留档（_reset）', () => {
    const h = startRun()
    h.push({ type: 'budget_extended', initial: 20, extended_to: 30, added: 10 })
    h.push({ type: 'reflection_request', final_state: 'completed' })
    h.store.runAgent({ task: 't2', conversationId: 'c2', modelId: 'm1' })
    expect(h.store.budgetExtension).toBeNull()
    expect(h.store.lastReflection).toBeNull()
  })
})

describe('O5 运行中成本可见', () => {
  beforeEach(() => {
    runs.length = 0
    setActivePinia(createPinia())
  })

  it('state 事件带 cost 时实时更新 costInfo', () => {
    const { store, push } = startRun()
    expect(store.costInfo).toBeNull()
    const cost = {
      prompt_tokens: 120, completion_tokens: 30, total_tokens: 150,
      cost_usd: 0.0012, tool_call_count: 1, llm_call_count: 1,
      duration_ms: 500, tool_duration_ms: 100, iterations: 2,
    }
    push({ type: 'state', state: 'thinking', iteration: 2, run_id: 'r1', cost })
    expect(store.costInfo).toMatchObject({ total_tokens: 150, cost_usd: 0.0012 })
  })

  it('无 cost 的 state 事件不覆盖已有读数', () => {
    const { store, push } = startRun()
    const cost = {
      prompt_tokens: 120, completion_tokens: 30, total_tokens: 150,
      cost_usd: 0.0012, tool_call_count: 1, llm_call_count: 1,
      duration_ms: 500, tool_duration_ms: 100, iterations: 2,
    }
    push({ type: 'state', state: 'thinking', run_id: 'r1', cost })
    push({ type: 'state', state: 'acting', run_id: 'r1' })
    expect(store.costInfo).toMatchObject({ total_tokens: 150 })
  })
})
