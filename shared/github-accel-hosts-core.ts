/**
 * GitHub 加速 —— 托管块域（~/.ssh/config 443 块 + 系统 hosts 优选 IP 块）
 *
 * 2026-12-02 自 github-accel-core.ts 拆出（大文件纪律：原文件 970 行超 800 门限）。
 * 域内全部是「带 BEGIN/END 标记的托管块」读写原语 —— 纯字符串操作、零外部依赖，
 * 是 github-accel-core 里最自洽的一块。原模块经 `export *` re-export 本文件全部
 * 符号，既有消费方导入路径不变；方向必须单向 —— 本文件不得 import
 * github-accel-core（HOST_RE 随域迁来，validateProxyPrefix 留在原模块反向引用），
 * 否则拆分制造出当初要消灭的环。
 *
 * 两个域的公共纪律：标记损坏（只有 BEGIN / 只有 END / END 在 BEGIN 前 / 重复标记）
 * 一律拒绝写入并报中文原因 —— 宁可停手交用户手动清理，也不猜着改用户系统文件。
 */

/** 合法 DNS 主机名（防注入注释 / 空白 / 路径段）；原模块 validateProxyPrefix 同用 */
export const HOST_RE = /^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$/

// ─── ~/.ssh/config 托管块（github.com → ssh.github.com:443） ───

export const SSH_BLOCK_BEGIN = '# >>> cKunAgentSSH github-accel >>>'
export const SSH_BLOCK_END = '# <<< cKunAgentSSH github-accel <<<'

export interface SshGResult {
  hostname: string | null
  port: number | null
}

/**
 * 解析 `ssh -G <host>` 的生效配置输出（小写 key + 空白分隔）。
 * 自检用它确认托管块真的把 github.com 解析成 ssh.github.com:443；
 * 缺字段返回 null，由调用方判失败而不是猜默认值。
 */
export function parseSshG(stdout: string): SshGResult {
  let hostname: string | null = null
  let port: number | null = null
  for (const rawLine of (stdout || '').split(/\r?\n/)) {
    const m = /^(\S+)\s+(.+)$/.exec(rawLine.trim())
    if (!m) continue
    const key = m[1].toLowerCase()
    const value = m[2].trim()
    if (key === 'hostname' && value) hostname = value
    else if (key === 'port' && /^\d+$/.test(value)) port = Number(value)
  }
  return { hostname, port }
}

/** GitHub 官方支持的 443 端口 SSH 接入（绕开被 QoS/封禁的 22 端口） */
export function renderSsh443Block(): string {
  return [
    SSH_BLOCK_BEGIN,
    'Host github.com',
    '  HostName ssh.github.com',
    '  Port 443',
    '  User git',
    SSH_BLOCK_END,
  ].join('\n')
}

export type SshBlockState = 'none' | 'ok' | 'broken'

export const SSH_BLOCK_BROKEN_MESSAGE =
  '~/.ssh/config 中的 cKunAgentSSH 托管标记不完整或顺序异常，已停止写入以免损坏配置；请手动清理多余的托管标记后重试'

/**
 * ssh443 托管块三态，判据与 hostsBlockState 相同。broken 包括：只有 BEGIN、只有 END、
 * END 在 BEGIN 前、重复标记。这些状态下按 indexOf 找「第一对标记」会把 broken 文件
 * 落进追加分支 —— 旧的手改块胜出、443 加速实际失效而 UI 仍显示已开启，标记还越积
 * 越多。所以 apply 前停手报错，修复/删除交用户手动确认（对齐 hosts 路径的既定做法）。
 */
export function sshBlockState(existing: string): SshBlockState {
  const begin = existing.indexOf(SSH_BLOCK_BEGIN)
  const end = existing.indexOf(SSH_BLOCK_END)
  if (begin === -1 && end === -1) return 'none'
  if (begin === -1 || end === -1 || end <= begin) return 'broken'
  const extraBegin = existing.indexOf(SSH_BLOCK_BEGIN, begin + SSH_BLOCK_BEGIN.length)
  const extraEnd = existing.indexOf(SSH_BLOCK_END, end + SSH_BLOCK_END.length)
  return extraBegin === -1 && extraEnd === -1 ? 'ok' : 'broken'
}

/**
 * 找到文件里第一个 `Host *`（通配 Host 段）的偏移。
 * OpenSSH 对同名关键字取「首个匹配值」，而 `Host *` 也匹配 github.com；
 * 我们的块追加在它后面就会失效（用户那段 `Host *` 里的 Port/ProxyJump 先落地）。
 */
export function findCatchAllHostOffset(text: string): number {
  const re = /^[ \t]*Host[ \t]+([^\r\n]+)/gim
  let m: RegExpExecArray | null
  while ((m = re.exec(text)) !== null) {
    const patterns = m[1].trim().toLowerCase().split(/[ \t]+/)
    if (patterns.includes('*')) return m.index
  }
  return -1
}

/**
 * 写入/更新托管块：已有标记块则原位替换；否则插到首个 `Host *` 之前（没有则追加
 * 到末尾）。标记损坏时拒绝写入。
 */
export function applySshBlock(existing: string): string {
  if (sshBlockState(existing) === 'broken') throw new Error(SSH_BLOCK_BROKEN_MESSAGE)
  const block = renderSsh443Block()
  const begin = existing.indexOf(SSH_BLOCK_BEGIN)
  const end = existing.indexOf(SSH_BLOCK_END)
  if (begin !== -1 && end !== -1 && end > begin) {
    return existing.slice(0, begin) + block + existing.slice(end + SSH_BLOCK_END.length)
  }
  const at = findCatchAllHostOffset(existing)
  if (at > 0) {
    // 切在行首：head 必以换行结尾，补一个空行分隔（remove 会把它吃掉）
    const head = existing.slice(0, at)
    const tail = existing.slice(at)
    return head + (head.endsWith('\n') ? '\n' : '\n\n') + block + '\n' + tail
  }
  if (at === 0) {
    return block + '\n' + existing
  }
  const sep = existing.length === 0 || existing.endsWith('\n') ? '' : '\n'
  return existing + sep + (existing.length === 0 ? '' : '\n') + block + '\n'
}

/** 移除托管块（连同块前我们补的空行）；无块则原样返回。 */
export function removeSshBlock(existing: string): string {
  const begin = existing.indexOf(SSH_BLOCK_BEGIN)
  const end = existing.indexOf(SSH_BLOCK_END)
  if (begin === -1 || end === -1 || end <= begin) return existing
  let start = begin
  // 只吃 apply 补的那一行空行：BEGIN 前恰好是两个换行时，去掉后一个。
  // （旧实现最多吃两个换行符，块被插到文件中间时会吞掉上一行的行尾换行。）
  if (start >= 2 && existing.slice(start - 2, start) === '\n\n') start -= 1
  let stop = end + SSH_BLOCK_END.length
  if (existing[stop] === '\r') stop++
  if (existing[stop] === '\n') stop++
  return existing.slice(0, start) + existing.slice(stop)
}

export function hasSshBlock(existing: string): boolean {
  const begin = existing.indexOf(SSH_BLOCK_BEGIN)
  const end = existing.indexOf(SSH_BLOCK_END)
  return begin !== -1 && end !== -1 && end > begin
}

// ─── 系统 hosts 托管块（优选 IP 增强模式，M3） ───

/**
 * hosts 文件按字节解码：Windows 上常用 ANSI/GBK 注释，按 UTF-8 解码会把非 ASCII
 * 字节替换成 U+FFFD 再写回，块外内容被永久改写。latin1 是逐字节映射，配合只增删
 * ASCII 托管块的改写方式，可保证块外字节原样往返。
 */
export function decodeHostsBytes(bytes: Uint8Array): string {
  let out = ''
  const chunk = 0x8000
  for (let i = 0; i < bytes.length; i += chunk) {
    out += String.fromCharCode(...bytes.subarray(i, i + chunk))
  }
  return out
}

export function encodeHostsBytes(text: string): Uint8Array {
  const out = new Uint8Array(text.length)
  for (let i = 0; i < text.length; i++) out[i] = text.charCodeAt(i) & 0xff
  return out
}

export const HOSTS_BLOCK_BEGIN = '# >>> cKunAgentSSH github-accel >>>'
export const HOSTS_BLOCK_END = '# <<< cKunAgentSSH github-accel <<<'

/** 块内生成时间戳行的前缀（只认紧跟 BEGIN 的那一行） */
const HOSTS_GENERATED_PREFIX = '# generated: '

/**
 * 优选 IP 的提醒阈值。GitHub 轮换接入 IP 没有公开节奏，取 7 天的理由是"出问题之前
 * 用户会被提醒一次"，而不是宣称 7 天后一定失效。
 */
export const HOSTS_STALE_AFTER_DAYS = 7

/** hosts 托管块覆盖的域名（GitHub 访问的关键面：网页/API/raw/资源/CDN） */
export function githubHostsDomains(): string[] {
  return [
    'github.com',
    'api.github.com',
    'raw.githubusercontent.com',
    'objects.githubusercontent.com',
    'codeload.github.com',
    'github.githubassets.com',
    'camo.githubusercontent.com',
    'user-images.githubusercontent.com',
  ]
}

/** 渲染一行 hosts 记录；IP 必须是合法 IPv4 数字点分（防注入注释/多行） */
export function isValidIPv4(ip: string): boolean {
  const parts = ip.split('.')
  return parts.length === 4 && parts.every(p => /^\d{1,3}$/.test(p) && Number(p) <= 255)
}

/**
 * 社区维护的优选 IP 数据源（GitHub520）。
 * 本地 DoH 只能拿到“当时当地解析到什么”，而 GitHub 在国内的可达 IP 是社区
 * 长期测出来的；两者取并集再本地测速，命中率明显高于单跑 DoH。
 */
export const COMMUNITY_HOSTS_SOURCE = 'https://raw.hellogithub.com/hosts'

/**
 * 解析社区 hosts 文本（`IP<TAB>域名`，可带 # 注释）。
 * 只保留我们托管的域名，非法 IP / 未知域名一律丢弃 —— 这份文本来自第三方，
 * 不能把任意域名写进用户系统 hosts。
 */
export function parseCommunityHosts(
  text: string,
  domains: string[] = githubHostsDomains(),
): { domain: string; ip: string }[] {
  const allowed = new Set(domains.map(d => d.toLowerCase()))
  const seen = new Set<string>()
  const out: { domain: string; ip: string }[] = []
  for (const rawLine of (text || '').split(/\r?\n/)) {
    const line = rawLine.replace(/#.*$/, '').trim()
    if (!line) continue
    const parts = line.split(/\s+/)
    if (parts.length < 2) continue
    const ip = parts[0]
    if (!isValidIPv4(ip)) continue
    for (const name of parts.slice(1)) {
      const domain = name.toLowerCase()
      if (!allowed.has(domain)) continue
      const key = `${ip} ${domain}`
      if (seen.has(key)) continue
      seen.add(key)
      out.push({ domain, ip })
    }
  }
  return out
}

/**
 * 合并两批候选 IP（本地 DoH 优先，社区源补充），去重并限量。
 * 顺序即优先级：测速并发不分先后，但它决定候选被截断时先保留谁。
 */
export function mergeHostCandidates(primary: string[], secondary: string[], limit = 10): string[] {
  const out: string[] = []
  const seen = new Set<string>()
  for (const ip of [...primary, ...secondary]) {
    if (typeof ip !== 'string' || !isValidIPv4(ip) || seen.has(ip)) continue
    seen.add(ip)
    out.push(ip)
    if (out.length >= limit) break
  }
  return out
}

export function renderHostsBlock(entries: { domain: string; ip: string }[], generatedAt: Date = new Date()): string {
  // SEC-001：domain 与 IP 同为硬校验（纵深防御对齐）。原实现只校验 IP，
  // domain 仅小写化 —— IPC 契约（ghaccel:hostsApply）接受渲染层任意输入，
  // domain 带换行可向系统 hosts 注入任意行、带空格可当别名、带 # 可篡改
  // 注释边界。HOST_RE 白名单字符集天然拒绝空白/#//，长度按 DNS 域名上限收口。
  const lines = entries
    .filter(e => {
      if (typeof e.domain !== 'string' || typeof e.ip !== 'string' || !isValidIPv4(e.ip)) return false
      const domain = e.domain.trim().toLowerCase()
      return domain.length <= 253 && HOST_RE.test(domain)
    })
    .map(e => `${e.ip}\t${e.domain.trim().toLowerCase()}`)
  // 时间戳行紧跟 BEGIN：这是块内唯一被 hostsBlockAgeDays 认账的 generated 行，
  // 用户或旧版本在块体里写的同类注释都不会影响时效判定。
  // 拿到的是无效 Date 时宁可不写这行 —— 时效未知会被判成"该重选"，不会谎报新鲜。
  const stamp = generatedAt instanceof Date && Number.isFinite(generatedAt.getTime())
    ? [`${HOSTS_GENERATED_PREFIX}${generatedAt.toISOString()}`]
    : []
  return [HOSTS_BLOCK_BEGIN, ...stamp, ...lines, HOSTS_BLOCK_END].join('\n')
}

export type HostsBlockState = 'none' | 'ok' | 'broken'

export const HOSTS_BLOCK_BROKEN_MESSAGE =
  'hosts 中的 cKunAgentSSH 托管标记不完整或顺序异常，已停止操作以免损坏文件；请手动检查 hosts 后重试'

/**
 * 托管块三态。broken 包括：只有 BEGIN、只有 END、END 在 BEGIN 前、重复标记。
 * 这些状态下按 indexOf 找"第一对标记"会跨过用户内容，写入/移除都可能误删用户的
 * hosts 行，所以宁可停手并明确报错，也不猜。
 */
export function hostsBlockState(existing: string): HostsBlockState {
  const begin = existing.indexOf(HOSTS_BLOCK_BEGIN)
  const end = existing.indexOf(HOSTS_BLOCK_END)
  if (begin === -1 && end === -1) return 'none'
  if (begin === -1 || end === -1 || end <= begin) return 'broken'
  const extraBegin = existing.indexOf(HOSTS_BLOCK_BEGIN, begin + HOSTS_BLOCK_BEGIN.length)
  const extraEnd = existing.indexOf(HOSTS_BLOCK_END, end + HOSTS_BLOCK_END.length)
  return extraBegin === -1 && extraEnd === -1 ? 'ok' : 'broken'
}

/** 写入/更新 hosts 托管块（已有标记块原位替换，否则文件尾追加） */
export function applyHostsBlock(
  existing: string,
  entries: { domain: string; ip: string }[],
  generatedAt: Date = new Date(),
): string {
  if (hostsBlockState(existing) === 'broken') throw new Error(HOSTS_BLOCK_BROKEN_MESSAGE)
  const block = renderHostsBlock(entries, generatedAt)
  const begin = existing.indexOf(HOSTS_BLOCK_BEGIN)
  const end = existing.indexOf(HOSTS_BLOCK_END)
  if (begin !== -1 && end !== -1 && end > begin) {
    return existing.slice(0, begin) + block + existing.slice(end + HOSTS_BLOCK_END.length)
  }
  // 追加时恒在块前加一个 LF、块后留一个 LF：与 removeHostsBlock 的"各消费一个"
  // 对应，才能做到空文件 / LF / CRLF / 无尾换行四种文件的精确往返。
  if (existing.length === 0) return block + '\n'
  return existing + '\n' + block + '\n'
}

/** 移除 hosts 托管块；无块原样返回，标记损坏时拒绝（否则会跨过用户内容误删） */
export function removeHostsBlock(existing: string): string {
  const state = hostsBlockState(existing)
  if (state === 'broken') throw new Error(HOSTS_BLOCK_BROKEN_MESSAGE)
  if (state === 'none') return existing
  const begin = existing.indexOf(HOSTS_BLOCK_BEGIN)
  const end = existing.indexOf(HOSTS_BLOCK_END)
  // 与 applyHostsBlock 的"块前一个 LF、块后一个 LF"严格对应：BEGIN 前只消费一个
  // LF（不碰 CRLF 的 \r，保证 CRLF 文件移除后仍是 CRLF），END 后消费一个换行序列。
  // 旧版本写入的"无尾换行文件 + 两个 LF"会多留一个换行——这是唯一的非精确项，
  // 有意的：多一个空行无害，而猜错会吞用户行。
  let start = begin
  if (start > 0 && existing[start - 1] === '\n') start--
  let stop = end + HOSTS_BLOCK_END.length
  if (existing[stop] === '\r') stop++
  if (existing[stop] === '\n') stop++
  return existing.slice(0, start) + existing.slice(stop)
}

export function hasHostsBlock(existing: string): boolean {
  return hostsBlockState(existing) === 'ok'
}

/**
 * 托管块的生成时间原文（ISO 串）；null = 块里没有可比对的 `# generated:` 行。
 *
 * 只认紧跟 BEGIN 的那一行：块体里出现同类注释（用户手改、旧版本残留）不影响判定。
 *
 * 为什么要时效：优选 IP 是某一次 DoH 解析 + TCP 测速的快照，写进系统 hosts 后
 * 不会自己更新。GitHub 换了接入 IP，这块就从加速器变成阻断器，而用户看不出
 * 任何异常——只有 hosts 文件里多了一段三年前写的注释都算不上的记录。
 */
export function hostsBlockGeneratedAt(existing: string): string | null {
  if (hostsBlockState(existing) !== 'ok') return null
  const begin = existing.indexOf(HOSTS_BLOCK_BEGIN)
  const end = existing.indexOf(HOSTS_BLOCK_END)
  const body = existing.slice(begin + HOSTS_BLOCK_BEGIN.length, end)
  const firstLine = body.replace(/^\r?\n/, '').split(/\r?\n/)[0] ?? ''
  if (!firstLine.startsWith(HOSTS_GENERATED_PREFIX)) return null
  const raw = firstLine.slice(HOSTS_GENERATED_PREFIX.length).trim()
  return Number.isFinite(Date.parse(raw)) ? raw : null
}

/** 托管块写入至今的天数；null = 无可比对的生成时间戳（见 hostsBlockGeneratedAt） */
export function hostsBlockAgeDays(existing: string, now: Date = new Date()): number | null {
  const raw = hostsBlockGeneratedAt(existing)
  if (raw === null) return null
  if (!Number.isFinite(now.getTime())) return null
  // 未来时间戳（改过系统时钟）按 0 天处理，不给负数，也不谎报"还能再用几天"
  const diff = now.getTime() - Date.parse(raw)
  return diff <= 0 ? 0 : Math.floor(diff / 86_400_000)
}

/**
 * 是否该提醒用户重选。两种情况判 stale：超过阈值；或时效未知（旧版本写的块、
 * 手改过的块）。未知一律算 stale 是有意的 —— 拿"新鲜"去担保一个无从考证的 IP
 * 才是风险，多提示一次点选的代价只是几个点击。
 */
export function isHostsBlockStale(existing: string, now: Date = new Date()): boolean {
  if (!hasHostsBlock(existing)) return false
  const age = hostsBlockAgeDays(existing, now)
  return age === null || age >= HOSTS_STALE_AFTER_DAYS
}
