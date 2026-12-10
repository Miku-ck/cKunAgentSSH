/**
 * Git for Windows 安装路径探测（原在 handlers/fs-handler.ts，迁出动机见下）。
 *
 * 为什么独立成 util：fsResolveProgram（渲染层选 Git Bash 时拿安装路径）与
 * PtyManager 的 shell 白名单（判断主进程要不要放行该路径）**都要读注册表**，
 * 却曾各持一份判据 —— 白名单只信 PATH / ProgramFiles，注册表解析出的
 * `D:\Program Files\Git\bin\bash.exe` 被自己的白名单拒掉，静默回退 cmd.exe
 * （main.log 2026-12-10 09:37:53 实例）。解析与放行必须同源，所以抽到这里
 * 供两处共用。
 */
import { existsSync } from 'fs'
import { execFileSync } from 'child_process'
import { join } from 'path'
import { resolvePowerShell } from './powershell-path'

/** 读取 Git for Windows 安装路径下的 bash.exe（优先 HKLM，fallback HKCU） */
export function findGitBashFromRegistry(): string | null {
  if (process.platform !== 'win32') return null
  // 注册表读取走 PowerShell Get-ItemProperty（与 utils/proxy.ts 同口径），不再
  // spawn reg.exe：reg.exe 是安全软件/命令黑名单的高频盯防对象，被拦时整棵
  // Electron 进程树会被连带终止。仍用 argv 数组形式 execFileSync（不经 cmd.exe
  // 拼接解析），resolvePowerShell 出绝对路径避免 PATH 裁剪环境下裸名 ENOENT。
  const psKeys = ['HKLM:\\SOFTWARE\\GitForWindows', 'HKCU:\\SOFTWARE\\GitForWindows']
  for (const key of psKeys) {
    try {
      const output = execFileSync(
        resolvePowerShell(),
        ['-NoProfile', '-NonInteractive', '-Command',
          `(Get-ItemProperty -Path '${key}' -ErrorAction Stop).InstallPath`],
        {
          encoding: 'utf-8',
          stdio: ['pipe', 'pipe', 'ignore'],
          timeout: 3000,
          windowsHide: true,
        },
      )
      const installPath = String(output ?? '').trim()
      if (!installPath) continue
      const bashPath = join(installPath, 'bin', 'bash.exe')
      if (existsSync(bashPath)) return bashPath
    } catch {
      // ignore registry errors
    }
  }
  return null
}
