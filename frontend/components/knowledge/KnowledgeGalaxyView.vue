<template>
  <div class="kgalaxy">
    <div
      ref="stageRef"
      class="kgalaxy-stage"
      :class="{ 'is-dragging': dragging, 'is-hovering': !!hoverId }"
      @wheel.prevent="onWheel"
      @pointerdown="onStageDown"
      @pointermove="onStageMove"
      @pointerup="onStageUp"
      @pointerleave="onStageLeave"
      @contextmenu.prevent="onStageContextMenu"
      @dblclick="resetView"
    >
      <canvas ref="glRef" class="kgalaxy-gl"></canvas>
      <canvas ref="hudRef" class="kgalaxy-hud"></canvas>

      <!-- 空状态：WebGL 不可用的降级说明与「真空 / 加载 / 报错」共用一套双向居中版式 -->
      <div v-if="!showSky" class="kgalaxy-empty">
        <p class="kgalaxy-empty-title">{{ emptyTitle }}</p>
        <p v-if="emptySub" class="kgalaxy-empty-sub">{{ emptySub }}</p>
        <button
          v-if="glFailed"
          type="button"
          class="btn btn-outline kgalaxy-empty-btn"
          @click="emit('switch-view', 'star')"
        >切回星图</button>
      </div>

      <!-- 坞站只在独立使用时出现：嵌入工作台时显示项在页面设置弹层的「星河」区（口径单一） -->
      <nav v-if="glReady && !embedded" class="kgalaxy-dock" aria-label="星河显示选项" @dblclick.stop @pointerdown.stop @wheel.stop>
        <div class="kgalaxy-dock-row">
          <span class="kgalaxy-chip-label">形态</span>
          <button
            v-for="m in MODES"
            :key="m.id"
            type="button"
            class="kgalaxy-chip"
            :class="{ 'is-on': mode === m.id }"
            :title="m.tip"
            @click="mode = m.id"
          >{{ m.label }}</button>
          <span class="kgalaxy-dock-sep" aria-hidden="true"></span>
          <span class="kgalaxy-chip-label">连线</span>
          <button
            v-for="e in EDGE_MODES"
            :key="e.id"
            type="button"
            class="kgalaxy-chip"
            :class="{ 'is-on': edgeMode === e.id }"
            :title="e.tip"
            @click="edgeMode = e.id"
          >{{ e.label }}</button>
          <span class="kgalaxy-dock-sep" aria-hidden="true"></span>
          <button
            type="button"
            class="kgalaxy-chip"
            :class="{ 'is-on': orbitOn }"
            title="开启或暂停 3D 星轨漂移"
            @click="orbitOn = !orbitOn"
          >漂移</button>
          <button
            type="button"
            class="kgalaxy-chip"
            :class="{ 'is-on': labelsOn }"
            title="显示或隐藏星名"
            @click="labelsOn = !labelsOn"
          >星名</button>
          <span class="kgalaxy-dock-sep" aria-hidden="true"></span>
          <span class="kgalaxy-stats" :title="statsTitle">{{ statsLabel }}</span>
        </div>

        <!-- 星座图例：色点 = 星座色；点选独奏该星座（座外退成远景，镜头推近），再点「全部星域」复位。
             嵌入页面壳层时左轨星表已提供全局星座筛选，这里不再重复一条图例 -->
        <div v-if="constellations.length" class="kgalaxy-dock-row kgalaxy-legend" aria-label="星座图例">
          <button
            type="button"
            class="kgalaxy-const"
            :class="{ 'is-on': soloKey === null }"
            @click="clearSolo"
          >全部星域</button>
          <button
            v-for="c in constellations"
            :key="c.key"
            type="button"
            class="kgalaxy-const"
            :class="{ 'is-on': soloKey === c.key, 'is-dim': soloKey !== null && soloKey !== c.key }"
            :style="{ '--kgx-dot': dotColor(c.colorIndex) }"
            :title="`${c.name}：${c.count} 颗星`"
            @click="toggleSolo(c)"
          >
            <span class="kgalaxy-const-dot" aria-hidden="true"></span>{{ c.name }}
            <span class="kgalaxy-const-count">{{ c.count }}</span>
          </button>
        </div>
      </nav>
    </div>
  </div>

  <KnowledgeDocPanel
    v-if="!embedded && selectedDoc"
    :doc="selectedDoc"
    placement="side"
    @close="clearSelection"
    @navigate="onPanelNavigate"
    @expand="expandSelectedDoc"
  />
  <KnowledgeDocPanel
    v-else-if="!embedded && selectedFolder"
    :folder="selectedFolder"
    placement="side"
    @close="clearSelection"
    @navigate-doc="locateNode"
  />
  <KnowledgeEntityPanel
    v-else-if="!embedded && selectedEntity"
    :entity-id="selectedEntity.id"
    :name-of="nameOf"
    placement="side"
    @close="clearSelection"
    @changed="load"
    @navigate="onNavigate"
    @renamed="applyEntity"
  />
  <!-- 实体星云模式的本地选中：实体图不进 composable 的 id 表，面板凭 entityId 自取详情 -->
  <KnowledgeEntityPanel
    v-if="!embedded && mode === 'entities' && entityPanelId"
    :entity-id="entityPanelId"
    :name-of="entityNameOf"
    placement="side"
    @close="closeEntityPanel"
    @navigate="onEntityNavigate"
    @changed="reloadEntities"
    @renamed="reloadEntities"
  />

  <KgNodeContextMenu
    v-if="menuTarget"
    :target="menuTarget"
    @close="menuTarget = null"
    @open-doc="onMenuOpenDoc"
    @expand-doc="onMenuExpandDoc"
    @filter-folder="onMenuFilterFolder"
    @filter-name="onMenuFilterName"
    @open-entity="onMenuOpenEntity"
    @clear-filter="onMenuClearFilter"
  />
</template>

<script setup lang="ts">
/**
 * 知识图谱星河视图：每篇笔记（或每个实体）是一颗恒星，文件夹（或实体类型）是星座，
 * 共现 / 语义关系是发光星丝。GPU 已解禁（2026-12-16），本档是全项目唯一的 WebGL
 * 渲染面 —— 布局与双模式数据适配在 utils/knowledge-galaxy/knowledge-galaxy-core.ts（纯函数、单测钉死），
 * 实例化缓冲装配在 utils/knowledge-galaxy/knowledge-galaxy-buffers.ts，着色器与渲染器在
 * utils/knowledge-galaxy-{shaders,renderer}.ts；舞台（相机 / 帧循环 / GPU 生命周期）在
 * composables/knowledge-galaxy/stage.ts，本组件只管取数、交互接线与面板。
 *
 * WebGL2 不可用的机器走空状态降级（「切回星图」按钮 emit switch-view 交页面切档），
 * 不做 Canvas2D 双实现 —— 四档 SVG 视图本身就是天然的降级路径。
 * 面板与右键菜单与另四档同一套接线（useKnowledgeGraphPanels），语义不会漂。
 */
import { computed, onUnmounted, ref, watch } from 'vue'
import { storeToRefs } from 'pinia'
import { useKnowledgeGraph } from '../../composables/useKnowledgeGraph'
import { KG_EMPTY_LOADING, KG_EMPTY_SUB, KG_EMPTY_TITLE } from '../../composables/knowledge-graph/empty-copy'
import { useKnowledgeGraphPanels } from '../../composables/useKnowledgeGraphPanels'
import { useKnowledgeGraphSelectionStore } from '@/stores/knowledge-graph-selection'
import { useKnowledgeGraphSettingsStore } from '@/stores/knowledge-graph-settings'
import { fetchEntityGraph } from '../../composables/knowledge-graph/fetchers'
import { GALAXY_NODE_CAP, useGalaxyStage } from '../../composables/knowledge-galaxy/stage'
import KnowledgeEntityPanel from './KnowledgeEntityPanel.vue'
import KnowledgeDocPanel from './KnowledgeDocPanel.vue'
import KgNodeContextMenu from './KgNodeContextMenu.vue'
import {
  buildDocsInputs,
  buildEntityInputs,
  layoutGalaxy,
  type GalaxyEdgeMode,
  type GalaxyMode,
  type GalaxyUniverse,
} from '@/utils/knowledge-galaxy/knowledge-galaxy-core'
import { readGalaxyPalette, type GalaxyRgb } from '@/utils/knowledge-galaxy/knowledge-galaxy-theme'

const emit = defineEmits<{ 'switch-view': [view: 'star'] }>()

/** 嵌入页面壳层时面板由壳层的检视列统一承载，视图自身不再叠弹窗 */
defineProps<{ embedded?: boolean }>()

const MODES: { id: GalaxyMode; label: string; tip: string }[] = [
  { id: 'docs', label: '笔记星座', tip: '每篇笔记一颗星，共现实体连成星座' },
  { id: 'entities', label: '实体星云', tip: '每个抽取实体一颗星，跨笔记关联成星网' },
]
const EDGE_MODES: { id: GalaxyEdgeMode; label: string; tip: string }[] = [
  { id: 'constellation', label: '星座连线', tip: '同星座骨架常亮，跨座星桥若隐若现' },
  { id: 'all', label: '全星网', tip: '点亮全部跨星座关联' },
  { id: 'minimal', label: '极简星野', tip: '隐藏常亮连线，悬停聚焦时才点亮' },
]

const DRAG_THRESHOLD = 4
const ZOOM_MIN = 0.38
const ZOOM_MAX = 3.2
const DRAG_SENS = 0.005
const PITCH_LIMIT = 1.25

const graph = useKnowledgeGraph({ physics: false })
const {
  docById, linkById,
  loading, error, selectedId,
  nameOf, matchedIds, matchCount, graphCounts, nodeDirectory,
  selectNode, applyEntity, load,
} = graph
const {
  selectedDoc, selectedEntity, selectedFolder,
  menuTarget, openNodeMenu,
  onMenuOpenDoc, onMenuExpandDoc, onMenuFilterFolder, onMenuFilterName,
  onMenuOpenEntity, onMenuClearFilter,
  onNavigate, onPanelNavigate, expandSelectedDoc,
  reload: reloadGraph, clearSelection,
} = useKnowledgeGraphPanels(graph)
// 页头「显示设置」三枚滑杆对本档的映射：节点大小 → 星体大小、连线粗细 → 星丝宽度、
// 文字透明度 → 星名透明度（物理两项对本档无意义，自算布局不读）
const settings = useKnowledgeGraphSettingsStore()

// 形态 / 连线 / 漂移 / 星名入设置 store（2026-12-21 从本地 ref 挪入）：坞站与设置弹层
// 共用一份口径，写入方谁改都走同一个 mode watcher 做重建与选中清理
const { galaxyMode: mode, galaxyEdgeMode: edgeMode, galaxyOrbit: orbitOn, galaxyLabels: labelsOn } = storeToRefs(settings)

const building = ref(false)
const buildError = ref('')
const universe = ref<GalaxyUniverse | null>(null)
const entityRaw = ref<Awaited<ReturnType<typeof fetchEntityGraph>> | null>(null)
const hoverId = ref('')
/** 导航定位钉住的星：与悬停分开，否则定位后「假悬停」会一直挂着直到鼠标移动 */
const pinnedId = ref('')
const entityPanelId = ref('')
const dragging = ref(false)
const pointerInside = ref(false)
const palette = ref<GalaxyRgb[]>(readGalaxyPalette())
/** 星座独奏键（图例条点选）：null = 全部星域 */
const soloKey = ref<string | null>(null)

/** 悬停 / 选中的 1 跳聚焦集与 2 跳弱关联集（选中态且未悬停时给背景星光） */
const focusSet = ref(new Set<string>())
const focus2Set = ref(new Set<string>())

/** 活动星：悬停 > 导航定位 > 选中 */
const activeId = computed(() => hoverId.value || pinnedId.value
  || (mode.value === 'docs' ? (selectedId.value || '') : entityPanelId.value))
const selectedForFrame = computed(() => (mode.value === 'docs'
  ? (selectedId.value || '')
  : entityPanelId.value))
/** 舞台停笔条件（加载中 / 报错 / 构建失败）：空态时整帧不画 */
const stageBlocked = computed(() => !!error.value || building.value || !!buildError.value)

const showSky = computed(() => glReady.value && !stageBlocked.value && !!universe.value?.nodes.length)

const {
  stageRef, glRef, hudRef, glReady, glFailed, truncated, cam,
  setUniverse, fitCamera, hitTest, markDirty,
} = useGalaxyStage({
  universe,
  mode,
  edgeMode,
  labelsOn,
  blocked: stageBlocked,
  hoverId,
  selectedId: selectedForFrame,
  activeId,
  focusSet,
  focus2Set,
  matchedIds,
  soloKey,
  dragging,
  pointerInside,
  orbitOn,
  palette,
  sizeFactor: computed(() => settings.sizeFactor),
  weightFactor: computed(() => settings.weightFactor),
  textFactor: computed(() => settings.textFactor),
})

let drag: { button: number; startX: number; startY: number; lastX: number; lastY: number; moved: boolean } | null = null

// ---- 星座图例 / 独奏 / 状态计数 ----

const constellations = computed(() => universe.value?.constellations ?? [])
const statsLabel = computed(() => {
  const u = universe.value
  if (!u) return ''
  const base = `${u.nodes.length} 星 · ${u.links.length} 星轨`
  return truncated.value ? `${base}（仅显示最亮的 ${GALAXY_NODE_CAP} 颗）` : base
})
const statsTitle = computed(() => (mode.value === 'docs'
  ? '每篇笔记一颗星；两篇笔记共现实体即连成星轨'
  : '每个抽取实体一颗星；实体间关系即连成星轨'))

/** 图例色点：调色板档位转 hex（模板里不写任何主题色字面量） */
function dotColor(colorIndex: number): string {
  const c = palette.value[colorIndex] ?? palette.value[0]
  const to = (v: number) => Math.round(Math.min(1, Math.max(0, v)) * 255).toString(16).padStart(2, '0')
  return `#${to(c.r)}${to(c.g)}${to(c.b)}`
}

function toggleSolo(c: { key: string; x: number; y: number }): void {
  if (soloKey.value === c.key) {
    clearSolo()
    return
  }
  soloKey.value = c.key
  cam.targetCamX = c.x
  cam.targetCamY = c.y
  cam.targetZoom = Math.max(cam.targetZoom, 1.25)
  markDirty()
}

function clearSolo(): void {
  if (soloKey.value === null) return
  soloKey.value = null
  fitCamera(false)
}

// ---- 双模式取数与布局重建 ----

/** 笔记星座：直接复用 composable 的文档共现图（load 已由 panels 接线在挂载时触发） */
function rebuildDocs(): void {
  const { nodeInputs, linkInputs } = buildDocsInputs([...docById.value.values()], [...linkById.value.values()])
  setUniverse(layoutGalaxy(nodeInputs, linkInputs))
}

/** 实体星云：一次拉取后缓存，重建 / 重载才再取 */
async function rebuildEntities(refetch = false): Promise<void> {
  building.value = true
  buildError.value = ''
  try {
    if (refetch || !entityRaw.value) entityRaw.value = await fetchEntityGraph()
    const { nodeInputs, linkInputs } = buildEntityInputs(entityRaw.value.entities, entityRaw.value.relations)
    setUniverse(layoutGalaxy(nodeInputs, linkInputs))
  } catch (e) {
    buildError.value = e instanceof Error ? e.message : '实体星云加载失败'
    universe.value = null
  } finally {
    building.value = false
  }
}

/** 形态切换副作用（选中 / 悬停 / 独奏清理与重建）：mode 已入 store，坞站或设置弹层
 * 谁写入都汇聚到这条 watcher，不再有第二个入口 */
watch(mode, (m) => {
  hoverId.value = ''
  pinnedId.value = ''
  entityPanelId.value = ''
  soloKey.value = null
  focusSet.value = new Set()
  focus2Set.value = new Set()
  if (m === 'entities') clearSelection()
  if (m === 'docs') rebuildDocs()
  else void rebuildEntities(false)
})

async function reloadEntities(): Promise<void> {
  await rebuildEntities(true)
}

/** 文档图就绪或变更时重建笔记星座（immediate 覆盖已缓存 / 同步完成场景） */
watch([docById, linkById], () => {
  if (mode.value === 'docs' && docById.value.size > 0) rebuildDocs()
}, { immediate: true })

// ---- 选中 / 悬停的聚焦集 ----

function recomputeFocus(): void {
  const u = universe.value
  const next = new Set<string>()
  const next2 = new Set<string>()
  const active = activeId.value
  if (u && active) {
    const n = u.nodeById.get(active)
    if (n) {
      next.add(n.id)
      for (const nb of n.neighbors) next.add(nb)
      for (const nb of n.neighbors) {
        const nbNode = u.nodeById.get(nb)
        if (!nbNode) continue
        for (const nb2 of nbNode.neighbors) next2.add(nb2)
      }
    }
  }
  focusSet.value = next
  focus2Set.value = next2
}

// ---- 空状态口径 ----

const emptyTitle = computed(() => {
  if (glFailed.value) return '此设备不支持 WebGL'
  if (error.value) return error.value
  if (buildError.value) return buildError.value
  if (loading.value || building.value) return KG_EMPTY_LOADING
  if (mode.value === 'entities') return '还没有抽取出的实体'
  return KG_EMPTY_TITLE
})
const emptySub = computed(() => {
  if (glFailed.value) return '星河视图需要 GPU 加速渲染，可切回星图继续浏览知识图谱'
  if (error.value || buildError.value || loading.value || building.value) return ''
  if (mode.value === 'entities') return '在知识库笔记里触发实体抽取后，这里会长出实体星云'
  return KG_EMPTY_SUB
})

// ---- 指针交互：左键平移 / 右键或 Shift 拖拽倾角 / 滚轮缩放 / 悬停聚焦 ----

function stagePos(e: MouseEvent | PointerEvent | WheelEvent): { x: number; y: number } {
  const box = stageRef.value?.getBoundingClientRect()
  if (!box) return { x: 0, y: 0 }
  return { x: e.clientX - box.left, y: e.clientY - box.top }
}

function onStageDown(e: PointerEvent): void {
  if (e.button !== 0 && e.button !== 2) return
  drag = {
    button: e.button,
    startX: e.clientX, startY: e.clientY,
    lastX: e.clientX, lastY: e.clientY,
    moved: false,
  }
  try {
    (e.currentTarget as Element).setPointerCapture(e.pointerId)
  } catch { /* 不支持捕获的环境忽略 */ }
}

function onStageMove(e: PointerEvent): void {
  const pos = stagePos(e)
  cam.mouseNx = (pos.x / Math.max(1, cam.width) - 0.5) * 2
  cam.mouseNy = (pos.y / Math.max(1, cam.height) - 0.5) * 2
  pointerInside.value = true
  markDirty()
  if (drag) {
    const dx = e.clientX - drag.startX
    const dy = e.clientY - drag.startY
    if (!drag.moved && Math.hypot(dx, dy) > DRAG_THRESHOLD) {
      drag.moved = true
      dragging.value = true
    }
    if (drag.moved) {
      if (drag.button === 2 || e.shiftKey) {
        cam.targetYaw += (e.clientX - drag.lastX) * DRAG_SENS
        cam.yaw += (e.clientX - drag.lastX) * DRAG_SENS
        cam.targetPitch = Math.max(-PITCH_LIMIT, Math.min(PITCH_LIMIT, cam.targetPitch + (e.clientY - drag.lastY) * DRAG_SENS))
        cam.pitch = cam.targetPitch
      } else {
        cam.targetCamX -= (e.clientX - drag.lastX) / cam.zoom
        cam.targetCamY -= (e.clientY - drag.lastY) / cam.zoom
        cam.camX = cam.targetCamX
        cam.camY = cam.targetCamY
      }
    }
    drag.lastX = e.clientX
    drag.lastY = e.clientY
    return
  }
  const hit = hitTest(pos.x, pos.y)
  if (hit !== hoverId.value) {
    hoverId.value = hit
    pinnedId.value = ''
    recomputeFocus()
  }
}

function onStageUp(e: PointerEvent): void {
  const d = drag
  drag = null
  dragging.value = false
  try {
    (e.currentTarget as Element).releasePointerCapture(e.pointerId)
  } catch { /* 元素已卸载时忽略 */ }
  if (!d || d.moved || d.button !== 0) return
  const pos = stagePos(e)
  const hit = hitTest(pos.x, pos.y)
  pinnedId.value = ''
  if (!hit) {
    // 点空处收起选中
    if (mode.value === 'docs') clearSelection()
    else closeEntityPanel()
    return
  }
  if (mode.value === 'docs') {
    void selectNode(hit)
  } else {
    entityPanelId.value = hit
  }
  recomputeFocus()
}

function onStageLeave(): void {
  pointerInside.value = false
  if (hoverId.value) {
    hoverId.value = ''
    recomputeFocus()
  }
}

function onStageContextMenu(e: MouseEvent): void {
  if (mode.value !== 'docs') return
  const pos = stagePos(e)
  const hit = hitTest(pos.x, pos.y)
  if (hit) openNodeMenu(hit, e.clientX, e.clientY)
}

function onWheel(e: WheelEvent): void {
  const factor = e.deltaY > 0 ? 1 / 1.18 : 1.18
  const next = Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, cam.targetZoom * factor))
  const pos = stagePos(e)
  const ratio = 1 - cam.targetZoom / next
  cam.targetCamX += (pos.x - cam.width * 0.5) / cam.targetZoom * ratio * 0.45
  cam.targetCamY += (pos.y - cam.height * 0.5) / cam.targetZoom * ratio * 0.45
  cam.targetZoom = next
  markDirty()
}

// ---- 页头契约：与另四档同名同型 ----

function focusNode(id: string): void {
  const u = universe.value
  if (!u) return
  const n = u.nodeById.get(id)
  if (!n) {
    // 文件夹在星河里不是节点：退化为聚焦该星座质心，避免「星表选了文件夹画面不动」
    const members = u.nodes.filter(x => x.clusterKey === id)
    if (!members.length) return
    if (soloKey.value !== null && soloKey.value !== id) soloKey.value = null
    cam.targetCamX = members.reduce((sum, x) => sum + x.x, 0) / members.length
    cam.targetCamY = members.reduce((sum, x) => sum + x.y, 0) / members.length
    cam.targetZoom = Math.max(cam.targetZoom, 1.05)
    markDirty()
    return
  }
  // 导航目标不在独奏星座里时解除独奏，否则目标被压成远景、定位等于没发生
  if (soloKey.value !== null && soloKey.value !== n.clusterKey) soloKey.value = null
  cam.targetCamX = n.x
  cam.targetCamY = n.y
  cam.targetZoom = Math.max(cam.targetZoom, 1.3)
  pinnedId.value = id
  recomputeFocus()
  markDirty()
}

function locateNode(id: string): void {
  focusNode(id)
  if (mode.value === 'docs') void selectNode(id)
}

function resetView(): void {
  fitCamera(false)
  cam.targetYaw = 0.08
  cam.targetPitch = 0.14
  markDirty()
}

function reload(): void {
  entityPanelId.value = ''
  reloadGraph()
  if (mode.value === 'entities') void rebuildEntities(true)
}

function closeEntityPanel(): void {
  entityPanelId.value = ''
  recomputeFocus()
}

function onEntityNavigate(id: string): void {
  focusNode(id)
}

const entityNameOf = computed(() => {
  const u = universe.value
  return (id: string) => u?.nodeById.get(id)?.label ?? id
})

// 实体星云不走 entityById 表：选中结果单独同步给页面检视列，名称解析也走星云自己的标签
const selectionStore = useKnowledgeGraphSelectionStore()
watch([mode, entityPanelId, universe], () => {
  if (mode.value !== 'entities') {
    selectionStore.setEntitySummary(null)
    selectionStore.setEntityNameOf(null)
    return
  }
  selectionStore.setEntityNameOf((id: string) => entityNameOf.value(id))
  const id = entityPanelId.value
  selectionStore.setEntitySummary(id ? { id, name: entityNameOf.value(id) } : null)
}, { immediate: true })
onUnmounted(() => {
  selectionStore.setEntitySummary(null)
  selectionStore.setEntityNameOf(null)
})

defineExpose({
  reload,
  resetView,
  nodeDirectory, graphCounts, matchCount, focusNode,
})
</script>

<style scoped src="./knowledge-galaxy.css"></style>
