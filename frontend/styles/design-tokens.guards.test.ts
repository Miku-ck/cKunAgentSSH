/// <reference types="node" />
/**
 * 设计令牌收口守卫 —— 钉住 DESIGN.md 的界面字号 / 行高 / 边框 / 变量闭环四条口径。
 *
 * 历史教训：样式令牌收口时遗留了 0.6923rem（网格外字号）、--lh-tight / --ls-label /
 * --status-success 等未定义变量（浏览器直接丢弃声明，颜色与行高静默回落）。
 * 靠肉眼复查挡不住这类漂移，必须由守卫逐行对账。
 */
import { describe, expect, it } from 'vitest'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { rel, SRC, walk } from './fs-walk'

const FONT_SIZE_GRID = new Set(['0.7692', '0.8462', '0.9231', '1', '1.0769', '1.2308'])
const LINE_HEIGHT_TOKENS = new Set([
  '--line-height-none', '--line-height-tight', '--line-height-snug',
  '--line-height-normal', '--line-height-relaxed', '--line-height-loose', '--line-height-pill',
])
// DESIGN.md 登记例外：笺纸 h1-h3 内容排版、global.css 的 html 基准字号
const FONT_SIZE_EXEMPT = new Set([
  'components/knowledge/knowledge-blocks.css',
  'styles/global.css',
])
// 版面节奏别名（--hcc-lh 横线行格、--kb-row 手记行格），非七档行高但同源
const LINE_HEIGHT_EXTRA = new Set(['var(--hcc-lh)', 'var(--kb-row)', '0', 'inherit'])
// 与字号例外同源：笺纸标题行高按 --kb-row 节奏派生
const LINE_HEIGHT_EXEMPT = new Set(['components/knowledge/knowledge-blocks.css'])

function styleLines(): Array<{ path: string; line: string }> {
  const out: Array<{ path: string; line: string }> = []
  for (const file of walk()) {
    for (const line of readFileSync(file, 'utf8').split(/\r?\n/)) {
      out.push({ path: rel(file), line })
    }
  }
  return out
}

function isComment(line: string): boolean {
  const t = line.trim()
  return t.startsWith('/*') || t.startsWith('*') || t.startsWith('//')
}

describe('设计令牌收口', () => {
  const lines = styleLines()

  it('界面 rem 字号只取六档网格', () => {
    const hits: string[] = []
    for (const { path, line } of lines) {
      if (FONT_SIZE_EXEMPT.has(path) || isComment(line)) continue
      for (const m of line.matchAll(/font-size:\s*([0-9.]+)rem/g)) {
        if (!FONT_SIZE_GRID.has(m[1])) hits.push(`${path}: ${m[0]}`)
      }
    }
    expect(hits, `字号网格外：${hits.join('; ')}`).toEqual([])
  })

  it('行高只读七档阶梯（纯图标钮 line-height: 0 与版面节奏除外）', () => {
    const hits: string[] = []
    for (const { path, line } of lines) {
      if (isComment(line) || LINE_HEIGHT_EXEMPT.has(path)) continue
      for (const m of line.matchAll(/line-height:\s*([^;}]+)/g)) {
        const v = m[1].trim()
        const token = v.startsWith('var(') ? v.slice(4, v.indexOf(')')).trim() : v
        if (LINE_HEIGHT_TOKENS.has(token) || LINE_HEIGHT_EXTRA.has(v)) continue
        hits.push(`${path}: ${m[0]}`)
      }
    }
    expect(hits, `行高未收口：${hits.join('; ')}`).toEqual([])
  })

  it('盒子轮廓不误用 --divider-primary，强调脊不写 3px', () => {
    const hits: string[] = []
    for (const { path, line } of lines) {
      if (isComment(line)) continue
      if (/(?<![a-z-])border:\s*[^;}]*var\(--divider-primary\)/.test(line)) hits.push(`${path}: ${line.trim()}`)
      if (/border-(?:left|right|top|bottom)-width:\s*3px|(?<![a-z-])border:\s*[^;}]*\b3px\b/.test(line)) {
        hits.push(`${path}: ${line.trim()}`)
      }
    }
    expect(hits, `边框口径漂移：${hits.join('; ')}`).toEqual([])
  })

  it('无回落的 var(--x) 引用必须有定义（阻止令牌名静默失效）', () => {
    const defined = new Set<string>()
    for (const file of walk()) {
      for (const m of readFileSync(file, 'utf8').matchAll(/(--[a-zA-Z0-9_-]+)\s*:/g)) defined.add(m[1])
    }
    // 运行时注入：TS 的 setProperty 与 Vue 模板的 :style="{ '--x': ... }"
    const walkSrc = (dir: string): string[] => readdirSync(dir).flatMap((name) => {
      const full = join(dir, name)
      if (statSync(full).isDirectory()) return name === 'node_modules' ? [] : walkSrc(full)
      return (name.endsWith('.ts') || name.endsWith('.vue')) && !name.includes('.test.') ? [full] : []
    })
    for (const file of walkSrc(SRC)) {
      const txt = readFileSync(file, 'utf8')
      for (const m of txt.matchAll(/setProperty\(['"](--[a-zA-Z0-9_-]+)/g)) defined.add(m[1])
      for (const m of txt.matchAll(/['"](--[a-zA-Z0-9_-]+)['"]\s*:/g)) defined.add(m[1])
    }
    const hits: string[] = []
    for (const { path, line } of lines) {
      if (isComment(line)) continue
      for (const m of line.matchAll(/var\((--[a-zA-Z0-9_-]+)([^)]*)\)/g)) {
        if (m[2].includes(',') || defined.has(m[1])) continue
        hits.push(`${path}: var(${m[1]})`)
      }
    }
    expect(hits, `未定义且无回落的令牌：${hits.join('; ')}`).toEqual([])
  })
})
