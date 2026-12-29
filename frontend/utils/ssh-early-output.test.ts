/**
 * 首屏输出缓冲回归：主进程在 sshConnect resolve 之前就吐出的 shell 提示符
 * 必须在 RemoteTerminal 挂载、订阅正式 onSshData 之后仍能回放，避免纯黑终端。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { connectSshWithEarlyOutput, takeEarlySshOutput } from './ssh-early-output'

type DataCb = (data: { id: string; data: string }) => void

interface FakeBridge {
  listeners: Set<DataCb>
  onSshData: (cb: DataCb) => () => void
  sshConnect: (cfg: { host: string }) => Promise<{ id: string; name: string }>
}

function makeBridge(connect: () => Promise<{ id: string; name: string }>): FakeBridge {
  const listeners = new Set<DataCb>()
  return {
    listeners,
    onSshData(cb) {
      listeners.add(cb)
      return () => { listeners.delete(cb) }
    },
    sshConnect: vi.fn(connect),
  }
}

function emit(bridge: FakeBridge, id: string, data: string): void {
  for (const cb of bridge.listeners) cb({ id, data })
}

describe('connectSshWithEarlyOutput', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.runOnlyPendingTimers())

  it('回放连接 resolve 前到达的首帧输出，并保序拼接分片', async () => {
    let finish!: (v: { id: string; name: string }) => void
    const bridge = makeBridge(() => new Promise(resolve => { finish = resolve }))
    const connecting = connectSshWithEarlyOutput(bridge, { host: 'example.com' })

    emit(bridge, 'ssh-1', 'MOTD\n')
    emit(bridge, 'ssh-1', 'user@host:~$ ')
    finish({ id: 'ssh-1', name: 'demo' })
    await connecting

    expect(takeEarlySshOutput('ssh-1')).toBe('MOTD\nuser@host:~$ ')
    // 取回一次即清空，正式订阅接管后不会重复回放
    expect(takeEarlySshOutput('ssh-1')).toBe('')
  })

  it('按会话 id 隔离，不把别的连接输出灌进当前终端', async () => {
    let finish!: (v: { id: string; name: string }) => void
    const bridge = makeBridge(() => new Promise(resolve => { finish = resolve }))
    const connecting = connectSshWithEarlyOutput(bridge, { host: 'example.com' })

    emit(bridge, 'ssh-other', 'other prompt')
    emit(bridge, 'ssh-1', 'my prompt')
    finish({ id: 'ssh-1', name: 'demo' })
    await connecting

    expect(takeEarlySshOutput('ssh-1')).toBe('my prompt')
    // 其它会话不在本次连接的 pending 里：由它自己挂载后的正式订阅消费
    expect(takeEarlySshOutput('ssh-other')).toBe('')
  })

  it('连接失败立即退订临时监听，不留 TTL 悬挂', async () => {
    const bridge = makeBridge(() => Promise.reject(new Error('connect refused')))
    await expect(connectSshWithEarlyOutput(bridge, { host: 'example.com' }))
      .rejects.toThrow('connect refused')
    expect(bridge.listeners.size).toBe(0)
    expect(takeEarlySshOutput('ssh-never')).toBe('')
  })
})
