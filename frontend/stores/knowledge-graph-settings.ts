/**
 * 图谱显示设置 —— 页头「显示」面板与画布渲染共享的唯一事实源。
 *
 * 页头（KnowledgeGraphPage）持有触发按钮与面板，画布（KnowledgeGraphView）消费
 * 渲染参数，两者不在同一组件树分支，所以放 pinia 而不是组件级 ref（先例：
 * knowledge-graph-focus 同样解决「跨分支传一个很小的状态」）。
 *
 * 参数口径：**100 = 当前默认行为**（倍率百分比）——
 * - nodeSize 50–200：节点半径倍率，100 = 逐像素现状；
 * - textOpacity 0–100：节点文字与边标签透明度百分比，100 = 现状（不透明）。
 *   文本不可能比不透明更「清楚」，所以这一项没有 >100 的上半区，与节点大小的
 *   对称倍率不同轴是刻意的（方案文档 §2.2 修订记录）。
 * - showIsolated：孤立节点（无任何边）是否入图，默认关 —— 散点噪音默认隐藏，
 *   这是相对旧版唯一**有意**的默认行为变化（docs/knowledge-graph-ui-plan.md §2.3）。
 * - filterText：页头筛选条件。空串 = 无筛选；`folder:<id>` = 按文件夹筛（右键菜单
 *   写入的机器格式），其余按节点名包含匹配（大小写不敏感）。
 * - lineWeight 50–200：连线粗细倍率，作用于 strokeOf 结果；
 * - edgeLength 50–200 / gravity 50–200：布局物理参数倍率，分别缩放
 *   KG_LAYOUT_DEFAULTS 的 springLength / centerPull。gravity 上限刻意压在 2 倍 ——
 *   shared/knowledge-graph-layout.ts 的默认参数注释记过：centerPull 只动不做别的
 *   补偿时调太大（5 倍）会与斥力形成极限环、布局永转不收敛，rAF 会空烧。
 */
import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import type { GalaxyEdgeMode, GalaxyMode } from '@/utils/knowledge-galaxy/knowledge-galaxy-core'

export const useKnowledgeGraphSettingsStore = defineStore('knowledgeGraphSettings', () => {
  const showIsolated = ref(false)
  const nodeSize = ref(100)
  const textOpacity = ref(100)
  const lineWeight = ref(100)
  const edgeLength = ref(100)
  const gravity = ref(100)
  const filterText = ref('')
  // 星河档显示项（2026-12-21 从画布坞站挪进设置面板）：mode 是数据口径（笔记星座 /
  // 实体星云，类比投影档位），resetDefaults 不动它；其余三项是渲染参数，随还原默认复位
  const galaxyMode = ref<GalaxyMode>('docs')
  const galaxyEdgeMode = ref<GalaxyEdgeMode>('constellation')
  const galaxyOrbit = ref(true)
  const galaxyLabels = ref(true)

  /** 渲染层只乘系数：100 → 1（与旧版逐像素一致），50 → 0.5，200 → 2 */
  const sizeFactor = computed(() => nodeSize.value / 100)
  /** 文本透明度系数：0–1，100 → 1 */
  const textFactor = computed(() => textOpacity.value / 100)
  /** 连线粗细系数：100 → 1（现状） */
  const weightFactor = computed(() => lineWeight.value / 100)
  /** 筛选是否激活（命中列表与计数文案共用这个判断） */
  const filtering = computed(() => filterText.value.trim().length > 0)

  function resetDefaults() {
    showIsolated.value = false
    nodeSize.value = 100
    textOpacity.value = 100
    lineWeight.value = 100
    edgeLength.value = 100
    gravity.value = 100
    galaxyEdgeMode.value = 'constellation'
    galaxyOrbit.value = true
    galaxyLabels.value = true
  }

  return {
    showIsolated, nodeSize, textOpacity, lineWeight, edgeLength, gravity, filterText,
    galaxyMode, galaxyEdgeMode, galaxyOrbit, galaxyLabels,
    sizeFactor, textFactor, weightFactor, filtering, resetDefaults,
  }
})
