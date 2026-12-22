/**
 * sudo 提权写入核心逻辑单测（electron/managers/ssh-sudo-write.ts）。
 *
 * 走假宿主而非真 SSH：这里钉的是命令形状（tee + sudo -S）、临时文件生命周期、
 * 密码只经 stdin 与失败文案归一 —— 这些是「借 shell 提权写文件」的全部风险面。
 */
import { describe, expect, it } from 'vitest'
import { sudoWriteRemoteFile, type SudoWriteHost } from './ssh-sudo-write'
import { shSingleQuote } from '../../shared/sh-quote-core'

type ExecArgs = { command: string; timeout?: number; execId?: string; stdinText?: string }

function makeHost(overrides: {
  probeStdout?: string
  runResult?: { stdout: string; stderr: string; exitCode: number | null }
  stdinProbeStdout?: string
  whoamiStdout?: string
} = {}) {
  const written: string[] = []
  const deleted: string[] = []
  const execs: ExecArgs[] = []
  let runIndex = 0
  const host: SudoWriteHost = {
    execCommandWithExitCode: async (_id, command, timeout, execId, stdinText) => {
      execs.push({ command, timeout, execId, stdinText })
      runIndex += 1
      if (command.includes('command -v sudo')) {
        return { stdout: overrides.probeStdout ?? 'yes\n', stderr: '', exitCode: 0 }
      }
      // stdin 自检命令：只读回显，返回值由用例控制
      if (command.startsWith('read x;')) {
        return { stdout: overrides.stdinProbeStdout ?? 'ckun-probe\n', stderr: '', exitCode: 0 }
      }
      // 密码被拒时的账号核对：空串表示探测不可用
      if (command === 'id -un') {
        return { stdout: overrides.whoamiStdout ?? '', stderr: '', exitCode: 0 }
      }
      return overrides.runResult ?? { stdout: '', stderr: '', exitCode: 0 }
    },
    sftpWriteFile: async (_id, remotePath) => { written.push(remotePath) },
    sftpDelete: async (_id, remotePath) => { deleted.push(remotePath) },
  }
  return { host, written, deleted, execs }
}

describe('sudoWriteRemoteFile', () => {
  it('空密码直接拒绝，不产生任何远端调用', async () => {
    const { host, written, execs } = makeHost()
    await expect(sudoWriteRemoteFile(host, 's1', '/etc/app.conf', 'x', '')).rejects.toThrow(/密码/)
    expect(written).toEqual([])
    expect(execs).toEqual([])
  })

  it('服务端没有 sudo 时给出可读提示，不进 tee 流程', async () => {
    const { host, written, execs } = makeHost({ probeStdout: 'no\n' })
    await expect(sudoWriteRemoteFile(host, 's1', '/etc/app.conf', 'x', 'pw')).rejects.toThrow(/不支持 sudo/)
    expect(written).toEqual([])
    expect(execs.some(e => e.command.includes('tee'))).toBe(false)
  })

  it('成功路径：/tmp 暂存 → sudo -S + tee 原 inode 写回 → 清理临时文件', async () => {
    const { host, written, deleted, execs } = makeHost()
    await sudoWriteRemoteFile(host, 's1', '/etc/app.conf', 'hello', 'pw')
    expect(written).toHaveLength(1)
    expect(written[0]).toMatch(/^\/tmp\/\.ckun_sudo_/)
    const tee = execs.find(e => e.command.includes('tee'))
    expect(tee, '未发出 tee 提权命令').toBeTruthy()
    // 命令形状：sudo -S 读 stdin 密码；重定向必须在 sudo 起的 sh 里（root 侧）做，
    // 否则调用方 shell 的重定向会和 sudo -S 抢同一个 stdin。双层引号由此而来。
    const inner = `tee ${shSingleQuote('/etc/app.conf')} < ${shSingleQuote(written[0])}`
    expect(tee!.command).toBe(`sudo -S -p '' sh -c ${shSingleQuote(inner)}`)
    // 密码只在 stdin 里出现一次，且不落进命令串（避免暴露在远端进程列表）
    expect(tee!.stdinText).toBe('pw\n')
    expect(tee!.command).not.toContain('pw')
    expect(deleted).toEqual([written[0]])
  })

  it('路径含单引号按 POSIX 规则转义（注入面）', async () => {
    const { host, written, execs } = makeHost()
    await sudoWriteRemoteFile(host, 's1', "/tmp/a'b.conf", 'x', 'pw')
    const tee = execs.find(e => e.command.includes('tee'))
    const inner = `tee ${shSingleQuote("/tmp/a'b.conf")} < ${shSingleQuote(written[0])}`
    expect(tee!.command).toBe(`sudo -S -p '' sh -c ${shSingleQuote(inner)}`)
    expect(written[0]).toMatch(/^\/tmp\/\.ckun_sudo_/)
  })

  it('sudo 密码被拒时带服务端原文与当前会话用户，不再只说一句「密码错误」', async () => {
    const { host, written, execs } = makeHost({
      runResult: { stdout: '', stderr: 'Sorry, try again.\n\nsudo: 1 incorrect password attempt', exitCode: 1 },
      whoamiStdout: 'pulun\n',
    })
    await expect(sudoWriteRemoteFile(host, 's1', '/etc/app.conf', 'x', 'bad'))
      .rejects.toThrow(/密码被服务端拒绝.*incorrect password/)
    // 账号核对是只读命令，且失败路径不因它出错而变形
    expect(execs.find(e => e.command === 'id -un')).toBeTruthy()
    await expect(sudoWriteRemoteFile(host, 's1', '/etc/app.conf', 'x', 'bad'))
      .rejects.toThrow(/默认校验当前账号 pulun 的密码/)
    expect(written).toHaveLength(2) // 暂存文件仍写出，随后被清理
  })

  it('账号核对探测不可用时，密码被拒文案仍完整可用', async () => {
    const { host } = makeHost({
      runResult: { stdout: '', stderr: 'sudo: 1 incorrect password attempt', exitCode: 1 },
      whoamiStdout: '',
    })
    await expect(sudoWriteRemoteFile(host, 's1', '/etc/app.conf', 'x', 'bad'))
      .rejects.toThrow(/密码被服务端拒绝：sudo: 1 incorrect password attempt。请确认这是当前账号的 sudo 密码/)
  })

  it('sudo 说没收到密码时自检 stdin：通道正常则指向账号/策略', async () => {
    const { host, execs } = makeHost({
      runResult: { stdout: '', stderr: 'sudo: no password was provided', exitCode: 1 },
    })
    await expect(sudoWriteRemoteFile(host, 's1', '/etc/app.conf', 'x', 'pw'))
      .rejects.toThrow(/没有采用这次输入的密码.*no password was provided/)
    // 自检命令是只读回显，且用的不是真实密码
    const probe = execs.find(e => e.command.startsWith('read x;'))
    expect(probe, '未做 stdin 自检').toBeTruthy()
    expect(probe!.stdinText).toBe('ckun-probe\n')
  })

  it('stdin 自检失败时明确指向 exec 通道，而不是让用户重试密码', async () => {
    const { host } = makeHost({
      runResult: { stdout: '', stderr: 'sudo: no password was provided', exitCode: 1 },
      stdinProbeStdout: '\n',
    })
    await expect(sudoWriteRemoteFile(host, 's1', '/etc/app.conf', 'x', 'pw'))
      .rejects.toThrow(/exec 通道无法把密码送到远端/)
  })

  it('中文服务端的密码拒绝文案同样归类并带原文与账号', async () => {
    const { host } = makeHost({
      runResult: { stdout: '', stderr: 'sudo: 3 次密码尝试失败', exitCode: 1 },
      whoamiStdout: 'pulun\n',
    })
    await expect(sudoWriteRemoteFile(host, 's1', '/etc/app.conf', 'x', 'pw'))
      .rejects.toThrow(/密码被服务端拒绝：sudo: 3 次密码尝试失败.*默认校验当前账号 pulun 的密码/)
  })

  // 复现线上截图：「Sorry, try again. + no password was provided + N incorrect
  // password attempt」是同一次 sudo 的输出——首行是真实拒绝，第三行才是重试 artifact。
  // 旧分类先匹配 no-input，会把真实原因误报成「密码没送到」，这里钉死优先级。
  it('密码被拒 + 重试 artifact 同现时仍归为密码拒绝，且不做 stdin 自检', async () => {
    const { host, execs } = makeHost({
      runResult: {
        stdout: '',
        stderr: 'Sorry, try again.\nsudo: no password was provided\nsudo: 1 incorrect password attempt',
        exitCode: 1,
      },
      whoamiStdout: 'pulun\n',
    })
    await expect(sudoWriteRemoteFile(host, 's1', '/etc/app.conf', 'x', 'pw'))
      .rejects.toThrow(/密码被服务端拒绝.*默认校验当前账号 pulun 的密码/)
    expect(execs.some(e => e.command.startsWith('read x;'))).toBe(false)
  })

  it('其他非零退出保留远端细节', async () => {
    const { host } = makeHost({
      runResult: { stdout: '', stderr: 'tee: /etc/app.conf: No space left on device', exitCode: 1 },
    })
    await expect(sudoWriteRemoteFile(host, 's1', '/etc/app.conf', 'x', 'pw')).rejects.toThrow(/No space left/)
  })

  it('写入失败也清理临时文件（不留 /tmp 垃圾）', async () => {
    const { host, deleted } = makeHost({
      runResult: { stdout: '', stderr: 'boom', exitCode: 1 },
    })
    await expect(sudoWriteRemoteFile(host, 's1', '/etc/app.conf', 'x', 'pw')).rejects.toThrow()
    expect(deleted).toHaveLength(1)
    expect(deleted[0]).toMatch(/^\/tmp\/\.ckun_sudo_/)
  })
})
