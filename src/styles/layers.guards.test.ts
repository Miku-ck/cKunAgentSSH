/// <reference types="node" />
/**
 * 浮层层级守卫 —— DESIGN.md「toast 必须最顶层」
 *
 * toast 长期停在 2000，和 BaseModal 同层：于是被确认框（3000）、模型弹窗（2100）、
 * 页面里几处 9999 浮层和命令面板（10000）盖住。那些场景下「保存失败」「已复制」
 * 这类提示等于没提示，用户只会觉得操作没生效 —— 这类回归在 code review 里看不出来，
 * 只能靠断言钉住「toast 严格高于每一个已知浮层」。
 *
 * 数值收敛到 variables.css 的 --z-* 阶梯后，守卫读令牌表而不是写死的数字：
 * 组件只许引用令牌，谁改了阶梯里的值仍会被这条关系网抓住。
 */
import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { SRC, rel, walk } from './fs-walk'

/** variables.css 的 :root 里读 --z-* 阶梯（token -> 数值） */
export function zTable(): Record<string, number> {
  const css = readFileSync(join(SRC, 'styles', 'variables.css'), 'utf8')
  const table: Record<string, number> = {}
  for (const [, name, value] of css.matchAll(/(--z-[a-z-]+):\s*(\d+)\s*;/g)) {
    table[name] = Number(value)
  }
  // 空表守卫：令牌没写进去时，下面所有断言都会对着 undefined 成立
  expect(Object.keys(table).length).toBeGreaterThanOrEqual(10)
  return table
}

/** 一个文件里出现的最高层级（令牌解析为数值；组件内局部层叠保留裸数字）。 */
export function maxZ(name: string, table: Record<string, number>): number {
  const src = readFileSync(join(SRC, name), 'utf8')
  const found = [
    ...[...src.matchAll(/z-index:\s*var\((--z-[a-z-]+)\)/g)].map((m) => table[m[1]]),
    ...[...src.matchAll(/z-index:\s*(\d+)/g)].map((m) => Number(m[1])),
  ].filter((n): n is number => Number.isFinite(n))
  expect(found.length, `${name} 里没有 z-index`).toBeGreaterThan(0)
  return Math.max(...found)
}

/** 已知浮层：任何一个高过 toast 都会吞掉提示。 */
const LAYERS = [
  'components/common/BaseModal.vue',
  'components/common/ConfirmDialog.vue',
  'components/common/SettingsDialog.vue',
  'components/common/CommandPalette.vue',
  'components/settings/panels/models-panel.css',
  'components/ssh/QuickCommandBar.vue',
  'components/ssh/RemoteManager.vue',
  'components/ssh/SftpView.vue',
  'views/ssh/ssh-view.css',
  'styles/docker-modal.css',
]

describe('浮层层级', () => {
  const table = zTable()

  it('toast 严格高于每个已知浮层', () => {
    const toast = maxZ('components/common/ToastContainer.vue', table)
    for (const name of LAYERS) {
      expect(toast, `${name} 会盖住 toast`).toBeGreaterThan(maxZ(name, table))
    }
  })

  it('阶梯严格递增：toast > 命令面板 > 确认框 > 右键菜单 > 模态 > 弹窗 > 下拉', () => {
    // 注意 --z-menu-top(9999) 高于确认框是既有决策：弹出式右键菜单要盖住它
    // 所依附的弹窗/模态；它与确认框不会同屏竞争，不纳入「确认框之上」的链。
    expect(table['--z-toast']).toBeGreaterThan(table['--z-palette'])
    expect(table['--z-palette']).toBeGreaterThan(table['--z-menu-top'])
    expect(table['--z-menu-top']).toBeGreaterThan(table['--z-confirm'])
    expect(table['--z-confirm']).toBeGreaterThan(table['--z-alert'])
    expect(table['--z-alert']).toBeGreaterThan(table['--z-dialog-pop'])
    expect(table['--z-dialog-pop']).toBeGreaterThan(table['--z-dialog'])
    expect(table['--z-dialog']).toBeGreaterThan(table['--z-menu'])
  })

  it('浮层遮罩只许引用令牌，不写死层级数字', () => {
    // 局部层叠（sticky 表头、tab 内浮层、模型面板的 z-index:10）是同一上下文里的
    // 相对关系，保留裸数字。只钉「遮罩/浮层容器」这一类：它们才需要全局阶梯。
    // 用选择器+声明块定位，避免误伤同文件里的局部层叠。
    const OVERLAY_SEL = /(?:overlay|dialog|popup|palette|toast|ctx-menu|switcher)/i
    for (const name of [...LAYERS, 'components/common/ToastContainer.vue']) {
      const src = readFileSync(join(SRC, name), 'utf8')
      const offenders: string[] = []
      for (const m of src.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
        const [, sel, body] = m
        if (!OVERLAY_SEL.test(sel)) continue
        const literal = body.match(/z-index:\s*(\d+)/)
        if (literal) offenders.push(`${sel.trim().split('\n').pop()} → ${literal[1]}`)
      }
      expect(offenders, `${name} 的浮层写了裸 z-index`).toEqual([])
    }
  })

  it('DESIGN.md 记着这一层', () => {
    const design = readFileSync(join(SRC, '..', 'DESIGN.md'), 'utf8')
    expect(design).toContain('11000')
    expect(design).toContain('--z-toast')
  })

  it('裸 z-index 只许落在组件局部层叠区（0 建上下文，1~30 局部），超出必须走 --z-* 阶梯', () => {
    // DESIGN.md「z-index 只许引用 --z-* 阶梯，不写裸数字……组件内的相对层叠
    // （sticky 表头 / tab 内浮层，1~30）是局部关系，留在组件里不进阶梯」。
    // 全库复扫把这句话量化成硬边界：谁给局部元素写 100/9999，或给浮层写 50，
    // 都会在这里被拦下 —— 这类「层级悄悄盖过确认框」的回归靠人眼看不出来。
    // 0 是合法的层叠上下文占位（App.vue 背景层：压在 body 背景上、互不竞争）。
    const offenders: string[] = []
    for (const file of walk()) {
      const src = readFileSync(file, 'utf8')
      for (const m of src.matchAll(/z-index:\s*(\d+)\s*[;}]/g)) {
        const v = Number(m[1])
        if (v !== 0 && v > 30) offenders.push(`${rel(file)} → ${v}`)
      }
    }
    expect(offenders, '裸 z-index 超出组件局部层叠区（0/1~30），请改引 --z-* 令牌').toEqual([])
  })
})
