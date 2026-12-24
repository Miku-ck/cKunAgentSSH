<template>
  <div class="kgp">
    <div class="kgp-workbench">
      <!-- 左：星表（搜索 + 星座筛选 + 目录树） -->
      <aside class="kgp-rail" aria-label="星表">
        <header class="kgp-rail-head">
          <h2 class="kgp-rail-title">星表</h2>
          <span class="kgp-rail-count">{{ graphCounts.docs }} 笔记</span>
        </header>

        <div class="kgp-search">
          <input
            ref="filterRef"
            v-model="settings.filterText"
            type="text"
            class="kgp-filter-input"
            placeholder="搜笔记、实体，或 folder:文件夹"
            aria-label="搜索图谱节点"
            spellcheck="false"
            autocomplete="off"
          />
          <button
            v-if="settings.filtering"
            type="button"
            class="kgp-filter-clear"
            aria-label="清空筛选"
            @click="clearFilter"
          >×</button>
        </div>

        <div class="kgp-rail-scroll">
          <section class="kgp-sec">
            <div class="kgp-sec-head">
              <span>目录</span>
              <span class="kgp-sec-meta">
                <button v-if="settings.filtering" type="button" class="kgp-clear-inline" @click="resetFilter">清除</button>
                <span>{{ treeHead }}</span>
              </span>
            </div>
            <ul class="kgp-tree">
              <li v-for="g in hitGroups" :key="g.key" class="kgp-tree-group">
                <div
                  v-if="g.header !== null"
                  class="kgp-tree-row is-folder"
                  :class="{ 'is-on': selection.selectedId === g.headerTarget }"
                >
                  <button type="button" class="kgp-tree-main" @click="onRowClick(g.headerTarget)">
                    <span class="kgp-dot is-folder"></span>
                    <span class="kgp-tree-label">{{ g.header }}</span>
                    <span class="kgp-tree-count">{{ g.items.length }}</span>
                  </button>
                  <button
                    v-if="g.headerTarget"
                    type="button"
                    class="kgp-tree-filter"
                    :class="{ 'is-on': folderActive(g.headerTarget) }"
                    :aria-pressed="folderActive(g.headerTarget)"
                    :aria-label="`筛选文件夹：${g.header}`"
                    :title="folderActive(g.headerTarget) ? '取消筛选' : '筛选此文件夹'"
                    @click="soloFolder(g.headerTarget)"
                  >
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" width="12" height="12" aria-hidden="true">
                      <path d="M3 5h18l-7 8v5l-4 2v-7z"/>
                    </svg>
                  </button>
                </div>
                <button
                  v-for="it in g.items"
                  :key="it.id"
                  type="button"
                  class="kgp-tree-row is-doc"
                  :class="{ 'is-on': selection.selectedId === it.id }"
                  @click="onRowClick(it.id)"
                >
                  <span class="kgp-tree-label">{{ it.label }}</span>
                </button>
              </li>
            </ul>
            <p v-if="treeTruncated" class="kgp-tree-note">节点过多，请输入关键字缩小范围</p>
            <p v-else-if="!hitGroups.length" class="kgp-tree-note">没有匹配的节点</p>
          </section>
        </div>

        <footer class="kgp-rail-foot">
          <input
            id="kgp-hide-isolated"
            type="checkbox"
            :checked="!settings.showIsolated"
            @change="onToggleIsolated"
          />
          <label for="kgp-hide-isolated">隐藏孤立节点</label>
          <span class="kgp-rail-note">已隐藏 {{ graphCounts.hidden }}</span>
        </footer>
      </aside>

      <!-- 中：画布 + 投影 / 适应 / 设置 / 重载 -->
      <section class="kgp-stage" aria-label="知识图谱画布">
        <!-- 挂载区带 key：切档时整棵视图树重建，.kgp-view 的一次性淡入随之重放 -->
        <div class="kgp-view" :key="viewMode">
          <KnowledgeGraphView v-if="viewMode === 'flat'" ref="graphRef" :embedded="true" />
          <KnowledgeStarGraph v-else-if="viewMode === 'star'" ref="starRef" :embedded="true" />
          <KnowledgeGalaxyView
            v-else-if="viewMode === 'galaxy'"
            ref="galaxyRef"
            :embedded="true"
            @switch-view="onSwitchView"
          />
          <KnowledgeRadialTree v-else-if="viewMode === 'radial'" ref="radialRef" :embedded="true" />
          <KnowledgeConcentric v-else-if="viewMode === 'concentric'" ref="concentricRef" :embedded="true" />
        </div>

        <div class="kgp-tools-wrap">
          <div class="kgp-tools">
            <div class="kgp-seg" role="group" aria-label="投影方式">
              <button
                v-for="v in VIEWS"
                :key="v.id"
                type="button"
                class="kgp-seg-btn"
                :aria-pressed="viewMode === v.id"
                @click="setView(v.id)"
              >{{ v.label }}</button>
            </div>
            <button
              type="button"
              class="kgp-icon-btn"
              aria-label="适应画布"
              title="适应画布"
              @click="fitOrReset()"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" width="15" height="15" aria-hidden="true">
                <path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>
              </svg>
            </button>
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
            <button
              type="button"
              class="kgp-icon-btn"
              aria-label="重新加载"
              title="重新加载"
              @click="reload()"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" width="15" height="15" aria-hidden="true">
                <path d="M20 12a8 8 0 1 1-2.34-5.66"/>
                <path d="M20 4v4h-4"/>
              </svg>
            </button>
          </div>
          <KnowledgeGraphSettings
            v-if="settingsOpen"
            :meta-line="metaLine"
            :galaxy="viewMode === 'galaxy'"
            @close="settingsOpen = false"
          />
        </div>
      </section>

      <!-- 右：常驻检视列 -->
      <KnowledgeGraphInspector :counts="graphCounts" :folders="folderRows" @locate="locate" />
    </div>

    <footer class="kgp-status">
      <span class="kgp-status-count">{{ countLabel }}</span>
      <span class="kgp-status-sep" aria-hidden="true"></span>
      <span class="kgp-status-ctx">{{ contextLabel }}</span>
      <span class="kgp-status-hints">Esc 取消选中 · / 搜索 · Ctrl+F 定位</span>
    </footer>
  </div>
</template>

<script setup lang="ts">
/**
 * 知识图谱页（顶级页签）—— 单页工作台。
 *
 * 一屏三栏 + 底部状态条，不切模式：
 *   左：星表（搜索、星座筛选、目录树）
 *   中：当前投影视图 + 右上角投影切换 / 适应 / 显示设置 / 重新加载
 *   右：常驻检视列（未选中显示全图概览，选中后显示笔记 / 实体 / 文件夹摘要）
 *
 * 五档视图仍由 VIEWS 表驱动，各自经 defineExpose 暴露同型契约
 * （fitView / reload / zoomPercent / locateNode / graphCounts / matchCount /
 * nodeDirectory / playEntrance），本文件不复制它们的画布判据。选中态经
 * knowledge-graph-selection store 汇总给检视列与左轨，动作回调由视图注册。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useKnowledgeStore } from '@/stores/knowledge'
import { useKnowledgeGraphSettingsStore } from '@/stores/knowledge-graph-settings'
import { useKnowledgeGraphSelectionStore } from '@/stores/knowledge-graph-selection'
import { type KgNodeDirItem } from '../../composables/useKnowledgeGraph'
import { KG_MAX_NODES } from '../../composables/knowledge-graph/limits'
import KnowledgeGraphView from './KnowledgeGraphView.vue'
import KnowledgeStarGraph from './KnowledgeStarGraph.vue'
import KnowledgeGalaxyView from './KnowledgeGalaxyView.vue'
import KnowledgeRadialTree from './KnowledgeRadialTree.vue'
import KnowledgeConcentric from './KnowledgeConcentric.vue'
import KnowledgeGraphInspector from './KnowledgeGraphInspector.vue'
import KnowledgeGraphSettings from './KnowledgeGraphSettings.vue'

/** 目录树 DOM 行数闸：画布上限即上限，全部平铺既慢也翻不到底 */
const MAX_HIT_ITEMS = KG_MAX_NODES

/** 视图档位表：**加一档只动这里**（外加一个组件 ref 与一段挂载分支） */
const VIEWS = [
  { id: 'galaxy', label: '星河' },
  { id: 'star', label: '星图' },
  { id: 'flat', label: '平面' },
  { id: 'radial', label: '径向树' },
  { id: 'concentric', label: '同心圆' },
] as const
type ViewMode = (typeof VIEWS)[number]['id']

/** 左轨星座色点：按目录顺序轮转，只作分组提示，不参与画布着色 */
const FOLDER_COLORS = [
  'var(--accent-cyan)',
  'var(--accent-green)',
  'var(--accent-orange)',
  'var(--accent-purple)',
  'var(--kb-zhu)',
  'var(--accent-yellow)',
  'var(--accent-indigo)',
]

const store = useKnowledgeStore()
const settings = useKnowledgeGraphSettingsStore()
const selection = useKnowledgeGraphSelectionStore()
const graphRef = ref<InstanceType<typeof KnowledgeGraphView> | null>(null)
const starRef = ref<InstanceType<typeof KnowledgeStarGraph> | null>(null)
const galaxyRef = ref<InstanceType<typeof KnowledgeGalaxyView> | null>(null)
const radialRef = ref<InstanceType<typeof KnowledgeRadialTree> | null>(null)
const concentricRef = ref<InstanceType<typeof KnowledgeConcentric> | null>(null)
/** 视图模式：档位见 VIEWS，切换即换挂载组件。
 * 默认星图：一簇一个文件夹，结构一眼可读，作为第一眼的默认视图 */
const viewMode = ref<ViewMode>('star')

/** 当前模式的画布控制源：各视图 expose 同名同型（nodeDirectory / graphCounts /
 * matchCount），导航与计数读它 —— 每种模式下导航都有数据源 */
const activeRef = computed(() =>
  viewMode.value === 'flat' ? graphRef.value
    : viewMode.value === 'star' ? starRef.value
      : viewMode.value === 'galaxy' ? galaxyRef.value
        : viewMode.value === 'radial' ? radialRef.value
          : concentricRef.value)
/** 非平面视图的句柄：这四档 expose 完全同型（focusNode + resetView），
 *  定位与复位共用；平面走 fitView / locateNode，不进这张表 */
const svgViewRef = computed(() =>
  viewMode.value === 'star' ? starRef.value
    : viewMode.value === 'galaxy' ? galaxyRef.value
      : viewMode.value === 'radial' ? radialRef.value
        : viewMode.value === 'concentric' ? concentricRef.value
          : null)

const settingsOpen = ref(false)
const filterRef = ref<HTMLInputElement | null>(null)

const graphCounts = computed(() => activeRef.value?.graphCounts ?? { folders: 0, docs: 0, hidden: 0 })

/** 目录数据：只列文件夹与笔记 —— 实体是点画布节点看检视的信息层，不是导航目标 */
const allDirs = computed<KgNodeDirItem[]>(() =>
  (activeRef.value?.nodeDirectory ?? []).filter(it => it.kind !== 'entity'))

/** 搜索过滤：有输入按关键字筛（含 `folder:<id>` 机器格式），无输入 = 全量导航 */
const treeItems = computed<KgNodeDirItem[]>(() => {
  const raw = settings.filterText.trim()
  if (!raw) return allDirs.value.slice(0, MAX_HIT_ITEMS)
  const folderPrefix = 'folder:'
  if (raw.startsWith(folderPrefix)) {
    const fid = raw.slice(folderPrefix.length)
    return allDirs.value.filter(it => it.folderId === fid).slice(0, MAX_HIT_ITEMS)
  }
  const q = raw.toLowerCase()
  return allDirs.value.filter(it =>
    it.label.toLowerCase().includes(q) || it.folderName.toLowerCase().includes(q)).slice(0, MAX_HIT_ITEMS)
})

const treeTruncated = computed(() =>
  treeItems.value.length >= MAX_HIT_ITEMS && allDirs.value.length > MAX_HIT_ITEMS)

const treeHead = computed(() =>
  settings.filtering ? `匹配 ${treeItems.value.length} 项` : `全部 ${allDirs.value.length} 项`)

/** 目录分组：文件夹作组头（组头可定位文件夹节点），笔记按 folderId 挂进组里；
 * 没有文件夹的笔记归「未归档」。组顺序跟随 nodeDirectory（文件夹在前）。 */
interface KgHitGroup {
  key: string
  header: string | null
  /** 组头可定位的节点 id（文件夹组头 = 文件夹节点）；纯组头（未归档）为 null */
  headerTarget: string | null
  items: KgNodeDirItem[]
}

function groupDirectory(items: KgNodeDirItem[]): KgHitGroup[] {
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
  for (const it of items) {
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
}

const hitGroups = computed<KgHitGroup[]>(() => groupDirectory(treeItems.value))
const allGroups = computed<KgHitGroup[]>(() => groupDirectory(allDirs.value))

/** 星座筛选行：始终按全量目录给，不随搜索抖动 */
const folderRows = computed(() => {
  const rows: { id: string; name: string; count: number; color: string }[] = []
  for (const g of allGroups.value) {
    if (!g.headerTarget) continue
    rows.push({
      id: g.headerTarget,
      name: g.header ?? '未命名文件夹',
      count: g.items.length,
      color: FOLDER_COLORS[rows.length % FOLDER_COLORS.length],
    })
  }
  return rows
})

function folderActive(id: string | null): boolean {
  return !!id && settings.filterText.trim() === `folder:${id}`
}

/** 点文件夹行的筛选钮 = 独奏该文件夹（沿用既有 folder:<id> 机器筛选），再点一次复位 */
function soloFolder(id: string | null): void {
  if (!id) return
  const next = `folder:${id}`
  settings.filterText = settings.filterText.trim() === next ? '' : next
}

function resetFilter(): void {
  settings.filterText = ''
}

function clearFilter(): void {
  settings.filterText = ''
  filterRef.value?.focus()
}

function onToggleIsolated(e: Event): void {
  const checked = (e.target as HTMLInputElement).checked
  settings.showIsolated = !checked
}

/** 目录行点击：定位 + 选中，检视列随之切换。
 * 平面走 locateNode（自身含选中）；其余四档 focusNode 只居中，选中另走 selection.select。 */
function locate(id: string): void {
  if (viewMode.value === 'flat') {
    graphRef.value?.locateNode(id, true)
    return
  }
  svgViewRef.value?.focusNode(id)
  selection.select(id)
}

function onRowClick(targetId: string | null): void {
  if (targetId) locate(targetId)
}

/** 模式切换：按钮传字符串，过一遍白名单再落 ref（不裸收） */
const VIEW_IDS = new Set<string>(VIEWS.map(v => v.id))
function setView(v: string): void {
  if (VIEW_IDS.has(v)) viewMode.value = v as ViewMode
}

/** 子视图主动请求切档（如星河档 WebGL 不可用时点击「切回星图」） */
function onSwitchView(v: ViewMode): void {
  setView(v)
}

/** 适应画布：平面 = fitView 收拢全图；其余四档 = resetView 复位视口与选中。
 *  两个入口都连显示设置一并还原默认（2026-12-15 用户指定）——否则滑块停在上次的值，
 *  画面不是初始状态，「适应」就只适应了一半。 */
function fitOrReset() {
  settings.resetDefaults()
  if (viewMode.value === 'flat') graphRef.value?.fitView()
  else svgViewRef.value?.resetView()
}

/** 重新加载：五个视图都 expose 了 reload，统一入口省得模板里写分支。
 *  与「适应画布」同口径，先还原显示设置再重拉，避免旧调节参数混进新数据。 */
function reload() {
  settings.resetDefaults()
  void activeRef.value?.reload()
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

/** 底部状态条：当前选中 / 筛选上下文 */
const contextLabel = computed(() => {
  if (selection.selectedDoc) return `选中：${selection.selectedDoc.title}`
  if (selection.selectedFolder) return `选中：${selection.selectedFolder.name}`
  if (selection.selectedEntity) return `选中：${selection.selectedEntity.name}`
  if (selection.entitySummary) return `选中：${selection.entitySummary.name}`
  if (settings.filtering) {
    const raw = settings.filterText.trim()
    if (raw.startsWith('folder:')) {
      const row = folderRows.value.find(f => f.id === raw.slice(7))
      return `筛选：${row?.name ?? '文件夹'}`
    }
    return `筛选：${raw}`
  }
  return '未选中'
})

function onGlobalKeydown(e: KeyboardEvent) {
  const target = e.target as HTMLElement | null
  const typing = !!target && (
    target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)
  // Ctrl/Cmd+F 与 / 聚焦星表搜索框：图谱页挂载时才监听，不与其他页签抢快捷键
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'f') {
    e.preventDefault()
    filterRef.value?.focus()
    filterRef.value?.select()
    return
  }
  if (e.key === '/' && !typing && !e.ctrlKey && !e.metaKey && !e.altKey) {
    e.preventDefault()
    filterRef.value?.focus()
    filterRef.value?.select()
  }
}

onMounted(() => {
  // 图谱本体自己会拉文档与关系；这里只补状态条与概览的计数
  void store.loadStats()
  window.addEventListener('keydown', onGlobalKeydown)
})

onUnmounted(() => {
  window.removeEventListener('keydown', onGlobalKeydown)
})
</script>

<style scoped src="./knowledge-graph-page.css"></style>
