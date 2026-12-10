/**
 * 知识图谱域端点（只放图谱相关；契约由 P6 计划钉死，后端按同一份实现）。
 *
 * 约定：embedding BLOB 不出后端，前端只会拿到 has_embedding；status 取值
 * active / pending / merged / rejected，merged 的实体不再出现在图里。
 * 三个写操作（PATCH / merge / reject）的响应体契约没有钉，前端只判 HTTP 成功，
 * 所以返回 unknown —— 断言一个没写进契约的字段形状只会骗类型检查。
 */
import { request } from './base'

export type KgStatus = 'active' | 'pending' | 'merged' | 'rejected'

/**
 * 实体类型取值域 —— 必须与后端 `knowledge/graph_store.py` 的 `ENTITY_TYPES` 同序同值：
 * 着色档位按这个顺序取，顺序变了图上的颜色就会整体错位，而不会有任何报错。
 */
export const KG_ENTITY_TYPES = [
  'person', 'org', 'product', 'host', 'concept', 'command', 'config',
] as const

export type KgEntityType = (typeof KG_ENTITY_TYPES)[number]

/** 实体类型中文名（展示用）；取值域外的脏类型由渲染层原样显示，不冒充认识它 */
export const KG_TYPE_LABEL: Record<string, string> = {
  person: '人物',
  org: '组织',
  product: '产品',
  host: '主机',
  concept: '概念',
  command: '命令',
  config: '配置',
}

export interface KgEntity {
  id: string
  name: string
  type: string
  mention_count: number
  confidence: number
  status: KgStatus
  aliases: string[]
  /** 列表端点不给（只详情给），故可选 */
  has_embedding?: boolean
}

export interface KgRelation {
  id: string
  src_id: string
  dst_id: string
  rel_type: string
  weight: number
  confidence: number
  evidence_count: number
  status: KgStatus
}

export interface KgGraphResult {
  entities: KgEntity[]
  relations: KgRelation[]
}

export interface KgEntityListResult {
  entities: KgEntity[]
}

export interface KgMention {
  chunk_id: string
  surface: string
  offset: number
  doc_id: string
  /** 文档标题；kb_mentions.doc_id 为空或文档已删时后端回 null */
  doc_title: string | null
  heading: string
  char_start: number
  char_end: number
}

export interface KgPerspective {
  role_id: string
  role_name: string
  stance: string
  weight: number
}

export interface KgAuditEntry {
  entity_type: string
  entity_id: string
  action: string
  actor: string
  reason: string
  created_at: string
}

export interface KgEntityDetail {
  entity: KgEntity
  mentions: KgMention[]
  relations: KgRelation[]
  perspectives: KgPerspective[]
  audit: KgAuditEntry[]
}

/** 某篇笔记里提到的实体；surfaces 是正文里实际出现过的写法（长的排前面） */
export interface KgDocEntity {
  id: string
  name: string
  type: string
  status: KgStatus
  surfaces: string[]
}

export interface KgDocEntitiesResult {
  entities: KgDocEntity[]
  count: number
}

export interface KgRole {
  id: string
  name: string
  knowledge_scope: string
}

/** 文档视角的节点：一篇文档 */
export interface KgDocNode {
  id: string
  title: string
  chunk_count: number
  entity_count: number
  folder_id: string
  folder_name: string
  updated_at: string
}

/** 文档视角的边：两篇文档共现了多少个实体（统计相似度，不是语义关系） */
export interface KgDocLink {
  src: string
  dst: string
  shared_entities: number
  shared_names: string[]
}

export interface KgDocGraphResult {
  documents: KgDocNode[]
  links: KgDocLink[]
  truncated: boolean
}

/** 提及某实体的文档（点实体节点 → 追加文档节点的数据源）；行形状与文档视角一致 */
export interface KgEntityDocsResult {
  documents: KgDocNode[]
}

/** 本文实体之间的语义关系（点文档节点 → 查看实体关系） */
export interface KgDocRelationsResult {
  relations: KgRelation[]
  count: number
}

export interface KgRoleList {
  roles: KgRole[]
}

export interface KgEntityPatch {
  name?: string
  type?: string
  aliases?: string[]
}

function qs(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') search.set(key, String(value))
  }
  const out = search.toString()
  return out ? `?${out}` : ''
}

const seg = (id: string) => encodeURIComponent(id)

export const knowledgeGraphApi = {
  /** 当前角色可见文档产生的实体与关系 */
  graph: (params: { role_id?: string; hops?: number; limit?: number } = {}) =>
    request<KgGraphResult>(`/knowledge/graph${qs(params)}`),

  /** 实体列表（limit 默认 50，1–500） */
  entities: (params: { role_id?: string; q?: string; status?: KgStatus; limit?: number } = {}) =>
    request<KgEntityListResult>(`/knowledge/entities${qs(params)}`),

  /** 文档视角子图：节点 = 文档，边 = 共现实体数（虚线，标「共现 n」） */
  docGraph: (params: { role_id?: string; limit?: number; min_shared?: number } = {}) =>
    request<KgDocGraphResult>(`/knowledge/graph/docs${qs(params)}`),

  /** 本文提到的实体（笺纸内联 chip 与点文档节点展开的数据源；墓碑实体不回）。
   * 文档对该角色不可见时后端回空列表 —— 实体名与 surface 写法本身就是文档内容的摘要。 */
  docEntities: (docId: string, params: { role_id?: string; limit?: number } = {}) =>
    request<KgDocEntitiesResult>(`/knowledge/docs/${seg(docId)}/entities${qs(params)}`),

  /** 本文实体之间的语义关系（点文档节点 → 查看实体关系；两端都在本文提及才回） */
  docRelations: (docId: string, roleId?: string) =>
    request<KgDocRelationsResult>(`/knowledge/docs/${seg(docId)}/relations${qs({ role_id: roleId })}`),

  /** 提及该实体的可见文档（点实体节点后追加文档节点用；墓碑实体回空列表） */
  entityDocs: (id: string, params: { role_id?: string; limit?: number } = {}) =>
    request<KgEntityDocsResult>(`/knowledge/entities/${seg(id)}/docs${qs(params)}`),

  /** 实体详情：证据 / 关系 / 各角色视角 / 审计；实体在该角色可见范围外时后端回 404 */
  entity: (id: string, roleId?: string) =>
    request<KgEntityDetail>(`/knowledge/entities/${seg(id)}${qs({ role_id: roleId })}`),

  updateEntity: (id: string, patch: KgEntityPatch) =>
    request<unknown>(`/knowledge/entities/${seg(id)}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    }),

  /** 旧实体 status='merged'，写审计 action='MERGE' / actor='user' */
  mergeEntity: (id: string, targetId: string) =>
    request<unknown>(`/knowledge/entities/${seg(id)}/merge`, {
      method: 'POST',
      body: JSON.stringify({ target_id: targetId }),
    }),

  /** 角色视角列表（读写端点在 routes/knowledge_roles.py：视角的主语是角色） */
  perspectives: (id: string) =>
    request<{ perspectives: KgPerspective[] }>(`/knowledge/entities/${seg(id)}/perspectives`),

  /** 写/改一个角色视角（UPSERT）；实体或角色不存在 → 404 */
  setPerspective: (id: string, payload: { role_id: string; stance: string; weight?: number }) =>
    request<{ perspectives: KgPerspective[] }>(`/knowledge/entities/${seg(id)}/perspectives`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),

  /** 删一个角色视角；本来就不存在 → 404 */
  deletePerspective: (id: string, roleId: string) =>
    request<{ ok: boolean }>(
      `/knowledge/entities/${seg(id)}/perspectives/${seg(roleId)}`,
      { method: 'DELETE' },
    ),

  /** status='rejected'，不物理删 */
  rejectEntity: (id: string) =>
    request<unknown>(`/knowledge/entities/${seg(id)}/reject`, { method: 'POST' }),

  rejectRelation: (id: string) =>
    request<unknown>(`/knowledge/relations/${seg(id)}/reject`, { method: 'POST' }),

  roles: () => request<KgRoleList>('/knowledge/roles'),
}
