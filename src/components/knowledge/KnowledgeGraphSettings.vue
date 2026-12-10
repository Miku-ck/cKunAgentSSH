<template>
  <div ref="cardRef" class="kgs" role="group" aria-label="图谱显示设置">
    <header class="kgs-head">
      <span class="kgs-title">图谱显示</span>
      <button type="button" class="kgs-close" title="关闭" aria-label="关闭设置面板" @click="emit('close')">×</button>
    </header>

    <div class="kgs-body">
      <!-- 视图操作从页头移入此处（2026-12-09）：页头只留导航 / 模式 / 设置三个锚点 -->
      <section class="kgs-sec">
        <h3 class="kgs-h">视图操作</h3>
        <div class="kgs-actions">
          <button type="button" class="btn btn-sm kgs-action" @click="emit('fit')">适应画布</button>
          <button type="button" class="btn btn-sm kgs-action" @click="emit('reload')">重新加载</button>
        </div>
        <p class="kgs-note">平面 = 收拢全图；3D 球面 / 径向树 = 复位视角与选中</p>
      </section>

      <section class="kgs-sec">
        <h3 class="kgs-h">显示设置</h3>
        <label class="kgs-row">
          <span class="kgs-label">孤立节点</span>
          <ToggleSwitch :model-value="settings.showIsolated" @update:model-value="settings.showIsolated = $event" />
        </label>
        <p class="kgs-note">无任何连线的节点不入图，图例计数随之变化</p>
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

defineProps<{
  /** 面板底部次要信息行：实体 / 关系 / 已隐藏（孤立）计数 */
  metaLine: string
}>()

const emit = defineEmits<{ close: []; fit: []; reload: [] }>()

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

.kgs-close {
  margin-left: auto;
  width: var(--control-h-xs);
  height: var(--control-h-xs);
  display: flex;
  align-items: center;
  justify-content: center;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-secondary);
  cursor: pointer;
}

.kgs-close:hover {
  background: var(--bg-hover);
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
  font-size: 0.6923rem;
  font-weight: 600;
  color: var(--text-tertiary);
}

.kgs-row {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
  min-height: 24px;
}

/* 视图操作双钮：平分面板宽，避免一长一短 */
.kgs-actions {
  display: flex;
  gap: var(--spacing-8);
}

.kgs-action {
  flex: 1;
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
  font-size: 0.6923rem;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

.kgs-note {
  margin: 0;
  font-size: 0.6923rem;
  color: var(--text-tertiary);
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
  font-size: 0.6923rem;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
