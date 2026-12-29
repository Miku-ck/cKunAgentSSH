/**
 * 「初始化系统提示词」行的纯逻辑：标签识别、段落归一/过滤与首轮 tools 提取。
 * 与 Vue 解耦，供 tw-system.test.ts 直接覆盖。
 */
import type {
  TracePromptSection, TraceStreamItem, TraceToolSchema,
} from '@/api/trace'

const SYS_SPLIT_RE = /\n\n+/
const TAG_RE = /^(?:\[([^\]\n]{1,24})\]|【([^】\n]{1,24})】)/

const KNOWN_PREFIXES: Array<[string, string, string]> = [
  ['专家角色设定', 'expert_identity', '专家身份设定'],
  ['工具使用效率', 'tool_discipline', '工具使用纪律'],
  ['记忆使用', 'memory_guide', '记忆使用'],
  ['任务拆分', 'task_split', '任务拆分'],
  ['子 Agent', 'subagent_guide', '子 Agent'],
  ['输出格式', 'output_format', '输出格式'],
  ['本任务为纯对话型问题', 'conversation_boundary', '对话边界'],
  ['插件工具安全约束', 'plugin_policy', '插件安全约束'],
  ['远程运维方法（只读任务）', 'ops_readonly', '远程运维方法（只读）'],
  ['远程运维方法（变更任务）', 'ops_change', '远程运维方法（变更）'],
]

/** 仅 iter=0 的首轮基础系统提示行属于「系统」标签，其余 context 行仍为「上下文」。 */
export function isInitSystemItem(it: TraceStreamItem | null | undefined): boolean {
  return Boolean(it && it.kind === 'context' && it.iter === 0 && it.why === '初始化系统提示词')
}

function labelForSegment(seg: string): TracePromptSection {
  const m = TAG_RE.exec(seg)
  if (m) {
    const tag = m[1] || m[2]
    return { key: tag === '相关记忆' ? 'related_memory' : `tag:${tag}`, label: tag, text: seg, dynamic: true }
  }
  for (const [prefix, key, label] of KNOWN_PREFIXES) {
    if (seg.startsWith(prefix)) return { key, label, text: seg, dynamic: false }
  }
  if (seg.startsWith('你是')) return { key: 'identity', label: '角色与身份', text: seg, dynamic: false }
  return { key: 'seg', label: seg.slice(0, 12) || '提示段', text: seg, dynamic: false }
}

function fallbackSections(item: TraceStreamItem | null | undefined, spanInput: unknown): TracePromptSection[] {
  let full = ''
  if (spanInput && typeof spanInput === 'object') {
    const msgs = (spanInput as { messages?: unknown }).messages
    if (Array.isArray(msgs)) {
      const sysTexts = msgs
        .filter((m): m is Record<string, unknown> => Boolean(m && typeof m === 'object' && m.role === 'system'))
        .map(m => (typeof m.content === 'string' ? m.content : ''))
        .filter(Boolean)
      full = sysTexts.join('\n\n')
    }
  }
  if (!full && item?.text) full = item.text
  return full.split(SYS_SPLIT_RE).map(s => s.trim()).filter(Boolean).map(labelForSegment)
}

/** 优先消费后端实时投影的 sys_sections（含清单精确切段），缺失时前端兜底切段。 */
export function resolvePromptSections(
  item: TraceStreamItem | null | undefined, spanInput?: unknown,
): TracePromptSection[] {
  const raw = item?.sys_sections
  if (Array.isArray(raw)) {
    const valid = raw
      .filter(s => s && typeof s.text === 'string' && s.text.trim())
      .map(s => ({
        key: String(s.key || 'sec'),
        label: String(s.label || s.key || '提示段'),
        text: s.text,
        dynamic: Boolean(s.dynamic),
      }))
    if (valid.length) return valid
  }
  return fallbackSections(item, spanInput)
}

export function filterPromptSections(
  sections: TracePromptSection[], scope: 'all' | 'static',
): TracePromptSection[] {
  if (scope === 'all') return sections
  const stat = sections.filter(s => !s.dynamic)
  return stat.length ? stat : sections
}

export function promptSectionsText(sections: TracePromptSection[]): string {
  return sections.map(s => s.text.trim()).filter(Boolean).join('\n\n')
}

function normalizeTool(raw: unknown): TraceToolSchema | null {
  if (!raw || typeof raw !== 'object') return null
  const rec = raw as Record<string, unknown>
  const fn = (rec.function && typeof rec.function === 'object' ? rec.function : rec) as Record<string, unknown>
  if (typeof fn.name !== 'string' || !fn.name) return null
  return {
    name: fn.name,
    description: typeof fn.description === 'string' ? fn.description : '',
    parameters: (fn.parameters && typeof fn.parameters === 'object'
      ? fn.parameters : {}) as TraceToolSchema['parameters'],
  }
}

/**
 * 从 LLM Span input 提取本次请求实际下发的 tools：
 * - 返回数组（含空数组 []）表示「已明确记录 tools 字段」，空数组即真的未下发工具；
 * - 返回 null 表示 input 尚未懒加载完成或该字段不存在，调用方可走 tool_schemas 兜底。
 */
export function extractInputTools(input: unknown): TraceToolSchema[] | null {
  if (!input || typeof input !== 'object') return null
  const tools = (input as { tools?: unknown }).tools
  if (!Array.isArray(tools)) return null
  const byName = new Map<string, TraceToolSchema>()
  for (const t of tools) {
    const norm = normalizeTool(t)
    if (norm && norm.name) byName.set(norm.name, norm)
  }
  return Array.from(byName.values())
}

export interface SystemToolsView {
  tools: TraceToolSchema[]
  /** true = 来自本次请求 input.tools；false = 跨轮 tool_schemas 并集兜底 */
  authoritative: boolean
}

export function resolveSystemTools(
  input: unknown, fallbackSchemas: Record<string, TraceToolSchema> | undefined,
): SystemToolsView {
  const direct = extractInputTools(input)
  if (direct !== null) return { tools: direct, authoritative: true }
  const merged = fallbackSchemas ? Object.values(fallbackSchemas).filter(t => Boolean(t?.name)) : []
  return { tools: merged, authoritative: false }
}

export function toolParamSummary(schema: TraceToolSchema): { total: number; required: number } {
  const propsObj = schema.parameters?.properties || {}
  const req = schema.parameters?.required || []
  return { total: Object.keys(propsObj).length, required: req.length }
}

export interface ToolParamRow {
  name: string
  type: string
  required: boolean
  desc: string
}

export function toolParamRows(schema: TraceToolSchema): ToolParamRow[] {
  const propsObj = schema.parameters?.properties || {}
  const req = schema.parameters?.required || []
  return Object.entries(propsObj).map(([name, p]) => ({
    name,
    type: p?.type || 'any',
    required: req.includes(name),
    desc: p?.description || '',
  }))
}
