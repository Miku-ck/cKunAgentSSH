<template>
  <article class="sheet" aria-label="笔记">
    <div class="outline-col">
      <button
        type="button"
        class="outline-toggle"
        :aria-expanded="!outlineCollapsed"
        :aria-label="outlineCollapsed ? '展开大纲' : '收起大纲'"
        :title="outlineCollapsed ? '展开大纲' : '收起大纲'"
        aria-controls="kb-outline"
        @click="outlineCollapsed = !outlineCollapsed"
      ><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m11 17-5-5 5-5" /><path d="m18 17-5-5 5-5" /></svg></button>

      <aside id="kb-outline" v-show="!outlineCollapsed" class="outline" aria-label="小节大纲">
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
          <span class="outline-body">
            <span class="outline-text">{{ item.text }}</span>
          </span>
        </button>
      </aside>
    </div>

    <div class="paper">
      <div class="title-row">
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
        <!-- 新笔记没有导读：不摆虚线空框，只留一个安静的添加入口 -->
        <button v-if="!summaryVisible" type="button" class="meta-add" @click="openSummary">添加导读</button>
        <span class="status" role="status" aria-live="polite">{{ statusText }}</span>
      </div>

      <input
        v-if="summaryVisible"
        ref="summaryRef"
        v-model="summary"
        class="doc-summary"
        type="text"
        placeholder="写一句导读，打开笔记时先看到它"
        aria-label="文档摘要"
        maxlength="2000"
        @input="markDirty"
        @blur="closeSummaryIfEmpty"
      />

      <p v-if="docError" class="doc-error">{{ docError }}</p>

      <div class="ink-wrap">
        <KnowledgeBlocks
          v-if="loaded"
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
    <!-- 药丸挂 body：fixed + getBoundingClientRect 不受任何滚动容器约束，
         列表与页面怎么滚都不会裁掉它；滚动/换窗即消失 -->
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
import { toFriendlyMessage } from '@/api/base'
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
const summaryRef = ref<HTMLInputElement | null>(null)
const title = ref('')
const content = ref('')
/** 头部导读摘要：单行纯文本，与标题/正文同一条自动保存链路。
 *  新笔记没有导读：输入框平时不出现，只留 meta 里的「添加导读」入口；
 *  点开后失焦仍为空就再收起来（不留虚线空框占位）。 */
const summaryOpen = ref(false)
const summaryVisible = computed(() => !!summary.value.trim() || summaryOpen.value)

function openSummary(): void {
  summaryOpen.value = true
  nextTick(() => summaryRef.value?.focus())
}

function closeSummaryIfEmpty(): void {
  if (!summary.value.trim()) summaryOpen.value = false
}
/** 头部导读摘要：单行纯文本，与标题/正文同一条自动保存链路 */
const summary = ref('')
/** 只在切文档时喂给编辑器的种子（之后编辑器是事实源，避免回灌重绘丢光标） */
const contentSeed = ref('')
/** 当前 docId 是否已成功加载并同步进编辑器：加载失败时禁止保存，避免拿空/旧内容覆盖 */
const loaded = ref(false)
const loadError = ref('')
/** 本文提到的实体：异步加载，正文里的 surface 会变成可点 chip */
const entities = ref<KgDocEntity[]>([])
const statusText = ref('')
const busy = ref(false)
const dirty = ref(false)
let saveTimer: ReturnType<typeof setTimeout> | undefined

const created = computed(() => store.currentDoc?.created_at?.slice(0, 10) ?? '—')
const chars = computed(() => content.value.replace(/\s+/g, '').length)
const docError = computed(() => {
  if (loadError.value) return loadError.value
  const doc = store.currentDoc
  return doc && doc.id === props.docId ? (doc.error || '') : ''
})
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

interface KbOutlineRow {
  flat: number
  depth: number
  text: string
  preview: string
}

/** 展平成行：深度即层级（缩进用），不做小节折叠 */
const visibleOutline = computed<KbOutlineRow[]>(() =>
  outline.value.map((item, i) => ({
    flat: i,
    depth: item.level,
    text: item.text,
    preview: item.preview,
  }))
)

function jumpTo(i: number): void {
  outlineActive.value = i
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
  loaded.value = true
  statusText.value = '已保存'
}

function onEdit(md: string): void {
  content.value = md
  markDirty()
}

async function loadEntities(id: string): Promise<void> {
  try {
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
  // 文档没加载成功时编辑器不接受编辑（见模板 disabled 的种子态），这里再兜一层
  if (!loaded.value) return
  dirty.value = true
  statusText.value = '正在保存…'
  clearTimeout(saveTimer)
  // 改正文会触发后端重切 + 重向量化，所以停下来再存，不跟着每次击键打接口
  saveTimer = setTimeout(() => { void saveNow() }, 1200)
}

async function saveNow(): Promise<void> {
  clearTimeout(saveTimer)
  if (!props.docId) return
  if (!loaded.value || store.currentDoc?.id !== props.docId) {
    statusText.value = loadError.value || '文档尚未加载完成'
    return
  }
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
  if (ok) {
    dirty.value = false
    statusText.value = '已保存'
  } else {
    // 失败保留 dirty：切走/卸载时的补存仍会把它带上，且提示保持可见
    statusText.value = store.error || '保存失败'
  }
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
    statusText.value = toFriendlyMessage(err, '续写失败，可重试')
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
  if (oldId && oldId !== id && dirty.value && loaded.value && title.value.trim() && content.value.trim()) {
    await store.updateDoc(oldId, {
      title: title.value.trim(),
      content: content.value,
      summary: summary.value.trim(),
    })
  }
  statusText.value = ''
  outlineActive.value = -1
  closeMore()
  // 先清空编辑器种子：加载失败时编辑区不会拿上一篇的正文顶包，也不会写回新文档
  title.value = ''
  content.value = ''
  contentSeed.value = ''
  summary.value = ''
  entities.value = []
  dirty.value = false
  loaded.value = false
  loadError.value = ''
  if (!id) return
  await Promise.all([store.loadDoc(id), loadEntities(id)])
  if (store.currentDoc?.id !== id) {
    loadError.value = store.error || '文档加载失败，请重试'
    return
  }
  syncFromDoc()
  await highlight()
}, { immediate: true })

// 同一篇里换命中切片（检索结果列表连点时）：docId 没变，watch 不会触发，这里单独补
watch(() => props.highlightChunkId, async (chunkId, oldChunk) => {
  if (!chunkId || chunkId === oldChunk) return
  if (!loaded.value || store.currentDoc?.id !== props.docId) return
  await highlight()
})

onUnmounted(() => {
  clearTimeout(saveTimer)
  window.removeEventListener('resize', closeTip)
  document.removeEventListener('keydown', onMoreKeydown)
  // 离开知识库页时编辑器随之卸载，未存上的改动补一枪（fire-and-forget）
  if (dirty.value && loaded.value && props.docId && title.value.trim() && content.value.trim()) {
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
  /* 参考图布局：三栏从左到右排布（卡片盒 | 大纲 | 纸面），
     余量留给右侧——不再把整组居中，宽屏不会在抽屉旁留出大空洞 */
  justify-content: flex-start;
  gap: clamp(var(--spacing-16), 2.5vw, var(--spacing-32));
  padding: var(--spacing-16) var(--spacing-24) var(--spacing-32);
}

/* 折叠开关：左列左上角的小幽灵图标（双箭头），无文字；
   展开时 « 、收起时 » （原地旋转 180°，状态自己说话）；
   高度读 --control-h-sm，≤992 随整列隐去 */
.outline-toggle {
  flex: none;
  align-self: flex-start;
  width: var(--control-h-sm);
  height: var(--control-h-sm);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 0;
  background: transparent;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  color: var(--text-secondary);
  cursor: pointer;
}
.outline-toggle:hover {
  color: var(--kb-zhu);
  background: color-mix(in srgb, var(--kb-zhu) 10%, transparent);
}
.outline-toggle:focus-visible {
  outline: none;
  color: var(--kb-zhu);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--kb-zhu) 22%, transparent);
}
/* 图标 16px；收起态原地翻转成 »，配合列的消失/出现 */
.outline-toggle svg {
  width: 1rem;
  height: 1rem;
  transition: transform 0.18s cubic-bezier(0.2, 0.7, 0.2, 1);
}
.outline-toggle[aria-expanded='false'] svg { transform: rotate(180deg); }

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
/* 空态不再摆虚线框（新笔记不需要导读）：入口收敛成 meta 行里的一条文字链 */
.meta-add {
  padding: 0;
  background: none;
  border: none;
  font: inherit;
  font-size: 0.7692rem;
  color: var(--text-tertiary);
  cursor: pointer;
}
.meta-add:hover { color: var(--kb-zhu); }
.meta-add:focus-visible {
  outline: none;
  border-radius: var(--radius-xs);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--kb-zhu) 22%, transparent);
}
.doc-summary:focus-visible {
  outline: none;
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--kb-zhu) 22%, transparent);
}

/* ── 小节大纲 ── */
/* 整列（顶部折叠开关 + 列表）sticky：滚正文时大纲仍在原地。
   列宽随窗口走（14vw 夹在 10–16rem），宽屏不再是一条固定窄条；
   列表自身不带滚动条——多出来的小节交给页面滚，项内省略、悬浮看全文 */
.outline-col {
  flex: none;
  width: clamp(10rem, 14vw, 16rem);
  position: sticky;
  top: var(--spacing-8);
  display: flex;
  flex-direction: column;
  gap: var(--spacing-8);
}

.outline {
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
   横向用 auto 边距：在大纲右侧的「剩余空间」里居中——
   这样收起大纲时列表消失、列位仍在，纸面位置不跳（对齐参考图两态）。 */
.paper {
  flex: 1;
  min-width: 0;
  max-width: 60rem;
  margin-inline: auto;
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

/* 规范档 ≤992：中屏以下收起大纲（整列带底部开关一起隐去），笺纸拿满宽度 */
@media (max-width: 991.98px) {
  .outline-col { display: none; }
  .sheet { padding: var(--spacing-12) var(--spacing-16) var(--spacing-24); }
}
</style>
