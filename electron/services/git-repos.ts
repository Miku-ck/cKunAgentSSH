/**
 * Git 仓库管理 —— 主进程服务（本地仓库注册表 git-repos.json + 本地 git 执行）。
 *
 * 持久化骨架照抄 github-accel.ts（读-改-写经 enqueue 串行化 / tmp+rename 原子写 /
 * 损坏隔离备份）。git 一律 execFile + `-C <path>` 参数数组（不经 shell，无注入面）；
 * 解析与命令构造的纯逻辑在 shared/git-repos-core.ts（单测在 electron/git-repos-core.test.ts）。
 * 远程仓库不在此处执行：渲染层构造命令经 sshExec 下发（同 Docker 路线），
 * 本服务只替渲染层保管「按 connectionId 记忆的远端路径表」。
 */
import { app } from 'electron'
import { join, dirname, basename } from 'path'
import { readFile, writeFile, rename, mkdir, unlink } from 'fs/promises'
import { existsSync } from 'fs'
import { execFile } from 'child_process'
import {
  GIT_LOG_FORMAT,
  buildGraphLogArgs,
  classifySyncEndpoint,
  deriveSyncConfig,
  firstLine,
  friendlyGitError,
  interpretPush,
  isValidBranchName,
  isValidCommitFiles,
  isValidCommitMsg,
  isValidRemoteRepoPath,
  parseGitLog,
  parseGitStatusPorcelain,
  parseWorktreeList,
  parseLsRemoteSha,
  parseRemoteConfig,
  parseRevListCount,
  pickRemote,
  type GitRawResult,
  type GitReposRegistry,
  type GitWorktree,
  type LocalRepoStatusResult,
  type RepoSyncConfig,
  type SyncCatchupResult,
  type SyncEndpoint,
  type SyncProbeResult,
  type SyncPushItem,
} from '../../shared/git-repos-core'
import { resolveGitExecutable } from '../utils/git-exe'

export type { GitRawResult, GitReposRegistry }

const GIT_TIMEOUT_MS = 8_000
const FETCH_TIMEOUT_MS = 60_000
/** pull 含 fetch + 合并，慢网络下给足预算 */
const PULL_TIMEOUT_MS = 120_000
/** switch / add / commit 是本地操作，常规预算 */
const ACTION_TIMEOUT_MS = 30_000
/** push 走网络（可能带新上传包），给足预算 */
const PUSH_TIMEOUT_MS = 120_000
/** statusAll 并发上限：几十个仓库时不对进程池倾泻 */
const STATUS_CONCURRENCY = 6
/** 单条命令输出上限：仓库多 / 长提交主题时 1MB 默认缓冲容易被顶爆 */
const GIT_MAX_BUFFER = 4 * 1024 * 1024
/** 超时被杀沿用 coreutils timeout 的退出码约定 */
const TIMEOUT_EXIT_CODE = 124

function getStorePath(): string {
  return join(app.getPath('userData'), 'git-repos.json')
}

function defaultRegistry(): GitReposRegistry {
  return { version: 2, local: [], remote: {}, sync: {} }
}

async function execGit(args: string[], timeoutMs = GIT_TIMEOUT_MS): Promise<GitRawResult> {
  // 打包后从资源管理器启动时 PATH 可能不含 Git for Windows；复用与 github-accel
  // 同一份解析（PATH → 常见安装目录 → 进程内缓存），解析不到才退回裸名 'git'，
  // 让原有的 git-not-found 提示继续生效。
  const exe = (await resolveGitExecutable()) ?? 'git'
  return new Promise((resolvePromise) => {
    execFile(exe, args, { timeout: timeoutMs, windowsHide: true, maxBuffer: GIT_MAX_BUFFER }, (err, stdout, stderr) => {
      if (err && (err as NodeJS.ErrnoException).code === 'ENOENT') {
        resolvePromise({ code: -1, stdout: '', stderr: 'git-not-found' })
        return
      }
      if (err) {
        const e = err as NodeJS.ErrnoException & { killed?: boolean }
        if (e.code === 'ERR_CHILD_PROCESS_STDIO_MAXBUFFER') {
          resolvePromise({ code: 1, stdout: '', stderr: `git 输出超过 ${GIT_MAX_BUFFER} 字节上限` })
          return
        }
        // 超时被杀时 err.code 为 null，只有 killed 能认出来；不折成普通失败
        if (e.killed) {
          resolvePromise({
            code: TIMEOUT_EXIT_CODE,
            stdout: String(stdout ?? ''),
            stderr: String(stderr ?? '') || `git 执行超时（${timeoutMs}ms）`,
          })
          return
        }
      }
      // execFile 的 err.code 对非零退出是数字退出码
      const code = err ? (typeof (err as unknown as { code?: number | string }).code === 'number' ? (err as unknown as { code: number }).code : 1) : 0
      resolvePromise({ code, stdout: String(stdout ?? ''), stderr: String(stderr ?? '') })
    })
  })
}

function isGitRepoPath(p: string): boolean {
  try {
    return existsSync(join(p, '.git'))
  } catch {
    return false
  }
}

/** Windows（盘符 / UNC）与 POSIX 绝对路径都认；相对路径登记进来没有意义 */
function isAbsolutePath(p: string): boolean {
  return /^[a-zA-Z]:[\\/]/.test(p) || p.startsWith('\\\\') || p.startsWith('/')
}

/**
 * 执行入口的形态复检：trim 后必须是绝对路径，拒绝空串与相对路径（相对路径会
 * 挂在主进程 cwd 上解析，结果不可预期）。注意它不校验「是否登记过」—— 任何
 * 绝对路径都放行，把执行范围收窄到 git 工作区的是下面这层 assertRepoPath。
 */
function assertAbsolutePath(p: string): string {
  const v = String(p ?? '').trim()
  if (!isAbsolutePath(v)) throw new Error(`非法路径（须为绝对路径）: ${v || '(空)'}`)
  return v
}

/** 读写动作入口：绝对路径形态之外，还确认当下 .git 仍在（注册后目录可能被删/换）。
 *  同样不是登记白名单：注册表只负责 UI 列表，这里拦的是「路径失形」与「目录已不是
 *  仓库」两类失效态。 */
function assertRepoPath(p: string): string {
  const v = assertAbsolutePath(p)
  if (!isGitRepoPath(v)) throw new Error(`不是 git 仓库（目录下没有 .git）: ${v}`)
  return v
}

async function quarantineCorruptFile(path: string, raw: string): Promise<void> {
  try {
    const bak = `${path}.corrupt-${Date.now()}.bak`
    try {
      await rename(path, bak)
    } catch {
      await writeFile(bak, raw, 'utf-8')
    }
    console.warn(`[GitRepos] 损坏文件已备份到: ${bak}`)
  } catch (e) {
    console.warn('[GitRepos] 备份损坏文件失败:', e)
  }
}

/** 注册表来自磁盘（外部可改）：本地路径只留绝对路径，去重 */
function sanitizeLocalPaths(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  const out = new Set<string>()
  for (const p of value) {
    if (typeof p === 'string' && isAbsolutePath(p)) out.add(p)
  }
  return [...out]
}

/** 远端路径同理只留可安全拼进远程命令的 POSIX 绝对路径，去重 */
function sanitizeRemotePaths(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  const out = new Set<string>()
  for (const p of value) {
    if (typeof p === 'string' && isValidRemoteRepoPath(p)) out.add(p)
  }
  return [...out]
}

/** 三仓同步配置消毒：键 = 本地绝对路径，值 = 非空 primary + 字符串数组 mirrors */
function sanitizeSyncConfigs(value: unknown): Record<string, RepoSyncConfig> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
  const out: Record<string, RepoSyncConfig> = {}
  for (const [path, cfg] of Object.entries(value as Record<string, unknown>)) {
    if (!isAbsolutePath(path) || !cfg || typeof cfg !== 'object') continue
    const c = cfg as { primary?: unknown; mirrors?: unknown }
    const primary = typeof c.primary === 'string' ? c.primary.trim() : ''
    if (!primary) continue
    const mirrors = (Array.isArray(c.mirrors) ? c.mirrors : []).filter((m): m is string => typeof m === 'string' && m !== primary)
    out[path] = { primary, mirrors: [...new Set(mirrors)] }
  }
  return out
}

async function readRegistryFromDisk(): Promise<GitReposRegistry> {
  const path = getStorePath()
  if (!existsSync(path)) return defaultRegistry()
  let raw: string
  try {
    raw = await readFile(path, 'utf-8')
  } catch (e) {
    // 读失败向上抛，防止后续写以出厂配置覆写用户配置（tunnel-store 同口径）
    throw new Error(`读取仓库注册表失败（文件可能被占用或权限不足，请重试）: ${e instanceof Error ? e.message : String(e)}`)
  }
  try {
    const obj = JSON.parse(raw)
    if (!obj || typeof obj !== 'object') {
      await quarantineCorruptFile(path, raw)
      return defaultRegistry()
    }
    // version 1（无 sync 段）读进来即升 2：sync 缺省时探测端按 deriveSyncConfig 推默认
    return {
      version: 2,
      local: sanitizeLocalPaths(obj.local),
      remote: obj.remote && typeof obj.remote === 'object'
        ? Object.fromEntries(
            Object.entries(obj.remote).map(([k, v]) => [k, sanitizeRemotePaths(v)]),
          )
        : {},
      sync: sanitizeSyncConfigs(obj.sync),
    }
  } catch (e) {
    if (e instanceof SyntaxError) {
      console.warn('[GitRepos] git-repos.json 损坏（JSON 解析失败），已隔离原文件')
      await quarantineCorruptFile(path, raw)
      return defaultRegistry()
    }
    throw e
  }
}

async function writeRegistryToDisk(reg: GitReposRegistry): Promise<void> {
  const path = getStorePath()
  await mkdir(dirname(path), { recursive: true })
  const tmpPath = path + '.tmp'
  const data = JSON.stringify(reg, null, 2)
  await writeFile(tmpPath, data, 'utf-8')
  // Windows rename 到已存在目标可能 EPERM/EBUSY：重试一次后回退直写（与 tunnel-store 同款）
  try {
    await rename(tmpPath, path)
  } catch (err) {
    const code = (err as NodeJS.ErrnoException)?.code
    if (code === 'EPERM' || code === 'EACCES' || code === 'EBUSY') {
      await new Promise(r => setTimeout(r, 200))
      try {
        await rename(tmpPath, path)
        return
      } catch {
        await writeFile(path, data, 'utf-8')
        try { await unlink(tmpPath) } catch { /* ignore */ }
      }
    } else {
      throw err
    }
  }
}

export class GitReposService {
  /** 读-改-写串行化（与 GithubAccelService.enqueue 同款） */
  private queue: Promise<unknown> = Promise.resolve()

  private enqueue<T>(op: () => Promise<T>): Promise<T> {
    const run = this.queue.then(op)
    this.queue = run.catch(() => undefined)
    return run
  }

  getRegistry(): Promise<GitReposRegistry> {
    return this.enqueue(() => readRegistryFromDisk())
  }

  /** 任务台「工作树」落点：枚举该仓库的全部 git worktree（含主仓与分支工作树）。
   *  只读；路径仍须是登记的绝对路径且当下仍是 git 仓库。linked worktree 的
   *  路径由 porcelain 原样给出，选作 cwd 前不再二次校验 —— 那份输出即权威。 */
  async listWorktrees(path: string): Promise<GitWorktree[]> {
    const p = assertRepoPath(path)
    const res = await execGit(['-C', p, 'worktree', 'list', '--porcelain'])
    if (res.code !== 0) {
      throw new Error(
        res.code === -1
          ? '未检测到 git（请安装 git 或加入 PATH）'
          : (firstLine(res.stderr) || `git worktree list 退出码 ${res.code}`),
      )
    }
    return parseWorktreeList(res.stdout)
  }

  /**
   * 新建工作树（参考 Trae 的「任务驱动」形态）：从当前 HEAD 拉出新分支并签出到
   * 独立目录，成功即返回可直接落点的 worktree。目录建在仓库旁，名 = <仓库名>-<分支名
   * 中的 / 换 ->（如 D:\ws\cKunMTIE + feat/ai-ab12 → D:\ws\cKunMTIE-feat-ai-ab12），
   * 与主仓共享 .git，提交即时可见。分支查重与目标目录查重都先走一步，报错早于动手。
   */
  async createWorktree(path: string, branch: string): Promise<GitWorktree> {
    const repoPath = assertRepoPath(path)
    const name = String(branch ?? '').trim()
    if (!isValidBranchName(name)) throw new Error(`非法分支名: ${name || '(空)'}`)
    const dup = await execGit(['-C', repoPath, 'show-ref', '--verify', '--quiet', `refs/heads/${name}`])
    if (dup.code === 0) throw new Error(`分支已存在: ${name}`)
    const wtPath = join(dirname(repoPath), `${basename(repoPath)}-${name.replace(/[\\/]+/g, '-')}`)
    if (existsSync(wtPath)) throw new Error(`目标目录已存在: ${wtPath}`)
    const res = await execGit(['-C', repoPath, 'worktree', 'add', '-b', name, wtPath], ACTION_TIMEOUT_MS)
    if (res.code !== 0) {
      throw new Error(
        res.code === -1
          ? '未检测到 git（请安装 git 或加入 PATH）'
          : (firstLine(res.stderr) || `git worktree add 退出码 ${res.code}`),
      )
    }
    // 返回值从 worktree list 回读（单一事实源）：porcelain 的路径分隔符/大小写与
    // 我们拼的字符串可能不同（Windows 上 git 输出正斜杠），直接回读保证与后续
    // loadWorktrees 的条目逐字一致，chooseWorktree 的同路径复用才找得到。
    const norm = (p: string) => p.replace(/\\/g, '/').toLowerCase()
    const list = await this.listWorktrees(repoPath)
    const created = list.find(w => norm(w.path) === norm(wtPath))
    if (!created) throw new Error('工作树已创建，但未能在列表中确认（请刷新后重试）')
    return created
  }

  /** 清理失效工作树记录（git worktree prune）：目录已被手动删除的登记项清出，
   *  只动 git 的管理数据，绝不触碰任何现存目录。 */
  async pruneWorktrees(path: string): Promise<GitRawResult> {
    return execGit(['-C', assertRepoPath(path), 'worktree', 'prune'], ACTION_TIMEOUT_MS)
  }

  /** 登记本地仓库：绝对路径 + 目录下有 .git；重复登记幂等 */
  async addLocal(path: string): Promise<GitReposRegistry> {
    return this.enqueue(async () => {
      const p = String(path || '').trim()
      if (!isAbsolutePath(p)) throw new Error('请提供仓库的绝对路径')
      if (!isGitRepoPath(p)) throw new Error(`${p} 下没有 .git，不是 git 仓库`)
      const reg = await readRegistryFromDisk()
      if (!reg.local.includes(p)) reg.local.push(p)
      await writeRegistryToDisk(reg)
      return reg
    })
  }

  /** 仅从注册表移除，绝不触碰磁盘文件 */
  async removeLocal(path: string): Promise<GitReposRegistry> {
    return this.enqueue(async () => {
      const reg = await readRegistryFromDisk()
      reg.local = reg.local.filter(p => p !== path)
      await writeRegistryToDisk(reg)
      return reg
    })
  }

  /** 远端路径表按 connectionId 记忆（完整覆盖写，调用方给出增删后的全集） */
  async setRemotePaths(connectionId: string, paths: string[]): Promise<GitReposRegistry> {
    return this.enqueue(async () => {
      const key = String(connectionId || '').trim()
      if (!key) throw new Error('缺少连接标识，无法记忆远端仓库')
      const list = [...new Set(
        (Array.isArray(paths) ? paths : [])
          .map(p => String(p || '').trim())
          .filter(Boolean),
      )]
      const invalid = list.find(p => !isValidRemoteRepoPath(p))
      if (invalid) throw new Error(`非法远端仓库路径（须为无引号/控制字符的绝对 POSIX 路径）: ${invalid}`)
      const reg = await readRegistryFromDisk()
      if (list.length) reg.remote[key] = list
      else delete reg.remote[key]
      await writeRegistryToDisk(reg)
      return reg
    })
  }

  /** 单仓一次取数：status / 最近提交 / remote 配置三条 execFile 并行 */
  private async statusOne(path: string): Promise<LocalRepoStatusResult> {
    const [st, lg, og] = await Promise.all([
      execGit(['-C', path, '-c', 'core.quotePath=false', 'status', '--porcelain=v1', '-b', '--ignore-submodules=dirty']),
      execGit(['-C', path, 'log', '-1', `--format=${GIT_LOG_FORMAT}`]),
      // get-regexp 取全部远端：远端不叫 origin（gitee / upstream / 自定义名）同样能展示
      execGit(['-C', path, 'config', '--get-regexp', '^remote\\..*\\.url$']),
    ])
    if (st.code !== 0) {
      return {
        path,
        ok: false,
        error: st.code === -1 ? '未检测到 git（请安装 git 或加入 PATH）' : (firstLine(st.stderr) || `git status 退出码 ${st.code}`),
      }
    }
    const status = parseGitStatusPorcelain(st.stdout)
    const pick = pickRemote(parseRemoteConfig(og.stdout), status.upstream)
    return {
      path,
      ok: true,
      status,
      lastCommit: lg.code === 0 ? (parseGitLog(lg.stdout)[0] ?? null) : null,
      originUrl: pick?.url ?? null,
      remoteName: pick?.name ?? null,
      remotes: parseRemoteConfig(og.stdout),
    }
  }

  /** 逐仓取数（并发上限分批）；单仓失败不拖垮整批，按行上浮；非法路径条目直接丢弃 */
  async statusAll(paths: string[]): Promise<LocalRepoStatusResult[]> {
    const list = [...new Set(Array.isArray(paths) ? paths.filter(p => isAbsolutePath(String(p ?? ''))) : [])]
    const results: LocalRepoStatusResult[] = []
    for (let i = 0; i < list.length; i += STATUS_CONCURRENCY) {
      const batch = await Promise.all(list.slice(i, i + STATUS_CONCURRENCY).map(p => this.statusOne(p)))
      results.push(...batch)
    }
    return results
  }

  async fetchOne(path: string): Promise<GitRawResult> {
    return execGit(['-C', assertRepoPath(path), 'fetch', '--all', '--prune'], FETCH_TIMEOUT_MS)
  }

  async pullOne(path: string): Promise<GitRawResult> {
    return execGit(['-C', assertRepoPath(path), 'pull', '--ff-only'], PULL_TIMEOUT_MS)
  }

  /** 切换分支：git 自身的安全边界（未提交变更冲突时拒绝）就是这里的安全策略，不 stash 不丢弃 */
  async switchBranch(path: string, branch: string): Promise<GitRawResult> {
    const repoPath = assertRepoPath(path)
    const name = String(branch ?? '').trim()
    if (!isValidBranchName(name)) throw new Error(`非法分支名: ${name || '(空)'}`)
    return execGit(['-C', repoPath, 'switch', name], ACTION_TIMEOUT_MS)
  }

  /** 提交所选文件：add（覆盖未跟踪）→ commit -- pathspec（只提交所选，忽略其余已暂存） */
  async commitOne(path: string, files: string[], msg: string): Promise<GitRawResult> {
    const repoPath = assertRepoPath(path)
    if (!isValidCommitFiles(files)) throw new Error('未选择要提交的文件，或文件路径非法')
    if (!isValidCommitMsg(msg)) throw new Error('提交信息为空、超长（>200 字符）或含控制字符')
    const paths = files.map(f => f.trim())
    const added = await execGit(['-C', repoPath, 'add', '--', ...paths], ACTION_TIMEOUT_MS)
    if (added.code !== 0) return added
    return execGit(['-C', repoPath, 'commit', '-m', msg.trim(), '--', ...paths], ACTION_TIMEOUT_MS)
  }

  /** 选中文件（pathspec）对 HEAD 的 diff：供提交信息 AI 归纳（只读，-U2 收敛上下文，
   *  pathspec 校验与 commitOne 同口径）。空仓库无 HEAD → 非零退出，调用侧退回清单推断 */
  async diffFiles(path: string, files: string[]): Promise<GitRawResult> {
    const repoPath = assertRepoPath(path)
    if (!isValidCommitFiles(files)) throw new Error('未选择文件，或文件路径非法')
    return execGit(
      ['-C', repoPath, '-c', 'core.quotePath=false', 'diff', 'HEAD', '-U2', '--', ...files.map(f => f.trim())],
      ACTION_TIMEOUT_MS,
    )
  }

  /**
   * 推送：目标统一为主仓（deriveSyncConfig().primary，GitCode 优先）。
   * 上游已指向主仓 → 直接 push；否则 push -u 主仓 建立跟踪。
   * 无 gitcode 远端时主仓回退 origin/首个（保持既有可用行为）。
   */
  async pushOne(path: string): Promise<GitRawResult> {
    const repoPath = assertRepoPath(path)
    const head = await execGit(['-C', repoPath, 'rev-parse', '--abbrev-ref', 'HEAD'])
    const branch = head.stdout.trim()
    if (!branch || branch === 'HEAD') {
      return { code: 1, stdout: '', stderr: 'HEAD 游离（detached HEAD），没有可推送的分支' }
    }
    const upstream = await execGit(['-C', repoPath, 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{u}'])
    const remotesRaw = await execGit(['-C', repoPath, 'config', '--get-regexp', '^remote\\..*\\.url$'])
    const remotes = parseRemoteConfig(remotesRaw.stdout)
    const primary = deriveSyncConfig(remotes).primary
    if (!primary) {
      return { code: 1, stdout: '', stderr: '没有配置远程仓库，无法推送' }
    }
    const upstreamName = upstream.code === 0 ? upstream.stdout.trim().split('/')[0] : null
    if (upstreamName === primary) {
      return execGit(['-C', repoPath, 'push'], PUSH_TIMEOUT_MS)
    }
    return execGit(['-C', repoPath, 'push', '-u', primary, branch], PUSH_TIMEOUT_MS)
  }

  /** 详情三段原始输出（解析在渲染层 parseRepoDetailSections，单测共用同一份） */
  async detail(path: string): Promise<{ ok: boolean; error?: string; statusRaw?: string; branchRaw?: string; logRaw?: string }> {
    const repoPath = assertRepoPath(path)
    const [st, br, lg] = await Promise.all([
      execGit(['-C', repoPath, '-c', 'core.quotePath=false', 'status', '--porcelain=v1', '--ignore-submodules=dirty']),
      execGit(['-C', repoPath, 'branch', '-vv']),
      execGit(['-C', repoPath, 'log', '-20', `--format=${GIT_LOG_FORMAT}`]),
    ])
    if (st.code !== 0) {
      return { ok: false, error: firstLine(st.stderr) || '取数失败' }
    }
    return { ok: true, statusRaw: st.stdout, branchRaw: br.stdout, logRaw: lg.stdout }
  }

  /** 提交图谱原始输出（解析在渲染层 parseGraphLog，单测共用同一份）；limit 上限在 core 收口 */
  async graphLog(path: string, limit: number): Promise<GitRawResult> {
    return execGit(['-C', assertRepoPath(path), ...buildGraphLogArgs(limit)])
  }
  // ── 三仓同步（主仓 + 只读镜像）：探针 / 补齐 / 合并 ──

  /** 读取单仓的同步配置：按固定优先级自动推导主仓（gitcode → gitee → github → 其余远端） */
  private async syncConfigOf(_repoPath: string, _branch: string, remotes: Record<string, string>): Promise<RepoSyncConfig> {
    return deriveSyncConfig(remotes)
  }


  /** 单仓同步探测：全部远端各跑一次 ls-remote（只比 SHA 不拉对象），按端点分型 */
  async syncProbeOne(path: string): Promise<SyncProbeResult> {
    const repoPath = assertRepoPath(path)
    const base: SyncProbeResult = { path: repoPath, ok: false, branch: '', headSha: '', primary: '', endpoints: [], probedAt: Date.now() }
    const [head, sha, remotesRaw] = await Promise.all([
      execGit(['-C', repoPath, 'rev-parse', '--abbrev-ref', 'HEAD']),
      execGit(['-C', repoPath, 'rev-parse', 'HEAD']),
      execGit(['-C', repoPath, 'config', '--get-regexp', '^remote\\..*\\.url$']),
    ])
    if (head.code !== 0) {
      return { ...base, error: head.code === -1 ? '未检测到 git（请安装 git 或加入 PATH）' : (firstLine(head.stderr) || 'git rev-parse 失败') }
    }
    const branch = head.stdout.trim()
    if (!branch || branch === 'HEAD') {
      return { ...base, error: 'HEAD 游离（detached HEAD），没有可比对的分支' }
    }
    const remotes = parseRemoteConfig(remotesRaw.stdout)
    const names = Object.keys(remotes).sort()
    const headSha = sha.stdout.trim()
    if (!names.length || !headSha) {
      return { ...base, ok: true, branch, headSha, primary: '', endpoints: [] }
    }
    const cfg = await this.syncConfigOf(repoPath, branch, remotes)
    // 各远端并行 ls-remote（彼此独立，慢远端不拖累快远端）；超时口径同 fetch
    const endpoints: SyncEndpoint[] = await Promise.all(names.map(async (name): Promise<SyncEndpoint> => {
      const role = name === cfg.primary ? 'primary' : 'mirror'
      const ep: SyncEndpoint = { name, url: remotes[name], role, state: 'unknown', sha: null, behind: 0 }
      const ls = await execGit(['-C', repoPath, 'ls-remote', name, branch], FETCH_TIMEOUT_MS)
      const remoteSha = ls.code === 0 ? parseLsRemoteSha(ls.stdout) : null
      if (!remoteSha) {
        return { ...ep, state: 'unknown', error: ls.code === 0 ? '远端没有该分支' : friendlyGitError(ls.stderr, 'ls-remote 失败') }
      }
      if (remoteSha === headSha) return { ...ep, state: 'ok', sha: remoteSha }
      // SHA 不一致 → 问 rev-list 分型（本地不认识远端 SHA 时它非零退出 → 分叉）
      const counts = await execGit(['-C', repoPath, 'rev-list', '--left-right', '--count', `HEAD...${remoteSha}`])
      const parsed = counts.code === 0 ? parseRevListCount(counts.stdout) : null
      const state = classifySyncEndpoint(headSha, remoteSha, parsed)
      return { ...ep, state, sha: remoteSha, behind: state === 'behind' ? (parsed?.left ?? 0) : 0 }
    }))
    return { ...base, ok: true, branch, headSha, primary: cfg.primary, endpoints, probedAt: Date.now() }
  }

  /** 逐仓同步探测（并发上限分批，与 statusAll 同款；单仓失败按行上浮） */
  async syncProbeAll(paths: string[]): Promise<SyncProbeResult[]> {
    const list = [...new Set(Array.isArray(paths) ? paths.filter(p => isAbsolutePath(String(p ?? ''))) : [])]
    const results: SyncProbeResult[] = []
    for (let i = 0; i < list.length; i += STATUS_CONCURRENCY) {
      const batch = await Promise.all(list.slice(i, i + STATUS_CONCURRENCY).map(async p => {
        try {
          return await this.syncProbeOne(p)
        } catch (e) {
          return { path: p, ok: false, error: e instanceof Error ? e.message : String(e), branch: '', headSha: '', primary: '', endpoints: [], probedAt: Date.now() } satisfies SyncProbeResult
        }
      }))
      results.push(...batch)
    }
    return results
  }

  /**
   * 补齐落后远端：先探测再逐家 `push <remote> <branch> --follow-tags`（非原子，
   * 逐家回报）。只推 behind 态（快进）；ok 跳过、diverged/unknown 跳过并说明原因 ——
   * 分叉必须显式合并，绝不 force。remotes 缺省 = 全部落后远端，传单元素 = 单家补齐。
   */
  async syncCatchup(path: string, remotes?: string[]): Promise<SyncCatchupResult> {
    const repoPath = assertRepoPath(path)
    const probe = await this.syncProbeOne(repoPath)
    if (!probe.ok) {
      throw new Error(probe.error || '探测失败，无法补齐')
    }
    const filter = Array.isArray(remotes) && remotes.length ? new Set(remotes.map(r => String(r ?? '').trim()).filter(Boolean)) : null
    const items: SyncPushItem[] = []
    for (const ep of probe.endpoints) {
      if (filter && !filter.has(ep.name)) continue
      if (ep.state === 'ok') {
        items.push({ remote: ep.name, outcome: 'skipped', message: '已一致，无需补齐' })
        continue
      }
      if (ep.state === 'diverged') {
        items.push({ remote: ep.name, outcome: 'skipped', message: '已分叉：先拉取合并，绝不强推覆盖' })
        continue
      }
      if (ep.state === 'unknown') {
        items.push({ remote: ep.name, outcome: 'skipped', message: ep.error || '探测失败，无法补齐' })
        continue
      }
      const push = await execGit(['-C', repoPath, 'push', ep.name, probe.branch, '--follow-tags'], PUSH_TIMEOUT_MS)
      const verdict = interpretPush(push.stdout, push.stderr, push.code)
      items.push({
        remote: ep.name,
        outcome: verdict.kind === 'pushed' ? 'pushed' : verdict.kind === 'rejected' ? 'rejected' : 'failed',
        message: verdict.message,
      })
    }
    return { path: repoPath, items }
  }

  /** 分叉合并：fetch 该远端当前分支 → merge --ff-only FETCH_HEAD（真分叉时 git 拒绝，不自动合并） */
  async syncMerge(path: string, remote: string): Promise<GitRawResult> {
    const repoPath = assertRepoPath(path)
    const name = String(remote ?? '').trim()
    if (!isValidBranchName(name)) throw new Error(`非法远端名: ${name || '(空)'}`)
    const head = await execGit(['-C', repoPath, 'rev-parse', '--abbrev-ref', 'HEAD'])
    const branch = head.stdout.trim()
    if (!branch || branch === 'HEAD') {
      return { code: 1, stdout: '', stderr: 'HEAD 游离（detached HEAD），没有可合并的分支' }
    }
    const fetched = await execGit(['-C', repoPath, 'fetch', name, branch], FETCH_TIMEOUT_MS)
    if (fetched.code !== 0) return fetched
    return execGit(['-C', repoPath, 'merge', '--ff-only', 'FETCH_HEAD'], PULL_TIMEOUT_MS)
  }
}
