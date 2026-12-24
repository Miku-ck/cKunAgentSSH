import { describe, expect, it } from 'vitest'
import type { KgDocEntity } from '@/api/knowledge-graph'
import { blockHtmlWithEntities } from './kb-entity-chips'

const K8S: KgDocEntity = {
  id: 'e1', name: 'Kubernetes', type: 'technology', status: 'active',
  surfaces: ['Kubernetes', 'K8s'],
}
const POLARIS: KgDocEntity = {
  id: 'e2', name: '北极星项目', type: 'project', status: 'active',
  surfaces: ['北极星项目', '北极星'],
}

describe('kb-entity-chips', () => {
  it('把 surface 包成可点 chip，且原文一个字不少', () => {
    const html = blockHtmlWithEntities({ type: 'p', text: '部署在 Kubernetes 上' }, [K8S])
    expect(html).toContain('data-ent="e1"')
    expect(html).toContain('contenteditable="false"')
    expect(html.replace(/<[^>]*>/g, '')).toBe('部署在 Kubernetes 上')
  })

  it('代码块和公式块不装饰', () => {
    for (const type of ['code', 'math'] as const) {
      const html = blockHtmlWithEntities({ type, text: 'kubectl get Kubernetes' }, [K8S])
      expect(html).not.toContain('kbk-ent')
    }
  })

  it('重叠 surface 长的优先，同一段文字不重复标', () => {
    const html = blockHtmlWithEntities({ type: 'p', text: '北极星项目上线' }, [POLARIS])
    const chips = html.match(/class="kbk-ent"/g) ?? []
    expect(chips).toHaveLength(1)
    expect(html).toContain('>北极星项目</span>')
  })

  it('转义字符的 surface 仍能匹配', () => {
    const ent: KgDocEntity = { ...K8S, id: 'e3', surfaces: ['A&B'] }
    const html = blockHtmlWithEntities({ type: 'p', text: '见 A&B 文档' }, [ent])
    expect(html).toContain('data-ent="e3"')
    expect(html.replace(/<[^>]*>/g, '')).toBe('见 A&amp;B 文档')
  })

  it('没有实体时走原样渲染', () => {
    const html = blockHtmlWithEntities({ type: 'p', text: '普通段落' }, [])
    expect(html).toBe('<p>普通段落</p>')
  })

  it('纯函数不重复过滤墓碑（由后端端点保证不返回）', () => {
    const gone: KgDocEntity = { ...K8S, status: 'merged' }
    // 钉住职责边界：装饰层只认入参，过滤在后端 doc_entities 做
    expect(blockHtmlWithEntities({ type: 'p', text: 'Kubernetes' }, [gone])).toContain('kbk-ent')
  })
})
