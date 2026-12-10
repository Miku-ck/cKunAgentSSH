<template>
  <div ref="rootRef" class="kbk">
    <div class="kbk-handles">
      <button
        v-for="(h, i) in handles"
        :key="`${renderKey}-${i}`"
        type="button"
        class="handle"
        :class="{
          'is-current': h.current,
          'has-menu': menuOpen && menuIndex === i,
          'is-hover': hoverIndex === i,
        }"
        :style="{ top: `${h.top}px`, height: `${h.height}px` }"
        :aria-label="`第 ${i + 1} 段操作`"
        aria-haspopup="menu"
        :aria-expanded="menuOpen && menuIndex === i"
        @mouseenter="hoverIndex = i"
        @click.stop="openMenu(i)"
      >
        <span v-if="h.badge.kind === 'icon'" class="bic" v-html="h.badge.value"></span>
        <span v-else class="badge-text">{{ h.badge.value }}</span>
      </button>
    </div>

    <div
      ref="inkRef"
      class="kbk-ink"
      contenteditable="true"
      spellcheck="false"
      role="textbox"
      aria-multiline="true"
      aria-label="正文"
      :data-placeholder="placeholder"
      v-html="html"
      @input="onInput"
      @keydown="onKeydown"
      @paste="onPaste"
      @click="onInkClick"
      @mouseover="onInkOver"
      @mouseleave="hoverIndex = -1"
    ></div>

    <KnowledgeBlockMenu
      v-if="menuOpen && menuState"
      :state="menuState"
      :docs="props.docs ?? []"
      :style="menuPos"
      @type-change="onTypeChange"
      @mark-toggle="onMarkToggle"
      @indent="onIndent"
      @align="onAlign"
      @color="onColor"
      @bg="onBg"
      @color-reset="onColorReset"
      @ai="onAi"
      @copy="onCopy"
      @cut="onCut"
      @delete="onDelete"
      @add="onAdd"
      @layout="positionMenu"
      @close="closeMenu"
    />
  </div>
</template>

<script setup lang="ts">
/**
 * 笺纸块级编辑器（设计稿「段落手柄 + 悬浮菜单」的落地）：
 * 每段左侧手柄点开悬浮菜单；DOM 是编辑期的事实源，输入只同步模型不重绘
 * （重绘会丢光标），结构类动作（转类型/增删块/AI 插入）走「改模型 → 重绘 → 放回光标」。
 * 存盘格式仍是 markdown（serializeKbBlocks），后端切片/检索零影响。
 *
 * 取舍：撤销栈只覆盖纯输入（浏览器原生），结构动作后的 Ctrl+Z 不可用 ——
 * 与设计稿原型一致，先不引入自管 undo 栈。
 */
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  blockPlainText,
  convertBlock,
  emptyParagraph,
  KB_INTERNAL_SCHEME,
  MAX_BLOCK_INDENT,
  parseKbMarkdown,
  serializeKbBlocks,
  type KbAlign,
  type KbBlock,
  type KbBlockType,
  type KbColorName,
} from '@/utils/kb-blocks'
import {
  caretAtStart,
  caretOffsetIn,
  readBlockFromEl,
  textOffsetToPosition,
} from './kb-blocks-dom'
import { blockHtmlWithEntities } from './kb-entity-chips'
import type { KgDocEntity } from '@/api/knowledge-graph'
import { handleBadge, type KbBadgeSpec } from './kb-icons'
import { logWarn } from '@/utils/logger'
import { useConfirm } from '@/composables/useConfirm'
import KnowledgeBlockMenu, { type KbMenuState } from './KnowledgeBlockMenu.vue'

const props = defineProps<{
  docId: string
  /** 初始 markdown（只在 docId 切换时被消费，后续编辑以编辑器为事实源） */
  content: string
  /** 内部链接候选（库内文档标题），透传给「在下方添加 ▸ 内部链接」面板 */
  docs?: { id: string; title: string }[]
  /** 本文提到的实体：加载后正文中的 surface 会变成可点 chip */
  entities?: KgDocEntity[]
}>()

const emit = defineEmits<{
  'update:content': [md: string]
  'ai-continue': [text: string, index: number]
  /** 点正文里的实体 chip → 跳图谱并选中 */
  entity: [id: string]
  /** 滚动/编辑时回报当前视口顶部压着的小节序号（heading 列表里的第几个，-1 = 无） */
  'active-heading': [index: number]
  save: []
}>()

const inkRef = ref<HTMLElement | null>(null)
const rootRef = ref<HTMLElement | null>(null)
const html = ref('')
const renderKey = ref(0)
const blocks = ref<KbBlock[]>([])
const handles = ref<{ top: number; height: number; current: boolean; badge: KbBadgeSpec }[]>([])
const placeholder = '写下第一个想法，或点段落左侧的手柄选格式。'

const menuOpen = ref(false)
const menuIndex = ref(-1)
const { confirm } = useConfirm()
const menuPos = ref<Record<string, string>>({})
/** 鼠标当前悬在哪个块上：手柄只亮这一枚，不整列弹出 */
const hoverIndex = ref(-1)

/** ink 上的 mouseover 委托：把 target 折算成块序号（手柄覆盖层的索引基准是 blockEls） */
function onInkOver(e: MouseEvent): void {
  const ink = inkRef.value
  if (!ink) return
  let node: Node | null = e.target as Node
  while (node && node.parentNode !== ink) node = node.parentNode
  if (!node) return
  const els = blockEls()
  const idx = els.findIndex((el) => el === node)
  hoverIndex.value = idx
}

let pendingCaret: { index: number; offset?: number; li?: number } | null = null
let handleRaf = 0
let observer: MutationObserver | null = null

const menuState = ref<KbMenuState | null>(null)

// ── DOM → 模型（readText 是本文件的光标/文本基础设施；形状翻译在 kb-blocks-dom）──

function readText(el: Node): string {
  let out = ''
  const walk = (node: Node, isFirst: boolean): void => {
    if (node.nodeType === Node.TEXT_NODE) {
      out += node.nodeValue || ''
      return
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return
    const name = (node as Element).nodeName
    if (name === 'BR') {
      out += '\n'
      return
    }
    const kids = node.childNodes
    const isBlockChild = /^(LI|P|H1|H2|H3|BLOCKQUOTE|DIV|PRE|TD)$/.test(name)
    for (let i = 0; i < kids.length; i += 1) {
      if (isBlockChild && !isFirst && i === 0) out += '\n'
      walk(kids[i], true)
    }
  }
  walk(el, true)
  return out.replace(/\n+$/, '')
}

/** 只取类型（手柄徽章用），不读文本 */
function typeOfEl(el: HTMLElement): KbBlockType {
  return readBlockFromEl(el, () => '').type
}

function blockEls(): HTMLElement[] {
  const ink = inkRef.value
  if (!ink) return []
  return Array.from(ink.children).filter(
    (el): el is HTMLElement => el instanceof HTMLElement && !(el as HTMLElement).classList.contains('is-draft'),
  )
}

function readBlocksFromDom(): KbBlock[] {
  const out: KbBlock[] = []
  for (const el of blockEls()) {
    out.push(readBlockFromEl(el, readText))
  }
  if (!out.length) out.push(emptyParagraph())
  return out
}

// ── 模型 → DOM ──

function rerender(): void {
  html.value = blocks.value.map((b) => blockHtmlWithEntities(b, props.entities ?? [])).join('')
  renderKey.value += 1
  nextTick(() => {
    if (pendingCaret) {
      placeCaretInBlock(pendingCaret.index, pendingCaret.offset)
      pendingCaret = null
    }
    scheduleHandles()
    scheduleHeading()
  })
}

function syncOut(): void {
  emit('update:content', serializeKbBlocks(blocks.value))
}

// ── 光标 ──

function currentBlockEl(): HTMLElement | null {
  const sel = window.getSelection()
  const ink = inkRef.value
  if (!sel || !sel.rangeCount || !ink || !ink.contains(sel.anchorNode)) return null
  let node: Node | null = sel.anchorNode
  if (node && node.nodeType === Node.TEXT_NODE) node = node.parentElement
  while (node && node.parentElement && node.parentElement !== ink) node = node.parentElement
  return node instanceof HTMLElement && node !== ink ? node : null
}

function blockIndexOf(el: HTMLElement): number {
  return blockEls().indexOf(el)
}

function placeCaretInBlock(index: number, offset = -1, liIndex = -1): void {
  const el = blockEls()[Math.max(0, Math.min(index, blockEls().length - 1))]
  if (!el) return
  let target: Element = el
  if (/^(UL|OL)$/.test(el.tagName)) {
    const li = liIndex >= 0 ? el.children[liIndex] : el.firstElementChild
    target = li || el
  }
  if (offset >= 0) {
    const pos = textOffsetToPosition(target, offset)
    if (pos) {
      const sel = window.getSelection()
      const range = document.createRange()
      range.setStart(pos.node, pos.offset)
      range.collapse(true)
      sel?.removeAllRanges()
      sel?.addRange(range)
      return
    }
  }
  const range = document.createRange()
  range.selectNodeContents(target)
  range.collapse(false)
  const sel = window.getSelection()
  sel?.removeAllRanges()
  sel?.addRange(range)
}

function currentListItem(): { li: HTMLElement; index: number } | null {
  const sel = window.getSelection()
  const ink = inkRef.value
  if (!sel || !sel.rangeCount || !ink || !ink.contains(sel.anchorNode)) return null
  let node: Node | null = sel.anchorNode
  if (node && node.nodeType === Node.TEXT_NODE) node = node.parentElement
  while (node && node.parentElement && !(node instanceof HTMLElement && /^(LI)$/.test(node.nodeName))) {
    node = node.parentElement
    if (node === ink) return null
  }
  const li = node instanceof HTMLElement ? node : null
  if (!li || !li.parentElement) return null
  return { li, index: Array.from(li.parentElement.children).indexOf(li) }
}

// ── 手柄 ──

function layoutHandles(): void {
  const ink = inkRef.value
  if (!ink) return
  ink.classList.toggle('is-blank', readText(ink).trim() === '')
  const cur = currentBlockEl()
  handles.value = blockEls().map((el) => ({
    top: el.offsetTop,
    height: Math.max(el.offsetHeight, 34),
    current: el === cur,
    badge: handleBadge(typeOfEl(el)),
  }))
}

function scheduleHandles(): void {
  cancelAnimationFrame(handleRaf)
  handleRaf = requestAnimationFrame(layoutHandles)
}

// ── 悬浮菜单 ──

function openMenu(index: number): void {
  const list = blockEls()
  if (index < 0 || index >= list.length) return
  // 打开前以 DOM 现状为准同步一次模型（手柄可能落后于刚结束的输入）
  blocks.value = readBlocksFromDom()
  menuIndex.value = index
  const block = blocks.value[index]
  menuState.value = {
    type: block.type,
    mark: !!block.mark,
    align: block.align || 'left',
    color: block.color || '',
    bg: block.bg || '',
    bgSoft: !!block.bgSoft,
  }
  menuOpen.value = true
  nextTick(positionMenu)
}

function positionMenu(): void {
  const anchor = rootRef.value?.querySelectorAll<HTMLElement>('.kbk-handles .handle')[menuIndex.value]
  if (!anchor) {
    closeMenu()
    return
  }
  const rect = anchor.getBoundingClientRect()
  // 子面板展开后菜单变宽，按实测宽度定位（贴右缘时整体翻到左边）
  const menu = rootRef.value?.querySelector<HTMLElement>('.kbm')
  const width = menu?.offsetWidth || 208
  const left = rect.right + 8 + width > window.innerWidth - 8
    ? Math.max(8, rect.left - width - 8)
    : rect.right + 8
  menuPos.value = {
    position: 'fixed',
    left: `${left}px`,
    top: `${Math.max(8, Math.min(rect.top, window.innerHeight - 320))}px`,
    'z-index': 'var(--z-menu-top)',
  }
}

function closeMenu(): void {
  menuOpen.value = false
  menuIndex.value = -1
  menuState.value = null
}

function withBlock(fn: (block: KbBlock, index: number) => void): void {
  const i = menuIndex.value
  if (i < 0 || i >= blocks.value.length) {
    closeMenu()
    return
  }
  fn(blocks.value[i], i)
  closeMenu()
  rerender()
  syncOut()
}

function onTypeChange(type: KbBlockType): void {
  withBlock((block) => {
    Object.assign(block, convertBlock(block, type))
  })
}

function onMarkToggle(): void {
  withBlock((block) => {
    block.mark = !block.mark
  })
}

function onIndent(dir: 'more' | 'less'): void {
  withBlock((block) => {
    const delta = dir === 'more' ? 1 : -1
    if (block.items) {
      for (const item of block.items) {
        item.indent = Math.max(0, Math.min(MAX_BLOCK_INDENT, (item.indent || 0) + delta))
      }
    } else {
      block.indent = Math.max(0, Math.min(MAX_BLOCK_INDENT, (block.indent || 0) + delta))
    }
  })
}

function onAlign(value: KbAlign): void {
  withBlock((block) => { block.align = value })
}

function onColor(value: '' | KbColorName): void {
  withBlock((block) => {
    if (value) block.color = value
    else delete block.color
  })
}

function onBg(value: '' | KbColorName, soft: boolean): void {
  withBlock((block) => {
    if (value) {
      block.bg = value
      block.bgSoft = soft
    } else {
      delete block.bg
      delete block.bgSoft
    }
  })
}

/** 「恢复默认」：清掉字色 / 背景 / 标注，对齐与缩进保留 */
function onColorReset(): void {
  withBlock((block) => {
    delete block.color
    delete block.bg
    delete block.bgSoft
    delete block.mark
  })
}

function onAi(): void {
  const i = menuIndex.value
  const text = i >= 0 && blocks.value[i] ? blockPlainText(blocks.value[i]).trim() : ''
  closeMenu()
  if (text) emit('ai-continue', text, i)
}

function copyText(text: string): void {
  if (navigator.clipboard?.writeText) {
    navigator.clipboard.writeText(text).catch((err) => logWarn('kbk.copy', 'clipboard failed', err))
    return
  }
  logWarn('kbk.copy', 'clipboard API unavailable, copy skipped')
}

function onCopy(): void {
  withBlock((block) => copyText(blockPlainText(block)))
}

function onCut(): void {
  withBlock((block, i) => {
    copyText(blockPlainText(block))
    removeBlockAt(i)
  })
}

/** 删除不可撤销（本页没有 undo 栈），先问一声再删 */
async function onDelete(): Promise<void> {
  const ok = await confirm({ title: '删除段落', message: '删除后无法恢复。确定删除这个段落吗？', confirmText: '删除', danger: true })
  if (!ok) return
  withBlock((_block, i) => removeBlockAt(i))
}

/** 「在下方添加」：基础类型 + 扩展块（表格/公式/日期/文件/链接/表情） */
function onAdd(kind: string, payload?: string): void {
  const i = menuIndex.value
  closeMenu()
  if (i < 0 || i >= blocks.value.length) return
  if (kind === 'emoji') {
    insertEmoji(payload || '', i)
    return
  }
  let fresh: KbBlock | null = null
  if (kind === 'table') {
    fresh = { type: 'table', rows: [['', ''], ['', '']] }
  } else if (kind === 'link-ext') {
    fresh = { type: 'link', text: 'https://', href: 'https://' }
  } else if (kind === 'link-int') {
    const doc = props.docs?.find((d) => d.id === payload)
    if (!doc) return
    fresh = { type: 'link', text: doc.title, href: `${KB_INTERNAL_SCHEME}${doc.id}` }
  } else {
    const type = kind as KbBlockType
    if (type === 'date') fresh = { type: 'date', text: formatNow() }
    else if (type === 'file') fresh = { type: 'file', text: '附件名称' }
    else fresh = convertBlock(emptyParagraph(), type)
  }
  if (!fresh) return
  blocks.value.splice(i + 1, 0, fresh)
  pendingCaret = { index: i + 1 }
  rerender()
  syncOut()
  scheduleHandles()
}

/** 表情插进当前块的文字尾部（列表追加到末条；表格/分隔线退化为在下方补一段） */
function insertEmoji(char: string, i: number): void {
  const block = blocks.value[i]
  if (!block) return
  if (block.type === 'table' || block.type === 'hr') {
    blocks.value.splice(i + 1, 0, { type: 'p', text: char })
    pendingCaret = { index: i + 1 }
  } else if (block.items?.length) {
    block.items[block.items.length - 1].text += char
    pendingCaret = { index: i }
  } else {
    block.text = (block.text || '') + char
    pendingCaret = { index: i, offset: (block.text || '').length }
  }
  rerender()
  syncOut()
  scheduleHandles()
}

function formatNow(): string {
  const d = new Date()
  const pad = (n: number): string => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function removeBlockAt(i: number): void {
  if (blocks.value.length <= 1) {
    blocks.value.splice(0, blocks.value.length, emptyParagraph())
  } else {
    blocks.value.splice(i, 1)
  }
  pendingCaret = { index: Math.max(0, i - 1) }
}

// ── 编辑行为 ──

function onInput(): void {
  blocks.value = readBlocksFromDom()
  syncOut()
  scheduleHandles()
}

function splitAtCaret(): void {
  const el = currentBlockEl()
  if (!el) return
  const i = blockIndexOf(el)
  if (i < 0) return
  const block = blocks.value[i]
  // 表格是原子块（单元格内回车不分裂整块）；公式与代码围栏同理
  if (block.type === 'code' || block.type === 'math' || block.type === 'table') return

  if (block.items) {
    const li = currentListItem()
    if (!li) return
    const offset = caretOffsetIn(li.li)
    const item = block.items[li.index]
    if (!item) return
    const before = item.text.slice(0, offset)
    const after = item.text.slice(offset)
    if (!item.text.trim()) {
      // 空条目回车 = 退出列表
      const next = convertBlock(block, 'p')
      next.text = ''
      blocks.value[i] = next
      pendingCaret = { index: i, offset: 0 }
    } else {
      item.text = before
      const rest = { text: after, done: false, indent: item.indent }
      block.items?.splice(li.index + 1, 0, rest)
      pendingCaret = { index: i, offset: 0, li: li.index + 1 }
    }
    rerender()
    syncOut()
    scheduleHandles()
    return
  }

  const text = block.text || ''
  const offset = Math.min(caretOffsetIn(el), text.length)
  const before = text.slice(0, offset)
  const after = text.slice(offset)
  block.text = before
  // 标题裂出的下半段按正文处理（设计稿同构）；链接块裂出后 href 跟着走
  const nextType: KbBlockType = /^h[123]$/.test(block.type) ? 'p' : block.type
  const fresh: KbBlock = { type: nextType, text: after }
  if (nextType === 'link') fresh.href = block.href
  blocks.value.splice(i + 1, 0, fresh)
  pendingCaret = { index: i + 1, offset: 0 }
  rerender()
  syncOut()
  scheduleHandles()
}

function backspaceAtStart(): void {
  const el = currentBlockEl()
  if (!el) return
  const i = blockIndexOf(el)
  if (i < 0) return
  const block = blocks.value[i]

  if (block.items) {
    const li = currentListItem()
    if (li && !caretAtStart(li.li)) return
    const item = li ? block.items[li.index] : undefined
    if (li && item && item.indent > 0) {
      item.indent -= 1
      pendingCaret = { index: i, offset: 0, li: li.index }
      rerender()
      syncOut()
      scheduleHandles()
      return
    }
    if (li && item && item.text) return
    if (li) {
      if (block.items && block.items.length <= 1) {
        blocks.value[i] = convertBlock(block, 'p')
        blocks.value[i].text = ''
      } else {
        block.items?.splice(li.index, 1)
      }
      pendingCaret = { index: i, offset: Math.max(0, blockPlainText(blocks.value[i]).length) }
      rerender()
      syncOut()
      scheduleHandles()
    }
    return
  }

  if (!caretAtStart(el)) return

  if ((block.text || '') === '') {
    if (i === 0) return
    removeBlockAt(i)
    rerender()
    syncOut()
    scheduleHandles()
    return
  }
  if (i === 0) return
  const prev = blocks.value[i - 1]
  if (prev.type === 'p' && !prev.items) {
    prev.text = `${prev.text || ''}\n${block.text || ''}`
    removeBlockAt(i)
  } else {
    pendingCaret = { index: i - 1 }
  }
  rerender()
  syncOut()
  scheduleHandles()
}

function onKeydown(e: KeyboardEvent): void {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
    e.preventDefault()
    emit('save')
    return
  }
  if (menuOpen.value && e.key !== 'Escape') {
    closeMenu()
  }
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    splitAtCaret()
    return
  }
  if (e.key === 'Backspace') {
    backspaceAtStart()
  }
}

function onPaste(e: ClipboardEvent): void {
  const text = e.clipboardData?.getData('text/plain')
  if (text === undefined || text === null) return
  e.preventDefault()
  document.execCommand('insertText', false, text)
  onInput()
}

/** 待办复选框是 contenteditable=false 的独立控件，点它切 done 而不是动光标 */
function onInkClick(e: MouseEvent): void {
  const target = e.target instanceof Element ? e.target : null
  // 实体 chip 是 contenteditable=false 的原子节点：点它只跳图谱，不动光标
  const ent = target?.closest<HTMLElement>('.kbk-ent')
  if (ent) {
    e.preventDefault()
    const id = ent.dataset.ent
    if (id) emit('entity', id)
    return
  }
  const box = target?.closest<HTMLElement>('.box')
  if (!box) return
  const li = box.closest('li')
  const ink = inkRef.value
  if (!li || !ink) return
  const block = blocks.value.find((b) => b.type === 'todo')
  if (!block || !block.items) return
  const list = Array.from(ink.querySelectorAll('ul.todo > li'))
  const idx = list.indexOf(li)
  if (idx >= 0 && block.items[idx]) {
    block.items[idx].done = !block.items[idx].done
    rerender()
    syncOut()
    scheduleHandles()
  }
}

// ── 对外 API ──

function insertBelow(index: number, text: string): void {
  const i = Math.max(0, Math.min(index, blocks.value.length - 1))
  blocks.value.splice(i + 1, 0, { type: 'p', text })
  pendingCaret = { index: i + 1 }
  rerender()
  syncOut()
}

/** 命中切片定位：找到内容匹配的块，整块高亮并滚到跟前 */
function highlightChunkText(chunkText: string): void {
  const needle = chunkText.trim().slice(0, 120)
  if (!needle) return
  const target = blocks.value.findIndex(
    (b) => blockPlainText(b).replace(/\s+/g, '').includes(needle.replace(/\s+/g, '')),
  )
  if (target < 0) return
  nextTick(() => {
    const el = blockEls()[target]
    if (!el) return
    el.classList.add('is-hl')
    el.scrollIntoView({ block: 'center', behavior: 'smooth' })
    window.setTimeout(() => el.classList.remove('is-hl'), 2400)
  })
}

// ── 小节大纲联动 ──

function headingEls(): HTMLElement[] {
  return blockEls().filter((el) => /^H[123]$/.test(el.tagName))
}

/** 大纲点击 → 滚到第 n 个小节 */
function scrollToHeading(n: number): void {
  const els = headingEls()
  if (!els.length) return
  els[Math.max(0, Math.min(n, els.length - 1))].scrollIntoView({ block: 'start', behavior: 'smooth' })
}

let activeHeadingIdx = -2
let headingRaf = 0

/** 视口顶部压着哪个小节（只在小节序号变化时 emit） */
function emitActiveHeading(): void {
  const els = headingEls()
  let active = -1
  for (let i = 0; i < els.length; i += 1) {
    if (els[i].getBoundingClientRect().top <= 160) active = i
  }
  if (active === activeHeadingIdx) return
  activeHeadingIdx = active
  emit('active-heading', active)
}

function scheduleHeading(): void {
  cancelAnimationFrame(headingRaf)
  headingRaf = requestAnimationFrame(emitActiveHeading)
}

// ── 生命周期 ──

/** 外部数据重建块；编辑 emit 只改父组件 content（非 contentSeed），不成环。
 *  正文异步加载：挂载时 docId 就绪但 content 为空，加载完成后才到达。 */
function rebuildFromProps(): void { closeMenu(); blocks.value = parseKbMarkdown(props.content); activeHeadingIdx = -2; rerender() }

watch(() => [props.docId, props.content] as const, ([id]) => { if (id) rebuildFromProps() }, { immediate: true })

/** 实体列表晚于文档到达时补一次装饰（引用不变，编辑中的输入不会触发） */
watch(() => props.entities, () => { rerender() })

onMounted(() => {
  observer = new MutationObserver(scheduleHandles)
  if (inkRef.value) observer.observe(inkRef.value, { childList: true, subtree: true, characterData: true })
  window.addEventListener('resize', onWindowChange)
  window.addEventListener('scroll', onWindowChange, true)
  // 光标移动不改 DOM（MutationObserver 看不见），current 手柄要跟着光标走
  document.addEventListener('selectionchange', onSelectionChange)
  scheduleHandles()
})

function onSelectionChange(): void {
  scheduleHandles()
}

function onWindowChange(): void {
  if (menuOpen.value) positionMenu()
  scheduleHeading()
}

onBeforeUnmount(() => {
  cancelAnimationFrame(handleRaf)
  cancelAnimationFrame(headingRaf)
  observer?.disconnect()
  observer = null
  window.removeEventListener('resize', onWindowChange)
  window.removeEventListener('scroll', onWindowChange, true)
  document.removeEventListener('selectionchange', onSelectionChange)
})

defineExpose({
  insertBelow,
  highlightChunkText,
  scrollToHeading,
  getMarkdown: () => serializeKbBlocks(blocks.value),
})
</script>

<style scoped src="./knowledge-blocks.css"></style>
