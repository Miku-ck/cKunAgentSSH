/**
 * LocalExecManager — 用户本机一次性受控命令执行（供 Agent local_shell 工具经 Bridge 调用）
 *
 * 安全边界：
 * - 只跑在用户面前的桌面端（Electron 主进程），与 Python 后端所在机器无关；
 *   后端 bridge 不可用时会 fail-closed，绝不回退到后端 Python 本机执行。
 * - 不做长驻交互式 PTY：用一次性非交互子进程跑完即退，固定白名单 shell + 固定参数模板，
 *   模型只能传命令串，不能传任意解释器路径或自定义启动参数。
 * - OS 画像走 Node `os` 模块直读（不执行 shell），零命令注入面。
 * - 超时杀整棵进程树（Windows taskkill /T /F，POSIX 进程组 SIGKILL）；输出有字节上限。
 */
import { spawn, execFile } from 'child_process'
import type { ChildProcess } from 'child_process'
import os from 'os'

const DEFAULT_TIMEOUT_S = 30
const MIN_TIMEOUT_S = 1
const MAX_TIMEOUT_S = 120
const MAX_COMMAND_CHARS = 20_000
const MAX_STREAM_BYTES = 64 * 1024
const MAX_CONCURRENT = 3
/** 终止发出后仍未收到 close/error 的兜底收敛时长（防僵死进程永久占住并发槽） */
const KILL_GRACE_MS = 2000

interface ShellSpec {
  key: string
  label: string
  bin: string
  argsPrefix: string[]
}

export interface LocalProbeResult {
  platform: string
  platform_label: string
  release: string
  version: string
  arch: string
  shell_label: string
  default_cwd: string
  user: string
}

export interface LocalExecResult {
  success: boolean
  output: string
  error: string
  exit_code: number | null
  timed_out: boolean
}

export interface LocalKillResult {
  found: boolean
  signaled: boolean
}

/** 按平台给出受控 shell 白名单（不接受模型传任意可执行路径） */
export function localShellSpecs(platform: NodeJS.Platform): ShellSpec[] {
  if (platform === 'win32') {
    return [
      // 注意：cmd 必须配 windowsVerbatimArguments 原样传命令串，否则 Node 会把内嵌 " 转成字面 \"；
      // 不要带 /s：/s 的剥引号规则会让带引号的首段参数误判边界。PowerShell 则相反，用默认转义最稳。
      // 固定解释器而非读 COMSPEC：进程环境变量可被篡改，一旦指向任意可执行文件，
      // 固定参数模板 + windowsVerbatimArguments 就会变成任意程序启动面。
      { key: 'cmd', label: 'cmd.exe', bin: 'cmd.exe', argsPrefix: ['/d', '/c'] },
      { key: 'powershell', label: 'powershell.exe', bin: 'powershell.exe', argsPrefix: ['-NoLogo', '-NoProfile', '-NonInteractive', '-Command'] },
    ]
  }
  return [
    { key: 'sh', label: '/bin/sh', bin: '/bin/sh', argsPrefix: ['-c'] },
    { key: 'bash', label: '/bin/bash', bin: '/bin/bash', argsPrefix: ['-c'] },
    { key: 'zsh', label: '/bin/zsh', bin: '/bin/zsh', argsPrefix: ['-c'] },
  ]
}

export function resolveLocalShell(platform: NodeJS.Platform, shellRaw?: string): ShellSpec | null {
  const specs = localShellSpecs(platform)
  const want = (shellRaw || '').trim().toLowerCase()
  if (!want) return specs[0]
  return (
    specs.find(
      s => s.key === want || s.label.toLowerCase() === want || s.bin.toLowerCase() === want
        || (want === 'powershell.exe' && s.key === 'powershell') || (want === 'cmd.exe' && s.key === 'cmd'),
    ) || null
  )
}

function platformLabel(platform: string): string {
  if (platform === 'win32') return 'Windows'
  if (platform === 'darwin') return 'macOS'
  if (platform === 'linux') return 'Linux'
  return platform
}

type SpawnLike = typeof spawn
type KillTreeLike = (child: ChildProcess) => void

function defaultKillTree(platform: NodeJS.Platform, child: ChildProcess): void {
  const pid = child.pid
  if (!pid) return
  if (platform === 'win32') {
    execFile('taskkill', ['/pid', String(pid), '/T', '/F'], () => {
      try { child.kill('SIGKILL') } catch { /* 进程已退出 */ }
    })
    return
  }
  try {
    process.kill(-pid, 'SIGKILL')
  } catch {
    try { child.kill('SIGKILL') } catch { /* 进程已退出 */ }
  }
}

interface RunningEntry {
  child: ChildProcess
  forceFinish: () => void
}

export class LocalExecManager {
  private running = new Map<string, RunningEntry>()
  private killGraces = new Map<string, ReturnType<typeof setTimeout>>()
  private platform: NodeJS.Platform
  private spawnFn: SpawnLike
  private killTreeFn: KillTreeLike

  constructor(deps?: { platform?: NodeJS.Platform; spawnFn?: SpawnLike; killTreeFn?: KillTreeLike }) {
    this.platform = deps?.platform ?? process.platform
    this.spawnFn = deps?.spawnFn ?? spawn
    this.killTreeFn = deps?.killTreeFn ?? ((child) => defaultKillTree(this.platform, child))
  }

  /** 超时/主动 kill 后武装兜底定时器：进程树清理失败时仍强制 settle 并释放并发槽 */
  private armKillGrace(key: string, forceFinish: () => void): void {
    if (!this.running.has(key)) return
    const prev = this.killGraces.get(key)
    if (prev) clearTimeout(prev)
    this.killGraces.set(key, setTimeout(() => {
      this.killGraces.delete(key)
      forceFinish()
    }, KILL_GRACE_MS))
  }

  probe(): LocalProbeResult {
    let username = ''
    try {
      username = os.userInfo().username.slice(0, 32)
    } catch {
      /* 无用户环境变量时用户名留空即可，不影响探测 */
    }
    const spec = localShellSpecs(this.platform)[0]
    return {
      platform: this.platform,
      platform_label: platformLabel(this.platform),
      release: os.release(),
      version: os.version(),
      arch: os.arch(),
      shell_label: spec.label,
      default_cwd: os.homedir(),
      user: username,
    }
  }

  async exec(
    command: string,
    timeoutSec: number = DEFAULT_TIMEOUT_S,
    execId?: string,
    shellRaw?: string,
  ): Promise<LocalExecResult> {
    const cmd = (command || '').trim()
    if (!cmd) return { success: false, output: '', error: '命令为空，未执行', exit_code: null, timed_out: false }
    if (cmd.length > MAX_COMMAND_CHARS) {
      return { success: false, output: '', error: '命令长度超限，未执行', exit_code: null, timed_out: false }
    }
    if (this.running.size >= MAX_CONCURRENT) {
      return { success: false, output: '', error: '本机命令并发已达上限（3），请等待前序命令完成', exit_code: null, timed_out: false }
    }
    const spec = resolveLocalShell(this.platform, shellRaw)
    if (!spec) {
      const allowed = localShellSpecs(this.platform).map(s => s.key).join(' / ')
      return { success: false, output: '', error: `不支持的 shell「${shellRaw}」，仅支持：${allowed}`, exit_code: null, timed_out: false }
    }
    const tSec = Math.max(MIN_TIMEOUT_S, Math.min(MAX_TIMEOUT_S, Number.isFinite(timeoutSec) ? timeoutSec : DEFAULT_TIMEOUT_S))

    return await new Promise<LocalExecResult>((resolve) => {
      let child: ChildProcess
      const isWin = this.platform === 'win32'
      try {
        child = this.spawnFn(spec.bin, [...spec.argsPrefix, cmd], {
          cwd: os.homedir(),
          windowsHide: true,
          // 仅 cmd 原样透传 argv 末尾命令串；PowerShell 依赖 Node 默认 C-runtime 引号转义
          windowsVerbatimArguments: isWin && spec.key === 'cmd',
          stdio: ['ignore', 'pipe', 'pipe'],
          detached: !isWin,
        })
      } catch (e) {
        resolve({ success: false, output: '', error: `无法启动本机 shell（${spec.label}）：${(e as Error).message}`, exit_code: null, timed_out: false })
        return
      }

      // 先按字节攒 Buffer，close 时一次性解码：既避免 chunk 边界切断多字节汉字，又能处理 Windows GBK 输出
      const outChunks: Buffer[] = []
      const errChunks: Buffer[] = []
      let outBytes = 0
      let errBytes = 0
      let settled = false
      let timedOut = false
      const regKey = execId && /^[0-9a-f]{32}$/.test(execId) ? execId : `anon-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
      let timer: ReturnType<typeof setTimeout> | undefined

      const pushCapped = (target: Buffer[], chunk: Buffer | string, used: number): number => {
        if (used >= MAX_STREAM_BYTES) return used
        const buf = Buffer.isBuffer(chunk) ? chunk : Buffer.from(String(chunk), 'utf-8')
        const slice = buf.subarray(0, MAX_STREAM_BYTES - used)
        target.push(slice)
        return used + slice.length
      }
      // cmd 与未改码页的 Windows PowerShell 管道输出均为系统 ANSI/OEM GBK；用户显式 chcp 65001 时走 UTF-8
      const winUtf8 = isWin && /chcp\s+65001/i.test(cmd)
      const decode = (chunks: Buffer[]) => {
        const buf = Buffer.concat(chunks)
        return new TextDecoder(isWin && !winUtf8 ? 'gbk' : 'utf-8').decode(buf)
      }

      const finish = (code: number | null, spawnErr?: string) => {
        if (settled) return
        settled = true
        if (timer) clearTimeout(timer)
        const grace = this.killGraces.get(regKey)
        if (grace) clearTimeout(grace)
        this.killGraces.delete(regKey)
        this.running.delete(regKey)
        const stderr = spawnErr || decode(errChunks).trim()
        const errorMsg = timedOut
          ? `命令执行超时（${tSec}s）已终止本机进程树`
          : (code !== 0 ? (stderr || `命令退出码 ${code ?? 'null'}`) : stderr)
        resolve({
          success: code === 0 && !timedOut,
          output: decode(outChunks),
          error: errorMsg,
          exit_code: code,
          timed_out: timedOut,
        })
      }
      const forceFinish = () => finish(null)
      this.running.set(regKey, { child, forceFinish })

      timer = setTimeout(() => {
        timedOut = true
        // 先武装 2s 兜底再发起杀进程：即便 taskkill / SIGKILL 失败或子进程僵死，
        // Promise 与 running 槽位也必然收敛，不会把 MAX_CONCURRENT 打满后永久拒绝新命令。
        this.armKillGrace(regKey, forceFinish)
        this.killTreeFn(child)
      }, tSec * 1000)

      child.stdout?.on('data', (chunk: Buffer | string) => {
        outBytes = pushCapped(outChunks, chunk, outBytes)
      })
      child.stderr?.on('data', (chunk: Buffer | string) => {
        errBytes = pushCapped(errChunks, chunk, errBytes)
      })
      child.on('error', (e: Error) => finish(null, `本机进程启动/运行异常：${e.message}`))
      child.on('close', (code: number | null) => finish(code))
    })
  }

  kill(execId: string): LocalKillResult {
    const entry = this.running.get(execId)
    if (!entry) return { found: false, signaled: false }
    this.armKillGrace(execId, entry.forceFinish)
    this.killTreeFn(entry.child)
    return { found: true, signaled: true }
  }

  killAll(): void {
    for (const entry of this.running.values()) {
      this.killTreeFn(entry.child)
      entry.forceFinish()
    }
    for (const grace of this.killGraces.values()) clearTimeout(grace)
    this.killGraces.clear()
    this.running.clear()
  }
}
