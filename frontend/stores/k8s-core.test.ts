/**
 * k8s-core 命令构造 / 校验 / 错误归类测试（2026-12-02 随生产拆分重排）
 */
import { describe, expect, it, vi } from 'vitest'
import {
  NODES_CMD, WORKLOAD_CMDS, WORKLOAD_KINDS, PODS_CMD, SERVICE_CMDS, EVENTS_CMD, EVENTS_CMD_WITH_NORMAL,
  TOP_NODES_CMD, getOneCmd, getOneYamlCmd, objectEventsCmd, logsCmd,
  rolloutRestartCmd, scaleCmd, deletePodCmd, deleteJobCmd, SCALABLE_KINDS,
  validateObjectName, validateReplicas, assertConcreteNs, shortKind,
  type K8sError,
  k8sErrorFromResult, describeThrownK8sError, k8sErrText, isHostLevelError, isNotDetectedError, isNotDetectedState,
  hostErrorCopy, parseEnvProbe, envProbeNote, withExecDeadline, createExecLimiter,
} from './k8s-core'

describe('列表命令：一律 -A，多 kind 按类拆开', () => {
  it('所有列表命令都带 -A，没有 ns 选择器就没有第二种取数范围', () => {
    for (const cmd of [...WORKLOAD_CMDS, PODS_CMD, ...SERVICE_CMDS, EVENTS_CMD]) {
      expect(cmd, cmd).toContain(' -A')
      expect(cmd, cmd).not.toContain(' -n ')
    }
  })
  it('负载与服务拆成单 kind 命令，不让 5×12s 的顺序请求撞上 15s SSH 预算', () => {
    expect(WORKLOAD_CMDS).toHaveLength(WORKLOAD_KINDS.length)
    expect(SERVICE_CMDS).toHaveLength(2)
    for (const [i, cmd] of WORKLOAD_CMDS.entries()) {
      expect(cmd).toBe(`kubectl get ${WORKLOAD_KINDS[i]} --request-timeout=12s -o json -A`)
    }
    for (const [i, kind] of ['services', 'ingresses'].entries()) {
      expect(SERVICE_CMDS[i]).toBe(`kubectl get ${kind} --request-timeout=12s -o json -A`)
    }
    // 任何一条命令里都不能再出现逗号拼接的多 kind 列表
    expect(WORKLOAD_CMDS.join(' ')).not.toMatch(/get\s+\w+,/)
    expect(SERVICE_CMDS.join(' ')).not.toMatch(/get\s+\w+,/)
  })
  it('每条取数都带 --request-timeout，比渲染层 15s 预算短', () => {
    for (const cmd of [...WORKLOAD_CMDS, PODS_CMD, ...SERVICE_CMDS, EVENTS_CMD, NODES_CMD]) {
      expect(cmd).toContain('--request-timeout=12s')
    }
  })
  it('节点是 cluster-scoped，既不带 -n 也不带 -A', () => {
    expect(NODES_CMD).not.toContain('-n ')
    expect(NODES_CMD).not.toContain('-A')
  })
  it('事件默认只取 Warning，且按 lastTimestamp 服务端排序', () => {
    expect(EVENTS_CMD).toContain('--field-selector type=Warning')
    expect(EVENTS_CMD).toContain('--sort-by=.lastTimestamp')
    expect(EVENTS_CMD_WITH_NORMAL).not.toContain('type=Warning')
    expect(EVENTS_CMD_WITH_NORMAL).toContain('--sort-by=.lastTimestamp')
  })
  it('top 走 --no-headers 文本表，不用 json（json 里 cpu 是 nanocores 串）', () => {
    expect(TOP_NODES_CMD).toContain('--no-headers')
    expect(TOP_NODES_CMD).not.toContain('-o json')
  })
})

describe('名称白名单（而不是 shell 转义）', () => {
  it('合法 DNS-1123 通过', () => {
    expect(validateObjectName('web-1')).toBeNull()
    expect(validateObjectName('app.kubernetes.io')).toBeNull()
    expect(validateObjectName('a')).toBeNull()
  })
  it('带空格 / 引号 / 大写 / 空 一律拒绝', () => {
    expect(validateObjectName('my web')).toContain('不是合法的 Kubernetes 名称')
    expect(validateObjectName("a'; rm -rf /")).toContain('不是合法的')
    expect(validateObjectName('Web')).toContain('不是合法的')
    expect(validateObjectName('')).toContain('不能为空')
    expect(validateObjectName('x'.repeat(300))).toContain('过长')
  })
  it('注入串过不了校验，也就进不了命令', () => {
    expect(() => deletePodCmd('p; touch /tmp/x', 'default')).toThrow()
    expect(() => logsCmd('$(id)', 'default')).toThrow()
  })
})

describe('动作的下发边界', () => {
  it('动作的目标 ns 必须是行上那个具体名字：通配与空值都拒绝', () => {
    expect(assertConcreteNs('*')).toContain('不是合法的 Kubernetes 名称')
    expect(assertConcreteNs('')).toContain('不能为空')
    expect(assertConcreteNs('default')).toBeNull()
    expect(() => rolloutRestartCmd('Deployment', 'web', '*')).toThrow('不是合法的')
    expect(() => deleteJobCmd('backup', '')).toThrow('不能为空')
  })
  it('四个动作各自拼出单条命令，ns 显式带上', () => {
    expect(rolloutRestartCmd('Deployment', 'web', 'prod')).toBe('kubectl rollout restart deployments/web -n prod --request-timeout=12s')
    expect(scaleCmd('deployments', 'web', 'prod', 3)).toBe('kubectl scale deployments/web -n prod --replicas=3')
    expect(deletePodCmd('web-1', 'prod')).toBe('kubectl delete pods web-1 -n prod')
    expect(deleteJobCmd('nightly', 'prod')).toBe('kubectl delete jobs nightly -n prod')
  })
  it('只有 Deployment/StatefulSet 有副本数可改', () => {
    expect(SCALABLE_KINDS).toEqual(['deployments', 'statefulsets'])
    expect(() => scaleCmd('daemonsets', 'ds-x', 'prod', 2)).toThrow('没有副本数可改')
  })
  it('副本数只能是非负整数，且有上限', () => {
    expect(validateReplicas('0')).toBeNull()
    expect(validateReplicas('12')).toBeNull()
    expect(validateReplicas('-1')).toContain('非负整数')
    expect(validateReplicas('1.5')).toContain('非负整数')
    expect(validateReplicas('abc')).toContain('非负整数')
    expect(validateReplicas('1000')).toContain('上限')
    expect(() => scaleCmd('deployments', 'web', 'prod', '-2')).toThrow('非负整数')
  })
  it('kind 原名与短名都能落到同一个复数键', () => {
    expect(shortKind('Deployment')).toBe('deployments')
    expect(shortKind('deployments')).toBe('deployments')
    expect(shortKind('Pod')).toBe('pods')
    expect(shortKind('CronJob')).toBe('cronjobs')
  })
})

describe('日志与关联事件命令', () => {
  it('多容器选容器、崩溃看上一次、tail 有下限', () => {
    expect(logsCmd('web-1', 'prod')).toBe('kubectl logs web-1 -n prod --tail=200 2>&1')
    expect(logsCmd('web-1', 'prod', { container: 'sidecar' })).toContain('-c sidecar')
    expect(logsCmd('web-1', 'prod', { previous: true })).toContain('--previous')
    expect(logsCmd('web-1', 'prod', { tail: 0 })).toContain('--tail=1')
    expect(logsCmd('web-1', 'prod', { tail: 50 })).toContain('--tail=50')
  })
  it('详情与对象事件都按 kind/name/ns 定位', () => {
    expect(getOneCmd('Deployment', 'web', 'prod')).toContain('kubectl get deployments web -n prod')
    expect(objectEventsCmd('web-1', 'Pod', 'prod')).toContain('involvedObject.name=web-1,involvedObject.kind=Pod')
  })
  it('YAML 页签取同一对象的原文，集群级对象不带 -n', () => {
    expect(getOneYamlCmd('Deployment', 'web', 'prod')).toBe('kubectl get deployments web -n prod --request-timeout=12s -o yaml')
    expect(getOneYamlCmd('Node', 'k1', '')).toBe('kubectl get nodes k1 --request-timeout=12s -o yaml')
    expect(() => getOneYamlCmd('Pod', '$(id)', 'default')).toThrow()
  })
})


describe('k8sErrorFromResult', () => {
  it('exit 0 即成功：kubectl 把 warning 打到 stderr 不算失败', () => {
    expect(k8sErrorFromResult('Warning: resource is deprecated', 0)).toBeNull()
  })
  it('127 / command not found → KUBECTL_NOT_FOUND', () => {
    expect(k8sErrorFromResult('bash: kubectl: command not found', 127)?.code).toBe('KUBECTL_NOT_FOUND')
    expect(k8sErrorFromResult('', 127)?.code).toBe('KUBECTL_NOT_FOUND')
  })
  it('kubeconfig 读不到（kubeadm 上非 root 最常见）单独成类', () => {
    const e = k8sErrorFromResult('error loading config file "/home/app/.kube/config": open /home/app/.kube/config: permission denied', 1)
    expect(e?.code).toBe('KUBECONFIG_UNREADABLE')
    expect(e?.message).toBe('未检测到 k8s')
    expect(e?.hint).toContain('~/.kube/config')
  })
  it('配置里的证书指向别的账号目录：也算读不到 kubeconfig，不透裸的 Error in configuration', () => {
    const e = k8sErrorFromResult(
      'error: Error in configuration: \n* unable to read client-cert /root/.minikube/profiles/minikube/client.crt for minikube due to open /root/.minikube/profiles/minikube/client.crt: permission denied', 1)
    expect(e?.code).toBe('KUBECONFIG_UNREADABLE')
    expect(e?.message).toBe('未检测到 k8s')
    expect(e?.message).not.toContain('Error in configuration')
    expect(e?.hint).toContain('证书')
  })
  it('没有 current-context 与连不上 API server 是两回事', () => {
    expect(k8sErrorFromResult('error: current-context is not set', 1)?.code).toBe('K8S_CONTEXT_MISSING')
    expect(k8sErrorFromResult('The connection to the server 10.0.0.5:6443 was refused - did you specify the right host or port?', 1)?.code).toBe('K8S_NO_CLUSTER')
    expect(k8sErrorFromResult('Unable to connect to the server: dial tcp 10.0.0.5:6443: connect: connection refused', 1)?.code).toBe('K8S_NO_CLUSTER')
  })
  it('RBAC 无权 / 证书与鉴权 / 缺 API 各自成类', () => {
    expect(k8sErrorFromResult('Error from server (Forbidden): pods is forbidden: User "app" cannot list resource "pods"', 1)?.code).toBe('K8S_FORBIDDEN')
    expect(k8sErrorFromResult('error: x509: certificate has expired or is not yet valid', 1)?.code).toBe('K8S_AUTH')
    expect(k8sErrorFromResult('error: Unauthorized', 1)?.code).toBe('K8S_AUTH')
    expect(k8sErrorFromResult('error: the server doesn\'t have a resource type "ingresses"', 1)?.code).toBe('K8S_MISSING_KIND')
  })
  it('没装 metrics-server 的失败单独成类（富集静默降级，不该和列表失败混）', () => {
    expect(k8sErrorFromResult('error: Metrics API not available', 1)?.code).toBe('K8S_NO_METRICS')
  })
  it('NotFound 是「刷新一下」，可重试', () => {
    expect(k8sErrorFromResult('Error from server (NotFound): pods "web-9" not found', 1)?.code).toBe('K8S_NOT_FOUND_OBJ')
    expect(k8sErrorFromResult('Error from server (NotFound): x', 1)?.retryable).toBe(true)
  })
  it('其它非零退出透首行；exit-code 缺失且不安静才报 unknown', () => {
    const other = k8sErrorFromResult('error: unknown shorthand flag: q', 1)
    expect(other?.code).toBe('K8S_EXEC_FAILED')
    expect(other?.message).toContain('unknown shorthand flag')
    // 没回 exit-status 且不安静才报 unknown；安静收尾就什么都不报，别凭空造一条错误
    expect(k8sErrorFromResult('通道被远端关闭', null)?.code).toBe('K8S_UNKNOWN')
    expect(k8sErrorFromResult('', null)).toBeNull()
  })
  it('stderr 空时回落合并 stdout（kubectl 的错误有时只出现在 stdout）', () => {
    expect(k8sErrorFromResult('', 1, 'error: current-context is not set')?.code).toBe('K8S_CONTEXT_MISSING')
  })
  it('判据顺序敏感：未安装 kubectl 不能被后面的分类抢走', () => {
    expect(k8sErrorFromResult('bash: kubectl: command not found', 127)?.code).toBe('KUBECTL_NOT_FOUND')
  })
  it('回落到默认 8080 是「这台主机没有集群配置」，不是「集群连不上」', () => {
    // kubectl 找不到 kubeconfig 时不报「没配置」，而是连默认的 http://localhost:8080。
    // 把它当连不上（retryable）会让用户在一台没有 k8s 的主机上反复点重试。
    const e = k8sErrorFromResult(
      'The connection to the server localhost:8080 was refused - did you specify the right host or port?', 1)
    expect(e?.code).toBe('K8S_NOT_DETECTED')
    expect(e?.message).toBe('未检测到 k8s')
    expect(e?.retryable).toBe(false)
    expect(k8sErrorFromResult(
      'Unable to connect to the server: dial tcp 127.0.0.1:8080: connect: connection refused', 1)?.code,
    ).toBe('K8S_NOT_DETECTED')
    // 真地址上的同一句话仍然是「连不上」
    expect(k8sErrorFromResult('Unable to connect to the server: dial tcp 10.0.0.5:6443: connect: connection refused', 1)?.code).toBe('K8S_NO_CLUSTER')
  })
  it('回包是网页不是 JSON：单独成类，不把 kubectl 的日志行原样吐给用户', () => {
    const e = k8sErrorFromResult(
      'E1030 16:17:17.042406 1116243 memcache.go:265] "Unhandled Error" err="couldn\'t get current server API group list: invalid character \'<\' looking for beginning of value"', 1)
    expect(e?.code).toBe('K8S_API_NOT_JSON')
    expect(e?.message).not.toContain('memcache.go')
    expect(e?.message).toBe('集群地址配置有误')
    expect(e?.hint).toContain('server 地址')
    expect(e?.retryable).toBe(false)
  })
})

describe('用户看到的措辞：什么问题就说什么问题', () => {
  const cases: Array<[string, number, string]> = [
    ['bash: kubectl: command not found', 127, 'KUBECTL_NOT_FOUND'],
    ['error loading config file "/home/app/.kube/config": open /home/app/.kube/config: permission denied', 1, 'KUBECONFIG_UNREADABLE'],
    ['error: current-context is not set', 1, 'K8S_CONTEXT_MISSING'],
    ['The connection to the server localhost:8080 was refused - did you specify the right host or port?', 1, 'K8S_NOT_DETECTED'],
    ['E1030 16:17:17.042406 1116243 memcache.go:265] "Unhandled Error" err="couldn\'t get current server API group list: invalid character \'<\' looking for beginning of value"', 1, 'K8S_API_NOT_JSON'],
    ['Unable to connect to the server: dial tcp 10.0.0.5:6443: connect: connection refused', 1, 'K8S_NO_CLUSTER'],
    ['error: x509: certificate has expired or is not yet valid', 1, 'K8S_AUTH'],
    ['Error from server (Forbidden): pods is forbidden: User "app" cannot list resource "pods"', 1, 'K8S_FORBIDDEN'],
    ['error: the server doesn\'t have a resource type "ingresses"', 1, 'K8S_MISSING_KIND'],
    ['error: Metrics API not available', 1, 'K8S_NO_METRICS'],
    ['Error from server (NotFound): pods "web-9" not found', 1, 'K8S_NOT_FOUND_OBJ'],
  ]
  it('不夹 kubectl 日志、调试开关、RBAC / 证书术语', () => {
    for (const [stderr, exitCode, code] of cases) {
      const e = k8sErrorFromResult(stderr, exitCode)
      expect(e?.code).toBe(code)
      const copy = `${e?.message} ${e?.hint ?? ''}`
      expect(copy).not.toMatch(/memcache\.go|-v=6|admin\.conf|kubelet\.conf|sshd|RBAC|ClusterRole|x509/i)
    }
  })
  it('没检测到 k8s 的几种原因，标题统一「未检测到 k8s」，细节各说各的', () => {
    const titles = new Set<string>()
    for (const [stderr, exitCode, code] of cases.filter(c => isNotDetectedError(c[2]))) {
      const e = k8sErrorFromResult(stderr, exitCode)
      expect(e?.message, code).toBe('未检测到 k8s')
      titles.add(e?.hint || '')
    }
    // 细节不能退化成同一句：读不到配置和没装 kubectl 要做的事不一样
    expect(titles.size).toBe(4)
  })
  it('说「当前账号」而不是「这台主机没有 k8s」：同一台机器换个账号就有配置', () => {
    const e = k8sErrorFromResult(
      'The connection to the server localhost:8080 was refused - did you specify the right host or port?', 1)
    expect(e?.hint).toContain('当前 SSH 账号')
    expect(e?.hint).not.toContain('这台主机没有集群配置')
  })
  it('网络问题直说是网络问题', () => {
    const e = k8sErrorFromResult('Unable to connect to the server: dial tcp 10.0.0.5:6443: connect: connection refused', 1)
    expect(e?.message).toBe('连不上集群')
    expect(e?.hint).toContain('网络')
  })
  it('没权限 / 资源不存在都不把 kubectl 原文透给用户', () => {
    const forbidden = k8sErrorFromResult('Error from server (Forbidden): pods is forbidden: User "app" cannot list resource "pods"', 1)
    expect(forbidden?.message).toBe('当前账号没有读取权限')
    const gone = k8sErrorFromResult('Error from server (NotFound): pods "web-9" not found', 1)
    expect(gone?.message).toBe('这个资源已经不在了')
  })
  it('认不出的失败保留原始首行：如实说「不知道这是什么」，不编一句像样的解释', () => {
    const e = k8sErrorFromResult('error: unknown shorthand flag: q', 1)
    expect(e?.code).toBe('K8S_EXEC_FAILED')
    expect(e?.message).toContain('unknown shorthand flag')
  })
})

describe('环境自检：为什么读不到 k8s', () => {
  it('解析 exec 现场的 key=value；缺项留空，不拿本地猜', () => {
    const p = parseEnvProbe('user=root\nhome=/root\nkubeconfig=\nkubectl=/usr/local/bin/kubectl\nconfig_file=missing\n')
    expect(p).toEqual({
      user: 'root', home: '/root', kubeconfigEnv: '', kubectl: '/usr/local/bin/kubectl', configReadable: false,
    })
    expect(parseEnvProbe('')).toEqual({
      user: '', home: '', kubeconfigEnv: '', kubectl: '', configReadable: false,
    })
  })
  it('说清是哪个账号、断在哪一步', () => {
    const base = {
      user: 'root', home: '/root', kubeconfigEnv: '', kubectl: '/usr/local/bin/kubectl', configReadable: false,
    }
    expect(envProbeNote(null)).toBe('')
    expect(envProbeNote(base)).toContain('root（HOME=/root）')
    expect(envProbeNote(base)).toContain('没有可读的 ~/.kube/config')
    expect(envProbeNote({ ...base, kubeconfigEnv: '/tmp/k' })).toContain('KUBECONFIG 指向 /tmp/k')
    expect(envProbeNote({ ...base, kubectl: '' })).toContain('PATH 里找不到 kubectl')
    expect(envProbeNote({ ...base, configReadable: true })).toContain('能读到 ~/.kube/config')
  })
})

describe('hostErrorCopy：页顶错误带最终显示的那两行', () => {
  const err = (code: string, message: string, hint = ''): K8sError => ({ code, message, hint, retryable: false })
  it('分类层已说「未检测到 k8s」的直接透出', () => {
    const copy = hostErrorCopy(err('K8S_NOT_DETECTED', '未检测到 k8s', '把集群的 kubeconfig 放到 ~/.kube/config'), '')
    expect(copy).toEqual({ title: '未检测到 k8s', hint: '把集群的 kubeconfig 放到 ~/.kube/config' })
  })
  it('回包是网页时看 context：说不出 context 并进「未检测到 k8s」，说得出才报地址配错', () => {
    const e = err('K8S_API_NOT_JSON', '集群地址配置有误', '核对 kubeconfig 里的 server 地址和端口')
    expect(hostErrorCopy(e, '')?.title).toBe('未检测到 k8s')
    expect(hostErrorCopy(e, 'prod-master')).toEqual({ title: '集群地址配置有误', hint: '核对 kubeconfig 里的 server 地址和端口' })
  })
  it('其余错误原样透出分类层措辞；没有错误就没有错误带', () => {
    expect(hostErrorCopy(err('K8S_NO_CLUSTER', '连不上集群', '网络不通'), 'prod-master'))
      .toEqual({ title: '连不上集群', hint: '网络不通' })
    expect(hostErrorCopy(undefined, '')).toBeNull()
  })
  it('hint 缺失时给空串，页面不必再判 undefined', () => {
    expect(hostErrorCopy(err('K8S_AUTH', '集群认证失败'), 'prod')).toEqual({ title: '集群认证失败', hint: '' })
  })
})

describe('isNotDetectedError：哪些失败等于「这台主机没有 k8s」', () => {
  it('未装 / 读不到 kubeconfig / 没有 context / 回落到 8080 都算没检测到', () => {
    for (const code of ['KUBECTL_NOT_FOUND', 'KUBECONFIG_UNREADABLE', 'K8S_CONTEXT_MISSING', 'K8S_NOT_DETECTED']) {
      expect(isNotDetectedError(code)).toBe(true)
    }
  })
  it('集群在但读不了（连不上 / 鉴权 / RBAC / 地址回网页）不算没检测到', () => {
    for (const code of ['K8S_NO_CLUSTER', 'K8S_AUTH', 'K8S_FORBIDDEN', 'K8S_API_NOT_JSON', 'K8S_NO_METRICS']) {
      expect(isNotDetectedError(code)).toBe(false)
    }
    expect(isNotDetectedError(undefined)).toBe(false)
  })
  it('这两类是整机级的：五个页签报同一句，只在页顶说一次', () => {
    expect(isHostLevelError('K8S_NOT_DETECTED')).toBe(true)
    expect(isHostLevelError('K8S_API_NOT_JSON')).toBe(true)
  })
})

describe('isNotDetectedState：页顶那句是「未检测到 k8s」还是「集群出错」', () => {  const err = (code: string): K8sError => ({ code, message: 'x', retryable: false })
  it('没装 / 读不到 kubeconfig / 没 context / 连回落地址：报未检测到', () => {
    for (const code of ['KUBECTL_NOT_FOUND', 'KUBECONFIG_UNREADABLE', 'K8S_CONTEXT_MISSING', 'K8S_NOT_DETECTED']) {
      expect(isNotDetectedState(err(code), 'prod-master')).toBe(true)
    }
  })
  it('回包是网页时看 context 定夺：说不出 context 就是没配 k8s，说得出就是地址配错', () => {
    expect(isNotDetectedState(err('K8S_API_NOT_JSON'), '')).toBe(true)
    expect(isNotDetectedState(err('K8S_API_NOT_JSON'), 'prod-master')).toBe(false)
  })
  it('集群在、只是这台主机读不了（连不上 / 鉴权 / RBAC）不报未检测到', () => {
    for (const code of ['K8S_NO_CLUSTER', 'K8S_AUTH', 'K8S_FORBIDDEN', 'K8S_EXEC_FAILED']) {
      expect(isNotDetectedState(err(code), 'prod-master')).toBe(false)
    }
    expect(isNotDetectedState(undefined, '')).toBe(false)
  })
})

describe('describeThrownK8sError / k8sErrText', () => {
  it('普通 Error → EXEC_THROWN 带消息', () => {
    const e = describeThrownK8sError(new Error('channel closed'))
    expect(e.code).toBe('EXEC_THROWN')
    expect(e.message).toBe('channel closed')
  })
  it('Electron 把 name 折进 IPC 信封时仍从 message 认回 SSHError code', () => {
    // 截图里那条：`Error invoking remote method 'ssh:exec': SSHError:EXEC_TIMEOUT: …`
    // __sshError 与 e.name 两条腿都丢了，不能再把整个信封端给用户。
    const e = describeThrownK8sError(new Error(
      "Error invoking remote method 'ssh:exec': SSHError:EXEC_TIMEOUT: 命令执行超时（15秒），可增大命令超时时间",
    ))
    expect(e.code).toBe('EXEC_TIMEOUT')
    expect(e.message).toBe('命令执行超时（15秒），可增大命令超时时间')
    expect(e.retryable).toBe(true)
    expect(e.message).not.toContain('Error invoking remote method')
    expect(isHostLevelError(e.code)).toBe(true)
  })
  it('信封里是不认识的 code 时不硬认，按普通错误保留原文', () => {
    const e = describeThrownK8sError(new Error(
      "Error invoking remote method 'ssh:exec': SSHError:NOT_A_CODE: boom",
    ))
    expect(e.code).toBe('EXEC_THROWN')
    expect(e.message).toContain('SSHError:NOT_A_CODE')
  })
  it('取数抛出的 K8sError 直接给文本，不落成 [object Object]', () => {
    const err = { code: 'K8S_FORBIDDEN', message: '当前身份无权读取该类资源', retryable: false }
    expect(k8sErrText(err)).toBe('当前身份无权读取该类资源')
    expect(k8sErrText(new Error('boom'))).toBe('boom')
  })
})

describe('withExecDeadline：IPC 回包丢了也不能永远转圈', () => {
  it('过了预算就拒绝，并说清等了多少秒', async () => {
    vi.useFakeTimers()
    try {
      const p = withExecDeadline(new Promise<string>(() => { /* 永不结算 */ }), 15)
      const rejected = expect(p).rejects.toThrow('18 秒未返回')
      await vi.advanceTimersByTimeAsync(18_000)
      await rejected
    } finally {
      vi.useRealTimers()
    }
  })
  it('正常回包原样透传，且把定时器清掉（不在后台留一颗哑弹）', async () => {
    vi.useFakeTimers()
    try {
      await expect(withExecDeadline(Promise.resolve('ok'), 15)).resolves.toBe('ok')
      expect(vi.getTimerCount()).toBe(0)
    } finally {
      vi.useRealTimers()
    }
  })
  it('原错误原样抛，不被超时吞成成功', async () => {
    vi.useFakeTimers()
    try {
      await expect(withExecDeadline(Promise.reject(new Error('channel closed')), 15)).rejects.toThrow('channel closed')
      expect(vi.getTimerCount()).toBe(0)
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('createExecLimiter：同一 SSH 连接上的 exec 不许一起挤', () => {
  it('最多 max 条在途；排队的命令拿到槽位才起跑（计时器才起跑）', async () => {
    const run = createExecLimiter(2)
    let started = 0
    const gates: Array<() => void> = []
    const task = (): Promise<string> => run(async () => {
      started++
      return new Promise<string>(resolve => { gates.push(() => resolve('ok')) })
    })
    const ps = [task(), task(), task()]
    await Promise.resolve(); await Promise.resolve(); await Promise.resolve()
    expect(started).toBe(2)
    gates[0]()
    await ps[0]
    await Promise.resolve(); await Promise.resolve()
    expect(started).toBe(3)
    gates[1](); gates[2]()
    expect(await Promise.all(ps)).toEqual(['ok', 'ok', 'ok'])
  })
  it('失败也归还槽位，后续任务不会被永久堵在队列里', async () => {
    const run = createExecLimiter(1)
    await expect(run(() => Promise.reject(new Error('boom')))).rejects.toThrow('boom')
    await expect(run(() => Promise.resolve('next'))).resolves.toBe('next')
  })
})
