/**
 * 渲染层统一日志 API（P2-1）。
 *
 * 目的：把散落在 frontend/ 下的裸 console.* 收敛到一处，统一加 [tag] 来源标签。
 * 关键约束：**不改变底层 console 方法**——logWarn/logError 一对一映射到
 * console.warn/error，因此 electron/core/main-logger.ts 的 console 劫持层
 * （时间戳/级别前缀/落盘）行为完全不变，主进程看到的级别与格式与改动前一致。
 *
 * 用法（保留多参数透传，与原有 console.error('[tag] msg', err) 等价）：
 *   logError('streamAgentRun', 'onError 回调异常:', cbErr)
 *   logWarn('API', `Request ${path} failed`)
 */

export function logWarn(tag: string, ...args: unknown[]): void {
  console.warn(`[${tag}]`, ...args)
}

export function logError(tag: string, ...args: unknown[]): void {
  console.error(`[${tag}]`, ...args)
}
