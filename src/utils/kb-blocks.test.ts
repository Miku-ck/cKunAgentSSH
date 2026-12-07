/**
 * 笺纸块模型（kb-blocks）的往返契约：parse(serialize(x)) 必须稳定。
 * 这是「存储格式仍是 markdown」这条承诺的守卫 —— 往返不稳，存盘就丢内容。
 */
import { describe, expect, it } from 'vitest'
import {
  blockPlainText,
  convertBlock,
  parseKbMarkdown,
  serializeKbBlocks,
  type KbBlock,
} from './kb-blocks'

function roundtrip(md: string): string {
  return serializeKbBlocks(parseKbMarkdown(md))
}

describe('kb-blocks 解析', () => {
  it('空文本回落成一个空段落', () => {
    expect(parseKbMarkdown('')).toEqual([{ type: 'p', text: '' }])
    expect(parseKbMarkdown('   \n\n')).toEqual([{ type: 'p', text: '' }])
  })

  it('标题 / 正文 / 引用 / 代码围栏各归其位', () => {
    const blocks = parseKbMarkdown('# 一\n\n正文两行\n第二行\n\n> 引用一\n> 引用二\n\n```py\nx=1\n```')
    expect(blocks.map(b => b.type)).toEqual(['h1', 'p', 'quote', 'code'])
    expect(blocks[1].text).toBe('正文两行\n第二行')
    expect(blocks[2].text).toBe('引用一\n引用二')
    expect(blocks[3].lang).toBe('py')
    expect(blocks[3].text).toBe('x=1')
  })

  it('####–###### 不当标题（保留原样，避免降级丢信息）', () => {
    const blocks = parseKbMarkdown('#### 四级\n')
    expect(blocks[0].type).toBe('p')
    expect(blocks[0].text).toBe('#### 四级')
  })

  it('列表按行聚合，待办记 done，嵌套按 2 空格记 indent', () => {
    const blocks = parseKbMarkdown('- a\n- b\n\n1. one\n2. two\n\n- [x] 完成\n- [ ] 待办\n  - 子项')
    const [ul, ol, todo, nested] = blocks
    expect(ul.type).toBe('ul')
    expect(ul.items?.map(i => i.text)).toEqual(['a', 'b'])
    expect(ol.type).toBe('ol')
    expect(todo.type).toBe('todo')
    expect(todo.items?.map(i => i.done)).toEqual([true, false])
    // 待办后面的普通子弹是紧邻的独立无序块（不吞进待办，语义不漂移）
    expect(nested.type).toBe('ul')
    expect(nested.items?.map(i => i.text)).toEqual(['子项'])
    expect(nested.items?.[0].indent).toBe(1)
    expect(nested.tight).toBe(true)
  })

  it('整行 ==包裹== 识别为标注；正文行首语法字符被转义保护', () => {
    const blocks = parseKbMarkdown('==这一段是标注==\n\n\\- 不是列表的开头')
    expect(blocks[0].mark).toBe(true)
    expect(blocks[0].text).toBe('这一段是标注')
    expect(blocks[1].text).toBe('- 不是列表的开头')
  })
})

describe('kb-blocks 序列化', () => {
  it('完整文档往返稳定', () => {
    const md = '# 标题\n\n正文一段。\n\n- a\n- b\n\n1. one\n\n- [x] 完成\n- [ ] 待办\n  - 子项\n\n> 引用\n\n==标注==\n\n```js\nlet x = 1\n```'
    expect(roundtrip(md)).toBe(md)
  })

  it('标注块逐行包裹 ==，往返后仍是标注', () => {
    const block: KbBlock = { type: 'p', text: '第一行\n第二行', mark: true }
    const md = serializeKbBlocks([block])
    expect(md).toBe('==第一行==\n==第二行==')
    const back = parseKbMarkdown(md)
    expect(back[0].mark).toBe(true)
    expect(back[0].text).toBe('第一行\n第二行')
  })

  it('引用标注块落成 > ==行==，往返稳定', () => {
    const block: KbBlock = { type: 'quote', text: '引文', mark: true }
    const md = serializeKbBlocks([block])
    expect(md).toBe('> ==引文==')
    const back = parseKbMarkdown(md)
    expect(back[0].type).toBe('quote')
    expect(back[0].mark).toBe(true)
    expect(back[0].text).toBe('引文')
  })

  it('列表缩进持久化，段落缩进是会话内视觉（不落盘）', () => {
    const list: KbBlock = { type: 'ul', items: [{ text: 'a', done: false, indent: 0 }, { text: 'b', done: false, indent: 2 }] }
    const md = serializeKbBlocks([list])
    expect(md).toBe('- a\n    - b')
    expect(parseKbMarkdown(md)[0].items?.[1].indent).toBe(2)

    const para: KbBlock = { type: 'p', text: '正文', indent: 2 }
    expect(roundtrip(serializeKbBlocks([para]))).toBe('正文')
  })

  it('正文行首的语法字符被转义，往返不改字', () => {
    const para: KbBlock = { type: 'p', text: '- 看着像列表\n1. 看着像有序\n> 看着像引用' }
    const back = parseKbMarkdown(roundtrip(serializeKbBlocks([para])))
    expect(back[0].type).toBe('p')
    expect(back[0].text).toBe('- 看着像列表\n1. 看着像有序\n> 看着像引用')
  })

  it('扩展块往返：表格=管道表、公式=$$ 围栏、hr=---', () => {
    const table: KbBlock = { type: 'table', rows: [['功能', '状态'], ['切片', '就绪'], ['a|b', '']] }
    const md = serializeKbBlocks([table])
    expect(md).toBe('| 功能 | 状态 |\n| --- | --- |\n| 切片 | 就绪 |\n| a\\|b |  |')
    const back = parseKbMarkdown(md)
    expect(back[0].type).toBe('table')
    expect(back[0].rows).toEqual([['功能', '状态'], ['切片', '就绪'], ['a|b', '']])

    const math: KbBlock = { type: 'math', text: 'E = mc^2' }
    expect(roundtrip(serializeKbBlocks([math]))).toBe('$$\nE = mc^2\n$$')
    expect(parseKbMarkdown('$$\nE = mc^2\n$$')[0]).toMatchObject({ type: 'math', text: 'E = mc^2' })

    expect(parseKbMarkdown('上文\n\n---\n\n下文').map(b => b.type)).toEqual(['p', 'hr', 'p'])
    expect(roundtrip('上文\n\n---\n\n下文')).toBe('上文\n\n---\n\n下文')
  })

  it('日期/文件/链接记号往返稳定；正文里手打的记号被转义保护', () => {
    const md = '[[date:2026-12-07 14:30]]\n\n[[file:需求说明.pdf]]\n\n[知识库](kbdoc://abc)\n\n[官网](https://example.com)'
    expect(roundtrip(md)).toBe(md)
    const blocks = parseKbMarkdown(md)
    expect(blocks.map(b => b.type)).toEqual(['date', 'file', 'link', 'link'])
    expect(blocks[2].href).toBe('kbdoc://abc')
    expect(blocks[3].href).toBe('https://example.com')

    // 用户正文里手打 [[ 记号不会被吞成块
    const para: KbBlock = { type: 'p', text: '[[date:这不是日期]]' }
    const back = parseKbMarkdown(serializeKbBlocks([para]))
    expect(back[0].type).toBe('p')
    expect(back[0].text).toBe('[[date:这不是日期]]')
  })

  it('字色/背景色是会话内视觉，往返后不落盘', () => {
    const para: KbBlock = { type: 'p', text: '彩色段落', color: 'zhu', bg: 'yellow', bgSoft: true }
    const md = serializeKbBlocks([para])
    expect(md).toBe('彩色段落')
    expect(parseKbMarkdown(md)[0].color).toBeUndefined()
    expect(parseKbMarkdown(md)[0].bg).toBeUndefined()
  })
})

describe('kb-blocks 工具函数', () => {
  it('blockPlainText 不带语法记号，列表逐条换行', () => {
    expect(blockPlainText({ type: 'p', text: '一段' })).toBe('一段')
    const list: KbBlock = { type: 'todo', items: [{ text: 'a', done: true, indent: 0 }, { text: 'b', done: false, indent: 0 }] }
    expect(blockPlainText(list)).toBe('a\nb')
  })

  it('convertBlock 保留标注等属性，列表互转按行拆合', () => {
    const converted = convertBlock({ type: 'p', text: '一\n二', mark: true }, 'todo')
    expect(converted.type).toBe('todo')
    expect(converted.items?.map(i => i.text)).toEqual(['一', '二'])
    expect(converted.mark).toBe(true)
    const back = convertBlock(converted, 'p')
    expect(back.text).toBe('一\n二')
  })
})
