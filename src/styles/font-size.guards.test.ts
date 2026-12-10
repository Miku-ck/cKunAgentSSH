/// <reference types="node" />
/**
 * 字号单位守卫 —— DESIGN.md「界面字号一律 rem，跟随 html{font-size:13px} 基准」
 *
 * px 字号不跟基准走：用户系统字号或以后的项目级缩放一改，界面文字原地不动，
 * 而 rem 布局全体等比变化。这类漂移 review 时看不见，只能钉住。
 *
 * 唯一例外是基准本身 global.css 的 `html { font-size: 13px }` —— 它是 rem 的
 * 换算原点，改成 rem 会自指。另外 var(--x, 13px) 这类回落值也算违规（已收口）。
 */
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { rel, walk } from './fs-walk'

/** 白名单：基准声明（文件:行号）。改动该行需同步这里。 */
const ALLOWED = new Set(['styles/global.css:14'])

describe('字号单位', () => {
  it('除 html 基准外不再出现 px 字号声明', () => {
    const hits: string[] = []
    for (const file of walk()) {
      const lines = readFileSync(file, 'utf8').split(/\r?\n/)
      lines.forEach((line, i) => {
        if (/font-size:\s*\d+(?:\.\d+)?px/.test(line)) {
          hits.push(`${rel(file)}:${i + 1}`)
        }
      })
    }
    const unexpected = hits.filter((h) => !ALLOWED.has(h))
    expect(unexpected, `px 字号未收口为 rem：${unexpected.join(', ')}`).toEqual([])
  })

  it('var() 回落的 px 字号同样收口', () => {
    const hits: string[] = []
    for (const file of walk()) {
      const lines = readFileSync(file, 'utf8').split(/\r?\n/)
      lines.forEach((line, i) => {
        if (/font-size:\s*var\([^)]*\d+(?:\.\d+)?px/.test(line)) {
          hits.push(`${rel(file)}:${i + 1}`)
        }
      })
    }
    expect(hits, `var() 里的 px 回落要换成 rem：${hits.join(', ')}`).toEqual([])
  })
})
