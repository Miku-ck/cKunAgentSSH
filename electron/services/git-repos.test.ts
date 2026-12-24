/**
 * GitReposService 集成测试：注册表读改写 / 登记校验 / 真实 git 仓库取数。
 * git 命令在本机真实执行（spawn 一个临时仓库），覆盖「添加仓库」全链路 ——
 * 渲染层报过的登记错误在这里按同样路径复现。
 */
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { execFileSync } from 'node:child_process'
import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest'

let userDataDir = ''
vi.mock('electron', () => ({
  app: { getPath: () => userDataDir },
}))

// 服务要在 electron mock 之后导入（其 getStorePath 读 mock 的 userData）
const { GitReposService } = await import('./git-repos')
const { parseGraphLog } = await import('../../shared/git-repos-core')

let svc: InstanceType<typeof GitReposService>
let workDir = ''
let repoA = ''
let repoB = ''

/** 造一个真实 git 仓库（含一次提交），失败说明环境缺 git —— 测试本身就该红 */
function makeRepo(path: string, file: string): void {
  mkdirSync(path, { recursive: true })
  const git = (args: string[]) => execFileSync('git', ['-C', path, ...args], { stdio: 'pipe' })
  git(['init', '-b', 'main'])
  git(['config', 'user.email', 't@t'])
  git(['config', 'user.name', 't'])
  writeFileSync(join(path, file), 'hello\n')
  git(['add', file])
  git(['commit', '-m', 'init commit'])
}

beforeAll(() => {
  userDataDir = mkdtempSync(join(tmpdir(), 'gitrepos-userdata-'))
  workDir = mkdtempSync(join(tmpdir(), 'gitrepos-work-'))
  repoA = join(workDir, 'repo-a')
  repoB = join(workDir, 'nested', 'repo-b')
  makeRepo(repoA, 'a.txt')
  makeRepo(repoB, 'b.txt')
  svc = new GitReposService()
})

afterAll(() => {
  rmSync(userDataDir, { recursive: true, force: true })
  rmSync(workDir, { recursive: true, force: true })
})

describe('GitReposService 登记链路（添加仓库）', () => {
  it('空注册表出厂（version 2，含空 sync 段）', async () => {
    const reg = await svc.getRegistry()
    expect(reg).toEqual({ version: 2, local: [], remote: {}, sync: {} })
  })

  it('addLocal：合法仓库登记并持久化', async () => {
    const reg = await svc.addLocal(repoA)
    expect(reg.local).toEqual([repoA])
    // 持久化校验：新实例从盘上读回同一份
    const again = await new GitReposService().getRegistry()
    expect(again.local).toEqual([repoA])
  })

  it('addLocal：重复登记幂等', async () => {
    const reg = await svc.addLocal(repoA)
    expect(reg.local).toEqual([repoA])
  })

  it('addLocal：相对路径与无 .git 目录被拒', async () => {
    await expect(svc.addLocal('relative/path')).rejects.toThrow('绝对路径')
    await expect(svc.addLocal(workDir)).rejects.toThrow('不是 git 仓库')
  })

  it('removeLocal 仅从注册表移除', async () => {
    await svc.addLocal(repoA)
    const after = await svc.removeLocal(repoA)
    expect(after.local).toEqual([])
  })

  it('setRemotePaths：按 connectionId 记忆与清空', async () => {
    await svc.setRemotePaths('conn-1', ['/var/www/app'])
    const withEntry = await svc.getRegistry()
    expect(withEntry.remote['conn-1']).toEqual(['/var/www/app'])
    await svc.setRemotePaths('conn-1', [])
    const cleared = await svc.getRegistry()
    expect(cleared.remote['conn-1']).toBeUndefined()
  })
})

describe('GitReposService 真实取数（statusAll / detail / fetch）', () => {
  it('statusAll：真实仓库解析出分支/提交/干净状态', async () => {
    const results = await svc.statusAll([repoB])
    expect(results).toHaveLength(1)
    const r = results[0]
    expect(r.ok).toBe(true)
    expect(r.error).toBeUndefined()
    expect(r.status?.branch).toBe('main')
    expect(r.status?.files).toHaveLength(0)
    expect(r.lastCommit?.subject).toBe('init commit')
    expect(r.originUrl).toBeNull() // 未配 remote
  })

  it('statusAll：远端不叫 origin 也能展示（upstream 指向的远端优先）', async () => {
    const g = (args: string[]) => execFileSync('git', ['-C', repoA, ...args], { stdio: 'pipe' })
    g(['remote', 'add', 'gitee', 'https://gitee.com/t/repo-a.git'])
    g(['config', 'branch.main.remote', 'gitee'])
    g(['config', 'branch.main.merge', 'refs/heads/master'])
    const r = (await svc.statusAll([repoA]))[0]
    expect(r.ok).toBe(true)
    expect(r.originUrl).toBe('https://gitee.com/t/repo-a.git')
  })

  it('statusAll：目录被删的仓库按行上浮错误，不拖垮整批', async () => {
    const ghost = join(workDir, 'ghost')
    makeRepo(ghost, 'g.txt')
    await svc.addLocal(ghost)
    rmSync(ghost, { recursive: true, force: true })
    const results = await svc.statusAll([ghost, repoB])
    expect(results).toHaveLength(2)
    expect(results[0].ok).toBe(false)
    expect(results[0].error).toBeTruthy()
    expect(results[1].ok).toBe(true)
    await svc.removeLocal(ghost)
  })

  it('detail：三段原始输出可被 parseRepoDetailSections 解析', async () => {
    const d = await svc.detail(repoB)
    expect(d.ok).toBe(true)
    const { parseRepoDetailSections } = await import('../../shared/git-repos-core')
    const parsed = parseRepoDetailSections(d.statusRaw ?? '', d.branchRaw ?? '', d.logRaw ?? '')
    expect(parsed.files).toHaveLength(0)
    expect(parsed.branches[0].name).toBe('main')
    expect(parsed.branches[0].current).toBe(true)
    expect(parsed.commits[0].subject).toBe('init commit')
  })

  it('graphLog：真实仓库的分叉合并拓扑与引用装饰', async () => {
    // 造拓扑：feat 分支一提交 + 回 main 合并（--no-ff 保留合叉结构）
    const g = (args: string[]) => execFileSync('git', ['-C', repoA, ...args], { stdio: 'pipe' })
    g(['checkout', '-b', 'feat-x'])
    writeFileSync(join(repoA, 'f2.txt'), 'x\n')
    g(['add', 'f2.txt'])
    g(['commit', '-m', 'feat: x'])
    g(['checkout', 'main'])
    g(['merge', '--no-ff', 'feat-x', '-m', 'merge: feat-x'])
    const r = await svc.graphLog(repoA, 30)
    expect(r.code).toBe(0)
    const rows = parseGraphLog(r.stdout)
    expect(rows.length).toBeGreaterThan(2)
    // 只保留提交行（连接线行的拓扑由 parents 承载）：合并提交带两个父哈希，且带 HEAD -> main 装饰
    expect(rows.every(row => row.commit !== null)).toBe(true)
    const merge = rows.find(row => row.commit?.subject === 'merge: feat-x')
    expect(merge?.parents).toHaveLength(2)
    expect(rows.some(row => row.refs.some(x => x.includes('main')))).toBe(true)
    g(['branch', '-d', 'feat-x'])
  })

  it('fetchOne：无 remote 的仓库静默成功（git 对 --all 无远端不报错）', async () => {
    const r = await svc.fetchOne(repoB)
    expect(r.code).toBe(0)
  })
})

describe('GitReposService 写操作（switch / commit / push）', () => {
  const g = (args: string[]) => execFileSync('git', ['-C', repoB, ...args], { stdio: 'pipe' })

  it('switchBranch：非法分支名被拒（不触达 git）', async () => {
    await expect(svc.switchBranch(repoB, '-oProxyCommand=calc')).rejects.toThrow('非法分支名')
    await expect(svc.switchBranch(repoB, 'a..b')).rejects.toThrow('非法分支名')
  })

  it('switchBranch：切换后 status 反映新分支，再切回', async () => {
    g(['branch', 'feat-x'])
    const r = await svc.switchBranch(repoB, 'feat-x')
    expect(r.code).toBe(0)
    const st = (await svc.statusAll([repoB]))[0]
    expect(st.status?.branch).toBe('feat-x')
    await svc.switchBranch(repoB, 'main')
    const back = (await svc.statusAll([repoB]))[0]
    expect(back.status?.branch).toBe('main')
    g(['branch', '-d', 'feat-x'])
  })

  it('switchBranch：不存在的分支按 git 语义失败，stderr 上浮', async () => {
    const r = await svc.switchBranch(repoB, 'no-such-branch')
    expect(r.code).not.toBe(0)
    expect(r.stderr).toContain('no-such-branch')
  })

  it('commitOne：只提交所选文件，未勾选的保持未提交', async () => {
    writeFileSync(join(repoB, 'b.txt'), 'changed\n')
    writeFileSync(join(repoB, 'c.txt'), 'new\n')
    const r = await svc.commitOne(repoB, ['c.txt'], 'add c only')
    expect(r.code).toBe(0)
    const st = (await svc.statusAll([repoB]))[0]
    expect(st.ok).toBe(true)
    // c.txt 已提交（不在未提交清单），b.txt 仍是未提交变更
    expect(st.status?.files.map(f => f.path)).toEqual(['b.txt'])
    expect(st.lastCommit?.subject).toBe('add c only')
  })

  it('commitOne：空信息 / 空文件列表 / 越权路径被拒', async () => {
    await expect(svc.commitOne(repoB, [], 'x')).rejects.toThrow('未选择要提交的文件')
    await expect(svc.commitOne(repoB, ['b.txt'], '   ')).rejects.toThrow('提交信息')
    await expect(svc.commitOne(repoB, ['../escape'], 'x')).rejects.toThrow('未选择要提交的文件')
  })

  it('pushOne：无远程仓库的仓库友好失败（不抛异常，按行上浮）', async () => {
    const r = await svc.pushOne(repoB)
    expect(r.code).not.toBe(0)
    expect(r.stderr).toContain('没有配置远程仓库')
  })
})

describe('GitReposService 三仓同步（probe / catchup / merge / 主仓切换）', () => {
  // 用本地裸仓库当远端：ls-remote / push / fetch 全走文件系统，离线可测
  let repoC = ''
  let bareA = ''
  let bareB = ''
  const g = (args: string[]) => execFileSync('git', ['-C', repoC, ...args], { stdio: 'pipe' })
  const commit = (msg: string): void => {
    writeFileSync(join(repoC, `${msg}.txt`), `${msg}\n`)
    g(['add', `${msg}.txt`])
    g(['commit', '-m', msg])
  }

  beforeAll(() => {
    repoC = join(workDir, 'repo-sync')
    bareA = join(workDir, 'bare-a.git')
    bareB = join(workDir, 'bare-b.git')
    makeRepo(repoC, 'init.txt')
    execFileSync('git', ['init', '--bare', '-b', 'main', bareA], { stdio: 'pipe' })
    execFileSync('git', ['init', '--bare', '-b', 'main', bareB], { stdio: 'pipe' })
    g(['remote', 'add', 'origin', bareA])
    g(['remote', 'add', 'backup', bareB])
    g(['push', 'origin', 'main'])
    g(['push', 'backup', 'main'])
  })

  it('syncProbeOne：本地裸远端推平后全 ok，主仓默认 origin', async () => {
    const r = await svc.syncProbeOne(repoC)
    expect(r.ok).toBe(true)
    expect(r.branch).toBe('main')
    expect(r.primary).toBe('origin')
    expect(r.endpoints).toHaveLength(2)
    expect(r.endpoints.every(e => e.state === 'ok')).toBe(true)
    expect(r.endpoints.find(e => e.name === 'origin')?.role).toBe('primary')
    expect(r.endpoints.find(e => e.name === 'backup')?.role).toBe('mirror')
  })

  it('syncProbeOne：本地新提交后远端转 behind，落后数 = 1', async () => {
    commit('local-2')
    const r = await svc.syncProbeOne(repoC)
    const origin = r.endpoints.find(e => e.name === 'origin')
    expect(origin?.state).toBe('behind')
    expect(origin?.behind).toBe(1)
    // headSha 与远端 SHA 不同但仍是其快进后代
    expect(origin?.sha).not.toBe(r.headSha)
  })

  it('syncCatchup：全部落后远端逐家补齐（push --follow-tags），再探全 ok', async () => {
    const res = await svc.syncCatchup(repoC)
    expect(res.items.map(i => i.remote).sort()).toEqual(['backup', 'origin'])
    expect(res.items.every(i => i.outcome === 'pushed')).toBe(true)
    const r = await svc.syncProbeOne(repoC)
    expect(r.endpoints.every(e => e.state === 'ok')).toBe(true)
  })

  it('分叉：远端独有提交 → diverged；catchup 跳过绝不强推；merge --ff-only 被拒', async () => {
    // 在 bare-a（origin）侧制造独有提交：clone → commit → push
    const cloneDir = join(workDir, 'clone-a')
    execFileSync('git', ['clone', bareA, cloneDir], { stdio: 'pipe' })
    const cg = (args: string[]) => execFileSync('git', ['-C', cloneDir, ...args], { stdio: 'pipe' })
    writeFileSync(join(cloneDir, 'remote-only.txt'), 'x\n')
    cg(['config', 'user.email', 't@t'])
    cg(['config', 'user.name', 't'])
    cg(['add', 'remote-only.txt'])
    cg(['commit', '-m', 'remote only'])
    cg(['push', 'origin', 'main'])
    // 本地再造一个独有提交 → 真分叉
    commit('local-3')
    const probe = await svc.syncProbeOne(repoC)
    const origin = probe.endpoints.find(e => e.name === 'origin')
    expect(origin?.state).toBe('diverged')
    // 补齐：origin 分叉被跳过（绝不强推），backup 快进补齐成功
    const res = await svc.syncCatchup(repoC)
    const originItem = res.items.find(i => i.remote === 'origin')
    expect(originItem?.outcome).toBe('skipped')
    expect(originItem?.message).toContain('分叉')
    // 合并：真分叉时 --ff-only 被 git 拒绝（非快进），不自动合并
    const merge = await svc.syncMerge(repoC, 'origin')
    const { interpretPull } = await import('../../shared/git-repos-core')
    const verdict = interpretPull(merge.stdout, merge.stderr, merge.code)
    expect(verdict.kind).toBe('diverged')
    // 真 git 子进程链（clone→commit→push→probe→catchup→merge），全量并行跑时会贴近默认 5s 上限
  }, 20000)

  it('syncProbeAll：目录被删的仓库按行上浮错误，不拖垮整批', async () => {
    const ghost = join(workDir, 'ghost-sync')
    makeRepo(ghost, 'g.txt')
    rmSync(ghost, { recursive: true, force: true })
    const results = await svc.syncProbeAll([ghost, repoC])
    expect(results).toHaveLength(2)
    expect(results[0].ok).toBe(false)
    expect(results[0].error).toBeTruthy()
    expect(results[1].ok).toBe(true)
  })

  it('syncProbeOne：无远端仓库 ok 且 endpoints 为空（渲染层显示未纳入）', async () => {
    const r = await svc.syncProbeOne(repoB)
    expect(r.ok).toBe(true)
    expect(r.endpoints).toEqual([])
    expect(r.primary).toBe('')
  })

})

describe('GitReposService 工作树创建与清理（Trae 式任务驱动）', () => {
  it('createWorktree：建分支 + 仓库旁目录，返回可落点的 worktree', async () => {
    const wt = await svc.createWorktree(repoA, 'feat/ai-test1')
    expect(wt.branch).toBe('feat/ai-test1')
    expect(wt.main).toBe(false)
    expect(wt.locked).toBe(false)
    // 目录建在仓库旁，名 = 仓库名-分支名（/ 换 -）；path 是 porcelain 口径（可能正斜杠）
    expect(wt.path.replace(/\\/g, '/')).toContain('repo-a-feat-ai-test1')
    expect(require('node:fs').existsSync(wt.path)).toBe(true)
    // 返回的是 worktree list 的权威条目：与刷新后的列表逐字一致（同路径复用靠它）
    const list = await svc.listWorktrees(repoA)
    const hit = list.find(w => w.path === wt.path)
    expect(hit?.branch).toBe('feat/ai-test1')
    expect(list.some(w => w.main)).toBe(true)
  })

  it('createWorktree：分支重名被拒，不动磁盘', async () => {
    await expect(svc.createWorktree(repoA, 'feat/ai-test1')).rejects.toThrow('分支已存在')
  })

  it('createWorktree：非法分支名与目标目录已存在被拒', async () => {
    await expect(svc.createWorktree(repoA, '-bad')).rejects.toThrow('非法分支名')
    mkdirSync(join(workDir, 'repo-a-feat-taken'), { recursive: true })
    await expect(svc.createWorktree(repoA, 'feat/taken')).rejects.toThrow('目标目录已存在')
  })

  it('pruneWorktrees：目录被手动删除后，prune 把失效记录清出', async () => {
    const wt = await svc.createWorktree(repoB, 'feat/gone')
    expect(wt.path).toContain('repo-b-feat-gone')
    rmSync(wt.path, { recursive: true, force: true })
    const stale = await svc.listWorktrees(repoB)
    expect(stale.some(w => w.prunable)).toBe(true)
    const res = await svc.pruneWorktrees(repoB)
    expect(res.code).toBe(0)
    const clean = await svc.listWorktrees(repoB)
    expect(clean.some(w => w.path === wt.path)).toBe(false)
  })
})
