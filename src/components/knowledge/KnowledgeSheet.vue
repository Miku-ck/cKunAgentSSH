<template>
  <article class="sheet" aria-label="笔记">
    <aside id="kb-outline" v-show="!outlineCollapsed" class="outline" aria-label="小节大纲" @scroll="closeTip">
      <button
        v-for="item in visibleOutline"
        :key="`${item.flat}-${item.text}`"
        type="button"
        class="outline-item"
        :class="[`lv${item.depth}`, { on: item.flat === outlineActive }]"
        @click="jumpTo(item.flat)"
        @mouseenter="onItemEnter($event, item)"
        @mouseleave="closeTip"
      >
        <span
          v-if="item.hasChildren"
          class="fold"
          role="button"
          tabindex="-1"
          :aria-label="item.collapsed ? '展开小节' : '折叠小节'"
          :aria-expanded="!item.collapsed"
          @click.stop="toggleFold(item.flat)"
        >{{ item.collapsed ? '▸' : '▾' }}</span>
        <span v-else class="fold fold-leaf" aria-hidden="true"></span>
        <span class="outline-body">
          <span class="outline-text">{{ item.text }}</span>
        </span>
      </button>
    </aside>

    <div class="paper">
      <div class="title-row">
        <button
          type="button"
          class="outline-toggle"
          :aria-expanded="!outlineCollapsed"
          aria-controls="kb-outline"
          @click="outlineCollapsed = !outlineCollapsed"
        >{{ outlineCollapsed ? '展开大纲' : '收起大纲' }}</button>
        <input
          v-model="title"
          class="doc-title"
          type="text"
          placeholder="给这条笔记起个名字"
          aria-label="笔记标题"
          @input="markDirty"
        />
        <button
          type="button"
          class="meta-more"
          aria-label="笔记设置"
          :aria-expanded="moreOpen"
          @click="toggleMore"
        >⋯</button>
      </div>

      <div class="meta">
        <span>正文 {{ chars }} 字</span>
        <span>创建 {{ created }}</span>
        <span class="status" role="status" aria-live="polite">{{ statusText }}</span>
      </div>

      <input
        v-model="summary"
        class="doc-summary"
        :class="{ empty: !summary.trim() }"
        type="text"
        placeholder="写一句导读，打开笔记时先看到它"
        aria-label="文档摘要"
        maxlength="2000"
        @input="markDirty"
      />

      <p v-if="docError" class="doc-error">{{ docError }}</p>

      <div class="ink-wrap">
        <KnowledgeBlocks
          ref="editorRef"
          :key="props.docId"
          :doc-id="props.docId"
          :content="contentSeed"
          :docs="docOptions"
          :entities="entities"
          @entity="onEntity"
          @update:content="onEdit"
          @ai-continue="onAiContinue"
          @active-heading="outlineActive = $event"
          @save="saveNow"
        />
      </div>
    </div>
  </article>

  <Teleport to="body">
    <!-- 药丸挂 body：aside 是 overflow-y:auto 的滚动容器，绝对定位的药丸会被裁掉
         还会撑出滚动条；fixed + getBoundingClientRect 不受容器约束 -->
    <div v-if="tip" class="outline-tip" :style="tipPos" role="tooltip">
      <span class="tip-title">{{ tip }}</span>
      <span v-if="tipPreview" class="tip-preview">{{ tipPreview }}</span>
    </div>
  </Teleport>

  <Teleport to="body">
    <div v-if="moreOpen" class="more-scrim" @click="closeMore"></div>
    <div v-if="moreOpen" ref="moreRef" class="more-pop" :style="morePos" aria-label="笔记设置">
      <p class="more-info">正文 {{ chars }} 字</p>
      <div class="more-actions">
        <button type="button" class="more-btn" :disabled="busy" @click="onReindex">重建索引</button>
        <button type="button" class="more-btn danger" :disabled="busy" @click="onDelete">删除笔记</button>
      </div>
    </div>
  </Teleport>
</template>

<script setup lang="ts">
/**
 * 笺：一条笔记一张纸。参考「干净版」版式：左侧小节大纲 + 右侧纸面，
 * 纸面上只有标题（⋯ 收在标题右端，hover/focus 才显）和正文 —— 其余操作收进 ⋯ 弹层。
 *
 * 正文是块级编辑器（KnowledgeBlocks，段落手柄 + 悬浮菜单），本身就是所见即所得，
 * 不再有写作/预览双模式。编辑器持有编辑态，每次改动把序列化后的 markdown 抛回来
 * （存储格式不变，后端切片/检索零影响）。
 */
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import { knowledgeApi } from '@/api/knowledge'
import { knowledgeGraphApi, type KgDocEntity } from '@/api/knowledge-graph'
import { useKnowledgeStore } from '@/stores/knowledge'
import { useKnowledgeGraphFocusStore } from '@/stores/knowledge-graph-focus'
import { useConfirm } from '@/composables/useConfirm'
import { logWarn } from '@/utils/logger'
import KnowledgeBlocks from './KnowledgeBlocks.vue'

const props = defineProps<{
  docId: string
  /** 命中切片时定位原文区间 */
  highlightChunkId?: string
}>()

const emit = defineEmits<{
  deleted: [id: string]
}>()

const store = useKnowledgeStore()
const focus = useKnowledgeGraphFocusStore()
const { confirm } = useConfirm()

const editorRef = ref<InstanceType<typeof KnowledgeBlocks> | null>(null)
const title = ref('')
const content = ref('')
/** 头部导读摘要：单行纯文本，与标题/正文同一条自动保存链路 */
const summary = ref('')
/** 只在切文档时喂给编辑器的种子（之后编辑器是事实源，避免回灌重绘丢光标） */
const contentSeed = ref('')
/** 本文提到的实体：异步加载，正文里的 surface 会变成可点 chip */
const entities = ref<KgDocEntity[]>([])
const statusText = ref('')
const busy = ref(false)
const dirty = ref(false)
let saveTimer: ReturnType<typeof setTimeout> | undefined

const created = computed(() => store.currentDoc?.created_at?.slice(0, 10) ?? '—')
const chars = computed(() => content.value.replace(/\s+/g, '').length)
const docError = computed(() => store.currentDoc?.error || '')
/** 内部链接候选（菜单「在下方添加 ▸ 内部链接」面板） */
const docOptions = computed(() => store.docs.map((d) => ({ id: d.id, title: d.title })))

// ── 小节大纲（H1–H3 + 首段预览）──

interface KbOutlineItem { level: number; text: string; preview: string }

/** 去掉行首记号与行内强调，大纲/预览只要纯文字 */
function stripInline(s: string): string {
  return s
    .replace(/^\s*(?:>|[-*+]|\d+\.)\s+/, '')
    .replace(/^\s*-\s\[[ xX]\]\s*/, '')
    .replace(/==+|[*_`~]+/g, '')
    .trim()
}

const outline = computed<KbOutlineItem[]>(() => {
  const lines = content.value.replace(/\r\n?/g, '\n').split('\n')
  const items: KbOutlineItem[] = []
  let cur: KbOutlineItem | null = null
  let inFence = false
  for (const raw of lines) {
    if (/^\s*```/.test(raw)) {
      inFence = !inFence
      continue
    }
    if (inFence) continue
    const h = /^(#{1,3})\s+(.+?)\s*$/.exec(raw)
    if (h) {
      cur = { level: h[1].length, text: stripInline(h[2]), preview: '' }
      items.push(cur)
      continue
    }
    if (cur && !cur.preview && raw.trim()) cur.preview = stripInline(raw).slice(0, 60)
  }
  return items
})

const outlineActive = ref(-1)

// ── 截断项的悬浮完整标题（粉色药丸，只在文字真被 line-clamp 剪掉时出现）──

const tip = ref('')
const tipPreview = ref('')
const tipPos = ref<Record<string, string>>({})

function closeTip(): void {
  tip.value = ''
  tipPreview.value = ''
}

function onItemEnter(e: MouseEvent, item: KbOutlineRow): void {
  const host = e.currentTarget as HTMLElement
  const textEl = host.querySelector<HTMLElement>('.outline-text')
  if (!textEl) return
  // 大纲项是单行省略；标题被截断、或下面还有首段预览时，悬浮弹药丸
  const truncated = textEl.scrollWidth > textEl.clientWidth
  if (!truncated && !item.preview) return
  // 药丸挂在 body 上（fixed 定位），滚动/换窗即消失
  const rect = host.getBoundingClientRect()
  tip.value = item.text
  tipPreview.value = item.preview || ''
  tipPos.value = {
    position: 'fixed',
    top: `${Math.min(rect.bottom + 6, window.innerHeight - 140)}px`,
    left: `${Math.max(8, Math.min(rect.left, window.innerWidth - 272))}px`,
    'z-index': 'var(--z-menu)',
  }
}

window.addEventListener('resize', closeTip)

/** 大纲整栏折叠（宽屏手动态；窄屏由断点直接隐藏） */
const outlineCollapsed = ref(false)
/** 已折叠的小节（key = 扁平小节序号）；编辑时内容变化序号会漂，漂掉就当作展开 */
const folded = ref(new Set<number>())

function toggleFold(flat: number): void {
  const next = new Set(folded.value)
  if (next.has(flat)) next.delete(flat)
  else next.add(flat)
  folded.value = next
}

interface KbOutlineRow {
  flat: number
  depth: number
  text: string
  preview: string
  hasChildren: boolean
  collapsed: boolean
}

/** 按折叠态展平：被收起的小节连同它的子节都不渲染；缩进按层级而不是原始 level */
const visibleOutline = computed<KbOutlineRow[]>(() => {
  const rows: KbOutlineRow[] = []
  let hideBelow: number | null = null
  for (let i = 0; i < outline.value.length; i += 1) {
    const item = outline.value[i]
    if (hideBelow !== null && item.level > hideBelow) continue
    const next = outline.value[i + 1]
    const hasChildren = !!next && next.level > item.level
    const collapsed = hasChildren && folded.value.has(i)
    rows.push({
      flat: i,
      depth: item.level,
      text: item.text,
      preview: item.preview,
      hasChildren,
      collapsed,
    })
    if (collapsed) hideBelow = item.level
    else hideBelow = null
  }
  return rows
})

function jumpTo(i: number): void {
  outlineActive.value = i
  // 当前节若被收起，展开它的祖先让它露出来
  const level = outline.value[i]?.level
  if (level !== undefined) {
    const ancestors: number[] = []
    for (let k = i - 1; k >= 0; k -= 1) {
      if (outline.value[k].level < level) ancestors.push(k)
    }
    if (ancestors.some(k => folded.value.has(k))) {
      const next = new Set(folded.value)
      for (const k of ancestors) next.delete(k)
      folded.value = next
    }
  }
  editorRef.value?.scrollToHeading(i)
}

// ── ⋯ 弹层（设置/操作收拢）──

const moreOpen = ref(false)
const moreRef = ref<HTMLElement | null>(null)
const morePos = ref<Record<string, string>>({})

function toggleMore(e: MouseEvent): void {
  if (moreOpen.value) {
    closeMore()
    return
  }
  const rect = (e.currentTarget as HTMLElement).getBoundingClientRect()
  const width = 224
  const left = Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8))
  morePos.value = {
    position: 'fixed',
    left: `${left}px`,
    top: `${Math.min(rect.bottom + 8, window.innerHeight - 260)}px`,
    'z-index': 'var(--z-menu)',
  }
  moreOpen.value = true
  void nextTick(() => moreRef.value?.querySelector('button')?.focus())
}

function closeMore(): void {
  moreOpen.value = false
}

function onMoreKeydown(e: KeyboardEvent): void {
  // 只在弹层开着时接管 Esc，别跟其它 Esc 消费者（菜单/面板）抢事件
  if (!moreOpen.value) return
  if (e.key === 'Escape') closeMore()
}

document.addEventListener('keydown', onMoreKeydown)

// ── 文档同步与保存 ──

function syncFromDoc(): void {
  const doc = store.currentDoc
  if (!doc || doc.id !== props.docId) return
  title.value = doc.title
  content.value = doc.content
  summary.value = doc.summary || ''
  contentSeed.value = doc.content
  dirty.value = false
  statusText.value = '已保存'
}

function onEdit(md: string): void {
  content.value = md
  markDirty()
}

async function loadEntities(id: string): Promise<void> {
  try {
    // 不给 role_id 时后端按 global 可见性返回，与图谱底座之外的展示口径一致
    entities.value = (await knowledgeGraphApi.docEntities(id)).entities
  } catch (e) {
    // chip 只是写作页的增强：图谱接口挂了也不该挡住正文
    entities.value = []
    logWarn('kb.sheet', '本文实体加载失败', e)
  }
}

/** 点正文里的实体 chip：聚焦请求交给全局 store，切页由 SshView 处理 */
function onEntity(id: string): void {
  focus.focus(id)
}

function markDirty(): void {
  dirty.value = true
  statusText.value = '正在保存…'
  clearTimeout(saveTimer)
  // 改正文会触发后端重切 + 重向量化，所以停下来再存，不跟着每次击键打接口
  saveTimer = setTimeout(() => { void saveNow() }, 1200)
}

async function saveNow(): Promise<void> {
  clearTimeout(saveTimer)
  if (!props.docId) return
  const trimmed = title.value.trim()
  if (!trimmed) {
    statusText.value = '标题不能为空'
    return
  }
  if (!content.value.trim()) {
    statusText.value = '正文不能为空'
    return
  }
  busy.value = true
  const ok = await store.updateDoc(props.docId, {
    title: trimmed,
    content: content.value,
    summary: summary.value.trim(),
  })
  busy.value = false
  dirty.value = false
  statusText.value = ok ? '已保存' : (store.error || '保存失败')
}

/** 「AI 续写这一段」：真模型出一稿，插到该段下方，用户改完随自动保存入库 */
async function onAiContinue(text: string, index: number): Promise<void> {
  busy.value = true
  statusText.value = '正在续写…'
  try {
    const res = await knowledgeApi.continueWrite(props.docId, { text })
    editorRef.value?.insertBelow(index, res.text)
    statusText.value = '已插入续写草稿，可继续编辑'
  } catch (err) {
    statusText.value = err instanceof Error ? err.message : (store.error || '续写失败，可重试')
  } finally {
    busy.value = false
  }
}

async function onReindex(): Promise<void> {
  closeMore()
  busy.value = true
  const ok = await store.reindexDoc(props.docId)
  busy.value = false
  statusText.value = ok ? '已投重建索引' : (store.error || '重建索引失败')
}

async function onDelete(): Promise<void> {
  closeMore()
  const ok = await confirm({
    title: '删除笔记',
    message: `确定删除「${title.value}」？它的切片与已抽取的实体证据会一并失效。`,
    confirmText: '删除',
    danger: true,
  })
  if (!ok) return
  busy.value = true
  const done = await store.deleteDoc(props.docId)
  busy.value = false
  if (done) emit('deleted', props.docId)
}

async function highlight(): Promise<void> {
  const chunkId = props.highlightChunkId
  if (!chunkId) return
  const ctx = await store.loadChunkContext(props.docId, chunkId)
  if (!ctx || !editorRef.value) return
  // 块编辑器不再有 setSelectionRange：定位降级为「整块高亮 + 滚到跟前」
  const full = store.currentDoc?.content || content.value
  const needle = full.slice(ctx.char_start, ctx.char_end)
  editorRef.value.highlightChunkText(needle)
}

watch(() => props.docId, async (id, oldId) => {
  clearTimeout(saveTimer)
  // 切走前把没存上的改动补存到旧文档（1200ms 防抖窗口内点别的卡片不丢字）
  if (oldId && oldId !== id && dirty.value && title.value.trim() && content.value.trim()) {
    await store.updateDoc(oldId, {
      title: title.value.trim(),
      content: content.value,
      summary: summary.value.trim(),
    })
  }
  statusText.value = ''
  outlineActive.value = -1
  folded.value = new Set()
  closeMore()
  if (!id) return
  await Promise.all([store.loadDoc(id), loadEntities(id)])
  syncFromDoc()
  await highlight()
}, { immediate: true })

onUnmounted(() => {
  clearTimeout(saveTimer)
  window.removeEventListener('resize', closeTip)
  document.removeEventListener('keydown', onMoreKeydown)
  // 离开知识库页时编辑器随之卸载，未存上的改动补一枪（fire-and-forget）
  if (dirty.value && props.docId && title.value.trim() && content.value.trim()) {
    void store.updateDoc(props.docId, {
      title: title.value.trim(),
      content: content.value,
      summary: summary.value.trim(),
    })
  }
})
</script>

<style scoped>
.sheet {
  display: flex;
  align-items: flex-start;
  /* 整组（大纲 + 纸面）居中：宽屏上不再左贴大纲、纸面飘中间，
     两侧留白由整组一起承担，构图才完整 */
  justify-content: center;
  gap: clamp(var(--spacing-16), 2.5vw, var(--spacing-32));
  padding: var(--spacing-16) var(--spacing-24) var(--spacing-32);
}

/* 折叠开关：常驻标题行左侧（不绝对定位、不压大纲内容），
   收起后同一位置变「展开大纲」，是唯一的回开入口 */
.outline-toggle {
  flex: none;
  height: var(--control-h-sm);
  padding: 0 var(--spacing-12);
  background: var(--bg-elevated);
  border: 1px solid color-mix(in srgb, var(--kb-zhu) 45%, transparent);
  border-radius: var(--radius-pill);
  color: var(--kb-zhu);
  font-family: var(--font-sans);
  font-size: 0.7692rem;
  white-space: nowrap;
  cursor: pointer;
}
.outline-toggle:hover {
  background: color-mix(in srgb, var(--kb-zhu) 14%, var(--bg-elevated));
}
.outline-toggle:focus-visible {
  outline: none;
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--kb-zhu) 22%, transparent);
}

/* 文档摘要：整块笺纸的导读条，用朱丝淡染做「这是开场白」的区分，
   不给粗边、不用满底色；空值（未写）时虚线 + 浅字提示 */
.doc-summary {
  width: 100%;
  margin-top: var(--spacing-10);
  padding: var(--spacing-10) var(--spacing-12);
  background: color-mix(in srgb, var(--kb-zhu) 8%, var(--bg-elevated));
  border: 1px solid color-mix(in srgb, var(--kb-zhu) 22%, transparent);
  border-radius: var(--radius-md);
  color: var(--text-primary);
  font-family: var(--font-sans);
  font-size: 0.9231rem;
  line-height: var(--line-height-normal);
}
.doc-summary::placeholder { color: var(--text-tertiary); }
.doc-summary.empty {
  background: transparent;
  border-style: dashed;
  border-color: var(--border-default);
  color: var(--text-tertiary);
}
.doc-summary:focus-visible {
  outline: none;
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--kb-zhu) 22%, transparent);
}

/* ── 小节大纲 ── */
.outline {
  flex: 0 0 13rem;
  position: sticky;
  top: var(--spacing-8);
  max-height: calc(100vh - 10rem);
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-2);
}

.outline-item {
  display: flex;
  align-items: center;
  gap: var(--spacing-4);
  width: 100%;
  padding: var(--spacing-6) var(--spacing-8);
  background: transparent;
  border: none;
  border-radius: var(--radius-sm);
  text-align: left;
  cursor: pointer;
  color: var(--text-secondary);
}
.outline-item:hover { background: var(--bg-elevated); }
.outline-item.on .outline-text { color: var(--kb-zhu); font-weight: 600; }
.outline-item.lv2 { padding-left: var(--spacing-16); }
.outline-item.lv3 { padding-left: var(--spacing-24); }

.fold {
  flex: none;
  width: 1rem;
  padding: 0;
  background: transparent;
  border: none;
  color: var(--text-tertiary);
  font-size: 0.7692rem;
  line-height: var(--line-height-snug);
  cursor: pointer;
  text-align: center;
}
.fold:hover { color: var(--kb-zhu); }
.fold-leaf { cursor: default; }

.outline-body {
  flex: 1;
  min-width: 0;
}

.outline-text {
  font-size: 0.8462rem;
  line-height: var(--line-height-snug);
  /* 只占一行：超出省略，完整内容与首段预览悬浮时看药丸 */
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  max-width: 100%;
}

/* 悬浮预览卡：完整标题 + 首段预览。朱红只作标题色与左边框点缀，
   卡面用浮起层令牌，避免满底朱红被误读成错误提示。
   位置由内联 fixed 定位（挂 body），滚动即关闭 */
.outline-tip {
  position: fixed;
  max-width: 16rem;
  padding: var(--spacing-6) var(--spacing-10);
  background: var(--bg-elevated);
  border-left: 2px solid var(--kb-zhu);
  border-radius: var(--radius-sm);
  box-shadow: var(--shadow-sm);
  pointer-events: none;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-2);
}
.tip-title {
  font-size: 0.7692rem;
  line-height: var(--line-height-relaxed);
  font-weight: 600;
  color: var(--kb-zhu);
}
.tip-preview {
  font-size: 0.7692rem;
  line-height: var(--line-height-normal);
  color: var(--text-secondary);
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

/* ── 纸面 ── */
/* 纸面：版心放宽到 60rem（13px 基准 ≈ 780px / 60 个汉字），
   避免宽屏上笺纸被两侧留白挤成「浮在画布中间的一条」；
   ≥1440 档再放到 64rem，吃满大屏而不拉长到难读。
   外边距交给 .sheet 的 justify-content（整组居中），这里不再 auto */
.paper {
  flex: 1;
  min-width: 0;
  max-width: 60rem;
}
@media (min-width: 1440px) {
  .paper { max-width: 64rem; }
}

/* 标题与 ⋯ 同一行：⋯ 贴文件名右端，平时隐去（主流文件列表范式），
   hover/focus-within 或弹层开着时才显 —— 光靠 hover 键盘用户就摸不到它。 */
.title-row {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
}
.doc-title {
  flex: 1;
  min-width: 0;
  padding: 0;
  background: transparent;
  border: none;
  color: var(--text-primary);
  /* 文档大标题自成比例（clamp 流式），不并进正文网格；重量 700 与行高走全局档 */
  font-family: var(--font-sans);
  font-size: clamp(1.625rem, 3.4vw, 2.125rem);
  font-weight: 700;
  line-height: var(--line-height-snug);
  letter-spacing: 0.01em;
}
.doc-title::placeholder { color: var(--text-tertiary); }
.doc-title:focus-visible {
  outline: none;
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--kb-zhu) 22%, transparent);
}

.meta {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  margin-top: var(--spacing-10);
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}
.meta .status { min-width: 4.5em; }
.meta-more {
  flex: none;
  width: 1.75rem;
  height: 1.75rem;
  display: flex;
  align-items: center;
  justify-content: center;
  background: transparent;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  color: var(--text-secondary);
  font-size: 1rem;
  line-height: var(--line-height-none);
  cursor: pointer;
  opacity: 0;
}
.title-row:hover .meta-more,
.title-row:focus-within .meta-more,
.meta-more[aria-expanded='true'] {
  opacity: 1;
}
.meta-more:hover,
.meta-more:focus-visible,
.meta-more[aria-expanded='true'] {
  background: var(--bg-elevated);
  border-color: var(--border-subtle);
  color: var(--text-primary);
}

.doc-error {
  margin: var(--spacing-8) 0 0;
  font-size: 0.8462rem;
  line-height: var(--line-height-normal);
  color: var(--status-error-text);
}

.ink-wrap { margin-top: var(--spacing-12); }

/* ── ⋯ 弹层 ── */
.more-scrim {
  position: fixed;
  inset: 0;
  z-index: calc(var(--z-menu) - 1);
}
.more-pop {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-10);
  width: 224px;
  padding: var(--spacing-12);
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-lg);
}
.more-info {
  margin: 0;
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}
.more-actions { display: flex; gap: var(--spacing-8); }
/* 带文字标签，属「统一带底」对象：底座 = 控件底 + 墨线（同 .row-btn） */
.more-btn {
  flex: 1;
  height: var(--control-h-sm);
  background: var(--bg-input);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  color: var(--text-secondary);
  font-size: 0.7692rem;
  cursor: pointer;
}
.more-btn:hover:not(:disabled) { color: var(--text-primary); border-color: var(--border-default); background: color-mix(in srgb, var(--bg-elevated-solid) 45%, var(--bg-input)); }
.more-btn.danger:hover:not(:disabled) { color: var(--danger-text); border-color: var(--danger-text); background: color-mix(in srgb, var(--danger-text) 14%, var(--bg-input)); }
.more-btn:disabled { opacity: .45; cursor: default; }

/* 规范档 ≤992：中屏以下收起大纲，笺纸拿满宽度；
   折叠开关只在大屏有意义（窄屏本来就无栏可收），一并隐去 */
@media (max-width: 991.98px) {
  .outline,
  .outline-toggle { display: none; }
  .sheet { padding: var(--spacing-12) var(--spacing-16) var(--spacing-24); }
}
</style>
