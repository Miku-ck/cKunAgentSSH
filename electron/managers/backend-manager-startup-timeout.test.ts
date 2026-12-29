/**
 * 冷启动宽限回归：Windows 上 imports + round1 + background 曾实测合计 12.75s，
 * 15s 健康就绪超时会让「后端其实已就绪」被主进程误判为 fatal。
 */
import { afterEach, describe, expect, it, vi } from 'vitest'

vi.mock('electron', () => ({
  app: { getPath: () => '', getAppPath: () => '/fake/app', isPackaged: false },
}))

import { BACKEND_STARTUP_TIMEOUT_MS, BackendManager } from './backend-manager'

afterEach(() => {
  vi.useRealTimers()
})

describe('后端启动健康就绪超时', () => {
  it('冷启动宽限至少 30s，避免瞬时磁盘/杀软抖动触发假 fatal', () => {
    expect(BACKEND_STARTUP_TIMEOUT_MS).toBeGreaterThanOrEqual(30_000)
  })

  it('whenReady 默认等待该宽限，而不是写死 15s', async () => {
    vi.useFakeTimers()
    const bm = new BackendManager()
    const waiting = bm.whenReady()
    let rejected: Error | null = null
    waiting.catch((e: Error) => { rejected = e })
    await vi.advanceTimersByTimeAsync(BACKEND_STARTUP_TIMEOUT_MS - 1)
    expect(rejected).toBeNull()
    await vi.advanceTimersByTimeAsync(1)
    expect(rejected).toBeInstanceOf(Error)
    expect((rejected as unknown as Error).message).toContain('后端服务启动超时')
  })
})
