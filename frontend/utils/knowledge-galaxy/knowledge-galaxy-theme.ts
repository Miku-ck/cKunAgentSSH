/**
 * 星河视图的主题取色 —— 启动时从 CSS 变量读角色调色板，WebGL 只认 0..1 浮点 RGB。
 *
 * 星座/星体颜色沿用其他四档的角色令牌（accent 系 + kb-zhu，与星图 ballGradients 同序），
 * 主题切换后重进视图即跟随；兜底值只在变量缺失时生效，镜像 variables.css 的 :root 值。
 * 全仓允许出现 hex 字面量的地方就是这一处兜底表（组件模板与 CSS 不写死任何主题色）。
 * 背景星尘的光谱色是天文常数不是主题，归 knowledge-galaxy-core.ts。
 */

export interface GalaxyRgb {
  r: number
  g: number
  b: number
}

/** 调色板档位：下标即 colorIndex，与星图着色档一一对应（c0..c6 + folder + 中性档） */
const COLOR_TOKENS = [
  '--accent-primary',
  '--accent-purple',
  '--accent-green',
  '--accent-orange',
  '--accent-cyan',
  '--accent-yellow',
  '--accent-indigo',
  '--kb-zhu',
  '--text-tertiary',
] as const

/** 兜底色表：只镜像 :root 深色档（浅色主题由 CSS 变量覆盖，读不到才算兜底） */
const COLOR_FALLBACKS = ['#0078d4', '#c586c0', '#4ec9b0', '#ce9178', '#9cdcfe', '#dcdcaa', '#818cf8', '#E86A9E', '#878787']

/** #rgb / #rrggbb → 0..1 RGB；解析失败返回 null（由调用方回落兜底表） */
function hexToRgb01(hex: string): GalaxyRgb | null {
  const m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(hex.trim())
  if (!m) return null
  const s = m[1]
  const full = s.length === 3 ? s.split('').map((c) => c + c).join('') : s
  const n = parseInt(full, 16)
  return { r: ((n >> 16) & 0xff) / 255, g: ((n >> 8) & 0xff) / 255, b: (n & 0xff) / 255 }
}

/** 读一枚 CSS 变量并解析成 0..1 RGB；变量缺失 / 非 hex 时返回 fallback */
function readVar(styles: CSSStyleDeclaration, name: string, fallback: GalaxyRgb): GalaxyRgb {
  const raw = styles.getPropertyValue(name).trim()
  return hexToRgb01(raw) ?? fallback
}

/** 深空底明度托底：浅色主题会把部分 accent 令牌加深，画在恒深星空底上偏暗；保留色相提亮至可见星光 */
function liftForDeepSpace(c: GalaxyRgb): GalaxyRgb {
  const lum = 0.2126 * c.r + 0.7152 * c.g + 0.0722 * c.b
  if (lum >= 0.42) return c
  const mix = Math.min(0.68, (0.48 - lum) / Math.max(0.2, 1 - lum))
  return {
    r: Math.min(1, c.r + (1 - c.r) * mix),
    g: Math.min(1, c.g + (1 - c.g) * mix),
    b: Math.min(1, c.b + (1 - c.b) * mix),
  }
}

/** 角色调色板（0..1 浮点 RGB，长度 = COLOR_TOKENS）；每次调用实时读取，主题切换后重建布局即跟随 */
export function readGalaxyPalette(): GalaxyRgb[] {
  let styles: CSSStyleDeclaration | null = null
  try {
    styles = typeof document !== 'undefined' ? getComputedStyle(document.documentElement) : null
  } catch {
    styles = null
  }
  return COLOR_TOKENS.map((name, i) => {
    const fb = hexToRgb01(COLOR_FALLBACKS[i]) ?? { r: 0.5, g: 0.5, b: 0.5 }
    return liftForDeepSpace(styles ? readVar(styles, name, fb) : fb)
  })
}

/** 0..1 RGB → css rgba() 字符串（HUD 2D 层用；WebGL 侧直接吃浮点数组） */
export function rgbaOf(c: GalaxyRgb, a: number): string {
  return `rgba(${Math.round(c.r * 255)}, ${Math.round(c.g * 255)}, ${Math.round(c.b * 255)}, ${a})`
}
