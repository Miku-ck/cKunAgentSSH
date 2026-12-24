/**
 * 笺纸正文的实体 chip 装饰（纯函数，不碰编辑行为）。
 *
 * 从 KnowledgeBlocks 拆出来（文件行数门禁 ≤800）。只把已经 esc 过的 HTML
 * 文本片段里的实体 surface 包成 contenteditable=false 的 span：
 * - 文本节点仍在，readText / serializeKbBlocks 原样读回 markdown，不污染存储；
 * - 代码块 / 公式块不装饰，避免把命令里的词标成实体；
 * - 命中区间重叠时长的优先，同一段文字不会被两家公司同时认领。
 */
import type { KbBlock } from '@/utils/kb-blocks'
import type { KgDocEntity } from '@/api/knowledge-graph'
import { blockHtml, esc } from './kb-blocks-dom'

interface Hit {
  start: number
  end: number
  id: string
}

/** surface 太长多半是整句误抽，宁可不标 */
const MAX_SURFACE = 40

function decorateText(text: string, entities: KgDocEntity[]): string {
  const hits: Hit[] = []
  for (const ent of entities) {
    for (const raw of ent.surfaces) {
      if (!raw || raw.length > MAX_SURFACE || /[\r\n]/.test(raw)) continue
      const needle = esc(raw)
      let from = 0
      for (;;) {
        const i = text.indexOf(needle, from)
        if (i < 0) break
        hits.push({ start: i, end: i + needle.length, id: ent.id })
        from = i + needle.length
      }
    }
  }
  if (!hits.length) return text

  hits.sort((a, b) => a.start - b.start || b.end - a.end)
  let out = ''
  let pos = 0
  for (const h of hits) {
    if (h.start < pos) continue
    out += text.slice(pos, h.start)
    out += `<span class="kbk-ent" data-ent="${esc(h.id)}" contenteditable="false" title="在图谱中查看">${text.slice(h.start, h.end)}</span>`
    pos = h.end
  }
  return out + text.slice(pos)
}

/** 模型 → 带实体 chip 的 innerHTML 片段 */
export function blockHtmlWithEntities(block: KbBlock, entities: KgDocEntity[]): string {
  if (!entities.length || block.type === 'code' || block.type === 'math') return blockHtml(block)
  return blockHtml(block)
    .split(/(<[^>]*>)/g)
    .map((part, i) => (i % 2 === 0 ? decorateText(part, entities) : part))
    .join('')
}
