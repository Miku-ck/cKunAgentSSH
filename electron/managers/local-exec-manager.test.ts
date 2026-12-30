import { EventEmitter } from 'events'
import { describe, it, expect, vi } from 'vitest'
import { LocalExecManager, resolveLocalShell } from './local-exec-manager'

function makeFakeChild(pid = 4321) {
  return Object.assign(new EventEmitter(), {
    pid,
    stdout: new EventEmitter(),
    stderr: new EventEmitter(),
    kill: vi.fn(),
  })
}

describe('resolveLocalShell 白名单', () => {
  it('拒绝任意路径或带参数的解释器注入', () => {
    expect(resolveLocalShell('win32', 'C:/evil/malware.exe')).toBeNull()
    expect(resolveLocalShell('win32', 'powershell -enc')).toBeNull()
    expect(resolveLocalShell('linux', '/tmp/mysh')).toBeNull()
    expect(resolveLocalShell('win32', 'powershell')?.label).toBe('powershell.exe')
    expect(resolveLocalShell('linux')?.key).toBe('sh')
  })
})

describe('LocalExecManager', () => {
  it('probe 不启动任何子进程，返回平台与 shell 事实', () => {
    const spawnFn = vi.fn()
    const m = new LocalExecManager({ platform: 'win32', spawnFn: spawnFn as never })
    const p = m.probe()
    expect(spawnFn).not.toHaveBeenCalled()
    expect(p.platform_label).toBe('Windows')
    expect(p.shell_label).toBe('cmd.exe')
    expect(p.default_cwd.length).toBeGreaterThan(0)
  })

  it('exec 成功汇总 stdout 并带 exit_code=0', async () => {
    const child = makeFakeChild()
    const spawnFn = vi.fn((_bin: string, _args: string[]) => child)
    const m = new LocalExecManager({ platform: 'win32', spawnFn: spawnFn as never })
    const p = m.exec('where python', 30, 'a'.repeat(32))
    child.stdout.emit('data', Buffer.from('C:\\Python\\python.exe\n'))
    child.emit('close', 0)
    const r = await p
    expect(r.success).toBe(true)
    expect(r.output).toContain('python.exe')
    expect(r.exit_code).toBe(0)
    expect(spawnFn).toHaveBeenCalledTimes(1)
    const args = spawnFn.mock.calls[0]![1]
    expect(args[args.length - 1]).toBe('where python')
  })

  it('exec 非零退出返回失败与 stderr 原因', async () => {
    const child = makeFakeChild()
    const m = new LocalExecManager({ platform: 'linux', spawnFn: (() => child) as never })
    const p = m.exec('ls /nonexistent', 30)
    child.stderr.emit('data', 'No such file or directory')
    child.emit('close', 2)
    const r = await p
    expect(r.success).toBe(false)
    expect(r.exit_code).toBe(2)
    expect(r.error).toContain('No such file')
  })

  it('超时触发进程树清理并标记 timed_out', async () => {
    vi.useFakeTimers()
    try {
      const child = makeFakeChild()
      const killTree = vi.fn((c: EventEmitter) => c.emit('close', null))
      const m = new LocalExecManager({
        platform: 'win32', spawnFn: (() => child) as never, killTreeFn: killTree as never,
      })
      const p = m.exec('sleep 999', 1)
      vi.advanceTimersByTime(1100)
      const r = await p
      expect(killTree).toHaveBeenCalledTimes(1)
      expect(r.timed_out).toBe(true)
      expect(r.success).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })

  it('并发上限为 3，第 4 条直接拒绝', async () => {
    const children = [makeFakeChild(1), makeFakeChild(2), makeFakeChild(3)]
    let i = 0
    const spawnFn = vi.fn(() => children[i++])
    const m = new LocalExecManager({ platform: 'linux', spawnFn: spawnFn as never })
    const p1 = m.exec('a', 30, '1'.repeat(32))
    const p2 = m.exec('b', 30, '2'.repeat(32))
    const p3 = m.exec('c', 30, '3'.repeat(32))
    const p4 = await m.exec('d', 30, '4'.repeat(32))
    expect(p4.success).toBe(false)
    expect(p4.error).toContain('并发')
    expect(spawnFn).toHaveBeenCalledTimes(3)
    for (const c of children) c.emit('close', 0)
    await Promise.all([p1, p2, p3])
  })

  it('kill 按 execId 找到在途进程并调用进程树清理', async () => {
    const child = makeFakeChild()
    const killTree = vi.fn((c: EventEmitter) => c.emit('close', null))
    const m = new LocalExecManager({
      platform: 'linux', spawnFn: (() => child) as never, killTreeFn: killTree as never,
    })
    const id = 'b'.repeat(32)
    const p = m.exec('sleep 10', 30, id)
    expect(m.kill(id).found).toBe(true)
    const r = await p
    expect(killTree).toHaveBeenCalledTimes(1)
    expect(r.success).toBe(false)
    expect(m.kill(id).found).toBe(false)
  })
})

describe('Windows 引号与编码回归', () => {
  it('win32 cmd 用 /d /c + verbatim 原样传命令串', async () => {
    const child = makeFakeChild()
    const spawnFn = vi.fn(() => child)
    const m = new LocalExecManager({ platform: 'win32', spawnFn: spawnFn as never })
    const p = m.exec('echo "a & b"', 30)
    child.emit('close', 0)
    await p
    const [bin, args, opts] = spawnFn.mock.calls[0] as unknown as [string, string[], Record<string, unknown>]
    expect(String(bin).toLowerCase()).toContain('cmd')
    expect(args).toEqual(['/d', '/c', 'echo "a & b"'])
    expect(opts.windowsVerbatimArguments).toBe(true)
    expect(opts.detached).toBe(false)
  })

  it('win32 默认 GBK 输出跨 chunk 拼接解码正确；ps 壳不启用 verbatim', async () => {
    const child = makeFakeChild()
    const spawnFn = vi.fn(() => child)
    const m = new LocalExecManager({ platform: 'win32', spawnFn: spawnFn as never })
    const p = m.exec('Write-Output hello', 30, undefined, 'powershell')
    // 「中文」GBK 字节 d6 d0 ce c4，拆成两段跨边界发出也不能切坏
    child.stdout.emit('data', Buffer.from([0xd6, 0xd0, 0xce]))
    child.stdout.emit('data', Buffer.from([0xc4]))
    child.emit('close', 0)
    const r = await p
    expect(r.output.trim()).toBe('中文')
    const [, args, opts] = spawnFn.mock.calls[0] as unknown as [string, string[], Record<string, unknown>]
    expect(args[0]).toBe('-NoLogo')
    expect(opts.windowsVerbatimArguments).toBe(false)
  })

  it('linux UTF-8 汉字跨 chunk 边界拼接后一次性解码不乱码', async () => {
    const child = makeFakeChild()
    const spawnFn = vi.fn(() => child)
    const m = new LocalExecManager({ platform: 'linux', spawnFn: spawnFn as never })
    const p = m.exec('echo hi', 30)
    const gb = Buffer.from('中文', 'utf-8')
    child.stdout.emit('data', gb.subarray(0, 2))
    child.stdout.emit('data', gb.subarray(2))
    child.emit('close', 0)
    const r = await p
    expect(r.output).toBe('中文')
  })
})
