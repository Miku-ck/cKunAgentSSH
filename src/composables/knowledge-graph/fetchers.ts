/**
 * 知识图谱读接口的「按角色各拉一份再合并」—— 统一图不选角色，前端取所有角色的并集；
 * 可见性裁剪在后端 SQL 里做（`knowledge/acl.py`），前端只做并集，不做二次过滤。
 *
 * 单独成域：这三个拉取器「roleIds 进、数据出」，零布局依赖、零共享可变状态，与
 * `useKnowledgeGraph` 的迭代循环 / 视口 / 选中态都不沾边。composable 只管
 * 「什么时候迭代 / 迭代谁 / 视口怎么动」，拉取细节留在这里。
 *
 * 为什么不用 `shared/knowledge-graph-roles` 的 `collectByRole`：它在「一个都没成功」
 * 时才抛，中途某个角色失败是**静默丢掉**的。这里要逐角色留 warning —— 角色多起来
 * 之后「少了一半节点」在界面上只表现为图变稀，没有日志就无从排查。
 */
import {
  knowledgeGraphApi,
  type KgDocLink,
  type KgDocNode,
  type KgEntity,
  type KgRelation,
} from '@/api/knowledge-graph'
import { logWarn } from '@/utils/logger'

import { KG_MAX_DOCS, KG_MAX_NODES, MAX_ENTITY_DOCS } from './limits'

/** 按角色各拉一份再合并：图谱端点只给「某角色可见的实体」，实体本身不带角色字段 */
export async function fetchEntityGraph(
  roleIds: string[],
): Promise<{ entities: KgEntity[]; relations: KgRelation[] }> {
  const call = (roleId?: string) =>
    knowledgeGraphApi.graph({ role_id: roleId, hops: 1, limit: KG_MAX_NODES })
  if (!roleIds.length) return call()

  const settled = await Promise.allSettled(roleIds.map(id => call(id)))
  const entities: KgEntity[] = []
  const relations: KgRelation[] = []
  const seen = new Set<string>()
  let ok = 0
  settled.forEach((res, i) => {
    if (res.status !== 'fulfilled') {
      logWarn('knowledge-graph', `角色 ${roleIds[i]} 的图谱拉取失败`, res.reason)
      return
    }
    ok++
    for (const e of res.value.entities) {
      if (seen.has(e.id)) continue
      seen.add(e.id)
      entities.push(e)
    }
    relations.push(...res.value.relations)
  })
  if (!ok) throw new Error('所有角色的图谱都拉取失败')
  return { entities, relations }
}

/** 按角色各拉一份文档共现图再合并（与实体图同一条可见性口径），去重靠文档 id。 */
export async function fetchDocGraph(
  roleIds: string[],
): Promise<{ documents: KgDocNode[]; links: KgDocLink[] }> {
  const call = (roleId?: string) =>
    knowledgeGraphApi.docGraph({ role_id: roleId, limit: KG_MAX_DOCS })
  if (!roleIds.length) return call()

  const settled = await Promise.allSettled(roleIds.map(id => call(id)))
  const documents: KgDocNode[] = []
  const links: KgDocLink[] = []
  const seenDocs = new Set<string>()
  const seenLinks = new Set<string>()
  let ok = 0
  settled.forEach((res, i) => {
    if (res.status !== 'fulfilled') {
      logWarn('knowledge-graph', `角色 ${roleIds[i]} 的文档图谱拉取失败`, res.reason)
      return
    }
    ok++
    for (const d of res.value.documents) {
      if (seenDocs.has(d.id)) continue
      seenDocs.add(d.id)
      documents.push(d)
    }
    for (const l of res.value.links) {
      const key = `${l.src}->${l.dst}`
      if (seenLinks.has(key)) continue
      seenLinks.add(key)
      links.push(l)
    }
  })
  if (!ok) throw new Error('所有角色的文档图谱都拉取失败')
  return { documents, links }
}

/** 提及某实体的文档：按角色各拉一份再合并（与实体图同一条可见性口径），去重靠文档 id */
export async function fetchEntityDocs(
  entityId: string,
  roleIds: string[],
): Promise<KgDocNode[]> {
  const call = (roleId?: string) =>
    knowledgeGraphApi.entityDocs(entityId, { role_id: roleId, limit: MAX_ENTITY_DOCS })
  if (!roleIds.length) return (await call()).documents

  const settled = await Promise.allSettled(roleIds.map(id => call(id)))
  const documents: KgDocNode[] = []
  const seen = new Set<string>()
  let ok = 0
  settled.forEach((res, i) => {
    if (res.status !== 'fulfilled') {
      logWarn('knowledge-graph', `角色 ${roleIds[i]} 的实体文档拉取失败`, res.reason)
      return
    }
    ok++
    for (const d of res.value.documents) {
      if (seen.has(d.id)) continue
      seen.add(d.id)
      documents.push(d)
    }
  })
  if (!ok) throw new Error('所有角色的实体文档都拉取失败')
  return documents
}
