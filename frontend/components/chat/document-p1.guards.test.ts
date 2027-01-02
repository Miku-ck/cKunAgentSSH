/**
 * P1 文档闭环守卫：消息卡片预览、预览内让 AI 修改、我的产物入口与列表/删除。
 */
import { describe, expect, it } from 'vitest'
import documentArtifacts from '@/components/chat/DocumentArtifacts.vue?raw'
import previewDialog from '@/components/chat/DocumentPreviewDialog.vue?raw'
import libraryDialog from '@/components/chat/DocumentLibraryDialog.vue?raw'
import homeWorkspace from '@/components/home/HomeWorkspace.vue?raw'

describe('消息卡片预览与继续编辑', () => {
  it('DocumentArtifacts 支持点击/按钮预览并挂载预览弹窗', () => {
    expect(documentArtifacts).toContain('DocumentPreviewDialog')
    expect(documentArtifacts).toContain('previewDoc')
    expect(documentArtifacts).toContain('预览')
    expect(documentArtifacts).toContain('下载')
    expect(documentArtifacts).toContain('downloadDocument')
  })

  it('预览弹窗走鉴权接口加载文本、下载与让 AI 修改', () => {
    expect(previewDialog).toContain('previewDocument')
    expect(previewDialog).toContain('downloadDocument')
    expect(previewDialog).toContain('renderMarkdown')
    expect(previewDialog).toContain('让 AI 修改')
    expect(previewDialog).toContain('sshAi.sendMessage')
    expect(previewDialog).toContain('请修改刚才的文档')
  })

  it('预览弹窗支持 PDF 内嵌预览、版本历史与结构化大纲', () => {
    expect(previewDialog).toContain('isPdf')
    expect(previewDialog).toContain('withApiToken')
    expect(previewDialog).toContain('ensureApiToken')
    expect(previewDialog).toContain('<iframe')
    expect(previewDialog).toContain('下载查看')
    expect(previewDialog).toContain('版本历史')
    expect(previewDialog).toContain('versions')
    expect(previewDialog).toContain('structured')
    expect(previewDialog).not.toContain('PDF 暂不支持')
  })

  it('卡片与产物列表共享格式标签映射并支持 PDF', () => {
    expect(documentArtifacts).toContain('documentTypeLabel')
    expect(libraryDialog).toContain('documentTypeLabel as formatLabel')
    expect(documentArtifacts).not.toContain('PDF 暂不支持')
    expect(libraryDialog).not.toContain('PDF 暂不支持')
  })
})

describe('我的产物入口与产物列表', () => {
  it('首页角落提供我的产物入口，异步挂载产物弹窗', () => {
    expect(homeWorkspace).toContain('我的产物')
    expect(homeWorkspace).toContain('DocumentLibraryDialog')
    expect(homeWorkspace).toContain('libraryOpen')
  })

  it('产物弹窗支持搜索/格式筛选/预览编辑/下载/删除二次确认', () => {
    expect(libraryDialog).toContain('listDocuments')
    expect(libraryDialog).toContain('deleteDocument')
    expect(libraryDialog).toContain('downloadDocument')
    expect(libraryDialog).toContain('useConfirm')
    expect(libraryDialog).toContain('搜索标题或文件名')
    expect(libraryDialog).toContain('全部格式')
    expect(libraryDialog).toContain('继续编辑')
    expect(libraryDialog).toContain('删除')
    expect(libraryDialog).toContain('DocumentPreviewDialog')
  })
})
