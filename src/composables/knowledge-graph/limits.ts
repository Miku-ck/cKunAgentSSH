/**
 * 知识图谱的规模闸：一次拉多少 / 一次补多少 / 画布最多摆多少。
 *
 * 单独成域的原因：请求上限与渲染上限是**同一个数** —— `KG_MAX_NODES` 既是传给
 * `/knowledge/graph` 的 `limit`，也是追加节点时的硬闸。两处各写一份必然漂移，
 * 漂移的方向还都是坏的：请求侧传大了被路由层 422（整页加载失败），渲染侧漏了闸
 * 则 SVG 节点数失控掉帧。
 *
 * 改大前先看后端路由的 cap（`routes/knowledge_graph.py` 的 `le=`），越界直接 422，
 * 与库里有无数据无关 —— 图谱页会整页加载失败，不是「少画几个节点」。
 */

/** 渲染规模上限：超限时先按视口裁剪，并在 UI 提示用户筛选。
 *
 * 这个值会原样作为 `limit` 传给 `/knowledge/graph`，所以必须 ≤ 后端路由的上限
 * （`routes/knowledge_graph.py` 的 `le=1000`）。
 */
export const KG_MAX_NODES = 600
export const KG_MAX_EDGES = 1200
/** 文档共现图上限：`/knowledge/graph/docs` 的路由 cap 与 doc_graph.MAX_DOCS 都是 400。
 *
 * 不能复用 KG_MAX_NODES：文档数天然远小于实体数，后端没有理由为它开到 600；
 * 传 600 会被路由层的 `le=400` 直接 422，图谱页整页加载失败（与库里有无数据无关）。
 */
export const KG_MAX_DOCS = 400
/** 一次点击最多补这么多邻居 —— hub 一次展开几百个既看不清也拖慢 SVG */
export const MAX_NEIGHBORS = 24
/** 点实体节点一次最多补多少篇「提及它的笔记」；须 ≤ 后端路由 cap（le=100）。改大前先改后端。 */
export const MAX_ENTITY_DOCS = 24
/** 文档信息面板一次最多列多少个实体（chip 端点 cap 是 500，这里取可读性优先的小档） */
export const MAX_DOC_ENTITIES = 50
