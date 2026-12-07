/**
 * 笺纸块的 DOM ⇄ 模型边界：模型 → innerHTML 片段、单个 DOM 元素 → 模型。
 * 从 KnowledgeBlocks 拆出来（文件行数门禁 ≤800），只做「形状翻译」，不含编辑行为。
 */
import type { KbAlign, KbBlock, KbBlockType, KbColorName } from '@/utils/kb-blocks'

export function esc(s: string): string {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
}

function attrsHtml(block: KbBlock): string {
  let s = ''
  if (block.mark) s += ' data-mark="1"'
  if (block.indent) s += ` data-indent="${block.indent}"`
  if (block.align && block.align !== 'left') s += ` data-align="${block.align}"`
  if (block.color) s += ` data-color="${block.color}"`
  if (block.bg) s += ` data-bg="${block.bg}" data-bg-soft="${block.bgSoft ? 1 : 0}"`
  return s
}

function listHtml(block: KbBlock): string {
  const items = block.items || []
  if (block.type === 'todo') {
    return `<ul class="todo"${attrsHtml(block)}>` + items.map((item) =>
      `<li data-done="${item.done ? 1 : 0}"${item.indent ? ` data-indent="${item.indent}"` : ''}>` +
      `<span class="box" contenteditable="false" role="checkbox" tabindex="0" aria-checked="${item.done}" aria-label="完成"></span>` +
      `<span class="txt">${esc(item.text) || '<br>'}</span></li>`,
    ).join('') + '</ul>'
  }
  const tag = block.type === 'ol' ? 'ol' : 'ul'
  return `<${tag}${attrsHtml(block)}>` + items.map((item) =>
    `<li${item.indent ? ` data-indent="${item.indent}"` : ''}>${esc(item.text) || '<br>'}</li>`,
  ).join('') + `</${tag}>`
}

/** 模型 → innerHTML 片段（ink 容器的直接子元素） */
export function blockHtml(block: KbBlock): string {
  const a = attrsHtml(block)
  const body = (t: string) => esc(t) || '<br>'
  if (block.type === 'h1') return `<h1${a}>${body(block.text || '')}</h1>`
  if (block.type === 'h2') return `<h2${a}>${body(block.text || '')}</h2>`
  if (block.type === 'h3') return `<h3${a}>${body(block.text || '')}</h3>`
  if (block.type === 'quote') return `<blockquote${a}>${body(block.text || '')}</blockquote>`
  if (block.type === 'code') return `<pre class="code"${a} data-lang="${esc(block.lang || '')}"><code>${body(block.text || '')}</code></pre>`
  if (block.type === 'math') return `<pre class="math"${a}><code>${body(block.text || '')}</code></pre>`
  if (block.type === 'hr') return `<hr${a}>`
  if (block.type === 'table') {
    const rows = block.rows && block.rows.length ? block.rows : [['', '']]
    return `<table${a}>` + rows.map((r) =>
      `<tr>${r.map((c) => `<td>${esc(c) || '<br>'}</td>`).join('')}</tr>`,
    ).join('') + '</table>'
  }
  if (block.type === 'date') return `<p data-kind="date"${a}>${body(block.text || '')}</p>`
  if (block.type === 'file') return `<p data-kind="file"${a}>${body(block.text || '')}</p>`
  if (block.type === 'link') {
    return `<p data-kind="link"${a} data-href="${esc(block.href || '')}">${body(block.text || '')}</p>`
  }
  if (block.type === 'ul' || block.type === 'ol' || block.type === 'todo') return listHtml(block)
  return `<p${a}>${body(block.text || '')}</p>`
}

function readAttrs(el: HTMLElement, block: KbBlock): KbBlock {
  if (el.dataset.mark === '1') block.mark = true
  if (el.dataset.indent) block.indent = Number(el.dataset.indent)
  if (el.dataset.align) block.align = el.dataset.align as KbAlign
  if (el.dataset.color) block.color = el.dataset.color as KbColorName
  if (el.dataset.bg) {
    block.bg = el.dataset.bg as KbColorName
    block.bgSoft = el.dataset.bgSoft === '1'
  }
  return block
}

/** 单个 DOM 元素 → 模型块；认不出的标签按正文处理 */
export function readBlockFromEl(el: HTMLElement, readText: (node: Node) => string): KbBlock {
  const tag = el.tagName
  let block: KbBlock
  if (tag === 'H1' || tag === 'H2' || tag === 'H3') {
    block = { type: tag.toLowerCase() as KbBlockType, text: readText(el) }
  } else if (tag === 'BLOCKQUOTE') {
    block = { type: 'quote', text: readText(el) }
  } else if (tag === 'PRE') {
    block = el.classList.contains('math')
      ? { type: 'math', text: readText(el.querySelector('code') || el) }
      : { type: 'code', text: readText(el.querySelector('code') || el), lang: el.dataset.lang || '' }
  } else if (tag === 'TABLE') {
    const table = el as HTMLTableElement
    block = {
      type: 'table',
      rows: Array.from(table.rows).map((tr) => Array.from(tr.cells).map((td) => readText(td))),
    }
  } else if (tag === 'HR') {
    block = { type: 'hr' }
  } else if (tag === 'UL' && el.classList.contains('todo')) {
    block = {
      type: 'todo',
      items: Array.from(el.children).map((li) => {
        const txt = readText(li.querySelector('.txt') || li)
        return { text: txt, done: (li as HTMLElement).dataset.done === '1', indent: 0 }
      }),
    }
  } else if (tag === 'UL' || tag === 'OL') {
    block = {
      type: tag.toLowerCase() as KbBlockType,
      items: Array.from(el.children).map((li) => {
        const pad = (li as HTMLElement).dataset.indent
        return { text: readText(li), done: false, indent: pad ? Number(pad) : 0 }
      }),
    }
  } else {
    const kind = (el as HTMLElement).dataset.kind
    if (kind === 'date') block = { type: 'date', text: readText(el) }
    else if (kind === 'file') block = { type: 'file', text: readText(el) }
    else if (kind === 'link') block = { type: 'link', text: readText(el), href: (el as HTMLElement).dataset.href || '' }
    else block = { type: 'p', text: readText(el) }
  }
  return readAttrs(el, block)
}

/** 块内纯文本偏移 → (文本节点, 节点内偏移)；落在非文本节点（复选框等）时尽力前移 */
export function textOffsetToPosition(root: Node, offset: number): { node: Node; offset: number } | null {
  let left = offset
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT)
  let node: Node | null = walker.nextNode()
  while (node) {
    if (node.nodeType === Node.TEXT_NODE) {
      const len = (node.nodeValue || '').length
      if (left <= len) return { node, offset: Math.max(0, left) }
      left -= len
    } else if ((node as Element).nodeName === 'BR') {
      left -= 1
      if (left < 0) return { node, offset: 0 }
    }
    node = walker.nextNode()
  }
  return null
}

/** 光标在块内的纯文本偏移 */
export function caretOffsetIn(root: HTMLElement): number {
  const sel = window.getSelection()
  if (!sel || !sel.rangeCount) return 0
  const probe = sel.getRangeAt(0).cloneRange()
  probe.selectNodeContents(root)
  probe.setEnd(sel.getRangeAt(0).startContainer, sel.getRangeAt(0).startOffset)
  return probe.toString().replace(/\n+$/, '').length
}

/** 光标是否压在块首（collapsed 且前面没有任何可见字符） */
export function caretAtStart(el: HTMLElement): boolean {
  const sel = window.getSelection()
  if (!sel || !sel.rangeCount) return false
  const cur = sel.getRangeAt(0)
  if (!cur.collapsed) return false
  const probe = cur.cloneRange()
  probe.selectNodeContents(el)
  probe.setEnd(cur.startContainer, cur.startOffset)
  return probe.toString().replace(/\n+$/, '').length === 0
}
