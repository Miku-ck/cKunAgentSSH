/**
 * transfer-notify —— 完成通知的聚合口径
 *
 * 钉住的是「批量结束时通知不刷屏、且不谎报数量」：
 *   · 窗口内多条同名任务去重后按数量合成一条，而不是同一文件名发两遍；
 *   · 成功与失败同窗口合并成一条 body，不拆成两条横幅；
 *   · 未到 1s 不抢跑（聚合的意义就在窗口）；
 *   · 宿主缺 notifyDesktop 通道时静默放弃，绝不影响传输主流程。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createTransferNotifier } from './transfer-notify'

function makeSrc(notifyDesktop: (title: string, body: string) => Promise<boolean>) {
  return () => ({ notifyDesktop })
}

describe('createTransferNotifier', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('单条完成：1s 后发出一条带文件名的通知', () => {
    const notifyDesktop = vi.fn(async () => true)
    const notify = createTransferNotifier(makeSrc(notifyDesktop))
    notify(true, 'a.tar')
    expect(notifyDesktop).not.toHaveBeenCalled()
    vi.advanceTimersByTime(1000)
    expect(notifyDesktop).toHaveBeenCalledTimes(1)
    expect(notifyDesktop).toHaveBeenCalledWith('传输任务', '已完成 a.tar')
  })

  it('窗口内多条去重合并：同名的只报一次数量', () => {
    const notifyDesktop = vi.fn(async () => true)
    const notify = createTransferNotifier(makeSrc(notifyDesktop))
    notify(true, 'dir/a.bin')
    notify(true, 'dir/a.bin')
    notify(true, 'b.bin')
    vi.advanceTimersByTime(1000)
    expect(notifyDesktop).toHaveBeenCalledTimes(1)
    expect(notifyDesktop).toHaveBeenCalledWith('传输任务', '已完成 2 个传输任务')
  })

  it('成功与失败同窗口合并成一条 body', () => {
    const notifyDesktop = vi.fn(async () => true)
    const notify = createTransferNotifier(makeSrc(notifyDesktop))
    notify(false, 'bad.bin')
    notify(true, 'good.bin')
    vi.advanceTimersByTime(1000)
    expect(notifyDesktop).toHaveBeenCalledTimes(1)
    expect(notifyDesktop).toHaveBeenCalledWith('传输任务', '已完成 good.bin；失败 bad.bin')
  })

  it('超过窗口的下一条另起一条，不追进上一条', () => {
    const notifyDesktop = vi.fn(async () => true)
    const notify = createTransferNotifier(makeSrc(notifyDesktop))
    notify(true, 'first.bin')
    vi.advanceTimersByTime(1000)
    notify(true, 'second.bin')
    vi.advanceTimersByTime(1000)
    expect(notifyDesktop).toHaveBeenNthCalledWith(1, '传输任务', '已完成 first.bin')
    expect(notifyDesktop).toHaveBeenNthCalledWith(2, '传输任务', '已完成 second.bin')
  })

  it('宿主没有这条通道：静默放弃，不抛错', () => {
    const notify = createTransferNotifier(() => undefined)
    expect(() => {
      notify(true, 'a.tar')
      vi.advanceTimersByTime(1000)
    }).not.toThrow()
  })
})
