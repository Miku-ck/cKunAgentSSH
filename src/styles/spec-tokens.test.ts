/**
 * spec-tokens.css 的静态验收
 *
 * 与 variables.test.ts 同一条纪律：新令牌必须有真实消费方。
 * 本文件扫 spec-tokens.css / button.css 两份样式层，
 * 断言「每条令牌都被 var() 读取」。
 *
 * 新令牌与消费方同批落地，所以这里用"裸引用"约束（同 variables.test.ts）：
 * var(--x, 回落) 里的回落是 :root 那条声明的第二份副本，改 :root 时它会静默留在后面。
 */
import { describe, expect, it } from 'vitest'
import rawSpecTokens from './spec-tokens.css?raw'
import rawButton from './button.css?raw'

const strip = (s: string) => s.replace(/\/\*[\s\S]*?\*\//g, '')

const specTokens = strip(rawSpecTokens)
const buttonCss = strip(rawButton)

/** :root 块里的令牌清单 */
const tokensOf = (block: string) =>
  [...block.matchAll(/(--[a-z0-9-]+)\s*:/g)].map(m => m[1]).sort()

const rootBlock = specTokens.match(/:root\s*\{[\s\S]*?\}/)
if (!rootBlock) throw new Error('spec-tokens.css 里找不到 :root 块')
const definedTokens = tokensOf(rootBlock[0])

/** 规范层 + 消费方合计的源码 */
const ALL_SOURCES = specTokens + '\n' + buttonCss

/** 令牌是否被 var() 读取 */
const readsVar = (src: string, token: string) =>
  new RegExp(`var\\(${token}[,)]`).test(src)

describe('spec-tokens.css 规范令牌层', () => {
  it('两份样式层都真读到了东西（css.include 白名单守卫）', () => {
    // 空串守卫：vitest 的 css.include 是白名单，漏一项就把空串当成"没有违规"
    expect(specTokens.length).toBeGreaterThan(80)
    expect(buttonCss.length).toBeGreaterThan(80)
  })

  it('每条令牌都有真实消费方（文件头维护约定）', () => {
    const orphan = definedTokens.filter(t => !readsVar(ALL_SOURCES, t))
    expect(orphan).toEqual([])
  })

  it('规范令牌一律裸引用：var(--x, 回落) 是 :root 声明的第二份副本', () => {
    for (const token of definedTokens) {
      expect(ALL_SOURCES, `${token} 有消费方写了回落值`)
        .not.toMatch(new RegExp(`var\\(${token},`))
    }
  })

  it('规范画布无关档与 24 栅格规则逐字对应', () => {
    expect(specTokens).toMatch(/--color-danger:\s*#c71a1a/)
  })

  it('规范层不另立主色：主色只有一条 --accent-primary 事实源', () => {
    // 规范里的「系统主色」就是项目的 --accent-primary（ACCENT_MAP 十档强调色）。
    // 曾有一枚 --color-primary: #0078d4 与它同值并存，只在 button.css 的
    // :focus-visible 用了一次 —— 切强调色时按钮跟着变、焦点描边扒着 #0078d4 不放，
    // 同一屏两套「主色」。删掉它，焦点描边改读 --accent-primary。
    expect(specTokens).not.toMatch(/--color-primary:/)
    expect(buttonCss).toMatch(/outline:\s*2px solid var\(--accent-primary\)/)
    expect(buttonCss).not.toMatch(/var\(--color-primary\)/)
  })

  it('中性色不写死在规范层，派生自 variables.css 的主题令牌', () => {
    // 规范给的 #333333 / #909399 / #E4E7ED 是为浅色画布定义的，
    // 抄成 :root 固定字面量会给深色主题装浅色皮（主文字 1.37:1）。
    // 规范层只放画布无关档，中性色随主题走。
    for (const hex of ['#333333', '#909399', '#c0c4cc', '#e4e7ed', '#c6c6c6']) {
      expect(specTokens, `规范层里出现了浅色档字面量 ${hex}`).not.toContain(hex)
    }
    expect(specTokens).not.toMatch(/--color-text-primary:/)
    expect(specTokens).not.toMatch(/--color-border-light:/)
  })

  it('栅格间距是 --spacing-* 刻度的别名（不新写同值常量）', () => {
    // 规范原文 Gutter 12 / Padding 16 / Spacing 12，与 variables.css 的
    // --spacing-12 / --spacing-16 同值。别名接回而不是各写一份 px：
    // 两套名字并存时改了一套另一套不知道，消费点会静默分裂成两半。
    // （gutter 别名随 grid.css 栅格骨架一并退役，消费点直读 --spacing-12。）
    expect(specTokens).toMatch(/--padding:\s*var\(--spacing-16\)/)
    expect(specTokens).toMatch(/--spacing:\s*var\(--spacing-12\)/)
  })

  it('规范字体档是 --font-sans 的别名（不另抄一份字表）', () => {
    // 规范 §4 要求 MAC 用 San Francisco / PingFangSC、Windows 用 Microsoft YaHei。
    // 项目 --font-sans 已满足（system-ui 在 MAC 解析成 San Francisco，回退含
    // PingFang SC / Microsoft YaHei），且手记主题会整族换衬线。
    // 规范层再抄一份固定栈会覆盖手记的衬线（64 处 --font-spec 消费点全部失效），
    // 且把 PingFang SC 排在 San Francisco 前面，与规范 §4 自己的字体序相悖。
    expect(specTokens).toMatch(/--font-spec:\s*var\(--font-sans\)/)
    expect(specTokens).not.toMatch(/--font-spec:\s*"/)
  })

  it('button.css 底座读规范控件高度 / 间距 / 圆角 / 字体', () => {
    expect(buttonCss).toMatch(/height:\s*var\(--control-h\)/)
    expect(buttonCss).toMatch(/height:\s*var\(--control-h-sm\)/)
    expect(buttonCss).toMatch(/gap:\s*var\(--spacing\)/)
    expect(buttonCss).toMatch(/font-family:\s*var\(--font-spec\)/)
  })

  it('规范 7.4 的危险实色在 button.css 有消费方', () => {
    // .btn-danger 改为无背景色后，--color-danger 作为文字色与焦点描边消费
    expect(buttonCss).toMatch(/color:\s*var\(--color-danger\)/)
  })

  it('控件高度 xl 断点档写在同一处（规范 7.1/7.2）', () => {
    expect(specTokens).toMatch(
      /@media \(min-width: 1920px\)\s*\{\s*:root\s*\{\s*--control-h:\s*var\(--control-h-xl\)/,
    )
    // 消费方只读 --control-h，不得各自再写高度断点
    expect(buttonCss).not.toMatch(/@media[^{]*1920[^{]*\{[^}]*height/)
  })
})
