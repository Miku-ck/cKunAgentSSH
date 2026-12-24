/**
 * K8s 管理 — 解析域（解析底座 + nodes/workloads/pods/services/events 解析）
 *
 * 2026-12-02 自 k8s-core.ts 拆出（大文件纪律）。行类型契约在 k8s-types-core.ts
 * （本文件 type-only 引用，不 re-export —— 两处 export * 同名会歧义）；k8s-core.ts
 * 保留命令构造 + 校验 + 错误归类并 re-export 本文件。方向单向：本文件不得
 * import k8s-core，否则拆分制造出当初要消灭的环。
 */

import { isOutputTruncated } from '../../shared/exec-outcome-core'
import type { EventRow, K8sError, NodeRow, PodRow, ResourceDetail, ServiceRow, WorkloadRow } from './k8s-types-core'

// ── 解析底座 ──

interface K8sObject {
  kind?: string
  metadata?: Record<string, unknown>
  spec?: Record<string, unknown>
  status?: Record<string, unknown>
  [key: string]: unknown
}

function asRec(v: unknown): Record<string, unknown> {
  return v && typeof v === 'object' && !Array.isArray(v) ? v as Record<string, unknown> : {}
}
function asArr(v: unknown): unknown[] { return Array.isArray(v) ? v : [] }
function asStr(v: unknown): string { return typeof v === 'string' ? v : '' }
/** 标量转文本：数字与布尔也要出字（端口号、副本数都是数字，asStr 会把它们吞成空串） */
function asText(v: unknown): string {
  if (typeof v === 'string') return v
  if (typeof v === 'number' || typeof v === 'boolean') return String(v)
  return ''
}
function asNum(v: unknown): number | undefined {
  if (typeof v === 'number') return Number.isFinite(v) ? v : undefined
  if (typeof v === 'string' && v.trim() !== '' && Number.isFinite(Number(v))) return Number(v)
  return undefined
}
const metaOf = (o: K8sObject): Record<string, unknown> => asRec(o.metadata)
const specOf = (o: K8sObject): Record<string, unknown> => asRec(o.spec)
const statusOf = (o: K8sObject): Record<string, unknown> => asRec(o.status)

function k8sErr(code: string, message: string, hint: string, retryable: boolean): K8sError {
  return { code, message, hint, retryable }
}

/**
 * 取 items（kubectl 的 list 响应恒有 items；单对象 get 没有）。
 * 截断与不可解析都如实抛出，绝不返回空数组冒充「这里没有资源」。
 */
export function requireParsableJson(raw: string): K8sObject[] {
  const text = String(raw ?? '').trim()
  if (!text) return []
  if (isOutputTruncated(raw)) {
    throw k8sErr(
      'K8S_TRUNCATED',
      '返回内容超过单次 1M 字符上限，这份列表不完整',
      '列表是全命名空间取的，最容易顶到上限：用搜索框按名称/命名空间收窄，事件保持「只看 Warning」，或到详情里逐个对象看',
      false,
    )
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch {
    throw k8sErr(
      'K8S_BAD_JSON',
      'kubectl 的输出不是可解析的 JSON',
      '常见于该版本的 kubectl 不认这个输出格式，或命令被登录 shell 的别名改写',
      false,
    )
  }
  if (Array.isArray(parsed)) return parsed as K8sObject[]
  const rec = asRec(parsed)
  if (rec.items !== undefined) return asArr(rec.items) as K8sObject[]
  return Object.keys(rec).length ? [rec as K8sObject] : []
}

// K8s quantity 是「数字 + 后缀」：4 / 500m / 3910276Ki / 1e3。两套进位混用是真实存在的
// （Gi 与 G 差 7.4%），所以按官方口径分开算：Ki/Mi/Gi/Ti/Pi 是 1024 进制，
// n/u/m/k/M/G/T/P/E 是 10 进制。认不出后缀就返回 undefined，不做看似合理的猜测。
const BINARY_SUFFIX: Record<string, number> = {
  Ki: 1024, Mi: 1024 ** 2, Gi: 1024 ** 3, Ti: 1024 ** 4, Pi: 1024 ** 5,
}
const DECIMAL_SUFFIX: Record<string, number> = {
  n: 1e-9, u: 1e-6, m: 1e-3, '': 1, k: 1e3, K: 1e3, M: 1e6, G: 1e9, T: 1e12, P: 1e15, E: 1e18,
}

/** → 基准量（内存=字节，CPU=核数）。undefined 表示读不懂，调用方留「—」 */
export function quantityToBase(q: unknown): number | undefined {
  const s = asText(q).trim()
  if (!s) return undefined
  // 数字部分允许 1e3 这种指数写法（K8s quantity 认它），后缀单独一段
  const m = /^([0-9.]+(?:[eE][-+]?[0-9]+)?)([A-Za-z]*)$/.exec(s)
  if (!m) return undefined
  const n = Number(m[1])
  if (!Number.isFinite(n)) return undefined
  const suffix = m[2]
  if (!suffix) return n
  if (BINARY_SUFFIX[suffix]) return n * BINARY_SUFFIX[suffix]
  if (DECIMAL_SUFFIX[suffix] !== undefined) return n * DECIMAL_SUFFIX[suffix]
  return undefined
}

export function formatK8sBytes(bytes: number): string {
  if (bytes >= 1024 ** 3) {
    const gib = bytes / 1024 ** 3
    return `${gib >= 10 ? Math.round(gib) : gib.toFixed(1)}Gi`
  }
  if (bytes >= 1024 ** 2) return `${Math.round(bytes / 1024 ** 2)}Mi`
  return `${Math.max(1, Math.round(bytes / 1024))}Ki`
}

/** CPU 数量 → 核数文本：'500m' → 0.5，'4' → 4，'2000000n' → 0.2 */
export function cpuText(q: unknown): string {
  const cores = quantityToBase(q)
  if (cores === undefined) return asText(q)
  const rounded = Math.round(cores * 1000) / 1000
  return String(rounded)
}

/** age：与 kubectl 同口径的极简相对时长（40s / 12m / 3h / 5d） */
export function ageText(iso: string, now = Date.now()): string {
  const t = Date.parse(String(iso ?? '') || '')
  if (!Number.isFinite(t)) return ''
  const s = Math.max(0, Math.floor((now - t) / 1000))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m`
  const h = Math.floor(m / 60)
  if (h < 24) return `${h}h`
  const d = Math.floor(h / 24)
  if (d < 365) return `${d}d`
  return `${Math.floor(d / 365)}y`
}

/** 时刻列：统一成本地 HH:mm:ss；读不出时刻就原样显示（不谎报成空） */
export function timeText(iso: string): string {
  const raw = String(iso ?? '')
  const t = Date.parse(raw)
  if (!Number.isFinite(t)) return raw
  return new Date(t).toLocaleTimeString()
}

function conditionOf(o: K8sObject, type: string): Record<string, unknown> | null {
  for (const c of asArr(statusOf(o).conditions)) {
    const rec = asRec(c)
    if (asStr(rec.type) === type) return rec
  }
  return null
}

/** node-role.kubernetes.io/<role> 的值恒为空串，存在即角色；worker 排最后（多数节点都是它） */
export function nodeRoles(labels: Record<string, unknown>): string {
  const out: string[] = []
  for (const key of Object.keys(labels || {})) {
    const prefix = 'node-role.kubernetes.io/'
    if (!key.startsWith(prefix)) continue
    const role = key.slice(prefix.length)
    if (role && !out.includes(role)) out.push(role)
  }
  if (!out.length) return ''
  const others = out.filter(r => r !== 'worker')
  const workers = out.filter(r => r === 'worker')
  return [...others, ...workers].join(',')
}

export function parseNodes(raw: string): NodeRow[] {
  return requireParsableJson(raw).map(o => {
    const m = metaOf(o)
    const st = statusOf(o)
    const sp = specOf(o)
    const readyCond = conditionOf(o, 'Ready')
    const ready = asStr(readyCond?.status) === 'True'
    const unschedulable = sp.unschedulable === true
    const info = asRec(st.nodeInfo)
    const allocatable = asRec(st.allocatable)
    const addresses = asArr(st.addresses).map(asRec)
    const addr = (type: string): string => asText(addresses.find(a => asStr(a.type) === type)?.address)
    const memBytes = quantityToBase(allocatable.memory)
    return {
      name: asStr(m.name),
      roles: nodeRoles(asRec(m.labels)),
      status: ready
        ? (unschedulable ? 'Ready,SchedulingDisabled' : 'Ready')
        : (unschedulable ? 'NotReady,SchedulingDisabled' : 'NotReady'),
      ready,
      unschedulable,
      version: asStr(info.kubeletVersion),
      internalIp: addr('InternalIP'),
      os: asStr(info.operatingSystem),
      arch: asStr(info.architecture),
      age: ageText(asStr(m.creationTimestamp)),
      cpu: cpuText(allocatable.cpu),
      memory: memBytes ? formatK8sBytes(memBytes) : '',
      pods: asText(allocatable.pods),
    }
  })
}

/**
 * kubectl top nodes --no-headers 的表：默认 5 列 NAME CPU(cores) CPU% MEMORY(bytes) MEMORY%，
 * `-v=0` 时退化成 3 列 NAME CPU MEMORY。
 * 失败（多数是没装 metrics-server）时它吐的是一行错误文本，所以逐列验形 ——
 * 不校验就会把「error: Metrics API not available」收成一条 cpu='Metrics' 的假数据。
 */
const QTY_CELL_RE = /^[0-9.]+([eE][-+]?[0-9]+)?(n|u|m|k|M|G|T|P|E)?i?$/
const PERC_CELL_RE = /^[0-9.]+%$/

export interface NodeUsage { cpu: string; cpuPerc: string; mem: string; memPerc: string }

export function parseTopNodes(raw: string): Map<string, NodeUsage> {
  const out = new Map<string, NodeUsage>()
  for (const line of String(raw ?? '').split('\n')) {
    const cells = line.replace(/\r$/, '').trim().split(/\s+/)
    if (cells.length < 3 || !cells[0] || cells[0] === 'Name') continue
    if (cells.length >= 5) {
      if (!QTY_CELL_RE.test(cells[1]) || !PERC_CELL_RE.test(cells[2]) || !QTY_CELL_RE.test(cells[3])) continue
      out.set(cells[0], { cpu: cells[1], cpuPerc: cells[2], mem: cells[3], memPerc: cells[4] })
    } else {
      if (!QTY_CELL_RE.test(cells[1]) || !QTY_CELL_RE.test(cells[2])) continue
      out.set(cells[0], { cpu: cells[1], cpuPerc: '', mem: cells[2], memPerc: '' })
    }
  }
  return out
}

/** top 结果并回节点行：命中才填，没装 metrics-server 时用量列保持缺省（不是 0） */
export function mergeNodeUsage(rows: NodeRow[], usage: Map<string, NodeUsage>): NodeRow[] {
  if (!usage.size) return rows
  return rows.map(r => {
    const hit = usage.get(r.name)
    if (!hit) return r
    return { ...r, cpuUsage: hit.cpu, cpuPerc: hit.cpuPerc, memUsage: hit.mem, memPerc: hit.memPerc }
  })
}

interface WorkloadCounts { desired?: number; ready?: number }

/** 每类负载的「期望/就绪」字段路径不同，按 kind 分派；判不出来就留空，不猜 */
function workloadCounts(kind: string, sp: Record<string, unknown>, st: Record<string, unknown>): WorkloadCounts {
  if (kind === 'Deployment' || kind === 'StatefulSet') {
    return { desired: asNum(sp.replicas) ?? 0, ready: asNum(st.readyReplicas) }
  }
  if (kind === 'DaemonSet') {
    return { desired: asNum(st.desiredNumberScheduled), ready: asNum(st.numberReady) }
  }
  if (kind === 'Job') {
    return { desired: asNum(sp.completions) ?? 1, ready: asNum(st.succeeded) }
  }
  return {}
}

function workloadImage(sp: Record<string, unknown>): string {
  const direct = asArr(asRec(asRec(sp.template).spec).containers)
    .map(c => asStr(asRec(c).image)).filter(Boolean)
  if (direct.length) return direct[0]
  const jobSpec = asRec(asRec(sp.jobTemplate).spec)
  const fromJob = asArr(asRec(asRec(jobSpec.template).spec).containers)
    .map(c => asStr(asRec(c).image)).filter(Boolean)
  return fromJob[0] || ''
}

function workloadStatus(kind: string, o: K8sObject, sp: Record<string, unknown>, c: WorkloadCounts): string {
  if (kind === 'CronJob') {
    const schedule = asText(sp.schedule)
    if (sp.suspend === true) return 'Suspended'
    const last = asStr(o.status?.lastScheduleTime)
    return schedule ? `${schedule} · ${last ? `上次 ${ageText(last)}` : '尚未触发'}` : 'CronJob'
  }
  if (kind === 'Job') {
    if (conditionOf(o, 'Failed')) return 'Failed'
    if (conditionOf(o, 'Complete')) return 'Completed'
    return 'Running'
  }
  const desired = c.desired ?? 0
  const ready = c.ready
  if (conditionOf(o, 'ReplicaFailure')) return 'Failure'
  if (desired === 0) return 'Scaled to 0'
  if (ready !== undefined && ready === desired) return 'OK'
  if (conditionOf(o, 'Progressing')?.reason === 'Progressing') return 'Rolling'
  return 'Degraded'
}

export function parseWorkloads(raw: string): WorkloadRow[] {
  return requireParsableJson(raw).map(o => {
    const kind = asStr(o.kind)
    const m = metaOf(o)
    const sp = specOf(o)
    const st = statusOf(o)
    const c = workloadCounts(kind, sp, st)
    const ready = c.ready ?? 0
    const desired = c.desired
    return {
      kind,
      name: asStr(m.name),
      namespace: asStr(m.namespace),
      ready: desired === undefined ? '' : `${ready}/${desired}`,
      desired: desired ?? 0,
      readyCount: ready,
      status: workloadStatus(kind, o, sp, c),
      age: ageText(asStr(m.creationTimestamp)),
      image: workloadImage(sp),
    }
  })
}

/**
 * Pod 的 READY 计数与 kubectl 同口径：分母含 init 容器；init 容器以
 * 「terminated 且 exit 0」或 ready=true（init 容器带 restartPolicy=Always 时）计就绪。
 */
export function podReadyCounts(pod: K8sObject): { ready: number; total: number } {
  const sp = specOf(pod)
  const st = statusOf(pod)
  const containers = asArr(sp.containers)
  const initContainers = asArr(sp.initContainers)
  let ready = 0
  for (const item of asArr(st.containerStatuses)) if (asRec(item).ready === true) ready++
  for (const item of asArr(st.initContainerStatuses)) {
    const s = asRec(item)
    const terminated = asRec(asRec(s.state).terminated)
    if (s.ready === true || terminated.exitCode === 0) ready++
  }
  return { ready, total: containers.length + initContainers.length }
}

/**
 * 崩溃循环 / 拉镜像失败这类 waiting reason 才是 Pod 的真实状态，phase 只会停在 Pending。
 * 优先级与 kubectl 一致：Terminating 压过一切，其后取第一个非 PodInitializing 的 reason。
 */
export function podDisplayStatus(pod: K8sObject): { status: string; phase: string; deleting: boolean } {
  const m = metaOf(pod)
  const st = statusOf(pod)
  const phase = asStr(st.phase) || 'Unknown'
  const deleting = Boolean(m.deletionTimestamp)
  const reasons: string[] = []
  for (const list of [st.containerStatuses, st.initContainerStatuses]) {
    for (const item of asArr(list)) {
      const state = asRec(asRec(item).state)
      const waitingReason = asStr(asRec(state.waiting).reason)
      if (waitingReason) reasons.push(waitingReason)
      const terminated = asRec(state.terminated)
      if (asStr(terminated.reason) && asNum(terminated.exitCode) !== 0) reasons.push(asStr(terminated.reason))
    }
  }
  if (deleting) return { status: 'Terminating', phase, deleting }
  const reason = reasons.find(r => r !== 'PodInitializing') || reasons[0] || ''
  if (reason) return { status: reason, phase, deleting }
  if (phase === 'Succeeded') return { status: 'Completed', phase, deleting }
  if (phase === 'Failed') {
    return { status: asStr(st.reason) === 'Evicted' ? 'Evicted' : 'Failed', phase, deleting }
  }
  return { status: phase, phase, deleting }
}

/** 重启次数取各容器的最大值，与 kubectl 的 RESTARTS 列一致 */
export function podRestarts(pod: K8sObject): number {
  const st = statusOf(pod)
  let max = 0
  for (const list of [st.containerStatuses, st.initContainerStatuses]) {
    for (const item of asArr(list)) {
      const n = asNum(asRec(item).restartCount)
      if (n !== undefined && n > max) max = n
    }
  }
  return max
}

export function parsePods(raw: string): PodRow[] {
  return requireParsableJson(raw).map(o => {
    const m = metaOf(o)
    const sp = specOf(o)
    const st = statusOf(o)
    const counts = podReadyCounts(o)
    const ds = podDisplayStatus(o)
    const first = asRec(asArr(sp.containers)[0])
    return {
      name: asStr(m.name),
      namespace: asStr(m.namespace),
      ready: counts.total ? `${counts.ready}/${counts.total}` : '0/0',
      status: ds.status,
      phase: ds.phase,
      restarts: podRestarts(o),
      age: ageText(asStr(m.creationTimestamp)),
      ip: asStr(st.podIP),
      node: asStr(sp.nodeName),
      image: asStr(first.image),
      readyCount: counts.ready,
      totalCount: counts.total,
      deleting: ds.deleting,
    }
  })
}

/**
 * 行的颜色语义 —— 「这一行是不是坏了」只留这一处判据。
 * 页签自己比 status 字符串、状态栏比 isAbnormalPod，两边就会打架：
 * 一个 Running 但探针没过的 Pod 会被涂绿，同时被计数成异常。
 */
export function podTone(p: Pick<PodRow, 'phase' | 'status' | 'restarts' | 'readyCount' | 'totalCount'>): 'ok' | 'warn' | 'bad' {
  if (p.phase === 'Succeeded' || p.status === 'Completed') return 'ok'
  if (p.status === 'Terminating') return 'warn'
  if (p.phase === 'Failed' || p.status === 'Evicted') return 'bad'
  if (p.restarts > 0) return 'bad'
  if (p.phase !== 'Running') return 'warn'
  return p.totalCount > 0 && p.readyCount === p.totalCount ? 'ok' : 'bad'
}

/** 异常判据（对应 docker 的 isAbnormal）：颜色不是 ok 就算异常，计数与置顶共用它 */
export function isAbnormalPod(p: Pick<PodRow, 'phase' | 'status' | 'restarts' | 'readyCount' | 'totalCount'>): boolean {
  return podTone(p) !== 'ok'
}

/** Service/Ingress 合并一张表，kind 决定字段读法 */
export function parseServices(raw: string): ServiceRow[] {
  return requireParsableJson(raw).map(o => {
    const kind = asStr(o.kind)
    const m = metaOf(o)
    const sp = specOf(o)
    const st = statusOf(o)
    const age = ageText(asStr(m.creationTimestamp))
    if (kind === 'Ingress') {
      const rules = asArr(sp.rules).map(r => {
        const rec = asRec(r)
        const host = asStr(rec.host) || '*'
        const paths = asArr(asRec(rec.http).paths).map(p => {
          const prec = asRec(p)
          const backend = asRec(prec.backend)
          const svc = asRec(backend.service)
          const port = asRec(backend.port)
          return `${asStr(prec.path) || '/'}→${asStr(svc.name)}:${asText(port.number) || asText(port.name)}`
        })
        return `${host} ${paths.join(' ')}`
      })
      const lb = asArr(asRec(st.loadBalancer).ingress)
      return {
        kind, name: asStr(m.name), namespace: asStr(m.namespace),
        type: asStr(sp.ingressClassName) || 'Ingress',
        clusterIp: '',
        externalIp: lb.map(x => asText(asRec(x).ip) || asText(asRec(x).hostname)).filter(Boolean).join(','),
        ports: '',
        rules: rules.join(' / '),
        age,
      }
    }
    const ports = asArr(sp.ports).map(p => {
      const rec = asRec(p)
      const nodePort = asNum(rec.nodePort)
      return `${asText(rec.port)}${nodePort ? `:${nodePort}` : ''}/${asStr(rec.protocol) || 'TCP'}`
    })
    const lb = asArr(asRec(st.loadBalancer).ingress)
    const external = [
      ...asArr(sp.externalIPs).map(asText),
      ...lb.map(x => asText(asRec(x).ip) || asText(asRec(x).hostname)),
    ].filter(Boolean)
    const endpoints = asArr(st.endpoints)
    return {
      kind, name: asStr(m.name), namespace: asStr(m.namespace),
      type: asStr(sp.type) || 'ClusterIP',
      clusterIp: asStr(sp.clusterIP) === 'None' ? 'None' : asText(sp.clusterIP),
      externalIp: external.join(','),
      ports: ports.join(','),
      rules: endpoints.length ? `${endpoints.length} 个后端` : '',
      age,
    }
  })
}

function eventObjectOf(o: K8sObject): string {
  const inv = asRec(o.involvedObject)
  const name = asStr(inv.name)
  const kind = asStr(inv.kind)
  return kind ? `${kind}/${name}` : name
}

export function parseEvents(raw: string): EventRow[] {
  // kubectl 已按 lastTimestamp 升序排好（--sort-by），这里只翻成「最近的在上」，
  // 不在本地重排：本地再排一次会让「服务端排序」这个约定变成可选，日后改一处就漂移。
  return requireParsableJson(raw).map(o => {
    const m = metaOf(o)
    return {
      namespace: asStr(m.namespace),
      object: eventObjectOf(o),
      type: asStr(o.type) || 'Normal',
      reason: asStr(o.reason),
      message: asStr(o.message),
      count: asNum(o.count) ?? 1,
      lastSeen: timeText(asStr(o.lastTimestamp) || asStr(o.eventTime) || asStr(m.creationTimestamp)),
      source: asStr(asRec(o.source).component) || asStr(asRec(o.reportingInstance).name),
    }
  }).reverse()
}

// ── 详情 ──

function resourceListText(resources: Record<string, unknown>, key: string): string {
  return Object.entries(asRec(resources[key]))
    .map(([k, v]) => `${k}=${asText(v)}`)
    .join(',')
}

export function parseResourceDetail(raw: string, relatedEventsRaw = ''): ResourceDetail {
  const o = requireParsableJson(raw)[0] || {}
  const m = metaOf(o)
  const sp = specOf(o)
  const st = statusOf(o)
  const statusByName = new Map<string, Record<string, unknown>>()
  for (const item of asArr(st.containerStatuses)) statusByName.set(asStr(asRec(item).name), asRec(item))
  for (const item of asArr(st.initContainerStatuses)) statusByName.set(asStr(asRec(item).name), asRec(item))
  const describe = (item: unknown, init: boolean) => {
    const c = asRec(item)
    const s = asRec(statusByName.get(asStr(c.name)))
    const stateKeys = asRec(s.state)
    const stateType = Object.keys(stateKeys)[0] || ''
    const inner = asRec(stateKeys[stateType])
    const resources = asRec(c.resources)
    const terminated = asRec(stateKeys.terminated)
    const ready = s.ready === true
      ? 'ready'
      : (stateType === 'terminated' && asNum(terminated.exitCode) === 0 ? 'done' : stateType || 'waiting')
    return {
      name: asStr(c.name),
      image: asStr(c.image),
      init,
      ready,
      state: [stateType, asStr(inner.reason), asStr(inner.message)].filter(Boolean).join(' · '),
      restarts: asNum(s.restartCount) ?? 0,
      limits: resourceListText(resources, 'limits'),
      requests: resourceListText(resources, 'requests'),
    }
  }
  const owners = asArr(m.ownerReferences).map(asRec)
  return {
    kind: asStr(o.kind),
    name: asStr(m.name),
    namespace: asStr(m.namespace),
    labels: Object.fromEntries(Object.entries(asRec(m.labels)).map(([k, v]) => [k, asText(v)])),
    conditions: asArr(st.conditions).map(c => {
      const rec = asRec(c)
      return { type: asStr(rec.type), status: asText(rec.status), reason: asStr(rec.reason), message: asStr(rec.message) }
    }),
    containers: [
      ...asArr(sp.containers).map(item => describe(item, false)),
      ...asArr(sp.initContainers).map(item => describe(item, true)),
    ],
    owner: owners.length ? `${asStr(owners[0].kind)}/${asStr(owners[0].name)}` : '',
    events: relatedEventsRaw ? parseEvents(relatedEventsRaw) : [],
    raw,
  }
}

/** Pod 的容器名（logsCmd 选容器用；顺序与 spec.containers 一致，init 在后） */
export function podContainerNames(raw: string): { name: string; init: boolean }[] {
  const sp = specOf(requireParsableJson(raw)[0] || {})
  return [
    ...asArr(sp.containers).map(c => ({ name: asStr(asRec(c).name), init: false })),
    ...asArr(sp.initContainers).map(c => ({ name: asStr(asRec(c).name), init: true })),
  ].filter(x => x.name)
}
