<template>
  <div class="kgp">
    <header class="kgp-head">
      <h2 class="kgp-name">知识图谱</h2>
      <span class="kgp-count">{{ countLabel }}</span>
      <!-- 画布控件并入页头一行：工具条曾浮在画布右上角，与页头叠成两排；现在归拢到页头右侧 -->
      <div class="kgp-tools">
        <div ref="filterWrapRef" class="kgp-filter">
          <input
            ref="filterRef"
            v-model="settings.filterText"
            type="text"
            class="kgp-filter-input"
            placeholder="图谱节点导航"
            aria-label="图谱节点导航"
            spellcheck="false"
            autocomplete="off"
            @focus="listOpen = true"
            @keydown="onFilterKeydown"
          />
          <button
            v-if="settings.filtering"
            type="button"
            class="kgp-filter-clear"
            aria-label="清空筛选"
            @click="clearFilter"
          >×</button>
          <!-- 命中列表 = 导航 + 筛选二合一（对标参考产品的「图谱节点导航」卡）：
               空输入列全量节点，有输入只列命中项；按知识库目录分组（文件夹作组头、
               笔记缩进挂在组下），点击行选中并居中，列表不关便于连续跳转 -->
          <div v-if="listOpen" class="kgp-hits" role="listbox" aria-label="图谱节点导航">
            <div class="kgp-hits-head">{{ hitsHead }}</div>
            <button
              v-for="(row, i) in hitRows"
              :key="row.key"
              type="button"
              class="kgp-hit"
              :class="[row.type === 'header' ? 'is-header' : 'is-nested', { 'is-active': i === hitIndex }]"
              role="option"
              :aria-selected="i === hitIndex ? 'true' : 'false'"
              @pointerenter="hitIndex = i"
              @click="onRowClick(row)"
            >
              <span v-if="row.dotKind" class="kgp-hit-dot" :class="`is-${row.dotKind}`" aria-hidden="true"></span>
              <span class="kgp-hit-label">{{ row.label }}</span>
              <span v-if="row.count !== null" class="kgp-hit-count">{{ row.count }}</span>
            </button>
            <p v-if="hitsTruncated" class="kgp-hits-note">节点过多，请输入关键字缩小范围</p>
            <p v-else-if="!hitRows.length" class="kgp-hits-note">没有匹配的节点</p>
          </div>
        </div>
        <span class="kgp-sep" aria-hidden="true"></span>
        <!-- 视图模式：档位由 VIEWS 表驱动（分组 = optgroup），加档只动那张表。
             默认星图——进图谱第一眼就是「哪个文件夹有多少笔记」 -->
        <select :value="viewMode" class="kgp-mode" aria-label="视图模式" @change="onModeChange">
          <optgroup v-for="g in viewGroups" :key="g.name" :label="g.name">
            <option v-for="v in g.views" :key="v.id" :value="v.id">{{ v.label }}</option>
          </optgroup>
        </select>
        <span class="kgp-sep" aria-hidden="true"></span>
        <!-- 显示设置 = 纯图标按钮，压轴放最右：与「设置」语义的通用位置一致，也不挤占画布控件 -->
        <button
          type="button"
          class="kgp-settings-btn"
          :class="{ 'is-open': settingsOpen }"
          aria-label="显示设置"
          title="显示设置"
          @click="settingsOpen = !settingsOpen"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" width="15" height="15" aria-hidden="true">
            <circle cx="12" cy="12" r="3.2"/>
            <path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-1.87-.34 1.7 1.7 0 0 0-1.03 1.56V21a2 2 0 1 1-4 0v-.09a1.7 1.7 0 0 0-1.11-1.56 1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.7 1.7 0 0 0 .34-1.87 1.7 1.7 0 0 0-1.56-1.03H3a2 2 0 1 1 0-4h.09A1.7 1.7 0 0 0 4.65 8.9a1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.7 1.7 0 0 0 1.87.34h.08A1.7 1.7 0 0 0 10.12 3V3a2 2 0 1 1 4 0v.09a1.7 1.7 0 0 0 1.03 1.56 1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.7 1.7 0 0 0-.34 1.87v.08a1.7 1.7 0 0 0 1.56 1.03H21a2 2 0 1 1 0 4h-.09a1.7 1.7 0 0 0-1.51 1.03z"/>
          </svg>
        </button>
      </div>
      <!-- 非模态浮层卡：锚在页头下缘右对齐，不遮画布。视图操作（适应画布/重新加载）已收进这里 -->
      <KnowledgeGraphSettings
        v-if="settingsOpen"
        :meta-line="metaLine"
        @close="settingsOpen = false"
        @fit="fitOrReset()"
        @reload="reload()"
      />
    </header>

    <!-- 挂载区带 key：切档时整棵视图树重建，.kgp-view 的一次性淡入随之重放 -->
    <div class="kgp-view" :key="viewMode">
      <KnowledgeGraphView v-if="viewMode === 'flat'" ref="graphRef" />
      <KnowledgeStarGraph v-else-if="viewMode === 'star'" ref="starRef" />
      <KnowledgeRadialTree v-else-if="viewMode === 'radial'" ref="radialRef" />
      <KnowledgeConcentric v-else-if="viewMode === 'concentric'" ref="concentricRef" />
    </div>
  </div>
</template>

<script setup lang="ts">
/**
 * 知识图谱页（顶级页签）。
 *
 * 图谱是**跨笔记的全局视图**：它回答的是「这些笔记合起来讲了什么」，而知识库页
 * 回答的是「这一篇写什么」。两者混在一页里时，页内视图切换会把「我现在在看什么」
 * 变成一个需要读状态才知道的问题，所以拆成并列的两个顶级入口。
 *
 * 这里做页头（画布控件 + 筛选 + 显示面板触发）与整页骨架；布局、交互与画布逻辑全在
 * KnowledgeGraphView 里（经 defineExpose 暴露 fitView / reload / zoomPercent /
 * locateNode / graphCounts / matchCount / nodeDirectory / playEntrance），本文件不复制它的任何判据。
 */
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useKnowledgeStore } from '@/stores/knowledge'
import { useKnowledgeGraphSettingsStore } from '@/stores/knowledge-graph-settings'
import { type KgNodeDirItem } from '../../composables/useKnowledgeGraph'
import { KG_MAX_NODES } from '../../composables/knowledge-graph/limits'
import KnowledgeGraphView from './KnowledgeGraphView.vue'
import KnowledgeStarGraph from './KnowledgeStarGraph.vue'
import KnowledgeRadialTree from './KnowledgeRadialTree.vue'
import KnowledgeConcentric from './KnowledgeConcentric.vue'
import KnowledgeGraphSettings from './KnowledgeGraphSettings.vue'

/** 命中列表 DOM 行数闸：画布上限即上限，全部平铺既慢也翻不到底 */
const MAX_HIT_ITEMS = KG_MAX_NODES

/** 视图档位表：**加一档只动这里**（外加一个组件 ref 与一段挂载分支）。
 *  group = 下拉里的 optgroup 分组；数组顺序 = 下拉里看到的顺序 */
const VIEWS = [
  { id: 'flat', label: '平面', group: '网络' },
  { id: 'star', label: '星图', group: '网络' },
  { id: 'radial', label: '径向树', group: '层级' },
  { id: 'concentric', label: '同心圆', group: '层级' },
] as const
type ViewMode = (typeof VIEWS)[number]['id']

const store = useKnowledgeStore()
const settings = useKnowledgeGraphSettingsStore()
const graphRef = ref<InstanceType<typeof KnowledgeGraphView> | null>(null)
const starRef = ref<InstanceType<typeof KnowledgeStarGraph> | null>(null)
const radialRef = ref<InstanceType<typeof KnowledgeRadialTree> | null>(null)
const concentricRef = ref<InstanceType<typeof KnowledgeConcentric> | null>(null)
/** 视图模式：档位见 VIEWS，切换即换挂载组件。
 * 默认星图：一簇一个文件夹，结构一眼可读，作为第一眼的默认视图 */
const viewMode = ref<ViewMode>('star')
/** 下拉分组：按 VIEWS 顺序把连续同 group 的档位并成一个 optgroup */
const viewGroups = computed(() => {
  const groups: { name: string; views: (typeof VIEWS)[number][] }[] = []
  for (const v of VIEWS) {
    const last = groups[groups.length - 1]
    if (last && last.name === v.group) last.views.push(v)
    else groups.push({ name: v.group, views: [v] })
  }
  return groups
})
/** 当前模式的画布控制源：各视图 expose 同名同型（nodeDirectory / graphCounts /
 * matchCount），导航与计数读它 —— 每种模式下导航都有数据源 */
const activeRef = computed(() =>
  viewMode.value === 'flat' ? graphRef.value
    : viewMode.value === 'star' ? starRef.value
      : viewMode.value === 'radial' ? radialRef.value
        : concentricRef.value)
/** 非平面视图的句柄：这三档 expose 完全同型（focusNode + resetView），
 *  定位与复位共用；平面走 fitView / locateNode，不进这张表 */
const svgViewRef = computed(() =>
  viewMode.value === 'star' ? starRef.value
    : viewMode.value === 'radial' ? radialRef.value
      : viewMode.value === 'concentric' ? concentricRef.value
        : null)

const settingsOpen = ref(false)
const listOpen = ref(false)
const hitIndex = ref(0)
const filterRef = ref<HTMLInputElement | null>(null)
const filterWrapRef = ref<HTMLElement | null>(null)

/** 命中列表项：有输入按关键字筛（含 `folder:<id>` 机器格式），无输入 = 全量导航。
 * 只列文件夹与笔记 —— 这是「图谱节点导航」，实体不进来：实体是点画布节点
 * 看面板的信息层，不是导航目标，混在导航里只会把目录撑长。 */
const hitItems = computed<KgNodeDirItem[]>(() => {
  const all = (activeRef.value?.nodeDirectory ?? []).filter(it => it.kind !== 'entity')
  const raw = settings.filterText.trim()
  if (!raw) return all.slice(0, MAX_HIT_ITEMS)
  const folderPrefix = 'folder:'
  let filtered: KgNodeDirItem[]
  if (raw.startsWith(folderPrefix)) {
    const fid = raw.slice(folderPrefix.length)
    filtered = all.filter(it => (it.kind === 'folder' || it.kind === 'doc') && it.folderId === fid)
  } else {
    const q = raw.toLowerCase()
    filtered = all.filter(it =>
      it.label.toLowerCase().includes(q) || it.folderName.toLowerCase().includes(q))
  }
  return filtered.slice(0, MAX_HIT_ITEMS)
})

const hitsTruncated = computed(() => {
  const all = activeRef.value?.nodeDirectory ?? []
  return hitItems.value.length >= MAX_HIT_ITEMS && all.length > MAX_HIT_ITEMS
})

/** 目录分组：文件夹作组头（组头可点击定位文件夹节点），笔记按 folderId 挂进组里；
 * 没有文件夹的笔记归「未归档」。组顺序跟随 nodeDirectory（文件夹在前）。 */
interface KgHitGroup {
  key: string
  header: string | null
  /** 组头可定位的节点 id（文件夹组头 = 文件夹节点）；纯组头（未归档/实体）为 null */
  headerTarget: string | null
  items: KgNodeDirItem[]
}

const hitGroups = computed<KgHitGroup[]>(() => {
  const groups: KgHitGroup[] = []
  const byFolder = new Map<string, KgHitGroup>()
  const folderGroup = (fid: string, name: string) => {
    let g = byFolder.get(fid)
    if (!g) {
      g = { key: `f:${fid}`, header: name || '未命名文件夹', headerTarget: fid, items: [] }
      byFolder.set(fid, g)
      groups.push(g)
    }
    return g
  }
  let ungrouped: KgHitGroup | null = null
  for (const it of hitItems.value) {
    if (it.kind === 'folder') {
      folderGroup(it.folderId || it.id, it.label)
    } else if (it.kind === 'doc' && it.folderId) {
      folderGroup(it.folderId, it.folderName).items.push(it)
    } else {
      if (!ungrouped) {
        ungrouped = { key: 'ungrouped', header: '未归档', headerTarget: null, items: [] }
        groups.push(ungrouped)
      }
      ungrouped.items.push(it)
    }
  }
  return groups
})

/** 目录式命中行：组头行 + 缩进条目行，扁平化供键盘 ↑↓/Enter 走索引 */
interface KgHitRow {
  key: string
  type: 'header' | 'item'
  label: string
  /** 点击/回车要定位的节点 id（组头 = 文件夹节点，条目 = 自身） */
  targetId: string | null
  /** 组头右侧的同组条数徽标；条目行为 null */
  count: number | null
  /** 行首色点档；纯组头（未归档）不带点。实体不进导航，没有 entity 档 */
  dotKind: 'folder' | 'doc' | null
}

const hitRows = computed<KgHitRow[]>(() => {
  const rows: KgHitRow[] = []
  for (const g of hitGroups.value) {
    if (g.header !== null) {
      rows.push({
        key: `h:${g.key}`,
        type: 'header',
        label: g.header,
        targetId: g.headerTarget,
        count: g.items.length,
        dotKind: g.headerTarget ? 'folder' : null,
      })
    }
    for (const it of g.items) {
      // items 里只可能是笔记（文件夹走了组头、实体在源头已被滤掉），仍写成判断而非断言
      rows.push({ key: `i:${it.id}`, type: 'item', label: it.label, targetId: it.id, count: null, dotKind: it.kind === 'folder' ? 'folder' : 'doc' })
    }
  }
  return rows
})

const hitsHead = computed(() =>
  settings.filtering ? `匹配 ${hitItems.value.length}` : `全部节点 ${hitItems.value.length}`)

// 输入变化回到列表头，别让高亮停在看不见的行上
watch(() => settings.filterText, () => {
  hitIndex.value = 0
  listOpen.value = true
})

function onFilterKeydown(e: KeyboardEvent) {
  if (e.key === 'ArrowDown') {
    e.preventDefault()
    hitIndex.value = Math.min(hitIndex.value + 1, hitRows.value.length - 1)
  } else if (e.key === 'ArrowUp') {
    e.preventDefault()
    hitIndex.value = Math.max(hitIndex.value - 1, 0)
  } else if (e.key === 'Enter') {
    e.preventDefault()
    const row = hitRows.value[hitIndex.value]
    if (row?.targetId) locate(row.targetId)
  } else if (e.key === 'Escape') {
    e.preventDefault()
    listOpen.value = false
  }
}

/** 图谱节点导航：定位到目标节点，不选中弹卡（选中是点画布节点才有的动作）。
 * 平面 = 视口居中（locateNode）；其余三档 = 选中 + 节点居中（focusNode）。 */
function locate(id: string) {
  if (viewMode.value === 'flat') graphRef.value?.locateNode(id, false)
  else svgViewRef.value?.focusNode(id)
}

/** 模式下拉改值：select 给的是字符串，过一遍白名单再落 ref（不裸收） */
const VIEW_IDS = new Set<string>(VIEWS.map(v => v.id))
function onModeChange(e: Event): void {
  const v = (e.target as HTMLSelectElement).value
  if (VIEW_IDS.has(v)) viewMode.value = v as ViewMode
}

/** 适应画布：平面 = fitView 收拢全图；其余三档 = resetView 复位视口与选中。
 *  两个入口都连显示设置一并还原默认（2026-12-15 用户指定）——否则滑块停在上次的值，
 *  画面不是初始状态，「适应」就只适应了一半。 */
function fitOrReset() {
  settings.resetDefaults()
  if (viewMode.value === 'flat') graphRef.value?.fitView()
  else svgViewRef.value?.resetView()
}

/** 重新加载：两个视图都 expose 了 reload，统一入口省得模板里写分支。
 *  与「适应画布」同口径，先还原显示设置再重拉，避免旧调节参数混进新数据。 */
function reload() {
  settings.resetDefaults()
  void activeRef.value?.reload()
}

/** 组头行定位文件夹节点，条目行定位自身；都没有就什么都不做 */
function onRowClick(row: KgHitRow) {
  if (row.targetId) locate(row.targetId)
}

function clearFilter() {
  settings.filterText = ''
  filterRef.value?.focus()
}

/** 计数文案：筛选中给「匹配 n / 笔记 m」，平时给「文件夹 n · 笔记 m · 实体 k」 */
const countLabel = computed(() => {
  const counts = activeRef.value?.graphCounts
  if (settings.filtering) {
    return `匹配 ${activeRef.value?.matchCount ?? 0} / 笔记 ${counts?.docs ?? 0}`
  }
  const s = store.stats
  const ent = s ? ` · 实体 ${s.entity_count}` : ''
  return `文件夹 ${counts?.folders ?? 0} · 笔记 ${counts?.docs ?? 0}${ent}`
})

/** 显示面板底部的次要信息行 */
const metaLine = computed(() => {
  const s = store.stats
  const parts: string[] = []
  if (s) parts.push(`实体 ${s.entity_count}`, `关系 ${s.relation_count}`)
  const hidden = activeRef.value?.graphCounts.hidden
  if (hidden !== undefined) parts.push(`已隐藏 ${hidden}`)
  return parts.join(' · ')
})

function onGlobalKeydown(e: KeyboardEvent) {
  // Ctrl/Cmd+F 聚焦本页筛选框：图谱页挂载时才监听，不与其他页签抢快捷键
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f') {
    e.preventDefault()
    filterRef.value?.focus()
    filterRef.value?.select()
  }
}

function onOutsidePointerDown(e: PointerEvent) {
  const el = filterWrapRef.value
  if (!el) return
  if (e.target instanceof Node && el.contains(e.target)) return
  listOpen.value = false
}

onMounted(() => {
  // 图谱本体自己会拉文档与关系；这里只补页头的计数
  void store.loadStats()
  window.addEventListener('keydown', onGlobalKeydown)
  window.addEventListener('pointerdown', onOutsidePointerDown, true)
})

onUnmounted(() => {
  window.removeEventListener('keydown', onGlobalKeydown)
  window.removeEventListener('pointerdown', onOutsidePointerDown, true)
})
</script>

<style scoped>
.kgp {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  /* 页头与视图同底：统一画布底令牌（DESIGN.md 背景条），消除页头 flat 灰与画布彩色之间的接缝 */
  background: var(--canvas-bg);
}

.kgp-head {
  position: relative;
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  height: var(--page-head-h);
  padding: 0 var(--spacing-16);
  border-bottom: 1px solid var(--divider-primary);
  flex-shrink: 0;
}

.kgp-name {
  margin: 0;
  font-size: 1.0769rem;
  font-weight: 600;
  color: var(--text-primary);
}

/* 视图挂载区：把 flex 高度传给当前档位组件；切档重建时一次性淡入（全局动画开关兜底） */
@keyframes kgp-view-in {
  from { opacity: 0; }
  to { opacity: 1; }
}

.kgp-view {
  flex: 1;
  min-height: 0;
  display: flex;
  animation: kgp-view-in var(--transition-fast) ease-out;
}

.kgp-count {
  font-size: 0.7692rem;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

/* 右侧画布控件组：整组推到页头最右（auto 只出现在这里，避免与计数平分空隙） */
.kgp-tools {
  margin-left: auto;
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
}

/* 筛选框 + 命中列表的锚：relative 包着 absolute 的下拉 */
.kgp-filter {
  position: relative;
  display: flex;
  align-items: center;
}

.kgp-filter-input {
  width: 180px;
  height: var(--control-h);
  padding: 0 var(--spacing-8);
  background: var(--bg-input);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  color: var(--text-primary);
  font-size: 0.7692rem;
}

.kgp-filter-input::placeholder {
  color: var(--text-tertiary);
}

.kgp-filter-input:focus {
  outline: none;
  border-color: var(--accent-primary);
}

.kgp-filter-clear {
  position: absolute;
  right: 2px;
  width: 20px;
  height: 20px;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-secondary);
  cursor: pointer;
}

.kgp-filter-clear:hover {
  background: var(--bg-hover);
  color: var(--text-primary);
}

/* 命中列表卡：与显示面板同一套浮层四件套，z 同 --z-menu */
.kgp-hits {
  position: absolute;
  top: 100%;
  left: 0;
  margin-top: var(--spacing-4);
  z-index: var(--z-menu);
  width: 240px;
  max-height: 280px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg);
  padding: var(--spacing-4) 0;
}

.kgp-hits-head {
  padding: 0 var(--spacing-12) var(--spacing-4);
  font-size: 0.7692rem;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

.kgp-hit {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  height: 28px;
  padding: 0 var(--spacing-12);
  border: none;
  background: none;
  text-align: left;
  cursor: pointer;
}

.kgp-hit.is-active,
.kgp-hit:hover {
  background: var(--bg-hover);
}

/* 键盘 ↑↓ 走查的当前位置：2px 主色强调脊（DESIGN.md 强调脊统一 2px），只给 is-active */
.kgp-hit.is-active {
  box-shadow: inset 2px 0 0 var(--accent-primary);
}

.kgp-hit-dot {
  flex: none;
  width: 0.5rem;
  height: 0.5rem;
  border-radius: 50%;
}

/* 行首色点与画布节点同色：文件夹朱红 / 笔记青 / 实体主色，一眼对得上 */
.kgp-hit-dot.is-folder {
  background: color-mix(in srgb, var(--kb-zhu) 55%, transparent);
  border: 1px solid var(--kb-zhu);
}

.kgp-hit-dot.is-doc {
  background: color-mix(in srgb, var(--accent-cyan) 55%, transparent);
  border: 1px solid var(--accent-cyan);
}

.kgp-hit-dot.is-entity {
  background: color-mix(in srgb, var(--accent-primary) 55%, transparent);
  border: 1px solid var(--accent-primary);
}

.kgp-hit-label {
  min-width: 0;
  font-size: 0.7692rem;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 目录式分组：组头 = 文件夹层（加粗、与上一组留一档空隙），条目 = 缩进的笔记 */
.kgp-hit.is-header {
  margin-top: var(--spacing-4);
  font-weight: 600;
}

.kgp-hit.is-nested {
  padding-left: calc(var(--spacing-12) + var(--spacing-12));
}

.kgp-hit-count {
  flex: none;
  margin-left: auto;
  min-width: 1.25rem;
  text-align: right;
  font-size: 0.7692rem;
  font-weight: 400;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

.kgp-hits-note {
  margin: 0;
  padding: var(--spacing-4) var(--spacing-12);
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}

/* 组间分隔：动作区 / 视图模式 / 设置三段，1px 竖线比放大 gap 更清晰且不占宽度 */
.kgp-sep {
  flex: none;
  width: 1px;
  height: 16px;
  background: var(--border-default);
}

/* 视图模式下拉：控件底与输入框同材质、宽高对齐页头一排；当前模式是信息，用主文字色 */
.kgp-mode {
  height: var(--control-h);
  padding: 0 var(--spacing-8);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  background: var(--bg-input);
  color: var(--text-primary);
  font-size: 0.7692rem;
  cursor: pointer;
}

.kgp-mode:hover {
  background: var(--bg-hover);
}

.kgp-mode:focus-visible {
  outline: 2px solid var(--accent-primary);
  outline-offset: 2px;
}

/* 显示设置的图标按钮：与 .btn 同高的方形幽灵钮，开启态描边主色 */
.kgp-settings-btn {
  flex: none;
  width: var(--control-h);
  height: var(--control-h);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 0;
  background: transparent;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  color: var(--text-secondary);
  cursor: pointer;
}

.kgp-settings-btn:hover {
  background: var(--bg-hover);
  color: var(--text-primary);
}

.kgp-settings-btn.is-open {
  border-color: var(--accent-primary);
  color: var(--accent-text);
}
</style>
