/**
 * K8s 管理 — 纯核心（无 vue/pinia 依赖，可独立单测）
 *
 * 与 docker-core.ts 同构：只放「命令构造 + 输出解析 + 错误归类」这些纯函数，
 * sshExec 编排与状态在 components/ssh/k8s/context.ts。
 *
 * 取数一律 `-o json`，不用 jsonpath / custom-columns。理由不是省事：
 * node 的 Ready 在 status.conditions 数组里（要按 type 挑元素），Pod 的 READY 与
 * 状态列要跟 `kubectl get pods` 同口径（init 容器计数、waiting.reason 决定显示
 * CrashLoopBackOff 而不是 Pending）—— 这两件都需要数组谓词，模板表达式做不到。
 * 代价是响应体比 TSV 大得多，会真撞上单次 1M 字符上限，所以两条兜法：
 *   1. 多 kind 列表拆成每类一条命令并行取，单条响应更小；
 *   2. 解析前先 requireParsableJson —— 截断的 JSON 是「不可解析的东西」，必须报成
 *      「输出被截断，请缩小范围」，绝不能静默变成空列表（那读起来像「这个集群没有
 *      Pod」，是运维场景里最危险的误导）。
 *
 * 每条命令带 --request-timeout=12s，比渲染层单条 15s 的 SSH 预算短：让 kubectl 自己
 * 超时退出、留下一句能读的 stderr，好过 ssh exec 超时后 exitCode 为 null（什么都不知道）。
 * 多 kind 刻意不合并：15s 是每条命令的预算，不是五次请求的共享预算；一条
 * `kubectl get deploy,sts,ds,job,cj` 最坏会花 5×12s，先撞上 15s 闸门，用户只看到
 * 一句没有 stderr 的 EXEC_TIMEOUT。拆开后由底座限流并行取：既不让五段顺序相加，
 * 也不让排队等 exec 通道的时间被主进程的 15s 定时器一起算走。
 */

import { unwrapIpcErrorEnvelope } from '@/api/base'
import {
  extractSSHError, isRetryable, isSSHErrorCode, toFriendlySshMessage,
} from '@/types/ssh-error-types'
// 解析/格式化域 2026-12-02 拆往 k8s-types-core.ts（行类型契约）与
// k8s-parse-core.ts（解析底座 + 各资源解析），本模块保留命令构造、校验与
// 错误归类。export * 双通道 re-export 保持消费方导入路径不变；方向单向：
// 两个拆出文件不得回 import 本模块。
import { type K8sError } from './k8s-types-core'
export * from './k8s-types-core'
export * from './k8s-parse-core'

// ── 名称与命名空间 ──

// K8s 的对象名与命名空间是 DNS-1123（只含小写字母、数字、- 与 .），不含空格与引号。
// 因此「过得了校验就出不了 shell 边界」。过不了就是数据不对，必须当场讲清楚，
// 而不是转义后发出去、换一个「什么都没有」的空列表 —— 空列表在运维面上是谎言。
const DNS1123_RE = /^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$/

export function validateObjectName(value: string, what = '资源名'): string | null {
  const v = String(value ?? '').trim()
  if (!v) return `${what}不能为空`
  if (v.length > 253) return `${what}过长（最多 253 字符）`
  if (!DNS1123_RE.test(v)) return `${what}「${v}」不是合法的 Kubernetes 名称（只允许小写字母、数字、- 和 .）`
  return null
}

/**
 * 动作必须落在具体 ns 上，而且只能从行数据里取：列表一律 -A，界面上没有「当前
 * 命名空间」这个状态，所以动作的目标 ns 与用户看到的那一行天然同源 —— 不存在
 * 「在全部视图里点了行、却按某个下拉的值去改」这种错法。
 */
export function assertConcreteNs(ns: string): string | null {
  return validateObjectName(ns, '命名空间')
}

/** 校验通过就返回可安全插入的 ns 片段，否则抛（调用方是 UI 动作，抛错即拒绝下发） */
function scoped(ns: string): string {
  const err = assertConcreteNs(ns)
  if (err) throw new Error(err)
  return ` -n ${String(ns).trim()}`
}

export function validateReplicas(input: string | number): string | null {
  const raw = String(input ?? '').trim()
  if (!/^\d+$/.test(raw)) return '副本数只能是非负整数'
  if (Number(raw) > 999) return '副本数上限 999'
  return null
}

// ── 采集命令 ──

export const REQ_TIMEOUT_SEC = 12
const REQ = `--request-timeout=${REQ_TIMEOUT_SEC}s`

/** 五类负载各自一条命令、并行取；缺某类时该条失败仍由 K8S_MISSING_KIND 说明 */
export const WORKLOAD_KINDS = ['deployments', 'statefulsets', 'daemonsets', 'jobs', 'cronjobs'] as const

/**
 * 列表一律 -A：命名空间选择器只是对已取回行的客户端收窄，不构成第二种取数范围。
 * 代价是 pods / events 的响应体最大 —— 撞上 1M 时 requireParsableJson 如实抛
 * K8S_TRUNCATED（带可操作建议），不会谎报成「这里没有资源」。
 */
export const CONTEXT_CMD = `kubectl config current-context`
/**
 * 未检测到 k8s 时的现场自检：应用实际以哪个账号、哪个 HOME、哪个 kubectl 执行，
 * KUBECONFIG 指到哪、默认配置文件读不读得到。全部是本地读取，不碰网络。
 * 输出用 key=value 而不是人读表格，解析不依赖列对齐。
 */
export const ENV_PROBE_CMD = [
  'echo "user=$(id -un 2>/dev/null)"',
  'echo "home=$HOME"',
  'echo "kubeconfig=${KUBECONFIG:-}"',
  'echo "kubectl=$(command -v kubectl 2>/dev/null)"',
  'if [ -r "$HOME/.kube/config" ]; then echo "config_file=readable"; else echo "config_file=missing"; fi',
].join('; ')
export const NODES_CMD = `kubectl get nodes ${REQ} -o json`
/** top 是人读表格：列数随版本变（3 或 5），--no-headers 后按空白拆比 -o json 稳 */
export const TOP_NODES_CMD = `kubectl top nodes --no-headers ${REQ}`
/**
 * 多 kind 列表按类拆开：一条 SSH exec 只有 15s，而一个 --request-timeout=12s 的
 * kubectl 可能刚好用满它。合并成 `get a,b,c` 会把预算乘到 5 倍，超时后连 stderr 都拿不到。
 */
export const WORKLOAD_CMDS: string[] = WORKLOAD_KINDS.map(k => `kubectl get ${k} ${REQ} -o json -A`)
export const PODS_CMD = `kubectl get pods ${REQ} -o json -A`
export const SERVICE_CMDS: string[] = ['services', 'ingresses'].map(k => `kubectl get ${k} ${REQ} -o json -A`)

/**
 * 事件默认只取 Warning：Normal 里绝大多数是调度器与拉镜像的成功心跳，全命名空间下
 * 一屏刷不完，也回答不了「为什么红了」；顺带把体积压住（它是最容易顶到 1M 的一类）。
 */
export const EVENTS_CMD = `kubectl get events ${REQ} -o json -A --field-selector type=Warning --sort-by=.lastTimestamp`
export const EVENTS_CMD_WITH_NORMAL = `kubectl get events ${REQ} -o json -A --sort-by=.lastTimestamp`

export function getOneCmd(kind: string, name: string, ns: string): string {
  const err = validateObjectName(name, '资源名')
  if (err) throw new Error(err)
  // 集群级对象（Node / Namespace）没有 ns 可带：行数据给空串，这里就不拼
  return `kubectl get ${shortKind(kind)} ${name}${ns ? ` -n ${ns}` : ''} ${REQ} -o json`
}

/** 详情页 YAML 页签：原文直出，不做结构化投影 */
export function getOneYamlCmd(kind: string, name: string, ns: string): string {
  const err = validateObjectName(name, '资源名')
  if (err) throw new Error(err)
  return `kubectl get ${shortKind(kind)} ${name}${ns ? ` -n ${ns}` : ''} ${REQ} -o yaml`
}

/**
 * 某个对象的关联事件（详情抽屉）。
 * ns 传空 = 集群级对象（Node / Namespace）：它们的 Event 落在 default 命名空间里，
 * 所以这里不能拒绝空值，而是要显式补成 -n default。
 */
export function objectEventsCmd(name: string, kind: string, ns: string): string {
  const err = validateObjectName(name, '资源名')
  if (err) throw new Error(err)
  const where = String(ns ?? '').trim() ? ` -n ${String(ns).trim()}` : ' -n default'
  return `kubectl get events ${REQ}${where} --field-selector involvedObject.name=${name},involvedObject.kind=${kind} --sort-by=.lastTimestamp -o json`
}

/** --previous：崩溃容器的当前日志是空的，上一次死亡那份才是答案 */
export function logsCmd(
  pod: string, ns: string, opts: { container?: string; tail?: number; previous?: boolean } = {},
): string {
  const err = validateObjectName(pod, 'Pod 名')
  if (err) throw new Error(err)
  if (opts.container) {
    const cErr = validateObjectName(opts.container, '容器名')
    if (cErr) throw new Error(cErr)
  }
  const tail = Math.max(1, Math.floor(opts.tail ?? 200))
  return `kubectl logs ${pod}${scoped(ns)}${opts.container ? ` -c ${opts.container}` : ''} --tail=${tail}${opts.previous ? ' --previous' : ''} 2>&1`
}

// ── 四个窄动作（单条命令、显式 ns、名称已校验） ──

export const SCALABLE_KINDS = ['deployments', 'statefulsets']

/** 动作下发前的统一校验：ns 必须具体、名字必须是合法 DNS-1123 */
function actionGuard(name: string, ns: string): void {
  const err = assertConcreteNs(ns) || validateObjectName(name, '资源名')
  if (err) throw new Error(err)
}

export function rolloutRestartCmd(kind: string, name: string, ns: string): string {
  const err = validateObjectName(name, '资源名')
  if (err) throw new Error(err)
  return `kubectl rollout restart ${shortKind(kind)}/${name}${scoped(ns)} ${REQ}`
}

export function scaleCmd(kind: string, name: string, ns: string, replicas: number | string): string {
  const err = validateObjectName(name, '资源名') || validateReplicas(replicas)
  if (err) throw new Error(err)
  const k = shortKind(kind)
  if (!SCALABLE_KINDS.includes(k)) throw new Error(`${kind} 没有副本数可改`)
  return `kubectl scale ${k}/${name}${scoped(ns)} --replicas=${Number(replicas)}`
}

/** 删 Pod 的语义是「换一个」：控制器管理的会立刻重建，裸 Pod 是真没了 —— 确认框必须写清 */
export function deletePodCmd(name: string, ns: string): string {
  actionGuard(name, ns)
  return `kubectl delete pods ${name}${scoped(ns)}`
}

export function deleteJobCmd(name: string, ns: string): string {
  actionGuard(name, ns)
  return `kubectl delete jobs ${name}${scoped(ns)}`
}

/** 确认框按动作给不同的后果说明，避免一句「确定吗」 */
export const ACTION_CONSEQUENCE: Record<string, string> = {
  rolloutRestart: '逐个替换该负载的全部 Pod（滚动，不是一次清空）；不可用时长取决于副本数与就绪探针。',
  scale: '立刻增删 Pod；被缩掉的 Pod 里正在处理的请求会中断。',
  deletePod: '由控制器（Deployment/StatefulSet/DaemonSet/Job）管理的 Pod 会重建一个；裸 Pod 不重建，是真删。',
  deleteJob: '连同该 Job 已生成的 Pod 一起删除，未跑完的批次不再重试。',
}

export function shortKind(kind: string): string {
  const map: Record<string, string> = {
    Deployment: 'deployments', StatefulSet: 'statefulsets', DaemonSet: 'daemonsets',
    Job: 'jobs', CronJob: 'cronjobs', Pod: 'pods', Service: 'services', Ingress: 'ingresses',
    Node: 'nodes', Namespace: 'namespaces', Event: 'events',
  }
  const k = String(kind ?? '').trim()
  if (map[k]) return map[k]
  // 已经是复数短名（deployments/pods/…）时原样传，避免再拼 s
  return /s$/.test(k) ? k : `${k.toLowerCase()}s`
}

// ── 错误归类 ──

/** kubectl 在没有可用 kubeconfig 时回落的默认地址 */
const API_FALLBACK_ADDR = /(?:localhost|127\.0\.0\.1|\[::1\]|0\.0\.0\.0):8080\b/i

/** 响应体没进 JSON 解码：'<' 是一段网页，其它字符多为压缩/乱码字节 */
const API_REPLY_NOT_JSON = /invalid character .* looking for beginning of value/i

/**
 * 用户看到的措辞：message 说「哪里不对」，hint 说「怎么办」，各留一句人话。
 * kubectl 的日志行、调试开关、RBAC / 证书术语只对排障者有意义，对页面使用者只会读成
 * 「程序坏了」。认不出的失败才保留原始首行 —— 那是在如实说「不知道这是什么」，而不是
 * 编一句像样的解释。
 */
const ERROR_COPY = {
  KUBECTL_NOT_FOUND: {
    message: '未检测到 k8s',
    hint: '这台主机没有安装 kubectl，或当前账号找不到它；装上后再试',
  },
  KUBECONFIG_UNREADABLE: {
    message: '未检测到 k8s',
    hint: '当前 SSH 账号读不到 kubeconfig，或它引用的证书文件；整理成一份自带证书的配置，放到该账号的 ~/.kube/config 后再试',
  },
  K8S_CONTEXT_MISSING: {
    message: '未检测到 k8s',
    hint: '当前 SSH 账号的 kubeconfig 里没有指定集群；先选定一个 context 再试',
  },
  K8S_NOT_DETECTED: {
    message: '未检测到 k8s',
    hint: '当前 SSH 账号没有可用的集群配置；从集群取一份 kubeconfig 放到该账号的 ~/.kube/config 后再试',
  },
  K8S_API_NOT_JSON: {
    message: '集群地址配置有误',
    hint: '这个地址回的是网页，不是 Kubernetes API；核对 kubeconfig 里的 server 地址和端口',
  },
  K8S_NO_CLUSTER: {
    message: '连不上集群',
    hint: '请检查网络，或确认 API server 在运行、端口已放通',
  },
  K8S_AUTH: {
    message: '集群认证失败',
    hint: '登录凭据或证书已失效；重新取一份 kubeconfig 再试',
  },
  K8S_FORBIDDEN: {
    message: '当前账号没有读取权限',
    hint: '需要管理员给这个账号授予查看权限',
  },
  K8S_MISSING_KIND: {
    message: '集群里没有这类资源',
    hint: '例如没有安装 Ingress，或集群版本较旧；其他页签不受影响',
  },
  K8S_NO_METRICS: {
    message: '集群没有安装 metrics-server',
    hint: '实时 CPU / 内存用量需要它；列表照常显示，用量列留空',
  },
  K8S_NOT_FOUND_OBJ: {
    message: '这个资源已经不在了',
    hint: '可能已被删除；刷新列表再试',
  },
} as const

/**
 * 依据 kubectl 的 stderr + 退出码归类，返回 null 表示无 kubectl 层错误。
 * 与 dockerErrorFromResult 同构：exit 0 即成功（kubectl 常把 warning 打到 stderr，
 * 那句不代表失败），非零才继续分类；顺序敏感，最具体的判据在前。
 */
export function k8sErrorFromResult(stderr: string, exitCode: number | null, mergedStdout = ''): K8sError | null {
  if (exitCode === 0) return null
  const e = String(stderr ?? '').trim() || String(mergedStdout ?? '').trim()
  const first = e.split('\n')[0] || ''

  if (exitCode === 127 || /kubectl:.*command not found|command not found: kubectl|No such file or directory.*kubectl/i.test(e)) {
    return { code: 'KUBECTL_NOT_FOUND', ...ERROR_COPY.KUBECTL_NOT_FOUND, retryable: false }
  }
  // kubeconfig 读不到：kubeadm/k3s 上非 root 用户最常见的一条。
  // 「Error in configuration」多是配置里的证书仍是绝对路径、指向别的账号的目录
  // （minikube 的 kubeconfig 就引用 /root/.minikube 下的 client.crt/key）——
  // 把 root 的配置直接拷给别的账号时必然踩到，和「读不到配置文件」同一族。
  if (/error loading config file|Error in configuration:|unable to read (client-cert|client-key|certificate-authority)|\.kube\/config.*(no such file|permission denied)|permission denied.*(admin\.conf|kubelet\.conf|\.kube)/i.test(e)) {
    return { code: 'KUBECONFIG_UNREADABLE', ...ERROR_COPY.KUBECONFIG_UNREADABLE, retryable: false }
  }
  if (/current-context is not set|no configuration has been provided|invalid configuration|empty initial config/i.test(e)) {
    return { code: 'K8S_CONTEXT_MISSING', ...ERROR_COPY.K8S_CONTEXT_MISSING, retryable: false }
  }
  if (/error: Metrics API not available|Metrics API not available|not found: metrics\.k8s\.io/i.test(e)) {
    return { code: 'K8S_NO_METRICS', ...ERROR_COPY.K8S_NO_METRICS, retryable: false }
  }
  if (/Unauthorized|x509|certificate signed by unknown authority|tls: /i.test(e)) {
    return { code: 'K8S_AUTH', ...ERROR_COPY.K8S_AUTH, retryable: false }
  }
  if (/cannot (list|get|watch) resource|is forbidden|error: forbidden/i.test(e)) {
    return { code: 'K8S_FORBIDDEN', ...ERROR_COPY.K8S_FORBIDDEN, retryable: false }
  }
  if (/the server doesn't have a resource type/i.test(e)) {
    return { code: 'K8S_MISSING_KIND', ...ERROR_COPY.K8S_MISSING_KIND, retryable: false }
  }
  if (/the connection to the server .* (was refused|failed)|dial tcp .*connection refused|no such host|was rejected by the server|context deadline exceeded|client\.timeout exceeded|net\.http: request timed out/i.test(e)) {
    // kubectl 找不到可用 kubeconfig 时不说「没配置」，而是连它自己的默认地址
    // http://localhost:8080。落在这里说明这台主机压根没接集群，按「连不上」报会给用户
    // 一个永远点不通的重试。
    if (API_FALLBACK_ADDR.test(e)) {
      return { code: 'K8S_NOT_DETECTED', ...ERROR_COPY.K8S_NOT_DETECTED, retryable: false }
    }
    return { code: 'K8S_NO_CLUSTER', ...ERROR_COPY.K8S_NO_CLUSTER, retryable: true }
  }
  if (/Error from server \(NotFound\)|^error: (no |resource )?".*" not found|not found$/i.test(first)) {
    return { code: 'K8S_NOT_FOUND_OBJ', ...ERROR_COPY.K8S_NOT_FOUND_OBJ, retryable: true }
  }
  if (API_REPLY_NOT_JSON.test(e)) {
    return { code: 'K8S_API_NOT_JSON', ...ERROR_COPY.K8S_API_NOT_JSON, retryable: false }
  }
  if (exitCode !== null && exitCode !== 0) {
    return { code: 'K8S_EXEC_FAILED', message: first || `kubectl 命令失败（退出码 ${exitCode}）`, retryable: true }
  }
  // exit-status 缺失（不知道成败）：不谎报成失败，交上层按 unknown 处理
  if (exitCode === null && e) return { code: 'K8S_UNKNOWN', message: first, retryable: true }
  return null
}

/**
 * Electron 把主进程 Error 的 name 折进 message 时，`SSHError:EXEC_TIMEOUT` 会留在
 * `Error invoking remote method 'ssh:exec': SSHError:EXEC_TIMEOUT: …` 里，而
 * extractSSHError 的两条腿（__sshError / e.name）同时失效 —— 页面就只能把整条 IPC
 * 信封原文端到用户面前，EXEC_TIMEOUT 也不再算整机级错误。这里按消息兜底认回 code，
 * 文案仍取共享错误码表，不自己拼中文。
 */
const IPC_SSH_ERROR_IN_MESSAGE = /SSHError:([A-Z_]+):\s*([^\n]*)/

/** 传输层抛错（会话缺失 / 超时等）→ K8sError，与 describeThrownDockerError 同构 */
export function describeThrownK8sError(err: unknown): K8sError {
  const t = extractSSHError(err)
  if (t) {
    return { code: t.code, message: t.message || 'SSH 通道错误', hint: t.detail, retryable: t.retryable }
  }
  const msg = unwrapIpcErrorEnvelope(err instanceof Error ? err.message : String(err ?? ''))
  const m = IPC_SSH_ERROR_IN_MESSAGE.exec(msg)
  if (m && isSSHErrorCode(m[1])) {
    const text = m[2].trim() || toFriendlySshMessage(m[1])
    return { code: m[1], message: text, hint: '', retryable: isRetryable(m[1]) }
  }
  return { code: 'EXEC_THROWN', message: msg || '命令执行失败', retryable: true }
}

/** 错误对象 → 上浮给错误带的文本（与 docker 的 errText 同口径） */
export const k8sErrText = (e: unknown): string => (e as K8sError)?.message || String(e)

/**
 * 「这台主机根本供不了 kubectl」的那批错误：未安装、kubeconfig 读不到、没有 context、
 * 连不上 API server、鉴权失败。它们会让五个分段同时失败且原因同一个，所以只在页顶
 * 说一次，五个列表各自重复同一句只是噪声。
 */
export const HOST_LEVEL_CODES = [
  'KUBECTL_NOT_FOUND', 'KUBECONFIG_UNREADABLE', 'K8S_CONTEXT_MISSING', 'K8S_NOT_DETECTED',
  'K8S_NO_CLUSTER', 'K8S_API_NOT_JSON', 'K8S_AUTH', 'NO_SESSION', 'EXEC_TIMEOUT', 'SESSION_NOT_FOUND',
]

export function isHostLevelError(code: string | undefined): boolean {
  return !!code && HOST_LEVEL_CODES.includes(code)
}

/**
 * 「这台主机上就没有 k8s」那一族：kubectl 没装、kubeconfig 读不到、没有 context、
 * 连的是 kubectl 自己的回落地址。页顶据此报「未检测到 k8s」而不是「集群出错」。
 * 连不上真地址 / 鉴权失败 / RBAC 无权不在这一族：集群在，只是这台主机读不了它。
 */
export const NOT_DETECTED_CODES = [
  'KUBECTL_NOT_FOUND', 'KUBECONFIG_UNREADABLE', 'K8S_CONTEXT_MISSING', 'K8S_NOT_DETECTED',
]

export function isNotDetectedError(code: string | undefined): boolean {
  return !!code && NOT_DETECTED_CODES.includes(code)
}

/**
 * 页顶那句到底怎么说。K8S_API_NOT_JSON 一个人定不了案：kubectl 找不到配置时会去连
 * 默认的 localhost:8080，那台机器上挂着的 Web 服务同样回一段网页过来——只有 context
 * 说得出口时，才谈得上「集群在、地址配错了」。
 */
export function isNotDetectedState(err: K8sError | undefined, contextName: string): boolean {
  if (!err) return false
  if (isNotDetectedError(err.code)) return true
  return err.code === 'K8S_API_NOT_JSON' && !contextName
}

/**
 * 页顶错误带最终显示的那两行。分类层归类时不知道 context 读没读到，而「回包是网页」
 * 的意思由它决定：读不到 context = 这台主机没有 kubeconfig（kubectl 去连 default 的
 * localhost:8080，那里的 Web 服务回了网页）；读得到 = 配置在，只是 server 地址指错了。
 */
export function hostErrorCopy(
  err: K8sError | undefined, contextName: string,
): { title: string; hint: string } | null {
  if (!err) return null
  if (err.code === 'K8S_API_NOT_JSON' && !contextName) {
    return { title: ERROR_COPY.K8S_NOT_DETECTED.message, hint: ERROR_COPY.K8S_NOT_DETECTED.hint }
  }
  return { title: err.message, hint: err.hint || '' }
}

/** 未检测到 k8s 时的执行现场（ENV_PROBE_CMD 的输出） */
export interface K8sEnvProbe {
  user: string
  home: string
  /** 非空说明 KUBECONFIG 被显式指向了别处 */
  kubeconfigEnv: string
  kubectl: string
  configReadable: boolean
}

export function parseEnvProbe(raw: string): K8sEnvProbe {
  const read = (key: string): string =>
    new RegExp(`^${key}=(.*)$`, 'm').exec(raw)?.[1].trim() || ''
  return {
    user: read('user'),
    home: read('home'),
    kubeconfigEnv: read('kubeconfig'),
    kubectl: read('kubectl'),
    configReadable: read('config_file') === 'readable',
  }
}

/**
 * 把现场翻成一句人话。用户在自己终端里跑得通、页面却读不到，原因通常就三样：
 * 执行账号不同、KUBECONFIG 指到别处、kubectl 不在 exec 的 PATH 里 —— 直接说出来，
 * 不让用户在两套 shell 之间猜。
 */
export function envProbeNote(p: K8sEnvProbe | null): string {
  if (!p) return ''
  const who = p.user ? `应用使用的 SSH 账号 ${p.user}（HOME=${p.home || '?'}）` : '应用使用的 SSH 账号'
  if (!p.kubectl) return `${who}的 PATH 里找不到 kubectl。`
  if (p.kubeconfigEnv) {
    return `${who}的 KUBECONFIG 指向 ${p.kubeconfigEnv}，那里读不到可用的集群配置。`
  }
  if (p.configReadable) {
    return `${who}能读到 ~/.kube/config，但里面没有可用的集群配置（证书文件可能不在这个账号下）。`
  }
  return `${who}下没有可读的 ~/.kube/config。`
}

/**
 * 渲染层的兜底闸门。主进程的 exec 自己会超时，但 IPC 回包一旦丢失，渲染层这边的
 * await 就再也不会结算——表现是页面永远停在「正在经 SSH 会话执行 …」，连刷新都被
 * loading 禁用。比主进程预算多 3 秒，正常路径永远轮不到它。
 */
export function withExecDeadline<T>(p: Promise<T>, timeoutSec: number): Promise<T> {
  const deadlineSec = timeoutSec + 3
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`命令 ${deadlineSec} 秒未返回`)), deadlineSec * 1000)
    p.then(
      (v) => { clearTimeout(timer); resolve(v) },
      (e) => { clearTimeout(timer); reject(e) },
    )
  })
}

/**
 * 同一 SSH 连接上的 exec 通道是有限资源（sshd 的 MaxSessions），而且主进程的 15s
 * 定时器从「发起调用」就开始算：排队等通道的那几秒会白吃预算。K8s 一次刷新最多
 * 发出十条命令，必须自己限流 —— 让排在后面的命令真正拿到通道时才起跑，而不是
 * 一进队列就开始倒计时。
 */
export function createExecLimiter(max: number) {
  const limit = Math.max(1, Math.floor(max))
  let active = 0
  const waiters: Array<() => void> = []
  return async function run<T>(fn: () => Promise<T>): Promise<T> {
    while (active >= limit) {
      await new Promise<void>(resolve => { waiters.push(resolve) })
    }
    active++
    try {
      return await fn()
    } finally {
      active--
      waiters.shift()?.()
    }
  }
}

/** 任何抛出的东西 → K8sError（requireParsableJson 抛的是纯对象，不是 Error） */
export function toK8sError(e: unknown): K8sError {
  const k = e as K8sError
  if (k && typeof k === 'object' && typeof k.code === 'string') return k
  if (e instanceof Error) return { code: 'EXEC_THROWN', message: e.message, retryable: true }
  return { code: 'EXEC_THROWN', message: String(e), retryable: true }
}
