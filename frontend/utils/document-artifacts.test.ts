import { describe, expect, it } from 'vitest'
import { collectDocumentArtifacts, documentTypeLabel, stripDocumentDownloadPaths } from './document-artifacts'

describe('document-artifacts', () => {
  it('优先使用 agentTrace.toolCalls 里的 artifact 并去重', () => {
    const artifact = {
      id: '542e3a6942a8', title: '杭州三日游方案', format: 'md',
      filename: '杭州三日游方案.md', size_bytes: 3955,
      download_url: '/api/documents/542e3a6942a8/download',
    }
    const out = collectDocumentArtifacts({
      toolCalls: [{ id: '1', tool: 'document_generate', args: {}, timestamp: 1, artifact }],
    }, '')
    expect(out).toEqual([artifact])
  })

  it('旧快照没有 artifact 时从工具结果/正文兜底还原', () => {
    const result = '文档已生成：杭州三日游方案.md\n格式：md · 大小：3.9 KB · 标题：杭州三日游方案\n下载链接：/api/documents/542e3a6942a8/download\n请在回复中把该下载链接交付给用户。'
    const out = collectDocumentArtifacts({
      toolCalls: [{
        id: '1', tool: 'document_generate', args: { title: '杭州三日游方案', format: 'md' },
        result, timestamp: 1,
      }],
    }, '下载：/api/documents/542e3a6942a8/download')
    expect(out).toHaveLength(1)
    expect(out[0]).toMatchObject({
      id: '542e3a6942a8', filename: '杭州三日游方案.md', format: 'md', size_bytes: 3994,
    })
  })

  it('documentTypeLabel 支持含 PDF 的全部格式，未知格式回显原名', () => {
    expect(documentTypeLabel('pdf')).toBe('PDF')
    expect(documentTypeLabel('PDF')).toBe('PDF')
    expect(documentTypeLabel('docx')).toBe('Word')
    expect(documentTypeLabel('xlsx')).toBe('Excel')
    expect(documentTypeLabel('pptx')).toBe('PPT')
    expect(documentTypeLabel('md')).toBe('Markdown')
    expect(documentTypeLabel('txt')).toBe('纯文本')
    expect(documentTypeLabel('')).toBe('Markdown')
    expect(documentTypeLabel('custom')).toBe('custom')
  })

  it('stripDocumentDownloadPaths 隐藏内部路径并清理开头空行', () => {
    const text = '\n\n已生成文档。\n\n📄 **下载链接**：`/api/documents/542e3a6942a8/download`\n\n> 提示'
    const out = stripDocumentDownloadPaths(text)
    expect(out).toBe('已生成文档。\n\n> 提示')
    expect(out).not.toContain('/api/documents/')
  })
})
