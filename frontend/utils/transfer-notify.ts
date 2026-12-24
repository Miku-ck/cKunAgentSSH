/**
 * 传输结束的桌面通知聚合。
 *
 * 为什么聚合而不是逐条弹：弱网批量传输会在同一时刻成批结束，逐条弹系统横幅
 * 会把通知中心刷成屏；1s 窗口内去重合并成一条（单任务报文件名，多任务报数量），
 * 与 useSftpTransfer.toastAutoRetryQueued 的既有口径一致。
 *
 * 为什么不自己把关开关/聚焦：主进程 desktop-prefs.notifyDesktop 已经是三重闸门
 * （用户开关、窗口是否被看、系统是否支持），聚焦时静默返回 false —— 用户在窗口里
 * 看得到 toast，再弹系统横幅就是噪音。这里只负责「说什么」，不重复「该不该说」。
 */

/** 只声明用得到的通道：测试/宿主缺这条通道时结构上就不满足，调用方无需 try */
export interface DesktopNotifySource {
  notifyDesktop: (title: string, body: string) => Promise<boolean>
}

export function createTransferNotifier(
  src: () => DesktopNotifySource | undefined,
): (ok: boolean, name: string) => void {
  let timer: ReturnType<typeof setTimeout> | null = null
  let items: Array<{ ok: boolean; name: string }> = []
  return (ok, name) => {
    items.push({ ok, name })
    if (timer) return
    timer = setTimeout(() => {
      timer = null
      const batch = items
      items = []
      const oks = [...new Set(batch.filter(i => i.ok).map(i => i.name))]
      const bads = [...new Set(batch.filter(i => !i.ok).map(i => i.name))]
      const parts: string[] = []
      if (oks.length === 1) parts.push(`已完成 ${oks[0]}`)
      else if (oks.length > 1) parts.push(`已完成 ${oks.length} 个传输任务`)
      if (bads.length === 1) parts.push(`失败 ${bads[0]}`)
      else if (bads.length > 1) parts.push(`失败 ${bads.length} 个传输任务`)
      const api = src()
      // 窗口聚合完才发现通道缺失（老宿主/测试环境）：放弃这一条，不影响传输本身。
      // Promise.resolve 包装：mock 环境可能返回非 Promise 形状，统一走 thenable 语义。
      if (!api || !parts.length) return
      void Promise.resolve(api.notifyDesktop('传输任务', parts.join('；'))).catch(() => { /* ignore */ })
    }, 1000)
  }
}
