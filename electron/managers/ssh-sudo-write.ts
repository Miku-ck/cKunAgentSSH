/**
 * sudo 提权写入远端文件 —— SFTP「权限不足」的图形化兜底。
 *
 * 为什么不能直接写：sshd 以登录用户身份操作远端文件系统，目标目录只要不属于该用户、
 * 或没有 w 位，内核就回 EACCES；SFTP 协议本身没有提权通道。chmod 同理 —— 只有属主
 * / root 能改。所以「普通用户 + 别人的目录」这一格，客户端唯一出路是借 shell 走一次
 * sudo（与 WinSCP 的 sudo 编辑同形）。
 *
 * 为什么是 tee 而不是 install/cp：编辑器保存走 `<path>.part` + rename，本就要求目录
 * 可写；提权后若用 cp/install 重建目标，inode 会被换掉、属主与权限位丢失（文件变
 * root 所有），下一次普通保存又失败。`tee` 只对既有 inode 做 O_TRUNC，属主 / 权限位
 * 原样保留，提权写完即可回到正常编辑节奏。
 *
 * 密码安全：只经 IPC 从渲染层传入、作为当次 exec 的 stdin 交给 `sudo -S`，不落盘、
 * 不缓存、不写进命令串（避免出现在远端进程列表里），本模块亦不打印。
 */
import { randomBytes } from 'crypto'

import { shSingleQuote } from '../../shared/sh-quote-core'

/** 宿主能力：由 SSHManager 结构满足，便于单测替换为内存假实现。 */
export interface SudoWriteHost {
  execCommandWithExitCode(
    sshSessionId: string,
    command: string,
    timeout?: number,
    execId?: string,
    stdinText?: string,
  ): Promise<{ stdout: string; stderr: string; exitCode: number | null }>
  sftpWriteFile(sshSessionId: string, remotePath: string, content: string): Promise<void>
  sftpDelete(sshSessionId: string, remotePath: string): Promise<void>
}

/** 与 sftpWriteFile / 读取侧同口径：超此size的内容编辑器本就打不开。 */
const MAX_CONTENT_BYTES = 10 * 1024 * 1024

/**
 * 服务端原文压成一行：多行文案（如 sudo 的 "Sorry, try again." + "N incorrect
 * password attempts"）只留首行会把关键计数丢掉，故取前几行非空内容，限长防刷屏。
 */
function compactDetail(text: string): string {
  const lines = text.trim().split(/\r?\n/).map(l => l.trim()).filter(Boolean)
  const joined = lines.slice(0, 3).join('；')
  return joined.length > 200 ? `${joined.slice(0, 200)}…` : joined
}

/**
 * 失败分类：只把「明确是密码不对」的文案说成密码错，其余一律带服务端原文。
 *
 * 顺序要紧：sudo 在密码错误后还会按 passwd_tries 重试，重试时 stdin 已 EOF，
 * 于是同一段 stderr 里既有「Sorry, try again. / incorrect password attempt」，
 * 也有「no password was provided」。后者只是重试 artifact，不是根因 —— 所以
 * 「明确拒绝」的判据必须先匹配，否则会把真正的密码拒绝误报成「没收到密码」。
 */
function classifyFailure(detail: string): 'no-input' | 'wrong-password' | 'other' {
  if (/incorrect password|try again|密码尝试|密码错误|密码不正确|密码验证失败|密码不匹配|认证失败|authentication failure|抱歉，请重试|senha|contraseña|mot de passe/i.test(detail)) {
    return 'wrong-password'
  }
  if (/no password was provided|a password is required|未提供密码|没有提供密码|未提供口令|需要密码|密码为空/i.test(detail)) {
    return 'no-input'
  }
  return 'other'
}

/**
 * stdin 自检：同一会话里跑一条只读命令，看送进去的字符串能否原样回来。
 * 用来区分「密码没送进远端」与「服务端不认这个密码」——两者在 sudo 的
 * 文案里都带「密码」字样，只靠文案分不开。
 */
async function stdinRoundTrip(host: SudoWriteHost, sshSessionId: string): Promise<boolean> {
  try {
    const r = await host.execCommandWithExitCode(sshSessionId, `read x; printf '%s' "$x"`, 15, undefined, 'ckun-probe\n')
    return (r.stdout || '').trim() === 'ckun-probe'
  } catch {
    return false
  }
}

/**
 * 只读取当前会话的用户名：密码被拒时一并报出，便于核对「SFTP 面板连的是不是
 * 你以为的那个账号」——账号不一致同样会被 sudo 拒，且用户往往毫无察觉。
 */
async function sessionUsername(host: SudoWriteHost, sshSessionId: string): Promise<string | null> {
  try {
    const r = await host.execCommandWithExitCode(sshSessionId, 'id -un', 15)
    const name = (r.stdout || '').trim()
    return name || null
  } catch {
    return null
  }
}

/**
 * 用 sudo 把内容写进远端文件。
 *
 * 流程：/tmp 临时文件（普通 SFTP 写）→ `sudo -S sh -c 'tee <目标> < <临时>'`
 * → 清理临时。任一步失败都抛中文原因，由渲染层面板呈现。
 */
export async function sudoWriteRemoteFile(
  host: SudoWriteHost,
  sshSessionId: string,
  remotePath: string,
  content: string,
  password: string,
): Promise<void> {
  if (!password) throw new Error('请输入 sudo 密码')
  if (Buffer.byteLength(content, 'utf-8') > MAX_CONTENT_BYTES) {
    throw new Error('内容过大（超过 10MB），无法写入远程文件')
  }

  // 先探 sudo：Windows OpenSSH 服务端 / 精简系统没有 sudo，提前给可读提示，
  // 而不是让 sh 报一句 "command not found"。
  const probe = await host.execCommandWithExitCode(
    sshSessionId,
    'command -v sudo >/dev/null 2>&1 && echo yes || echo no',
    undefined,
    undefined,
    '',
  )
  if ((probe.stdout || '').trim() !== 'yes') {
    throw new Error('服务端不支持 sudo 提权（非 Linux/Unix 或未安装 sudo）')
  }

  const tmp = `/tmp/.ckun_sudo_${Date.now()}_${randomBytes(4).toString('hex')}`
  try {
    await host.sftpWriteFile(sshSessionId, tmp, content)
    // 重定向由 sudo 起的 sh 执行（root），目标端 tee 保留原 inode。
    const inner = `tee ${shSingleQuote(remotePath)} < ${shSingleQuote(tmp)}`
    const cmd = `sudo -S -p '' sh -c ${shSingleQuote(inner)}`
    const result = await host.execCommandWithExitCode(sshSessionId, cmd, 60, undefined, `${password}\n`)
    if (result.exitCode === 0) return
    const detail = compactDetail(result.stderr || result.stdout)
    const kind = classifyFailure(detail)
    if (kind === 'wrong-password') {
      // 密码确实被服务端拒绝：带上原文与当前账号，并点明 sudo 默认校验的是
      // 当前账号密码（只有服务器配了 targetpw/rootpw 才校验 root 密码）
      const who = await sessionUsername(host, sshSessionId)
      const whoNote = who
        ? `默认校验当前账号 ${who} 的密码，服务器配置 targetpw 时才用 root 密码`
        : '请确认这是当前账号的 sudo 密码'
      throw new Error(`sudo 密码被服务端拒绝：${detail || '未知错误'}。${whoNote}`)
    }
    if (kind === 'no-input') {
      // 「没收到密码」既可能是 stdin 没送到，也可能是服务端策略；跑一次只读自检区分
      const stdinOk = await stdinRoundTrip(host, sshSessionId)
      const who = stdinOk ? await sessionUsername(host, sshSessionId) : null
      const whoNote = who ? `；当前会话用户：${who}` : ''
      throw new Error(stdinOk
        ? `sudo 没有采用这次输入的密码（服务端：${detail}）——密码通道正常，可能是账号被锁或 sudo 策略限制${whoNote}`
        : `当前会话的 exec 通道无法把密码送到远端（服务端：${detail}），可先在终端里验证 sudo 密码`)
    }
    throw new Error(`sudo 提权写入失败：${detail || '未知错误'}`)
  } finally {
    try { await host.sftpDelete(sshSessionId, tmp) } catch { /* 临时文件残留不影响结果 */ }
  }
}
