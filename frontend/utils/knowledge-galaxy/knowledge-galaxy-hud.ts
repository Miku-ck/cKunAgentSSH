/**
 * 星河视图的 HUD 叠加层 —— Canvas2D 矢量绘制（HiDPI），与 WebGL 层分离。
 *
 * WebGL 只画「光」（星 / 星丝 / 星云），可读性元素全部走这一层：星座虚线环与星域名、
 * 选中星的旋转瞄准环、连线中点的「共现实体」胶囊、防重叠的笔记星名标签。
 * 本模块零状态：输入全备好（投影坐标 / 展示档位 / 调色板），一次调用画一帧。
 *
 * 每帧重画是常态（镜头在漂），所以这里按「不分配」写：标签宽度缓存、按档位分桶免排序、
 * 避让盒走复用数组 —— 旧实现每帧 measureText × 标签数、数组拷贝排序、placed 全部新建对象。
 */
import type { GalaxyRgb } from './knowledge-galaxy-theme'
import { rgbaOf } from './knowledge-galaxy-theme'

/** 标签展示档位：优先级从高到低，防重叠时低档先被挤掉 */
export type HudLabelTier = 'active' | 'focus' | 'primary' | 'bright' | 'zoom'

export interface HudNode {
  id: string
  sx: number
  sy: number
  /** 命中半径（屏幕像素） */
  radius: number
  label: string
  tier: HudLabelTier
  color: GalaxyRgb
}

export interface HudConstellation {
  key: string
  name: string
  sx: number
  sy: number
  /** 星域环半径（屏幕像素） */
  radius: number
  color: GalaxyRgb
  /** 是否被独奏 / 聚焦点亮 */
  lit: boolean
  /** 被聚焦淡出 */
  dimmed: boolean
}

export interface HudLinkTag {
  x: number
  y: number
  text: string
}

/** 一帧 HUD 的绘制输入：数组与对象由调用方复用（见 knowledge-galaxy-frame.ts 的对象池） */
export interface GalaxyHudFrame {
  constellations: HudConstellation[]
  constellationCount: number
  nodes: HudNode[]
  nodeCount: number
  linkTags: HudLinkTag[]
  linkTagCount: number
  active: { x: number; y: number; radius: number; color: GalaxyRgb } | null
}

export function createGalaxyHudFrame(): GalaxyHudFrame {
  return {
    constellations: [],
    constellationCount: 0,
    nodes: [],
    nodeCount: 0,
    linkTags: [],
    linkTagCount: 0,
    active: null,
  }
}

interface HudDrawOptions {
  width: number
  height: number
  font: string
  /** 旋转时钟（瞄准环相位） */
  time: number
  /** 标签整体透明度倍率（页头「文字透明度」滑杆，0–1） */
  labelAlpha: number
}

/** 档位从高到低：分桶遍历即等于按优先级排序，不需要每帧排序 */
const TIERS: readonly HudLabelTier[] = ['active', 'focus', 'primary', 'bright', 'zoom']
const TIER_ALPHA: Record<HudLabelTier, number> = {
  active: 1,
  focus: 0.88,
  primary: 0.84,
  bright: 0.62,
  zoom: 0.68,
}
const TIER_FONT: Record<HudLabelTier, string> = {
  active: '600 12.5px',
  focus: '400 10.5px',
  primary: '600 11.5px',
  bright: '400 10.5px',
  zoom: '400 10.5px',
}
const TIER_FONT_SIZE: Record<HudLabelTier, number> = {
  active: 12.5,
  focus: 10.5,
  primary: 11.5,
  bright: 10.5,
  zoom: 10.5,
}
/** 垫胶囊衬底的档位：活动星 / 聚焦 / 主星 */
const PILL_TIERS: Record<HudLabelTier, boolean> = {
  active: true,
  focus: true,
  primary: true,
  bright: false,
  zoom: false,
}
/** 连线中点胶囊的绘制上限 */
const MAX_TAGS = 6

function roundRect(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number): void {
  const rr = Math.min(r, w / 2, h / 2)
  ctx.beginPath()
  ctx.moveTo(x + rr, y)
  ctx.arcTo(x + w, y, x + w, y + h, rr)
  ctx.arcTo(x + w, y + h, x, y + h, rr)
  ctx.arcTo(x, y + h, x, y, rr)
  ctx.arcTo(x, y, x + w, y, rr)
  ctx.closePath()
}

/** 标签宽度缓存：字体族变了就整体作废；条目过多时整体清空，避免无限增长 */
let widthCache = new Map<string, number>()
let cachedFamily = ''

function measureLabel(ctx: CanvasRenderingContext2D, font: string, family: string, text: string): number {
  if (family !== cachedFamily) {
    widthCache = new Map<string, number>()
    cachedFamily = family
  }
  const key = `${font}|${text}`
  const hit = widthCache.get(key)
  if (hit !== undefined) return hit
  if (widthCache.size > 4000) widthCache.clear()
  ctx.font = `${font} ${family}`
  const width = ctx.measureText(text).width
  widthCache.set(key, width)
  return width
}

/** 避让盒：4 个 float 一只（x, y, w, h），跨帧复用 */
let placed = new Float32Array(1024)
let placedCount = 0

function canPlace(x: number, y: number, w: number, h: number, width: number, height: number): boolean {
  if (x < 16 || x + w > width - 16 || y < 58 || y + h > height - 68) return false
  for (let i = 0; i < placedCount; i += 4) {
    if (x < placed[i] + placed[i + 2] + 6 && x + w + 6 > placed[i]
      && y < placed[i + 1] + placed[i + 3] + 4 && y + h + 4 > placed[i + 1]) return false
  }
  return true
}

function place(x: number, y: number, w: number, h: number): void {
  if (placedCount + 4 > placed.length) {
    const grown = new Float32Array(placed.length * 2)
    grown.set(placed)
    placed = grown
  }
  placed[placedCount] = x
  placed[placedCount + 1] = y
  placed[placedCount + 2] = w
  placed[placedCount + 3] = h
  placedCount += 4
}

/** 画一帧 HUD：星座星域 → 瞄准环 → 防重叠标签与共现胶囊 */
export function drawGalaxyHud(
  ctx: CanvasRenderingContext2D,
  frame: GalaxyHudFrame,
  opts: HudDrawOptions,
): void {
  ctx.clearRect(0, 0, opts.width, opts.height)

  // 1) 星座虚线环 + 星域名（放在环上缘，星域淡出时跟随变淡）
  for (let i = 0; i < frame.constellationCount; i++) {
    const c = frame.constellations[i]
    if (c.radius < 24 || c.radius > Math.max(opts.width, opts.height) * 1.4) continue
    ctx.beginPath()
    ctx.arc(c.sx, c.sy, c.radius, 0, Math.PI * 2)
    ctx.setLineDash([3, 7])
    ctx.strokeStyle = rgbaOf(c.color, c.lit ? 0.34 : c.dimmed ? 0.04 : 0.14)
    ctx.lineWidth = 1
    ctx.stroke()
    ctx.setLineDash([])
    const ly = c.sy - Math.min(c.radius * 0.86, 190) - 12
    if (ly > 58 && ly < opts.height - 84) {
      ctx.textAlign = 'center'
      ctx.font = `600 11.5px ${opts.font}`
      ctx.fillStyle = rgbaOf(c.color, c.lit ? 0.92 : c.dimmed ? 0.14 : 0.58)
      ctx.fillText(c.name, c.sx, ly)
    }
  }

  // 2) 活动星的旋转瞄准环（四段弧）
  if (frame.active) {
    const a = frame.active
    ctx.save()
    ctx.translate(a.x, a.y)
    ctx.rotate(opts.time * 0.45)
    ctx.strokeStyle = rgbaOf(a.color, 0.74)
    ctx.lineWidth = 1.25
    const ringR = Math.max(15, a.radius * 1.45)
    for (let k = 0; k < 4; k++) {
      const a0 = k * (Math.PI / 2) + 0.18
      ctx.beginPath()
      ctx.arc(0, 0, ringR, a0, a0 + 0.92)
      ctx.stroke()
    }
    ctx.restore()
  }

  // 3) 防重叠标签：按档位分桶（高档先放），桶内顺序即输入顺序
  placedCount = 0
  ctx.textAlign = 'center'
  ctx.textBaseline = 'middle'
  for (const tier of TIERS) {
    const font = TIER_FONT[tier]
    const fontSize = TIER_FONT_SIZE[tier]
    const alpha = TIER_ALPHA[tier] * opts.labelAlpha
    const isActive = tier === 'active'
    for (let i = 0; i < frame.nodeCount; i++) {
      const n = frame.nodes[i]
      if (n.tier !== tier) continue
      const textW = measureLabel(ctx, font, opts.font, n.label)
      const boxW = textW + (isActive ? 18 : 12)
      const boxH = fontSize + 8
      const lx = n.sx
      const ly = n.sy + Math.max(13, n.radius + 8)
      if (!isActive && !canPlace(lx - boxW / 2, ly - boxH / 2, boxW, boxH, opts.width, opts.height)) continue
      place(lx - boxW / 2, ly - boxH / 2, boxW, boxH)
      ctx.font = `${font} ${opts.font}`
      if (PILL_TIERS[tier]) {
        ctx.fillStyle = `rgba(6, 10, 22, ${isActive ? 0.78 : 0.52})`
        roundRect(ctx, lx - boxW / 2, ly - boxH / 2, boxW, boxH, 6)
        ctx.fill()
        if (isActive) {
          ctx.strokeStyle = rgbaOf(n.color, 0.55)
          ctx.lineWidth = 1
          ctx.stroke()
        }
      }
      ctx.fillStyle = `rgba(${isActive ? 245 : 224}, ${isActive ? 249 : 235}, 255, ${alpha})`
      ctx.fillText(n.label, lx, ly + 0.5)
    }
  }

  // 4) 连线中点「共现实体」胶囊（最多 6 枚，避让已放置的标签）
  let drawn = 0
  for (let i = 0; i < frame.linkTagCount && drawn < MAX_TAGS; i++) {
    const tag = frame.linkTags[i]
    const tw = measureLabel(ctx, '500 10px', opts.font, tag.text)
    const bw = tw + 12
    const bh = 18
    if (!canPlace(tag.x - bw / 2, tag.y - bh / 2, bw, bh, opts.width, opts.height)) continue
    place(tag.x - bw / 2, tag.y - bh / 2, bw, bh)
    ctx.font = `500 10px ${opts.font}`
    ctx.fillStyle = 'rgba(8, 14, 28, 0.76)'
    roundRect(ctx, tag.x - bw / 2, tag.y - bh / 2, bw, bh, 999)
    ctx.fill()
    ctx.strokeStyle = 'rgba(136, 194, 255, 0.32)'
    ctx.lineWidth = 1
    ctx.stroke()
    ctx.fillStyle = 'rgba(204, 228, 255, 0.9)'
    ctx.fillText(tag.text, tag.x, tag.y + 0.5)
    drawn += 1
  }
}
