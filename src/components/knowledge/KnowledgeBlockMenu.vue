<template>
  <div
    class="kbm"
    role="menu"
    aria-label="段落操作"
    @keydown="onKeydown"
    @click.stop
  >
    <div class="pane">
      <div class="grid" role="group" aria-label="段落格式">
        <button type="button" role="menuitemradio" :aria-checked="state.type === 'p'" class="grid-btn text-btn" aria-label="正文" title="正文" @click="emit('type-change', 'p')">T</button>
        <button type="button" role="menuitemradio" :aria-checked="state.type === 'h1'" class="grid-btn text-btn" aria-label="一级标题" title="一级标题" @click="emit('type-change', 'h1')">H1</button>
        <button type="button" role="menuitemradio" :aria-checked="state.type === 'h2'" class="grid-btn text-btn" aria-label="二级标题" title="二级标题" @click="emit('type-change', 'h2')">H2</button>
        <button type="button" role="menuitemradio" :aria-checked="state.type === 'h3'" class="grid-btn text-btn" aria-label="三级标题" title="三级标题" @click="emit('type-change', 'h3')">H3</button>
        <button type="button" role="menuitemradio" :aria-checked="state.type === 'ul'" class="grid-btn" aria-label="无序列表" title="无序列表" @click="emit('type-change', 'ul')"><span class="ic" v-html="IC.ul"></span></button>
        <button type="button" role="menuitemradio" :aria-checked="state.type === 'ol'" class="grid-btn" aria-label="有序列表" title="有序列表" @click="emit('type-change', 'ol')"><span class="ic" v-html="IC.ol"></span></button>
        <button type="button" role="menuitemradio" :aria-checked="state.type === 'todo'" class="grid-btn" aria-label="待办" title="待办" @click="emit('type-change', 'todo')"><span class="ic" v-html="IC.todo"></span></button>
        <button type="button" role="menuitemradio" :aria-checked="state.type === 'code'" class="grid-btn text-btn" aria-label="代码" title="代码" @click="emit('type-change', 'code')">{}</button>
        <button type="button" role="menuitemradio" :aria-checked="state.type === 'quote'" class="grid-btn" aria-label="引用" title="引用" @click="emit('type-change', 'quote')"><span class="ic" v-html="IC.quote"></span></button>
        <button type="button" role="menuitemradio" :aria-checked="state.type === 'hr'" class="grid-btn" aria-label="分隔线" title="分隔线" @click="emit('type-change', 'hr')"><span class="ic" v-html="IC.hr"></span></button>
      </div>

      <div class="sep" aria-hidden="true"></div>
      <button type="button" role="menuitem" class="row" aria-haspopup="menu" :aria-expanded="view === 'align'" @click="toggle('align')">
        <span class="ic" v-html="IC.indent"></span><span class="label">缩进和对齐</span><span class="trail ic" v-html="IC.chev"></span>
      </button>
      <button type="button" role="menuitem" class="row" aria-haspopup="menu" :aria-expanded="view === 'color'" @click="toggle('color')">
        <span class="ic" v-html="IC.color"></span><span class="label">颜色</span><span class="trail ic" v-html="IC.chev"></span>
      </button>
      <button type="button" role="menuitem" class="row" :aria-pressed="state.mark" @click="emit('mark-toggle')">
        <span class="ic" v-html="IC.mark"></span><span class="label">标注</span><span class="trail ic" v-html="state.mark ? IC.check : ''"></span>
      </button>

      <div class="sep" aria-hidden="true"></div>
      <button type="button" role="menuitem" class="row ai" @click="emit('ai')">
        <span class="ic" v-html="IC.ai"></span><span class="label">AI 续写这一段</span>
      </button>

      <div class="sep" aria-hidden="true"></div>
      <button type="button" role="menuitem" class="row" @click="emit('copy')">
        <span class="ic" v-html="IC.copy"></span><span class="label">复制</span>
      </button>
      <button type="button" role="menuitem" class="row" @click="emit('cut')">
        <span class="ic" v-html="IC.cut"></span><span class="label">剪切</span>
      </button>
      <button type="button" role="menuitem" class="row danger" @click="emit('delete')">
        <span class="ic" v-html="IC.trash"></span><span class="label">删除</span>
      </button>

      <div class="sep" aria-hidden="true"></div>
      <button type="button" role="menuitem" class="row" aria-haspopup="menu" :aria-expanded="view === 'add'" @click="toggle('add')">
        <span class="ic" v-html="IC.add"></span><span class="label">在下方添加</span><span class="trail ic" v-html="IC.chev"></span>
      </button>
    </div>

    <!-- 子面板：参考稿形态，右侧并排弹出（贴边时 positionMenu 整体翻转） -->
    <div v-if="view === 'align'" class="pane side">
      <button type="button" role="menuitemradio" :aria-checked="state.align === 'left'" class="row" @click="emit('align', 'left')">
        <span class="ic" v-html="IC.alignL"></span><span class="label">左对齐</span><span class="trail ic" v-html="state.align === 'left' ? IC.check : ''"></span>
      </button>
      <button type="button" role="menuitemradio" :aria-checked="state.align === 'center'" class="row" @click="emit('align', 'center')">
        <span class="ic" v-html="IC.alignC"></span><span class="label">居中对齐</span><span class="trail ic" v-html="state.align === 'center' ? IC.check : ''"></span>
      </button>
      <button type="button" role="menuitemradio" :aria-checked="state.align === 'right'" class="row" @click="emit('align', 'right')">
        <span class="ic" v-html="IC.alignR"></span><span class="label">右对齐</span><span class="trail ic" v-html="state.align === 'right' ? IC.check : ''"></span>
      </button>
      <div class="sep" aria-hidden="true"></div>
      <button type="button" role="menuitem" class="row" @click="emit('indent', 'more')">
        <span class="ic" v-html="IC.more"></span><span class="label">增加缩进</span>
      </button>
      <button type="button" role="menuitem" class="row" @click="emit('indent', 'less')">
        <span class="ic" v-html="IC.less"></span><span class="label">减少缩进</span>
      </button>
    </div>

    <div v-else-if="view === 'color'" class="pane side wide">
      <p class="side-title">字体颜色</p>
      <div class="palette" role="group" aria-label="字体颜色">
        <button
          type="button"
          role="menuitemradio"
          :aria-checked="!state.color"
          class="a-btn"
          :style="{ color: 'var(--text-primary)' }"
          aria-label="墨色（默认）"
          @click="emit('color', '')"
        >A</button>
        <button
          v-for="c in COLOR_NAMES"
          :key="`fc-${c}`"
          type="button"
          role="menuitemradio"
          :aria-checked="state.color === c"
          class="a-btn"
          :style="{ color: KB_COLOR_VARS[c] }"
          :aria-label="colorLabel(c)"
          @click="emit('color', c)"
        >A</button>
      </div>

      <p class="side-title">背景颜色</p>
      <div class="palette" role="group" aria-label="背景颜色">
        <button
          type="button"
          role="menuitemradio"
          :aria-checked="!state.bg"
          class="bg-btn none"
          aria-label="无背景"
          @click="emit('bg', '', false)"
        ></button>
        <button
          v-for="c in COLOR_NAMES"
          :key="`bg-soft-${c}`"
          type="button"
          role="menuitemradio"
          :aria-checked="state.bg === c && state.bgSoft"
          class="bg-btn"
          :style="{ background: bgMix(c, true) }"
          :aria-label="`浅底 ${colorLabel(c)}`"
          @click="emit('bg', c, true)"
        ></button>
        <button
          v-for="c in COLOR_NAMES"
          :key="`bg-solid-${c}`"
          type="button"
          role="menuitemradio"
          :aria-checked="state.bg === c && !state.bgSoft"
          class="bg-btn"
          :style="{ background: bgMix(c, false) }"
          :aria-label="`实底 ${colorLabel(c)}`"
          @click="emit('bg', c, false)"
        ></button>
      </div>
      <button type="button" role="menuitem" class="row reset" @click="emit('color-reset')">
        <span class="label center">恢复默认</span>
      </button>
    </div>

    <div v-else-if="view === 'add'" class="pane side wide">
      <div class="grid compact" role="group" aria-label="插入段落类型">
        <button type="button" role="menuitem" class="grid-btn text-btn" aria-label="正文" title="正文" @click="emit('add', 'p')">T</button>
        <button type="button" role="menuitem" class="grid-btn text-btn" aria-label="二级标题" title="二级标题" @click="emit('add', 'h2')">H2</button>
        <button type="button" role="menuitem" class="grid-btn" aria-label="无序列表" title="无序列表" @click="emit('add', 'ul')"><span class="ic" v-html="IC.ul"></span></button>
        <button type="button" role="menuitem" class="grid-btn" aria-label="待办" title="待办" @click="emit('add', 'todo')"><span class="ic" v-html="IC.todo"></span></button>
        <button type="button" role="menuitem" class="grid-btn" aria-label="表格" title="表格" @click="emit('add', 'table')"><span class="ic" v-html="IC.table"></span></button>
        <button type="button" role="menuitem" class="grid-btn" aria-label="公式" title="公式" @click="emit('add', 'math')"><span class="ic" v-html="IC.math"></span></button>
      </div>

      <div class="sep" aria-hidden="true"></div>
      <button type="button" role="menuitem" class="row" @click="emit('add', 'date')">
        <span class="ic" v-html="IC.date"></span><span class="label">日期时间</span>
      </button>
      <button type="button" role="menuitem" class="row" @click="emit('add', 'file')">
        <span class="ic" v-html="IC.file"></span><span class="label">文件</span>
      </button>
      <button type="button" role="menuitem" class="row" :aria-expanded="emojiOpen" @click="emojiOpen = !emojiOpen">
        <span class="ic" v-html="IC.emoji"></span><span class="label">表情</span><span class="trail ic" :class="{ flip: emojiOpen }" v-html="IC.chev"></span>
      </button>
      <div v-if="emojiOpen" class="emoji-grid" role="group" aria-label="表情">
        <button
          v-for="e in KB_EMOJIS"
          :key="e"
          type="button"
          role="menuitem"
          class="emoji-btn"
          :aria-label="`插入 ${e}`"
          @click="emit('add', 'emoji', e)"
        >{{ e }}</button>
      </div>
      <button type="button" role="menuitem" class="row" :aria-expanded="intOpen" @click="intOpen = !intOpen">
        <span class="ic" v-html="IC.link"></span><span class="label">内部链接</span><span class="trail ic" :class="{ flip: intOpen }" v-html="IC.chev"></span>
      </button>
      <div v-if="intOpen" class="doc-list" role="group" aria-label="库内文档">
        <button
          v-for="doc in props.docs.slice(0, 10)"
          :key="doc.id"
          type="button"
          role="menuitem"
          class="row"
          :title="doc.title"
          @click="emit('add', 'link-int', doc.id)"
        ><span class="label">{{ doc.title }}</span></button>
        <p v-if="!props.docs.length" class="side-title">库里还没有文档</p>
      </div>
      <button type="button" role="menuitem" class="row" @click="emit('add', 'link-ext')">
        <span class="ic" v-html="IC.linkExt"></span><span class="label">外部链接</span>
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 段落悬浮菜单（参考稿同构）：两行格式网格（T/H1/H2/H3/列表 + 待办/代码/引用/横线）
 * + 缩进对齐 ▸ / 颜色 ▸ / 标注 / AI 续写 / 复制剪切删除 / 在下方添加 ▸。
 * 子面板（对齐/颜色/添加）在主面板**右侧并排**弹出，不是替换主面板。
 * 颜色面板 = 字体 8 档（A 字板）+ 背景 15 板（无/浅 7/实 7）+ 恢复默认；
 * 色板颜色全部由现有语义令牌派生（KB_COLOR_VARS），不引新 hex。
 * 只负责呈现与分发，改模型的重活在 KnowledgeBlocks 里。
 */
import { ref } from 'vue'
import type { KbAlign, KbBlockType, KbColorName } from '@/utils/kb-blocks'
import { KB_COLOR_VARS } from '@/utils/kb-blocks'
import { IC, KB_EMOJIS } from './kb-icons'

export interface KbMenuState {
  type: KbBlockType
  mark: boolean
  align: KbAlign
  /** 字色档；'' = 墨色（默认） */
  color: '' | KbColorName
  /** 背景档；'' = 无底 */
  bg: '' | KbColorName
  bgSoft: boolean
}

const props = defineProps<{
  state: KbMenuState
  /** 内部链接候选：库内文档（标题即可认出） */
  docs: { id: string; title: string }[]
}>()

const emit = defineEmits<{
  'type-change': [type: KbBlockType]
  'mark-toggle': []
  indent: [dir: 'more' | 'less']
  align: [value: KbAlign]
  color: [value: '' | KbColorName]
  bg: [value: '' | KbColorName, soft: boolean]
  'color-reset': []
  ai: []
  copy: []
  cut: []
  delete: []
  add: [kind: string, payload?: string]
  close: []
  /** 子面板开合会改变菜单总宽，宿主要重新定位 */
  layout: []
}>()

const COLOR_NAMES: KbColorName[] = ['zhu', 'teng', 'red', 'yellow', 'green', 'blue', 'gray']

const view = ref<'' | 'align' | 'color' | 'add'>('')
const emojiOpen = ref(false)
const intOpen = ref(false)

function toggle(next: 'align' | 'color' | 'add'): void {
  view.value = view.value === next ? '' : next
  emojiOpen.value = false
  intOpen.value = false
  emit('layout')
}

function bgMix(c: KbColorName, soft: boolean): string {
  return `color-mix(in srgb, ${KB_COLOR_VARS[c]} ${soft ? 16 : 32}%, transparent)`
}

function colorLabel(c: KbColorName): string {
  return { zhu: '朱丝', teng: '藤紫', red: '红', yellow: '黄', green: '绿', blue: '蓝', gray: '灰' }[c]
}

/** Esc 关闭；上下键在当前面板的菜单项之间移动焦点 */
function onKeydown(e: KeyboardEvent): void {
  if (e.key === 'Escape') {
    e.preventDefault()
    e.stopPropagation()
    emit('close')
    return
  }
  if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
    e.preventDefault()
    const items = Array.from(
      (e.currentTarget as HTMLElement).querySelectorAll<HTMLButtonElement>('button'),
    )
    if (!items.length) return
    const i = items.indexOf(document.activeElement as HTMLButtonElement)
    const next = i < 0 ? 0 : (i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length
    items[next]?.focus()
  }
}
</script>

<style scoped>
.kbm {
  display: flex;
  align-items: flex-start;
  gap: var(--spacing-4);
}

.pane {
  min-width: 12.5rem;
  padding: var(--spacing-4);
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  box-shadow: var(--shadow-lg);
}
.pane.side { min-width: 9rem; }
.pane.side.wide { min-width: 13.5rem; }

.grid {
  display: grid;
  grid-template-columns: repeat(6, 1fr);
  gap: var(--spacing-2);
  margin-bottom: var(--spacing-4);
}
.grid.compact { grid-template-columns: repeat(6, 1fr); margin-bottom: 0; }

.grid-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 1.75rem;
  border: none;
  background: transparent;
  border-radius: var(--radius-xs);
  color: var(--text-secondary);
  font-size: 0.8462rem;
  font-weight: 600;
  cursor: pointer;
}
.grid-btn:hover { background: var(--bg-hover); color: var(--text-primary); }
.grid-btn[aria-checked='true'] { background: color-mix(in srgb, var(--kb-zhu) 16%, transparent); color: var(--kb-zhu); }

.text-btn { letter-spacing: 0.02em; }

.row {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  width: 100%;
  padding: var(--spacing-6) var(--spacing-8);
  border: none;
  background: transparent;
  border-radius: var(--radius-xs);
  color: var(--text-secondary);
  font-size: 0.8846rem;
  text-align: left;
  cursor: pointer;
}
.row:hover { background: var(--bg-hover); color: var(--text-primary); }
.row[aria-checked='true'] { color: var(--kb-zhu); }
.row.danger:hover { color: var(--danger-text); }
.row.ai { color: var(--kb-teng); }
.row.ai:hover { color: var(--kb-teng); background: color-mix(in srgb, var(--kb-teng) 12%, transparent); }
.row.reset { justify-content: center; border-top: 1px solid var(--divider-primary); border-radius: 0 0 var(--radius-xs) var(--radius-xs); }
.label.center { flex: 1; text-align: center; color: var(--text-secondary); }

.label { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.trail { flex: none; }
.trail.ic:empty { display: none; }
.trail.flip :deep(svg) { transform: rotate(90deg); }

.ic {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 1rem;
  height: 1rem;
}
.ic:empty { display: none; }
.ic :deep(svg) {
  width: 100%;
  height: 100%;
  stroke: currentColor;
  fill: none;
  stroke-width: 1.5;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.sep {
  height: 1px;
  margin: var(--spacing-4) var(--spacing-2);
  background: var(--border-subtle);
}

.side-title {
  margin: 0 0 var(--spacing-4);
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}

.palette {
  display: grid;
  grid-template-columns: repeat(8, 1fr);
  gap: var(--spacing-2);
  margin-bottom: var(--spacing-8);
}

.a-btn {
  height: 1.625rem;
  border: 1px solid transparent;
  background: transparent;
  border-radius: var(--radius-xs);
  font-size: 0.8462rem;
  font-weight: 600;
  cursor: pointer;
}
.a-btn:hover { background: var(--bg-hover); }
.a-btn[aria-checked='true'] { border-color: var(--kb-zhu); background: color-mix(in srgb, var(--kb-zhu) 12%, transparent); }

.bg-btn {
  height: 1.25rem;
  border: 1px solid var(--border-default);
  background: transparent;
  border-radius: var(--radius-xs);
  cursor: pointer;
}
.bg-btn:hover { border-color: var(--kb-zhu); }
.bg-btn[aria-checked='true'] { border-color: var(--kb-zhu); box-shadow: 0 0 0 1px var(--kb-zhu); }
.bg-btn.none {
  background-image: linear-gradient(to top right, transparent calc(50% - 0.5px), var(--text-tertiary) 50%, transparent calc(50% + 0.5px));
}

.emoji-grid {
  display: grid;
  grid-template-columns: repeat(6, 1fr);
  gap: var(--spacing-2);
  padding: var(--spacing-4) var(--spacing-2);
}
.emoji-btn {
  height: 1.75rem;
  border: none;
  background: transparent;
  border-radius: var(--radius-xs);
  font-size: 1rem;
  line-height: var(--line-height-none);
  cursor: pointer;
}
.emoji-btn:hover { background: var(--bg-hover); }

.doc-list {
  max-height: 10rem;
  overflow-y: auto;
  margin: 0 calc(var(--spacing-2) * -1);
}
</style>
