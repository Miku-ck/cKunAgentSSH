/**
 * 笺纸块模型 —— markdown ⇄ 段落块的唯一往返通路。
 *
 * 存储格式仍是 markdown（后端切片/检索零影响），块属性里只有 markdown 能表达的
 * 才持久化：
 *   - 块类型（标题/列表/待办/引用/代码围栏）与列表嵌套（2 空格一档）→ 原生语法；
 *   - 标注 → `==…==` 行包裹（`=` 是标点，FTS 分词与向量都当噪音，不污染检索）；
 *   - 表格 → 原生管道表；公式 → $$ 围栏；分隔线 → `---`；
 *   - 日期/文件 → `[[date:…]]` / `[[file:…]]` 行记号（短记号，FTS 当噪音）；
 *   - 链接 → 单行 `[文字](href)`（内链 href 用 kbdoc:// 伪协议，不进网络）；
 *   - 字色 / 背景色 / 对齐 / 非列表块的缩进 → 纯视觉，只在编辑会话内有效，不落盘
 *     （markdown 没有对应语法，硬编进去会污染切片语料 —— 这是刻意的取舍）。
 *
 * 序列化时对正文行首的 markdown 语法字符做转义，保证 parse(serialize(x)) 稳定。
 */

export type KbBlockType =
  | 'p' | 'h1' | 'h2' | 'h3' | 'quote' | 'ul' | 'ol' | 'todo' | 'code'
  | 'table' | 'math' | 'hr' | 'date' | 'file' | 'link'

/** 字色 / 背景色的色名（缺省 = 墨色 / 无底）。渲染时映射到语义令牌，不落盘 */
export type KbColorName = 'zhu' | 'teng' | 'red' | 'yellow' | 'green' | 'blue' | 'gray'
export type KbAlign = 'left' | 'center' | 'right'

export interface KbListItem {
  text: string
  done: boolean
  indent: number
}

export interface KbBlock {
  type: KbBlockType
  /** p / h1 / h2 / h3 / quote / code / math / date / file / link 的正文（quote 多行带 \n） */
  text?: string
  /** code 围栏的信息串（语言名），可为空 */
  lang?: string
  /** ul / ol / todo 的条目 */
  items?: KbListItem[]
  /** table 的单元格（第一行是表头） */
  rows?: string[][]
  /** link 的目标；内链用 kbdoc://docId 伪协议 */
  href?: string
  /** 标注：整块高亮，持久化为 ==…== */
  mark?: boolean
  /** 非列表块的缩进档（0–3，仅视觉） */
  indent?: number
  align?: KbAlign
  /** 字色档（会话内视觉，不落盘） */
  color?: KbColorName
  /** 背景色档（会话内视觉，不落盘）；bgSoft = 浅底一排 */
  bg?: KbColorName
  bgSoft?: boolean
  /** 与上一个列表块之间没有空行（序列化时保持紧邻，往返不凭空造空行） */
  tight?: boolean
}

export const MAX_BLOCK_INDENT = 3

const RE_HEADING = /^(#{1,3})\s+(.*)$/
const RE_TODO = /^(\s*)[-*+]\s+\[( |x|X)\]\s+(.*)$/
const RE_UL = /^(\s*)[-*+]\s+(.*)$/
const RE_OL = /^(\s*)\d+[.)]\s+(.*)$/
const RE_QUOTE = /^>\s?(.*)$/
const RE_MARK_LINE = /^==(.+)==$/
const RE_FENCE = /^```(.*)$/
const RE_MATH_FENCE = /^\$\$\s*$/
const RE_HR = /^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/
const RE_TABLE_SEP = /^\s*\|?[\s:|-]*-[\s:|-]*\|?\s*$/
const RE_TABLE_ROW = /^\s*\|.*\|\s*$/
const RE_DATE_MARK = /^\[\[date:([^\]]*)\]\]$/
const RE_FILE_MARK = /^\[\[file:([^\]]*)\]\]$/
const RE_LINK_LINE = /^\[([^\]]*)\]\(([^)\s]+)\)$/

/** 内链伪协议：绝不发起网络请求，只是给单行 md 链接一个「指向库内文档」的语义 */
export const KB_INTERNAL_SCHEME = 'kbdoc://'

/** 色名 → 语义令牌。调色板不引新 hex，全部从现有令牌派生（各主题自动换档） */
export const KB_COLOR_VARS: Record<KbColorName, string> = {
  zhu: 'var(--kb-zhu)',
  teng: 'var(--kb-teng)',
  red: 'var(--status-error-text)',
  yellow: 'var(--status-warn-text)',
  green: 'var(--status-success-text)',
  blue: 'var(--status-info-text)',
  gray: 'var(--text-tertiary)',
}

/** 正文行首踩到语法字符时要转义的模式（转义只在序列化时加，解析时剥掉） */
const RE_SYNTAX_LEAD = /^(#{1,6}\s|[-*+]\s|\d+[.)]\s|>\s|={2}|\[\[)/

function escapeLead(line: string): string {
  return RE_SYNTAX_LEAD.test(line) ? `\\${line}` : line
}

function unescapeLead(line: string): string {
  return /^\\(#{1,6}\s|[-*+]\s|\d+[.)]\s|>\s|={2}|\[\[)/.test(line) ? line.slice(1) : line
}

/** 管道表单元格拆分：`\|` 当字面量；反斜杠转义只在单元格内生效 */
function splitCells(line: string): string[] {
  const PIPE = '\u0000'
  const cells = line.trim()
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .replace(/\\\|/g, PIPE)
    .split('|')
    .map((c) => c.trim().replace(PIPE, '|'))
  return cells
}

function indentOf(spaces: string): number {
  return Math.min(MAX_BLOCK_INDENT, Math.floor(spaces.replace(/\t/g, '  ').length / 2))
}

function markWrapped(line: string): { text: string; mark: boolean } {
  const m = RE_MARK_LINE.exec(line)
  if (m) return { text: m[1], mark: true }
  return { text: line, mark: false }
}

/**
 * markdown → 块数组。规则与设计稿原型的 parseMarkdown 同构，另补两类取舍：
 * ####–###### 不当标题（保留原样进正文，避免降级丢信息）；``` 围栏整块保留为
 * code 块（菜单里没有它，但导入的 md 里常见，往返不能碎）。
 */
export function parseKbMarkdown(text: string): KbBlock[] {
  const out: KbBlock[] = []
  let para: string[] = []
  let paraMarks = 0
  let paraLines = 0
  /** 自上一个块结束以来是否见过空行（相邻列表块的紧邻性靠它还原） */
  let blankSince = true

  const isListFamily = (block: KbBlock | undefined): boolean =>
    !!block && (block.type === 'ul' || block.type === 'ol' || block.type === 'todo')

  const pushListBlock = (block: KbBlock): void => {
    if (isListFamily(out[out.length - 1]) && !blankSince) block.tight = true
    out.push(block)
    blankSince = false
  }

  const flushPara = (): void => {
    if (!para.length) return
    out.push({
      type: 'p',
      text: para.map(unescapeLead).join('\n'),
      mark: paraMarks === paraLines && paraMarks > 0,
    })
    para = []
    paraMarks = 0
    paraLines = 0
  }

  const lines = (text || '').replace(/\r\n?/g, '\n').split('\n')
  for (let i = 0; i < lines.length; i += 1) {
    const line = lines[i]
    const fence = RE_FENCE.exec(line)
    if (fence) {
      flushPara()
      const body: string[] = []
      i += 1
      while (i < lines.length && !RE_FENCE.test(lines[i])) {
        body.push(lines[i])
        i += 1
      }
      out.push({ type: 'code', lang: fence[1].trim(), text: body.join('\n') })
      blankSince = false
      continue
    }

    if (RE_MATH_FENCE.test(line)) {
      flushPara()
      const body: string[] = []
      i += 1
      while (i < lines.length && !RE_MATH_FENCE.test(lines[i])) {
        body.push(lines[i])
        i += 1
      }
      out.push({ type: 'math', text: body.join('\n') })
      blankSince = false
      continue
    }

    if (RE_HR.test(line)) {
      flushPara()
      out.push({ type: 'hr' })
      blankSince = false
      continue
    }

    // 表格：本行是管道行、下一行是分隔行（| --- | --- |）才算
    if (RE_TABLE_ROW.test(line) && i + 1 < lines.length && RE_TABLE_SEP.test(lines[i + 1])) {
      flushPara()
      const rows: string[][] = [splitCells(line)]
      i += 2
      while (i < lines.length && RE_TABLE_ROW.test(lines[i])) {
        rows.push(splitCells(lines[i]))
        i += 1
      }
      i -= 1
      out.push({ type: 'table', rows })
      blankSince = false
      continue
    }

    const dateMark = RE_DATE_MARK.exec(line)
    if (dateMark) {
      flushPara()
      out.push({ type: 'date', text: dateMark[1] })
      blankSince = false
      continue
    }

    const fileMark = RE_FILE_MARK.exec(line)
    if (fileMark) {
      flushPara()
      out.push({ type: 'file', text: fileMark[1] })
      blankSince = false
      continue
    }

    const linkLine = RE_LINK_LINE.exec(line)
    if (linkLine) {
      flushPara()
      out.push({ type: 'link', text: linkLine[1], href: linkLine[2] })
      blankSince = false
      continue
    }

    const heading = RE_HEADING.exec(line)
    if (heading) {
      flushPara()
      const m = markWrapped(heading[2])
      out.push({ type: `h${heading[1].length}` as KbBlockType, text: m.text, mark: m.mark })
      blankSince = false
      continue
    }

    const todo = RE_TODO.exec(line)
    if (todo) {
      flushPara()
      const last = out[out.length - 1]
      if (!last || last.type !== 'todo' || !last.items) {
        pushListBlock({ type: 'todo', items: [] })
      }
      const block = out[out.length - 1] as KbBlock & { items: KbListItem[] }
      const inner = markWrapped(todo[3])
      block.items.push({ text: inner.text, done: todo[2].toLowerCase() === 'x', indent: indentOf(todo[1]) })
      if (inner.mark) block.mark = true
      continue
    }

    const ul = RE_UL.exec(line)
    if (ul) {
      flushPara()
      const last = out[out.length - 1]
      if (!last || last.type !== 'ul' || !last.items) {
        pushListBlock({ type: 'ul', items: [] })
      }
      const block = out[out.length - 1] as Required<Pick<KbBlock, 'items'>>
      const inner = markWrapped(ul[2])
      block.items.push({ text: inner.text, done: false, indent: indentOf(ul[1]) })
      continue
    }

    const ol = RE_OL.exec(line)
    if (ol) {
      flushPara()
      const last = out[out.length - 1]
      if (!last || last.type !== 'ol' || !last.items) {
        pushListBlock({ type: 'ol', items: [] })
      }
      const block = out[out.length - 1] as Required<Pick<KbBlock, 'items'>>
      const inner = markWrapped(ol[2])
      block.items.push({ text: inner.text, done: false, indent: indentOf(ol[1]) })
      continue
    }

    const quote = RE_QUOTE.exec(line)
    if (quote) {
      flushPara()
      const last = out[out.length - 1]
      const inner = markWrapped(quote[1])
      if (last && last.type === 'quote' && typeof last.text === 'string') {
        last.text += `\n${inner.text}`
        last.mark = last.mark && inner.mark
      } else {
        out.push({ type: 'quote', text: inner.text, mark: inner.mark })
      }
      blankSince = false
      continue
    }

    if (!line.trim()) {
      flushPara()
      blankSince = true
      continue
    }

    const inner = markWrapped(line)
    para.push(inner.text)
    paraLines += 1
    if (inner.mark) paraMarks += 1
  }
  flushPara()

  if (!out.length) out.push({ type: 'p', text: '' })
  return out
}

function serializeTextBlock(block: KbBlock, lineOf: (line: string) => string): string {
  const lines = (block.text || '').split('\n')
  return lines
    .map((line) => (line.trim() ? lineOf(escapeLead(line)) : line))
    .join('\n')
}

/** 单行化：日期/文件/链接的载荷不允许换行，换行符与断记号的 `]` 都压掉 */
function squashText(text: string): string {
  return (text || '').replace(/\s*\n+\s*/g, ' ').replace(/\]/g, ')').trim()
}

/** 块数组 → markdown。标注块逐行 ==包裹；列表缩进 2 空格一档；块间空一行
 *  （原本就紧邻的列表块之间不凭空造空行 —— tight 是解析期记录的紧邻性）。 */
export function serializeKbBlocks(blocks: KbBlock[]): string {
  const parts: string[] = []
  for (let i = 0; i < blocks.length; i += 1) {
    const block = blocks[i]
    let part: string
    if (block.type === 'code') {
      part = `\`\`\`${block.lang || ''}\n${block.text || ''}\n\`\`\``
    } else if (block.type === 'math') {
      part = `$$\n${block.text || ''}\n$$`
    } else if (block.type === 'table') {
      const rows = block.rows && block.rows.length ? block.rows : [['', '']]
      const width = Math.max(...rows.map((r) => r.length), 1)
      const pad = (r: string[]): string[] => {
        const next = r.map((c) => (c || '').replace(/\n/g, ' ').replace(/\|/g, '\\|'))
        while (next.length < width) next.push('')
        return next
      }
      const head = pad(rows[0])
      const lineOf = (r: string[]): string => `| ${r.join(' | ')} |`
      const sep = `| ${Array.from({ length: width }, () => '---').join(' | ')} |`
      part = [lineOf(head), sep, ...rows.slice(1).map((r) => lineOf(pad(r)))].join('\n')
    } else if (block.type === 'hr') {
      part = '---'
    } else if (block.type === 'date') {
      part = `[[date:${squashText(block.text ?? '')}]]`
    } else if (block.type === 'file') {
      part = `[[file:${squashText(block.text ?? '')}]]`
    } else if (block.type === 'link') {
      part = `[${squashText(block.text ?? '')}](${(block.href || '').replace(/[)\s]/g, '')})`
    } else if (block.type === 'quote') {
      part = serializeTextBlock(block, (line) =>
        block.mark ? `> ==${line}==` : `> ${line}`)
    } else if (block.type === 'ul' || block.type === 'ol' || block.type === 'todo') {
      const items = block.items || []
      const rendered = items.map((item, j) => {
        const pad = '  '.repeat(Math.max(0, Math.min(MAX_BLOCK_INDENT, item.indent || 0)))
        if (block.type === 'ol') return `${pad}${j + 1}. ${item.text}`
        if (block.type === 'todo') return `${pad}- [${item.done ? 'x' : ' '}] ${item.text}`
        return `${pad}- ${item.text}`
      })
      part = rendered.join('\n')
    } else {
      const heading = block.type === 'h1' || block.type === 'h2' || block.type === 'h3'
        ? `${'#'.repeat(Number(block.type[1]))} `
        : ''
      const body = serializeTextBlock(block, (line) => line)
      const marked = body
        .split('\n')
        .map((line) => (line.trim() && block.mark ? `==${line}==` : line))
        .join('\n')
      part = heading + marked
    }
    const prev = blocks[i - 1]
    const tight = !!block.tight
      && i > 0
      && (prev.type === 'ul' || prev.type === 'ol' || prev.type === 'todo')
    parts.push(tight ? `\n${part}` : (i === 0 ? part : `\n\n${part}`))
  }
  return parts.join('')
}

/** 块的纯文本（字数统计 / AI 上下文用，不带任何语法记号） */
export function blockPlainText(block: KbBlock): string {
  if (block.type === 'table') {
    return (block.rows || []).map((r) => r.join(' ')).join('\n')
  }
  if (block.items) return block.items.map((i) => i.text).join('\n')
  return block.text || ''
}

/** 块转类型：列表 ⇄ 段落互转时文本按行拆/合（与原型 toType 同构） */
export function convertBlock(block: KbBlock, type: KbBlockType): KbBlock {
  const lines = blockPlainText(block).split('\n')
  const next: KbBlock = { type }
  if (type === 'ul' || type === 'ol' || type === 'todo') {
    next.items = lines.map((t) => ({ text: t, done: false, indent: 0 }))
  } else if (type === 'table') {
    next.rows = lines.map((t) => [t])
  } else if (type === 'link') {
    next.text = lines[0] || ''
    next.href = block.href || KB_INTERNAL_SCHEME
  } else {
    next.text = lines.join('\n')
  }
  for (const key of ['mark', 'align', 'color', 'bg', 'bgSoft', 'indent', 'href'] as const) {
    const value = block[key]
    if (value !== undefined) (next as unknown as Record<string, unknown>)[key] = value
  }
  return next
}

/** 新建一个空段落块 */
export function emptyParagraph(): KbBlock {
  return { type: 'p', text: '' }
}
