<template>
  <div ref="cardRef" class="kgs" role="group" aria-label="图谱显示设置">
    <header class="kgs-head">
      <span class="kgs-title">图谱显示</span>
      <button type="button" class="modal-close" title="关闭" aria-label="关闭设置面板" @click="emit('close')">×</button>
    </header>

    <div class="kgs-body">
      <section class="kgs-sec">
        <h3 class="kgs-h">显示设置</h3>
        <label class="kgs-row">
          <span class="kgs-label">孤立节点</span>
          <ToggleSwitch :model-value="settings.showIsolated" @update:model-value="settings.showIsolated = $event" />
        </label>
        <p class="kgs-note">无任何连线的节点不入图，图例计数随之变化</p>
      </section>

      <!-- 星河档专属显示项：仅星河挂载时出现（2026-12-21 从画布坞站挪入，嵌入工作台后坞站不再渲染） -->
      <section v-if="galaxy" class="kgs-sec">
        <h3 class="kgs-h">星河</h3>
        <div class="kgs-row">
          <span class="kgs-label">形态</span>
          <div class="kgs-chips" role="group" aria-label="星河形态">
            <button
              v-for="m in GALAXY_MODES"
              :key="m.id"
              type="button"
              class="kgs-chip"
              :class="{ 'is-on': settings.galaxyMode === m.id }"
              :title="m.tip"
              @click="settings.galaxyMode = m.id"
            >{{ m.label }}</button>
          </div>
        </div>
        <div class="kgs-row">
          <span class="kgs-label">连线</span>
          <div class="kgs-chips" role="group" aria-label="星河连线">
            <button
              v-for="e in GALAXY_EDGE_MODES"
              :key="e.id"
              type="button"
              class="kgs-chip"
              :class="{ 'is-on': settings.galaxyEdgeMode === e.id }"
              :title="e.tip"
              @click="settings.galaxyEdgeMode = e.id"
            >{{ e.label }}</button>
          </div>
        </div>
        <label class="kgs-row">
          <span class="kgs-label">漂移</span>
          <ToggleSwitch :model-value="settings.galaxyOrbit" @update:model-value="settings.galaxyOrbit = $event" />
        </label>
        <label class="kgs-row">
          <span class="kgs-label">星名</span>
          <ToggleSwitch :model-value="settings.galaxyLabels" @update:model-value="settings.galaxyLabels = $event" />
        </label>
        <p class="kgs-note">切换形态会按新口径重建星河并取消选中</p>
      </section>

      <section class="kgs-sec">
        <h3 class="kgs-h">调节</h3>
        <label class="kgs-row">
          <span class="kgs-label">节点大小</span>
          <input
            v-model.number="settings.nodeSize"
            type="range"
            min="50"
            max="200"
            step="5"
            class="kgs-slider"
            aria-label="节点大小"
          />
          <span class="kgs-value">{{ settings.nodeSize }}%</span>
        </label>
        <label class="kgs-row">
          <span class="kgs-label">文本透明度</span>
          <input
            v-model.number="settings.textOpacity"
            type="range"
            min="0"
            max="100"
            step="5"
            class="kgs-slider"
            aria-label="文本透明度"
          />
          <span class="kgs-value">{{ settings.textOpacity }}%</span>
        </label>
        <label class="kgs-row">
          <span class="kgs-label">连线粗细</span>
          <input
            v-model.number="settings.lineWeight"
            type="range"
            min="50"
            max="200"
            step="5"
            class="kgs-slider"
            aria-label="连线粗细"
          />
          <span class="kgs-value">{{ settings.lineWeight }}%</span>
        </label>
        <p class="kgs-note">100% = 默认；文字没法比不透明更清楚，所以透明度只往下调</p>
      </section>

      <section class="kgs-sec">
        <h3 class="kgs-h">布局调节</h3>
        <label class="kgs-row">
          <span class="kgs-label">连线长度</span>
          <input
            v-model.number="settings.edgeLength"
            type="range"
            min="50"
            max="200"
            step="5"
            class="kgs-slider"
            aria-label="连线长度"
          />
          <span class="kgs-value">{{ settings.edgeLength }}%</span>
        </label>
        <label class="kgs-row">
          <span class="kgs-label">向心力</span>
          <input
            v-model.number="settings.gravity"
            type="range"
            min="50"
            max="200"
            step="5"
            class="kgs-slider"
            aria-label="向心力"
          />
          <span class="kgs-value">{{ settings.gravity }}%</span>
        </label>
        <p class="kgs-note">往心力越大图越聚拢；上限 200% 是刻意的——再高布局会来回震荡停不下来</p>
      </section>

      <div class="kgs-foot">
        <button type="button" class="kgs-reset" @click="settings.resetDefaults()">还原默认</button>
        <span class="kgs-meta">{{ metaLine }}</span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
// 图谱显示设置面板 —— 页头「显示」按钮下的非模态浮层卡。
// 刻意不是弹窗：无 role=dialog、无焦点陷阱（不进 modal-focus 清单）、不遮画布，
// Esc / 点外部关闭由自己实现；参数本体在 knowledge-graph-settings store，这里只读写。
import { onMounted, onUnmounted, ref } from 'vue'
import ToggleSwitch from '../settings/fields/ToggleSwitch.vue'
import { useKnowledgeGraphSettingsStore } from '@/stores/knowledge-graph-settings'
import type { GalaxyEdgeMode, GalaxyMode } from '@/utils/knowledge-galaxy/knowledge-galaxy-core'

/** 星河坞站同款选项（坞站只在独立使用时渲染；嵌入工作台后这里是唯一入口） */
const GALAXY_MODES: { id: GalaxyMode; label: string; tip: string }[] = [
  { id: 'docs', label: '笔记星座', tip: '每篇笔记一颗星，共现实体连成星座' },
  { id: 'entities', label: '实体星云', tip: '每个抽取实体一颗星，跨笔记关联成星网' },
]
const GALAXY_EDGE_MODES: { id: GalaxyEdgeMode; label: string; tip: string }[] = [
  { id: 'constellation', label: '星座连线', tip: '同星座骨架常亮，跨座星桥若隐若现' },
  { id: 'all', label: '全星网', tip: '点亮全部跨星座关联' },
  { id: 'minimal', label: '极简星野', tip: '隐藏常亮连线，悬停聚焦时才点亮' },
]

defineProps<{
  /** 面板底部次要信息行：实体 / 关系 / 已隐藏（孤立）计数 */
  metaLine: string
  /** 当前是否挂着星河档：星河专属显示项只在这一档出现 */
  galaxy?: boolean
}>()

const emit = defineEmits<{ close: [] }>()

const settings = useKnowledgeGraphSettingsStore()
const cardRef = ref<HTMLElement | null>(null)

function onKeydown(e: KeyboardEvent) {
  if (e.key !== 'Escape') return
  e.preventDefault()
  e.stopPropagation()
  emit('close')
}

function onPointerDown(e: PointerEvent) {
  const el = cardRef.value
  if (el && e.target instanceof Node && el.contains(e.target)) return
  emit('close')
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown, true)
  window.addEventListener('pointerdown', onPointerDown, true)
})

onUnmounted(() => {
  window.removeEventListener('keydown', onKeydown, true)
  window.removeEventListener('pointerdown', onPointerDown, true)
})
</script>

<style scoped>
.kgs {
  position: absolute;
  top: 100%;
  right: var(--spacing-16);
  margin-top: var(--spacing-4);
  z-index: var(--z-menu);
  width: 240px;
  background: var(--bg-elevated);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg);
  /* 浮层卡四件套之外不加任何材质：不叠 backdrop-filter（scrim 守卫全仓扫） */
}

.kgs-head {
  display: flex;
  align-items: center;
  padding: var(--spacing-8) var(--spacing-12);
  border-bottom: 1px solid var(--divider-primary);
}

.kgs-title {
  font-size: 0.8462rem;
  font-weight: 600;
  color: var(--text-primary);
}



.kgs-body {
  padding: var(--spacing-8) var(--spacing-12) var(--spacing-12);
  display: flex;
  flex-direction: column;
  gap: var(--spacing-12);
}

.kgs-sec {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-4);
}

.kgs-h {
  margin: 0;
  font-size: 0.7692rem;
  font-weight: 600;
  color: var(--text-tertiary);
}

.kgs-row {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  min-height: 24px;
}

.kgs-label {
  flex: none;
  width: 64px;
  font-size: 0.7692rem;
  color: var(--text-secondary);
}

.kgs-slider {
  flex: 1;
  min-width: 0;
}

.kgs-value {
  flex: none;
  width: 38px;
  text-align: right;
  font-size: 0.7692rem;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

.kgs-note {
  margin: 0;
  font-size: 0.7692rem;
  color: var(--text-tertiary);
}

/* 星河区的选项 chips：令牌配方与 .kgalaxy-chip 同源（坞站只剩独立使用时渲染） */
.kgs-chips {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-4);
}

.kgs-chip {
  height: var(--control-h-xs);
  padding: 0 var(--spacing-8);
  border: 1px solid var(--border-input);
  border-radius: var(--radius-pill);
  background: var(--bg-input);
  color: var(--text-secondary);
  font-size: 0.7692rem;
  line-height: var(--line-height-none);
  cursor: pointer;
  white-space: nowrap;
}

.kgs-chip:hover {
  background: color-mix(in srgb, var(--bg-elevated-solid) 45%, var(--bg-input));
  color: var(--text-primary);
}

.kgs-chip.is-on {
  background: color-mix(in srgb, var(--accent-primary) 16%, transparent);
  border-color: color-mix(in srgb, var(--accent-primary) 55%, transparent);
  color: var(--text-primary);
}

.kgs-foot {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  padding-top: var(--spacing-8);
  border-top: 1px solid var(--divider-primary);
}

.kgs-reset {
  padding: 0;
  border: none;
  background: none;
  font-size: 0.7692rem;
  color: var(--accent-text);
  cursor: pointer;
}

.kgs-reset:hover {
  text-decoration: underline;
}

.kgs-meta {
  margin-left: auto;
  font-size: 0.7692rem;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 全局 .modal-close 的组件内定位覆写（几何与悬停以 button.css 为准） */
.modal-close { margin-left: auto; }
</style>
