/**
 * 知识图谱读接口的三个拉取器 —— 单次取回，不选角色、不做可见性并集。
 *
 * 单独成域：拉取器「参数进、数据出」，零布局依赖、零共享可变状态，与
 * `useKnowledgeGraph` 的迭代循环 / 视口 / 选中态都不沾边。composable 只管
 * 「什么时候迭代 / 迭代谁 / 视口怎么动」，拉取细节留在这里。
 */
import {
  knowledgeGraphApi,
  type KgDocLink,
  type KgDocNode,
  type KgEntity,
  type KgRelation,
} from '@/api/knowledge-graph'

import { KG_MAX_DOCS, KG_MAX_NODES, MAX_ENTITY_DOCS } from './limits'

export function fetchEntityGraph(): Promise<{ entities: KgEntity[]; relations: KgRelation[] }> {
  return knowledgeGraphApi.graph({ hops: 1, limit: KG_MAX_NODES })
}

export function fetchDocGraph(): Promise<{ documents: KgDocNode[]; links: KgDocLink[] }> {
  return knowledgeGraphApi.docGraph({ limit: KG_MAX_DOCS })
}

export async function fetchEntityDocs(entityId: string): Promise<KgDocNode[]> {
  const res = await knowledgeGraphApi.entityDocs(entityId, { limit: MAX_ENTITY_DOCS })
  return res.documents
}
