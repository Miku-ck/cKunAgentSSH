/**
 * 远程 SSH 首屏输出缓冲 —— 修「连接后终端纯黑、无提示符」的时序缺口。
 *
 * 主进程在 `client.shell()` 就绪时就 `stream.write(initCmd)` 并挂 `stream.on('data')`
 * 转发 shell 首帧（MOTD / PS1），之后才 `resolve` 给 `sshConnect`；渲染层要等
 * `sshConnect` 返回 → push session → 异步挂载 RemoteTerminal → `onMounted` 订阅
 * `onSshData`，这段窗口里的输出没有接收者，直接丢弃。远端 shell 随后静默等待输入，
 * 界面就一直停在 `--bg-terminal` 的纯黑底上，直到一次 resize 触发 shell 重绘 PS1。
 *
 * 这里在发起 `sshConnect` 之前先挂临时订阅按会话 id 收集输出；
 * RemoteTerminal 订阅正式 `onSshData` 后调用 `takeEarlySshOutput(id)` 回放，
 * 临时订阅由 TTL 兜底回收，不依赖组件一定挂载。
 */
const CAPTURE_TTL_MS = 10_000

export type EarlyOutputTaker = (id: string) => string

export interface EarlySshDataApi {
  onSshData: (cb: (data: { id: string; data: string }) => void) => () => void
}

export interface EarlySshConnectApi<C, R extends { id: string }> extends EarlySshDataApi {
  sshConnect: (config: C) => Promise<R>
}

interface EarlyCapture {
  take: EarlyOutputTaker
  dispose: () => void
}

/** 按会话 id 暂存待回放的首帧输出；组件挂载后取走并释放临时订阅 */
const pending = new Map<string, EarlyCapture>()

function armEarlyOutput(api: EarlySshDataApi): EarlyCapture {
  const chunks = new Map<string, string[]>()
  let disposed = false
  const dispose = () => {
    if (disposed) return
    disposed = true
    clearTimeout(timer)
    unsub()
    chunks.clear()
  }
  const unsub = api.onSshData(({ id, data }) => {
    if (disposed) return
    const list = chunks.get(id)
    if (list) list.push(data)
    else chunks.set(id, [data])
  })
  const timer = setTimeout(dispose, CAPTURE_TTL_MS)
  return {
    take: (id: string) => {
      const list = chunks.get(id)
      chunks.delete(id)
      return list?.join('') ?? ''
    },
    dispose,
  }
}

/** 包住 `api.sshConnect`：连接前开始缓冲，拿到 id 后挂到 pending 等终端组件取回 */
export async function connectSshWithEarlyOutput<C, R extends { id: string }>(
  api: EarlySshConnectApi<C, R>,
  config: C,
): Promise<R> {
  // 事件面缺失时（如测试替身只 mock 了 sshConnect）不阻断建连，只退回无缓冲
  const capture = typeof api.onSshData === 'function' ? armEarlyOutput(api) : null
  try {
    const result = await api.sshConnect(config)
    if (capture) pending.set(result.id, capture)
    return result
  } catch (err) {
    // 连接失败：没有会话 id 可回放，立即退订以免白等 TTL
    capture?.dispose()
    throw err
  }
}

/** RemoteTerminal 在正式订阅 onSshData 之后调用，返回连接初期丢失的原始数据 */
export function takeEarlySshOutput(id: string): string {
  const capture = pending.get(id)
  if (!capture) return ''
  pending.delete(id)
  const early = capture.take(id)
  capture.dispose()
  return early
}
