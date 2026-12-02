/**
 * Git 三仓同步 —— 纯逻辑（端点三态 / ls-remote 与 rev-list 解析 / 主仓推导）。
 *
 * 2026-12-02 自 git-repos-core.ts 拆出（大文件纪律：原文件 945 行超 800 门限，
 * 三仓同步是内聚自洽的一块 —— 同步类型 + 探针解析 + 主仓/镜像划分判据，叶子
 * 零依赖）。原模块经 `export * from './git-sync-core'` re-export 本文件全部符号，
 * 既有消费方（electron/services/git-repos.ts、GitReposPanel 等）导入路径不变；
 * 方向必须单向 —— 本文件不得 import git-repos-core，否则拆分制造出当初要消灭的环。
 *
 * 同步安全语义（判据全部集中在本文件，改任何一条都要同步 electron/git-repos.ts
 * 的执行侧）：主仓唯一可写（primaryRemoteOf / deriveSyncConfig 是唯一判据），
 * 其余远端一律只读镜像；behind 可快进补齐，diverged 必须显式合并、绝不强推。
 */

/** 三仓同步的单仓配置：主仓唯一可写，其余远端一律视为只读镜像 */
export interface RepoSyncConfig {
  /** 主仓 remote 名（推送与巡检比对的基准） */
  primary: string
  /** 只读镜像 remote 名（补齐 = 快进直推；分叉绝不覆盖） */
  mirrors: string[]
}

// ─── 三仓同步：端点三态 / ls-remote 与 rev-list 解析 / 默认配置推导 ───

/**
 * 远端端点相对本地 HEAD 的四态结论：
 * ok 一致 / behind 远端可快进（安全补齐）/ diverged 两边各有提交（必须显式合并）/
 * unknown 探测失败（网络 / 认证，state 与计数都不可信）。
 */
export type SyncEndpointState = 'ok' | 'behind' | 'diverged' | 'unknown'

/** 同步视图里的一个远端端点（探针结果行） */
export interface SyncEndpoint {
  name: string
  url: string
  role: 'primary' | 'mirror'
  state: SyncEndpointState
  /** 远端分支当前 SHA（ls-remote；探测失败为 null） */
  sha: string | null
  /** behind 态的补齐量（远端落后本地的提交数；其余态为 0） */
  behind: number
  /** unknown 态的失败原因（friendlyGitError 已翻好） */
  error?: string
}

/** 单仓一次同步探测的结果（electron/git-repos.ts syncProbe 的行结构） */
export interface SyncProbeResult {
  path: string
  ok: boolean
  error?: string
  branch: string
  headSha: string
  /** 主仓名（sync 配置或推导默认） */
  primary: string
  endpoints: SyncEndpoint[]
  /** 探测时刻（Date.now()，渲染层算「N 分钟前」用） */
  probedAt: number
}

/** 补齐回包里的单远端结论 */
export interface SyncPushItem {
  remote: string
  outcome: 'pushed' | 'rejected' | 'failed' | 'skipped'
  /** pushed 之外的中文原因（skipped 说明为何跳过） */
  message: string
}

/** 一键补齐的回包（逐家回报，非原子） */
export interface SyncCatchupResult {
  path: string
  items: SyncPushItem[]
}

/** 解析 `git ls-remote <remote> <branch>` 输出：`<sha>\t<ref>` 行取首行 sha */
export function parseLsRemoteSha(raw: string): string | null {
  for (const line of raw.split('\n')) {
    const m = line.match(/^([0-9a-f]{40})\t/)
    if (m) return m[1]
  }
  return null
}

/**
 * 解析 `git rev-list --left-right --count HEAD...<sha>`：输出 `<左>\t<右>`，
 * 左 = 仅本地有的提交数（远端落后量），右 = 仅远端有的提交数。
 * 形态不符返回 null（当作「远端有本地未见的提交」处理，见 classifySyncEndpoint）。
 */
export function parseRevListCount(raw: string): { left: number; right: number } | null {
  const m = raw.trim().match(/^(\d+)\t(\d+)$/)
  return m ? { left: Number(m[1]), right: Number(m[2]) } : null
}

/**
 * 端点三态判定：
 * - remoteSha 为 null（ls-remote 失败）→ unknown；
 * - 与本地一致 → ok；
 * - counts 为 null（远端 SHA 本地不认识：没 fetch 过的远端独有提交）→ diverged；
 * - 右为 0 且左 > 0 → behind（快进补齐左个提交）；
 * - 其余（右 > 0）→ diverged。
 */
export function classifySyncEndpoint(
  localSha: string,
  remoteSha: string | null,
  counts: { left: number; right: number } | null,
): SyncEndpointState {
  if (!remoteSha) return 'unknown'
  if (remoteSha === localSha) return 'ok'
  if (!counts) return 'diverged'
  if (counts.right === 0 && counts.left > 0) return 'behind'
  return 'diverged'
}

/** GitCode 主仓域名（host 命中即视为平台主仓，其余远端按只读镜像处理） */
const GITCODE_HOSTS = ['gitcode.com', 'gitcode.net']

/**
 * 从远端 URL 提取 host（小写）：兼容 https / ssh / git 协议与 scp 形式
 * `git@gitcode.com:owner/repo.git`。无法识别返回 null。
 */
export function remoteHostOf(url: string): string | null {
  const u = (url || '').trim()
  if (!u) return null
  // 协议形式：直接用 URL 解析
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(u)) {
    try {
      const host = new URL(u).hostname
      return host ? host.toLowerCase() : null
    } catch {
      return null
    }
  }
  // scp 形式：[user@]host:path（host 不含 / 与 :，path 可有 /）
  const scp = u.match(/^(?:[^@\s]+@)?([^:/@\s]+):/)
  if (scp) return scp[1].toLowerCase()
  return null
}

/**
 * 主仓 remote 名推导（仓库 / 同步两模块共用，唯一判据）：
 * 1) host 命中 GitCode 的远端优先（应用只推主仓，GitHub/Gitee 走平台镜像）；
 * 2) 回退 branch.<name>.remote 指向的远端；
 * 3) 回退 origin；
 * 4) 回退字典序第一个。
 * 无远端返回 null。
 */
export function primaryRemoteOf(remotes: Record<string, string>, branchRemote: string | null): string | null {
  const names = Object.keys(remotes)
  if (!names.length) return null
  const sorted = names.slice().sort()
  for (const host of GITCODE_HOSTS) {
    const hit = sorted.find(n => remoteHostOf(remotes[n]) === host)
    if (hit) return hit
  }
  if (branchRemote && names.includes(branchRemote)) return branchRemote
  if (remotes.origin) return 'origin'
  return sorted[0]
}

/**
 * 默认主仓推导（无手动配置时，也是唯一判据）：按固定优先级选主仓，其余远端全部为镜像。
 * 优先级：gitcode → gitee → github → 其余任意远端（首个）；无远端则为空。
 * 推送 / 镜像划分都以此为准。
 */
const PRIMARY_PRIORITY = ['gitcode', 'gitee', 'github']
export function deriveSyncConfig(remotes: Record<string, string>): RepoSyncConfig {
  const names = Object.keys(remotes)
  if (!names.length) return { primary: '', mirrors: [] }
  const primary = PRIMARY_PRIORITY.find(n => names.includes(n)) ?? names.find(n => !PRIMARY_PRIORITY.includes(n)) ?? ''
  return { primary, mirrors: names.filter(n => n !== primary) }
}
