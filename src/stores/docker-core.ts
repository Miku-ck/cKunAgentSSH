/**
 * Docker 管理 — 纯核心（无 vue/pinia 依赖，可独立单测）
 *
 * 依托远程 SSH 会话执行 docker 命令：这里只放「命令构造 + 输出解析 + 错误归类 +
 * shell 引用」这些纯函数，与 server-monitor-core.ts 同构。真正的 sshExec 编排与
 * 状态管理在 DockerView.vue 里做。
 *
 * 取数约定：docker 各 list 子命令用 `--format '{{printf "%s\t%s" ...}}'` 输出，
 * Go 模板的 printf 会把 \t 渲染成真实制表符（而非字面反斜杠 t），字段以 \t 分隔，
 * 解析层按 \t 拆行。字段内部（名称/镜像/命令）不含制表符，故拆分安全。
 */

import { extractSSHError } from '@/types/ssh-error-types'
import { shSingleQuote } from '../../shared/sh-quote-core'
// 解析/格式化域（行类型 + 列表/用量/inspect/stats/logs 解析）2026-12-02 拆往
// docker-parse-core.ts（大文件纪律：原文件 1060 行超 800 门限）。import 取回错误
// 归类所需的 DockerError 类型；export * re-export 保持消费方导入路径不变。
// 方向单向：parse 文件不回 import 本模块。
import { type DockerError } from './docker-parse-core'
export * from './docker-parse-core'

// ── 采集命令（真取数，非样例） ──

// 字段顺对齐 docker ps 原生列序：CONTAINER ID · IMAGE · COMMAND · CREATED · STATUS · PORTS · NAMES
// 末列是 compose 项目标签（非 compose 容器为空串），供容器列表按项目分组
export const PS_CMD =
  `docker ps -a --format '{{printf "%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s" .ID .Image .Command .RunningFor .Status .Ports .Names (.Label "com.docker.compose.project")}}'`
export const IMAGES_CMD =
  `docker images --format '{{printf "%s\\t%s\\t%s\\t%s\\t%s" .ID .Repository .Tag .Size .CreatedSince}}'`
// 卷：采用 `{{json .}}` 逐行 dump volumeContext。docker volume ls 没有 --verbose，
// 列表本身不含用量（UsageData 仅 GET /system/df 返回），Size/Links 缺失时显示「—」，
// 由下方的 VOLUME_USAGE_CMD 异步富集。
export const VOLUMES_CMD =
  `docker volume ls --format '{{json .}}'`
// 用量富集：只有在 -v 的自定义格式里才能拿到 .Volumes 的 UsageData；
// --format 在旧版 docker 上可能不存在，失败就保持「—」，不影响主列表。
export const VOLUME_USAGE_CMD =
  `docker system df -v --format '{{range .Volumes}}{{printf "%s\\t%s\\t%s" .Name .Links .Size}}{{"\\n"}}{{end}}'`
// 网络：同策略，json dump 避免 .Labels 在老版本不存在时模板失败
export const NETWORKS_CMD =
  `docker network ls --format '{{json .}}'`
// 磁盘占用概览：docker system df 的默认表格（不用 --format，老版本不认）
export const SYSTEM_DF_CMD = `docker system df`

// ── 操作命令构造（名称一律 shell 引用，容忍含空格的名字） ──

/** POSIX shell 单引号字面量的兼容别名；实现统一由 shared/sh-quote-core 提供。 */
export const sq = shSingleQuote

export const logsCmd = (name: string, tail = 200): string =>
  `docker logs --tail ${tail} ${shSingleQuote(name)} 2>&1`
export const startCmd = (name: string): string => `docker start ${shSingleQuote(name)}`
export const stopCmd = (name: string): string => `docker stop ${shSingleQuote(name)}`
export const restartCmd = (name: string): string => `docker restart ${shSingleQuote(name)}`
export const rmCmd = (name: string): string => `docker rm -f ${shSingleQuote(name)}`
// 默认不强制：确认框承诺「有容器（含已停止）正在使用时会失败」，带上 -f 会强删
// 并让引用它的容器变成悬空引用 —— 与用户确认的语义相反。
export const rmiCmd = (ref: string, force = false): string => `docker rmi${force ? ' -f' : ''} ${shSingleQuote(ref)}`
export const execCmd = (name: string): string => `docker exec -it ${shSingleQuote(name)} sh`
export const volumeRmCmd = (name: string): string => `docker volume rm ${shSingleQuote(name)}`
export const networkRmCmd = (name: string): string => `docker network rm ${shSingleQuote(name)}`
// prune -f：跳过交互确认；调用方须先经 UI 确认框（无 -f 时非 tty 环境直接失败）
export const volumePruneCmd = (): string => `docker volume prune -f`
export const networkPruneCmd = (): string => `docker network prune -f`
// inspect：一次拿一个对象的完整元数据，用于详情弹窗；docker 返回数组，取首元素
export const volumeInspectCmd = (name: string): string => `docker volume inspect ${shSingleQuote(name)}`
export const networkInspectCmd = (name: string): string => `docker network inspect ${shSingleQuote(name)}`
export const containerInspectCmd = (name: string): string => `docker container inspect ${shSingleQuote(name)}`
// --no-stream：取一次快照而不是持续刷屏；{{json .}} 的键为 CPUPerc/MemUsage/... 原始显示串
export const containerStatsCmd = (name: string): string =>
  `docker stats --no-stream --format '{{json .}}' ${shSingleQuote(name)}`
// --quiet：非 TTY 下不吐进度条，只留结果/错误，避免 1MB 截断；耗时由调用方放长预算
export const pullCmd = (ref: string): string => `docker pull --quiet ${shSingleQuote(ref)}`
// 不带 -a：只清 dangling（无标签层），不动任何带标签镜像
export const imagePruneCmd = (): string => `docker image prune -f`
// -a：连同带标签但未被任何容器（含已停止）引用的镜像一起清；破坏面更大，
// 调用方必须把「带标签镜像也在范围内」写进确认框
export const imagePruneAllCmd = (): string => `docker image prune -a -f`

// ── 镜像导出 / 加载（纯远端执行）──
// tar 只落在远端主机上：docker save 的 stdout 是二进制流，走不了 sshExec 的文本通道
// （1MB 截断 + UTF-8 解码），所以必须落盘；加载侧对称地读盘。
// 两端都不经过本地，所以不需要传输链路，也没有本地副本。
//
// 导出可选 gzip。既不能「先 -o 落到同名 .tar 再 gzip」（`app_v1.4.2.tar` 正是同目录
// 里真实可能存在的旧备份，那一步会把它静默覆盖），也不能只写管道：POSIX 管道的退出码
// 只反映最后一个命令，docker save 中途死掉时 gzip 照样退出 0，交出一份看起来完好、
// 实际截断的备份 —— 备份工具最不该有的失败模式。
//
// 所以走「同目录临时文件」：save 先落 .<名>.part，成功后 gzip 到目标，末尾用 $?
// 把两步的真实退出码带出来。临时文件放目标目录而不是 /tmp —— 后者常是 tmpfs，
// 多 GB 镜像会把内存吃穿。save 失败时 gzip 不跑，目标位置的旧备份原样保留。
export function saveTempPath(path: string): string {
  const i = path.lastIndexOf('/')
  if (i < 0) return `.${path}.part`
  const name = path.slice(i + 1) || 'image'
  return `${path.slice(0, i)}/.${name}.part`
}

const gzSaveCmd = (ref: string, remotePath: string): string => {
  const tmp = shSingleQuote(saveTempPath(remotePath))
  return `docker save -o ${tmp} ${shSingleQuote(ref)} && gzip -1 -c ${tmp} > ${shSingleQuote(remotePath)}; rc=$?; rm -f ${tmp}; exit $rc`
}

/**
 * gz=false 时 docker save 原样落盘；true 时先落临时文件再 gzip，路径本身应以 .tar.gz 结尾。
 * 压缩级别取 -1：镜像层多是二进制，-6 省不下多少体积，但在 600s 预算里明显更慢。
 */
export const dockerSaveCmd = (ref: string, remotePath: string, gz = false): string =>
  gz ? gzSaveCmd(ref, remotePath) : `docker save -o ${shSingleQuote(remotePath)} ${shSingleQuote(ref)}`
// 加载不看后缀：docker load 按魔数识别 gzip / bzip2 / xz，.tar.gz 直接能读
export const dockerLoadCmd = (remotePath: string): string =>
  `docker load -i ${shSingleQuote(remotePath)}`

/** 已知归档后缀：顺序从长到短，先到先删 —— 否则 .tar.gz 会被当成 .tar 只剥一层 */
const ARCHIVE_SUFFIX_RE = /(\.tar\.gz|\.tgz|\.tar|\.gz)$/i

/** 镜像引用里取文件名用的一段：去掉 namespace 前缀，只留仓库名末段 */
function repoTail(repo: string): string {
  return repo.split('/').pop() || repo
}

/** 把任意串清成可做文件名的字符集（Docker 标签允许 + 和 @，文件系统不欢迎） */
const fileSafe = (s: string): string => s.replace(/[^A-Za-z0-9._-]/g, '_')

/**
 * 导出时的默认文件名：仓库末段 + 标签，如 `app_v3.8.2.tar` / `app_v3.8.2.tar.gz`。
 * 悬空镜像（repo 或 tag 为 `<none>`）用短 ID —— 与表格里显示的那串保持一致，
 * 用户看到的和存下来的对得上。
 */
export function suggestTarName(repo: string, tag: string, id = '', gz = false): string {
  const suffix = gz ? '.tar.gz' : '.tar'
  if (!repo || repo === '<none>' || !tag || tag === '<none>') {
    return `${fileSafe(id || repoTail(repo) || 'image')}${suffix}`
  }
  return `${fileSafe(repoTail(repo))}_${fileSafe(tag)}${suffix}`
}

/**
 * 导出文件名校验：返回中文原因，合法返回 null。
 * 只校验主体 —— 后缀由格式开关说了算，ensureTarSuffix 会把 .tar / .tar.gz / .tgz
 * 统一归一到选中的那一种，所以用户敲什么后缀都不会落成「.gz.tar」这种四不像。
 */
export function validateSaveName(name: string): string | null {
  const n = String(name || '').trim().replace(ARCHIVE_SUFFIX_RE, '')
  if (!n || /^\.+$/.test(n)) return '文件名不能为空'
  if (n.length > 200) return '文件名过长'
  if (/[\/\\]/.test(n)) return '文件名不能包含 /'
  if (n.includes('..')) return '文件名不能包含 ..'
  if (n.startsWith('-')) return '文件名不能以 - 开头'
  if (/[\x00-\x1f\x7f]/.test(n)) return '文件名不能包含控制字符'
  return null
}

/** 把名字归一到选中的归档格式；空串原样返回（不造出 .tar 这种隐形文件名） */
export function ensureTarSuffix(name: string, gz = false): string {
  const n = String(name || '').trim()
  if (!n) return n
  // 先削尾点再剥后缀：`backup.` 直接拼会造出 `backup..tar`，而 validateSaveName
  // 明令禁止 `..` —— 校验说合法、预览里却出现一个它自己会拒的名字
  const body = n.replace(/\.+$/, '').replace(ARCHIVE_SUFFIX_RE, '')
  return body ? `${body}${gz ? '.tar.gz' : '.tar'}` : n
}

/**
 * 远端目录校验：必须是绝对路径。
 * `docker save -o relative.tar` 会落在 sshd 的默认工作目录（通常是家目录），
 * 用户以为存在 /tmp 里，回头找不到文件。
 */
export function validateRemoteDir(dir: string): string | null {
  const d = String(dir || '').trim()
  if (!d) return '目录不能为空'
  if (!d.startsWith('/')) return '必须是绝对路径（以 / 开头）'
  if (/[\x00-\x1f\x7f]/.test(d)) return '目录不能包含控制字符'
  return null
}

/** 目录 + 文件名拼绝对路径：尾斜杠不重复，根目录不多加一道 */
export function joinRemotePath(dir: string, name: string): string {
  const d = String(dir || '').trim()
  const n = String(name || '').trim()
  const base = d ? d.replace(/\/+$/, '') || '/' : '/'
  if (!n) return base
  return base === '/' ? `/${n}` : `${base}/${n}`
}

// ── 错误归类 ──

// exec 三态判据（`exitCode === null` 是「不知道」，不是失败）已收到
// shared/exec-outcome-core.ts：主进程 ssh-manager 与渲染层共用一份，长任务
// （镜像 save/load）必须按三态报，写完文件却没回 exit-status 是真实存在的。

/**
 * 依据 docker 命令的 stderr + 退出码归类错误。返回 null 表示无 docker 层错误。
 * sshExec 对非零退出码不抛异常（只在 SSH 传输层出错时抛），故须显式检查退出码。
 */
export function dockerErrorFromResult(stderr: string, exitCode: number | null, mergedStdout = ''): DockerError | null {
  // 退出码 0 视为成功：docker 偶尔把提示打到 stderr，不代表失败
  if (exitCode === 0) return null
  // 优先用 stderr；docker logs 用 2>&1 把 CLI 错误并到 stdout（stderr 为空），
  // 故 stderr 空时回落到合并输出，避免「No such container / 连不上守护进程」被降级成通用退出码错误
  const e = (stderr || '').trim() || (mergedStdout || '').trim()
  const first = e.split('\n')[0] || ''

  // 未安装 / 不在 PATH：命令找不到（127）或明确 not found
  if (exitCode === 127 || /docker:.*command not found|command not found: docker|No such file or directory.*docker/i.test(e)) {
    return {
      code: 'DOCKER_NOT_FOUND',
      message: '未检测到 Docker',
      hint: '这台主机没有安装 Docker，或当前账号找不到它；装上或修复安装后再试',
      retryable: false,
    }
  }
  // 权限：socket 拒绝 / 守护进程连不上
  if (/permission denied.*docker|docker\.sock|Cannot connect to the Docker daemon|Is the docker daemon running/i.test(e)) {
    return {
      code: 'DOCKER_PERM',
      message: '无权访问 Docker',
      hint: '让管理员把当前账号加入 docker 组，或确认 Docker 服务已启动',
      retryable: false,
    }
  }
  // 镜像仓库鉴权：pull 失败最常见且修法非显然（不是本机 docker.sock 权限）
  if (/unauthorized|authentication required|denied: requested access|no basic auth credentials/i.test(e)) {
    return {
      code: 'DOCKER_AUTH',
      message: '镜像仓库认证失败',
      hint: '先在目标主机登录镜像仓库（docker login），或确认镜像是否公开，再重试拉取',
      retryable: false,
    }
  }
  // Docker Hub 匿名拉取限流：等一段时间或登录后重试
  if (/toomanyrequests|pull rate limit/i.test(e)) {
    return {
      code: 'DOCKER_RATE_LIMIT',
      message: '镜像仓库限流',
      hint: '稍后重试；在目标主机执行 docker login 后重新拉取可提高额度',
      retryable: true,
    }
  }
  // 目标已不存在（多因列表未刷新）
  if (/No such (container|image|network|volume)/i.test(e)) {
    return {
      code: 'DOCKER_NOT_FOUND_OBJ',
      message: '这个资源已经不在了',
      hint: '可能已被删除；刷新列表再试',
      retryable: true,
    }
  }
  // 卷/网络仍被容器占用：rm 会失败，须先停并删关联容器；prune 只清理未被引用项
  if (/volume is in use|being used by some container|network .* has active endpoints|network is not empty/i.test(e)) {
    return {
      code: 'DOCKER_IN_USE',
      message: '资源仍被容器使用',
      hint: '先停止并删除引用它的容器，再重试；或用「清理未使用」回收未引用的卷 / 网络',
      retryable: false,
    }
  }
  // 其它非零退出：透首行，保守可重试
  if (exitCode !== null && exitCode !== 0) {
    return {
      code: 'DOCKER_EXEC_FAILED',
      message: first || `docker 命令失败（退出码 ${exitCode}）`,
      retryable: true,
    }
  }
  // exit-status 缺失（不知道成败）：不谎报，交由上层按 unknown 处理
  if (exitCode === null && e) {
    return { code: 'DOCKER_UNKNOWN', message: first, retryable: true }
  }
  return null
}

/** 传输层抛错（会话缺失 / 超时等）→ DockerError，与 describeMonitorError 同构 */
export function describeThrownDockerError(err: unknown): DockerError {
  const t = extractSSHError(err)
  if (t) {
    return {
      code: t.code,
      message: t.message || 'SSH 通道错误',
      hint: t.detail,
      retryable: t.retryable,
    }
  }
  const msg = err instanceof Error ? err.message : String(err)
  return { code: 'EXEC_THROWN', message: msg || '命令执行失败', retryable: true }
}
