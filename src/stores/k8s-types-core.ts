/**
 * K8s 管理 — 行类型契约（列表行 / 详情 / 错误归类结果）
 *
 * 2026-12-02 自 k8s-core.ts 拆出（大文件纪律）。本文件零依赖，是 k8s-core
 * （命令构造 + 校验 + 错误归类）与 k8s-parse-core（解析底座 + 各资源解析）
 * 的公共类型源；k8s-core 经 `export *` re-export，消费方导入路径不变。
 */

/** K8s 操作错误归类结果：UI 据 message/hint 渲染错误带，retryable 决定是否给重试 */
export interface K8sError {
  code: string
  message: string
  hint?: string
  retryable: boolean
}

// ── 数据类型 ──

export interface NodeRow {
  name: string
  /** 从 node-role.kubernetes.io/* 标签推出的角色；无角色标签时空串 */
  roles: string
  status: string
  ready: boolean
  unschedulable: boolean
  version: string
  internalIp: string
  os: string
  arch: string
  age: string
  /** allocatable（不是 capacity）：调度真正能用的量 */
  cpu: string
  memory: string
  pods: string
  /** kubectl top 富集；没有 metrics-server 时整列缺失（不是 0） */
  cpuUsage?: string
  cpuPerc?: string
  memUsage?: string
  memPerc?: string
}

/** 负载五类合并一张表：kind 决定「期望/就绪」从哪个字段读 */
export interface WorkloadRow {
  kind: string
  name: string
  namespace: string
  /** 就绪/期望，如 "2/3"；CronJob 这类没有就绪计数的留空串 */
  ready: string
  desired: number
  readyCount: number
  status: string
  age: string
  image: string
}

export interface PodRow {
  name: string
  namespace: string
  /** 与 kubectl get pods 的 READY 列同口径 */
  ready: string
  status: string
  phase: string
  restarts: number
  age: string
  ip: string
  node: string
  image: string
  readyCount: number
  totalCount: number
  deleting: boolean
}

export interface ServiceRow {
  kind: string
  name: string
  namespace: string
  type: string
  clusterIp: string
  externalIp: string
  ports: string
  /** Ingress 专用：host/path→svc:port 折叠串；Service 留空 */
  rules: string
  age: string
}

export interface EventRow {
  namespace: string
  /** 对象折叠串，如 Pod/nginx-7d9 */
  object: string
  type: string
  reason: string
  message: string
  count: number
  lastSeen: string
  source: string
}

export interface ResourceDetail {
  kind: string
  name: string
  namespace: string
  labels: Record<string, string>
  conditions: { type: string; status: string; reason: string; message: string }[]
  containers: {
    name: string
    image: string
    init: boolean
    ready: string
    state: string
    restarts: number
    limits: string
    requests: string
  }[]
  owner: string
  events: EventRow[]
  /** 原始 JSON：详情里的「完整 JSON」兜底视图 */
  raw: string
}

/**
 * 行键：忙锁、选中高亮、详情定位三处共用同一个形状。定义只留这一处 ——
 * 视图与页签各写一份模板串时，改一处会让「正在转圈的那一行」和「被选中的那一行」错开。
 */
export const workloadRowKey = (w: Pick<WorkloadRow, 'kind' | 'namespace' | 'name'>): string =>
  `${w.kind}/${w.namespace}/${w.name}`
export const podRowKey = (p: Pick<PodRow, 'namespace' | 'name'>): string => `${p.namespace}/${p.name}`
export const serviceRowKey = (s: Pick<ServiceRow, 'kind' | 'namespace' | 'name'>): string =>
  `${s.kind}/${s.namespace}/${s.name}`
export const nodeRowKey = (n: Pick<NodeRow, 'name'>): string => n.name

/** 详情抽屉的定位三元组：getOneCmd 与 objectEventsCmd 都从这里取 */
export interface DetailTarget { kind: string; name: string; namespace: string }
export const detailOfWorkload = (w: WorkloadRow): DetailTarget => ({ kind: w.kind, name: w.name, namespace: w.namespace })
export const detailOfPod = (p: PodRow): DetailTarget => ({ kind: 'Pod', name: p.name, namespace: p.namespace })
export const detailOfService = (s: ServiceRow): DetailTarget => ({ kind: s.kind, name: s.name, namespace: s.namespace })
export const detailOfNode = (n: NodeRow): DetailTarget => ({ kind: 'Node', name: n.name, namespace: '' })
