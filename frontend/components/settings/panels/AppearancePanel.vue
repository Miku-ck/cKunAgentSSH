<template>
  <div class="panel">
    <header class="panel-header">
      <h3>外观</h3>
    </header>
    <div class="panel-body">
      <SettingRow label="主题">
        <select v-model="settings.appearance.theme" class="setting-select">
          <!-- 选项由 themeLabels（Record<Theme, string>）枚举：新增主题忘了配文案直接编译报错，
               而不是像原来那样靠手抄 <option> 与 useAppearance 的 Theme 对齐全靠人眼 -->
          <option v-for="(label, value) in themeLabels" :key="value" :value="value">{{ label }}</option>
        </select>
      </SettingRow>

      <SettingRow label="强调色">
        <div class="color-swatches">
          <button
            v-for="c in accentOptions"
            :key="c.value"
            class="swatch-btn"
            :class="{ active: settings.appearance.accent === c.value }"
            :style="{ background: c.color }"
            :title="c.label"
            @click="settings.appearance.accent = c.value"
          />
        </div>
      </SettingRow>

      <SettingRow label="界面字号" desc="整个界面的基础字号（终端字号、消息字号在各自页签单独设）">
        <select v-model.number="settings.appearance.uiFontSize" class="setting-select">
          <option :value="12">12px</option>
          <option :value="13">13px</option>
          <option :value="14">14px</option>
          <option :value="15">15px</option>
        </select>
      </SettingRow>

      <SettingRow label="动效">
        <ToggleSwitch v-model="settings.appearance.animation" />
      </SettingRow>

      <SettingRow label="主题渐变色" desc="背景加入强调色氛围渐变（顶部微光 → 主题底色）">
        <ToggleSwitch v-model="settings.appearance.themeGradientEnabled" />
      </SettingRow>

      <template v-if="settings.appearance.themeGradientEnabled">
        <SettingRow label="渐变强度" desc="渐变明显程度（0% = 纯色，100% = 最强）">
          <SettingSlider v-model="settings.appearance.themeGradientStrength" />
        </SettingRow>
        <!-- 开关 on 但强度 0（或 localStorage 脏值被兜成 0）时，实际渐变已消失；
             不"顺手"帮用户关开关（那是隐式 surprise），只把状态说破 -->
        <p
          v-if="!Number.isFinite(settings.appearance.themeGradientStrength) || settings.appearance.themeGradientStrength <= 0"
          class="field-hint"
        >
          强度为 0：渐变实际未生效，可拖动滑块上调；若不需要渐变请关闭总开关。
        </p>

        <SettingRow label="渐变形态">
          <select v-model="settings.appearance.themeGradientMode" class="setting-select">
            <option v-for="(label, value) in gradientModeLabels" :key="value" :value="value">{{ label }}</option>
          </select>
        </SettingRow>

        <SettingRow v-if="settings.appearance.themeGradientMode !== 'glow'" label="渐变方向" desc="渐变方向（放射形态为起点位置）">
          <select v-model="settings.appearance.themeGradientDirection" class="setting-select">
            <option v-for="(label, value) in gradientDirectionLabels" :key="value" :value="value">{{ label }}</option>
          </select>
        </SettingRow>

        <SettingRow label="起始颜色" desc="渐变起点颜色（勾选则跟随强调色）">
          <div class="gradient-color-row">
            <input
              type="color"
              :value="settings.appearance.themeGradientStartColor || followedStart"
              :disabled="followStart"
              @input="onStartColorInput"
            />
            <label class="gradient-follow">
              <input type="checkbox" v-model="followStart" />
              跟随强调色
            </label>
          </div>
        </SettingRow>

        <SettingRow label="结束颜色" desc="渐变终点颜色（勾选则跟随主题底色）">
          <div class="gradient-color-row">
            <input
              type="color"
              :value="settings.appearance.themeGradientEndColor || followedEnd"
              :disabled="followEnd"
              @input="onEndColorInput"
            />
            <label class="gradient-follow">
              <input type="checkbox" v-model="followEnd" />
              跟随主题底色
            </label>
          </div>
        </SettingRow>
      </template>

      <div class="bg-section">
        <SettingRow label="自定义背景图">
          <ToggleSwitch v-model="settings.appearance.backgroundEnabled" />
        </SettingRow>

        <SettingRow label="背景图片">
          <div class="bg-control">
            <button
              class="bg-btn"
              :disabled="!settings.appearance.backgroundEnabled"
              @click="selectBackgroundImage"
            >
              {{ settings.appearance.backgroundImage ? '更换图片' : '选择图片' }}
            </button>
            <button
              v-if="settings.appearance.backgroundImage"
              class="bg-btn danger"
              :disabled="!settings.appearance.backgroundEnabled"
              @click="clearBackgroundImage"
            >
              清除
            </button>
          </div>
        </SettingRow>

        <div v-if="previewUrl" class="bg-preview-row">
          <img :src="previewUrl" class="bg-preview" alt="背景预览" />
        </div>

        <SettingRow label="背景透明度" desc="图片不透明度（0% = 完全隐藏）">
          <SettingSlider
            v-model="settings.appearance.backgroundOpacity"
            :disabled="!settings.appearance.backgroundEnabled"
          />
        </SettingRow>

        <SettingRow label="暗色遮罩" desc="保证文字和代码可读性">
          <SettingSlider
            v-model="settings.appearance.backgroundOverlay"
            :disabled="!settings.appearance.backgroundEnabled"
          />
        </SettingRow>
      </div>

      <div class="terminal-section">
        <SettingRow label="终端字号" desc="SSH 本地/远程终端文字大小">
          <SettingSlider v-model="settings.appearance.terminal.fontSize" :min="12" :max="18" unit="px" />
        </SettingRow>

        <SettingRow label="终端字体" desc="SSH 本地/远程终端等宽字体（未安装将回退）">
          <select v-model="settings.appearance.terminal.fontFamily" class="setting-select">
            <option v-for="f in TERMINAL_FONT_OPTIONS" :key="f.value" :value="f.value">{{ f.label }}</option>
          </select>
        </SettingRow>

        <SettingRow label="文字颜色" desc="终端正文默认字色；勾选跟随则随主题自动切换">
          <div class="gradient-color-row">
            <input
              type="color"
              :value="effectiveForeground"
              :disabled="followForeground"
              @input="onForegroundInput"
            />
            <label class="gradient-follow">
              <input type="checkbox" v-model="followForeground" />
              跟随主题
            </label>
          </div>
        </SettingRow>

        <SettingRow label="终端背景">
          <select v-model="settings.appearance.terminal.backgroundMode" class="setting-select">
            <option v-for="(label, value) in terminalBgModeLabels" :key="value" :value="value">{{ label }}</option>
          </select>
        </SettingRow>

        <template v-if="settings.appearance.terminal.backgroundMode === 'solid'">
          <SettingRow label="背景颜色">
            <div class="gradient-color-row">
              <input type="color" v-model="settings.appearance.terminal.backgroundColor" />
              <span class="bg-color-text">{{ settings.appearance.terminal.backgroundColor }}</span>
            </div>
          </SettingRow>

          <SettingRow label="背景透明度" desc="低于 100% 时与主题底色或全局背景图混合">
            <SettingSlider v-model="settings.appearance.terminal.backgroundOpacity" :min="0" :max="100" unit="%" />
          </SettingRow>
        </template>

        <!-- 状态说破：字色与底色的实际组合读不出来时不替用户改色（隐式 surprise），
             只讲清现在是什么效果 —— 同上方渐变强度为 0 那条做法。 -->
        <p v-if="terminalBgUnreadable" class="field-hint">
          终端字色与背景对比不足，文字会读不出来。请调整「文字颜色」或背景（改深一档 / 降低透明度），
          或把它们切回跟随主题。
        </p>

        <SettingRow label="AI 命令预测" desc="基于上下文智能预测下一步命令（需配置 AI 模型）">
          <ToggleSwitch v-model="settings.appearance.terminal.aiPredictionEnabled" />
        </SettingRow>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, watch, computed, onMounted } from 'vue'
import { useSettingsStore } from '@/stores/settings'
import { useToastStore } from '@/stores/toast'
import SettingRow from '@/components/settings/fields/SettingRow.vue'
import SettingSlider from '@/components/settings/fields/SettingSlider.vue'
import ToggleSwitch from '@/components/settings/fields/ToggleSwitch.vue'
import { TERMINAL_FONT_OPTIONS, TERMINAL_FOREGROUND, resolveTerminalTheme } from '@/composables/useTerminalConfig'
import { ACCENT_MAP, blendHex, contrastRatio, isHexColor, type Accent, type GradientDirection, type GradientMode, type TerminalBgMode, type Theme } from '@/utils/appearance-tokens'

const settingsStore = useSettingsStore()
const settings = settingsStore.settings
const toast = useToastStore()
const previewUrl = ref('')

// ── 主题渐变自定义 ──
// 勾了"跟随"时色板该显示什么：读 documentElement 上那两枚令牌的**当前计算值**，
// 而不是再抄一份占位 hex —— 原来抄的 #0f0f0f 在浅色/手记主题下与真实的终点色
// （白 / 米纸）完全相反，用户看着一块黑去判断一个白底的渐变。
const FOLLOW_FALLBACK = { start: '#818cf8', end: '#0f0f0f' }
const followedStart = ref(FOLLOW_FALLBACK.start)
const followedEnd = ref(FOLLOW_FALLBACK.end)

function refreshFollowedSwatches() {
  const cs = getComputedStyle(document.documentElement)
  const read = (name: string, fallback: string) => {
    const v = cs.getPropertyValue(name).trim()
    return isHexColor(v) ? v : fallback
  }
  followedStart.value = read('--accent-primary', FOLLOW_FALLBACK.start)
  followedEnd.value = read('--bg-base', FOLLOW_FALLBACK.end)
}
// useAppearance 的 watcher 在 App.vue 里更早注册，同一次改动会先它跑完；
// post flush + 挂载各读一次，覆盖"面板打开时已经是某个主题"这条路
watch(() => [settings.appearance.theme, settings.appearance.accent], refreshFollowedSwatches, { flush: 'post' })
onMounted(refreshFollowedSwatches)

const followStart = ref(!settings.appearance.themeGradientStartColor)
const followEnd = ref(!settings.appearance.themeGradientEndColor)

// ── 终端字色 ──
// 默认 #e6edf3（标准现代终端方案，见 TERMINAL_FOREGROUND）；勾选"跟随主题"才清空成空串。
// 取色器显示色与实际下发色同源：都走 resolveTerminalTheme()，不另抄一份主题→字色表。
const followForeground = ref(!settings.appearance.terminal.foregroundColor)
const effectiveForeground = computed(() => resolveTerminalTheme().foreground || TERMINAL_FOREGROUND)
function onForegroundInput(e: Event) {
  const v = (e.target as HTMLInputElement).value
  if (isHexColor(v)) settings.appearance.terminal.foregroundColor = v
}
watch(followForeground, (follow) => {
  if (follow) settings.appearance.terminal.foregroundColor = ''
})

function onStartColorInput(e: Event) {
  settings.appearance.themeGradientStartColor = (e.target as HTMLInputElement).value
  followStart.value = false
}

function onEndColorInput(e: Event) {
  settings.appearance.themeGradientEndColor = (e.target as HTMLInputElement).value
  followEnd.value = false
}

// 勾选“跟随默认”时清空自定义色（空串 = 跟随）
watch(followStart, (v) => { if (v) settings.appearance.themeGradientStartColor = '' })
watch(followEnd, (v) => { if (v) settings.appearance.themeGradientEndColor = '' })
// 防竞态：快速连续换图时，旧请求可能后完成覆盖新请求的结果
let previewLoadSeq = 0

async function loadPreview(fileName: string) {
  if (!fileName) {
    previewUrl.value = ''
    return
  }
  if (!window.electronAPI?.fsLoadBackgroundImage) {
    previewUrl.value = ''
    return
  }
  const mySeq = ++previewLoadSeq
  try {
    const newUrl = await window.electronAPI.fsLoadBackgroundImage(fileName)
    // 防竞态：若期间已有更新的请求发起，丢弃本次结果
    if (mySeq !== previewLoadSeq) return
    previewUrl.value = newUrl
  } catch (e) {
    if (mySeq !== previewLoadSeq) return
    toast.error((e as Error | null)?.message || '加载预览失败')
    previewUrl.value = ''
  }
}

async function selectBackgroundImage() {
  if (!window.electronAPI?.fsSelectImage) {
    toast.error('当前环境不支持文件选择')
    return
  }
  try {
    const result = await window.electronAPI.fsSelectImage()
    if (result?.fileName) {
      settings.appearance.backgroundImage = result.fileName
      settings.appearance.backgroundEnabled = true
      // 递增版本号：fs:selectImage 生成的文件名固定为 background.xxx，
      // 连续两次选同格式图片时文件名不变，App.vue 的 watch 不会触发；
      // 用版本号强制触发重新加载 data URL
      // 预览图由下方 watch 监听 [backgroundImage, backgroundVersion] 自动刷新，无需显式调用
      settings.appearance.backgroundVersion++
    }
  } catch (e) {
    toast.error((e as Error | null)?.message || '选择图片失败')
  }
}

async function clearBackgroundImage() {
  const fileName = settings.appearance.backgroundImage
  if (fileName && window.electronAPI?.fsDeleteBackgroundImage) {
    try {
      await window.electronAPI.fsDeleteBackgroundImage(fileName)
    } catch (e) {
      // Bug 3 修复：删除文件失败时中止清空操作，保持设置与磁盘文件一致，避免磁盘残留且 UI 指向空
      toast.error((e as Error | null)?.message || '删除背景图文件失败，已中止清空')
      return
    }
  }
  settings.appearance.backgroundImage = ''
  settings.appearance.backgroundEnabled = false
  previewUrl.value = ''
}

// 监听 [backgroundImage, backgroundVersion]：backgroundVersion 用于处理同格式图片换图场景
// （文件名不变如 background.png → background.png，仅版本号变化）
watch(
  () => [
    settings.appearance.backgroundImage,
    settings.appearance.backgroundVersion,
  ] as const,
  ([fileName]) => loadPreview(fileName)
)
onMounted(() => loadPreview(settings.appearance.backgroundImage))

// 文案表按 Record<联合, string> 写：漏一条 = 编译错误，多一条 = 类型错误。
// 强调色的 hex 直接取 ACCENT_MAP（原先面板另抄一份 hex，蓝色已经和实际下发的
// #0078d4 不一致：色板显示 #58a6ff，点下去界面却是另一个蓝）。
const themeLabels: Record<Theme, string> = {
  dark: '深色',
  light: '浅色',
  atelier: '手记',
  liquid: '液态玻璃',
}

const accentLabels: Record<Accent, string> = {
  blue: '蓝色',
  purple: '紫色',
  green: '绿色',
  orange: '橙色',
  white: '白色',
  forest: '森林',
  mint: '薄荷',
  bee: '蜜蜂',
  coral: '珊瑚',
  verm: '朱砂',
}

const accentOptions = (Object.keys(accentLabels) as Accent[]).map(value => ({
  value,
  label: accentLabels[value],
  color: ACCENT_MAP[value].hex,
}))

const gradientModeLabels: Record<GradientMode, string> = {
  glow: '顶部微光',
  linear: '线性渐变',
  radial: '放射渐变',
}

const gradientDirectionLabels: Record<GradientDirection, string> = {
  tb: '上 → 下',
  bt: '下 → 上',
  lr: '左 → 右',
  rl: '右 → 左',
  tlbr: '左上 → 右下',
  trbl: '右上 → 左下',
}

/**
 * 终端字色与底色的实际组合是否还读得出来（自定义字色或自定义纯色底任一命中即检查）。
 *
 * 透明度必须参与计算：40% 的白落在主题的深终端底上仍是灰，按原色算就是误报。
 * 底层取 #17181c 作保守下限：它曾是各套主题 --bg-terminal 里最浅的一档，
 * 2026-12 终端底统一纯黑后仍保留 —— 比真实底更浅只会让判断更敏感（宁可多提示，
 * 不漏报）。阈值沿用 contrastOnAccent 的 3:1（半粗字形的可读线），不另立一套判据。
 */
const TERMINAL_UNDERLAY = '#17181c'
const terminalBgUnreadable = computed(() => {
  const t = settings.appearance.terminal
  if (t.backgroundMode !== 'solid' && !isHexColor(t.foregroundColor)) return false
  const bg = t.backgroundMode === 'solid' && isHexColor(t.backgroundColor)
    ? blendHex(t.backgroundColor, t.backgroundOpacity, TERMINAL_UNDERLAY)
    : TERMINAL_UNDERLAY
  return contrastRatio(effectiveForeground.value, bg) < 3
})

const terminalBgModeLabels: Record<TerminalBgMode, string> = {
  auto: '跟随主题与全局背景',
  solid: '自定义纯色',
}
</script>

<style scoped src="./settings-panel-base.css"></style>
<style scoped>
/* 面板骨架与 .setting-select 见 settings-panel-base.css */

/* 颜色样本 */
.color-swatches {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-8);
}
.swatch-btn {
  width: 24px;
  height: var(--control-h-xs);
  border-radius: 50%;
  border: 2px solid transparent;
  cursor: pointer;
  transition: border-color 0.15s ease, transform 0.15s ease;
  outline: none;
  padding: 0;
}
.swatch-btn:hover { transform: scale(1.15); }
.swatch-btn:focus-visible {
  outline: none;
  /* 色板是键盘可达按钮：选中态的环留给 active，焦点另给一圈更淡的 */
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent-primary) 40%, transparent);
}
.swatch-btn.active {
  /* 描边取卡面自身的色而不是写死白：浅色主题的卡片就是白的，白环等于没有选中态；
     「白色」还是一枚可选强调色，白圈套白块更是彻底隐形 */
  border-color: var(--bg-elevated-solid);
  box-shadow: 0 0 0 2px rgba(var(--accent-primary-rgb), 0.4);
}

/* 状态说破条（渐变强度为 0 / 终端纯色底过浅共用）：不改用户的设置，只讲清现在实际是什么效果 */
.field-hint {
  margin: -4px 0 var(--spacing-8);
  padding: var(--spacing-6) var(--spacing-10);
  font-size: 0.9231rem;
  line-height: var(--line-height-normal);
  color: var(--text-secondary);
  background: var(--bg-input);
  border-left: 2px solid var(--accent-primary);
  border-radius: var(--radius-sm);
}

/* 渐变颜色行 */
.gradient-color-row {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
}
.gradient-color-row input[type="color"] {
  width: 28px;
  height: var(--control-h-sm);
  padding: 0;
  border: 1px solid var(--border-input);
  border-radius: var(--radius-sm);
  background: var(--bg-input);
  cursor: pointer;
}
.gradient-color-row input[type="color"]:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
/* 终端背景色当前值文本（色板取色器的回报） */
.bg-color-text {
  font-size: 0.8462rem;
  color: var(--text-secondary);
  font-family: var(--font-mono);
}
.gradient-follow {
  display: flex;
  align-items: center;
  gap: var(--spacing-4);
  font-size: 0.8462rem;
  color: var(--text-secondary);
  cursor: pointer;
  user-select: none;
}
.gradient-follow input[type="checkbox"] {
  width: 13px;
  height: 13px;
  accent-color: var(--accent-primary);
  margin: 0;
}

/* 背景图设置区域 */
.bg-section {
  margin-top: var(--spacing-8);
  padding-top: var(--spacing-8);
  border-top: 1px solid var(--divider-primary);
}

/* 终端设置区域 */
.terminal-section {
  margin-top: var(--spacing-8);
  padding-top: var(--spacing-8);
  border-top: 1px solid var(--divider-primary);
}

.bg-control {
  display: flex;
  align-items: center;
  gap: var(--spacing-8);
}

.bg-btn {
  height: var(--control-h-sm);
  padding: 0 var(--spacing-12);
  background: var(--bg-input);
  border: 1px solid var(--border-input);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font-size: 0.9231rem;
  font-family: inherit;
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
  outline: none;
}

.bg-btn:hover {
  border-color: var(--border-default);
  background: var(--bg-hover);
}
.bg-btn:focus-visible {
  outline: none;
  border-color: var(--accent-primary);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent-primary) 16%, transparent);
}
.bg-btn.danger:focus-visible {
  border-color: var(--status-error-text);
}

/* 同 ModelsPanel：错误红取 --status-error-text，与设置面板其余各处同一枚 */
.bg-btn.danger {
  color: var(--status-error-text);
  border-color: var(--border-input);
}

.bg-btn.danger:hover {
  border-color: var(--status-error-text);
  background: color-mix(in srgb, var(--status-error-text) 10%, transparent);
}

/* 总开关关闭时，图片相关控件一并失效（含悬停态，避免看起来还能点） */
.bg-btn:disabled,
.bg-btn:disabled:hover {
  opacity: 0.45;
  cursor: default;
  border-color: var(--border-input);
  background: var(--bg-input);
}

.bg-preview-row {
  padding: var(--spacing-8) 0 var(--spacing-8) 0;
  display: flex;
  justify-content: flex-end;
}

.bg-preview {
  width: 120px;
  height: 72px;
  object-fit: cover;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-input);
  background: var(--bg-input);
}
</style>
