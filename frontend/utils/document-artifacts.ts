import type { AgentDocumentArtifact, AgentTraceSnapshot } from '@/api/client'

type TraceToolCall = AgentTraceSnapshot['toolCalls'][number]

export const DOCUMENT_TYPE_LABELS: Record<string, string> = {
  md: 'Markdown',
  txt: '纯文本',
  docx: 'Word',
  pdf: 'PDF',
  xlsx: 'Excel',
  pptx: 'PPT',
}

/** 文档格式展示标签（含 PDF；未知格式原样回显） */
export function documentTypeLabel(type?: string | null): string {
  const key = (type || 'md').toLowerCase()
  return DOCUMENT_TYPE_LABELS[key] ?? key
}

const DOC_DOWNLOAD_PATH = /\/api\/documents\/([0-9a-f]{12})\/download/
const DOC_DOWNLOAD_GLOBAL = /\/api\/documents\/([0-9a-f]{12})\/download/g
const DOC_URL_LINE = /\/api\/documents\/[0-9a-f]{12}\/download/

function parseKb(text: string): number {
  const kb = Number(text)
  return Number.isFinite(kb) && kb > 0 ? Math.round(kb * 1024) : 0
}

/** 旧消息快照没有 artifact 字段时，从 document_generate 的工具结果里还原交付物元数据 */
function artifactFromLegacyCall(tc: TraceToolCall): AgentDocumentArtifact | null {
  if (tc.tool !== 'document_generate') return null
  const result = tc.result || ''
  const match = DOC_DOWNLOAD_PATH.exec(result)
  if (!match) return null
  const id = match[1]
  const args = tc.args || {}
  const argTitle = typeof args.title === 'string' ? args.title.trim() : ''
  const argFormat = typeof args.format === 'string' ? args.format.trim().toLowerCase() : ''
  const argFilename = typeof args.filename === 'string' ? args.filename.trim() : ''
  const title = argTitle || '文档'
  const filenameMatch = /文档已生成：(.+)/.exec(result)
  const metaMatch = /格式：([a-z0-9]+)\s*·\s*大小：([\d.]+)\s*KB/.exec(result)
  const format = (metaMatch?.[1] || argFormat || 'md').toLowerCase()
  const sizeBytes = metaMatch ? parseKb(metaMatch[2]) : 0
  const filename = (filenameMatch?.[1] || argFilename || `${title}.${format}`).trim()
  return {
    id,
    title,
    format,
    filename,
    size_bytes: sizeBytes,
    download_url: `/api/documents/${id}/download`,
  }
}

/** 从消息的 agentTrace（或旧消息正文/工具结果）收集文档交付物，按 id 去重 */
export function collectDocumentArtifacts(
  trace: Pick<AgentTraceSnapshot, 'toolCalls'> | undefined,
  content = '',
): AgentDocumentArtifact[] {
  const artifacts: AgentDocumentArtifact[] = []
  const seen = new Set<string>()
  const add = (artifact: AgentDocumentArtifact | null) => {
    if (!artifact || !artifact.id || seen.has(artifact.id)) return
    seen.add(artifact.id)
    artifacts.push(artifact)
  }
  const toolCalls = trace?.toolCalls ?? []
  for (const tc of toolCalls) add(tc.artifact ?? null)
  for (const tc of toolCalls) add(artifactFromLegacyCall(tc))
  for (const match of content.matchAll(DOC_DOWNLOAD_GLOBAL)) {
    const id = match[1]
    add({
      id,
      title: '文档',
      format: 'md',
      filename: `文档-${id}.md`,
      size_bytes: 0,
      download_url: `/api/documents/${id}/download`,
    })
  }
  return artifacts
}

/** 隐藏模型误输出的内部下载路径（下载入口由消息下的交付物卡片承担） */
export function stripDocumentDownloadPaths(text: string): string {
  if (!text) return ''
  const lines = text.split(/\r?\n/).filter(line => !DOC_URL_LINE.test(line))
  let out = lines.join('\n')
  out = out.replace(/!?\[[^\]]*\]\([^)]*\/api\/documents\/[0-9a-f]{12}\/download[^)]*\)/g, '')
  out = out.replace(/`[^`\n]*\/api\/documents\/[0-9a-f]{12}\/download[^`\n]*`/g, '')
  out = out.replace(/\/api\/documents\/[0-9a-f]{12}\/download/g, '')
  out = out.replace(/\n{3,}/g, '\n\n')
  return out.replace(/^(?:[ \t]*\n)+/, '').trimEnd()
}
