/**
 * watchTerminalConfig — 换字号/字体后必须把新网格下发给 PTY 的回归测试。
 *
 * 字号变了但容器像素尺寸没变，ResizeObserver 不会触发 —— 少了 fit 之后的
 * 那次 resize，远端 PTY 仍按旧行列数渲染，vim/htop 直接串列。
 *
 * 测试跑在 node 环境，先补 localStorage / window 两个最小垫片（settings store 需要）。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { nextTick } from 'vue'
import type { Terminal } from '@xterm/xterm'
import type { FitAddon } from '@xterm/addon-fit'

const lsMap = new Map<string, string>()
const g = globalThis as unknown as Record<string, unknown>
g.localStorage = {
  getItem: (k: string) => lsMap.get(k) ?? null,
  setItem: (k: string, v: string) => { lsMap.set(k, v) },
  removeItem: (k: string) => { lsMap.delete(k) },
}
g.window = {
  setTimeout: (fn: () => void, ms: number) => setTimeout(fn, ms),
  clearTimeout: (id: unknown) => clearTimeout(id as number),
}

import { useSettingsStore } from '@/stores/settings'
import { watchTerminalConfig, hexToRgba, resolveTerminalTheme } from '@/composables/useTerminalConfig'

function makeTerminal(cols = 80, rows = 24) {
  return { options: {} as Record<string, unknown>, cols, rows }
}

describe('watchTerminalConfig', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    lsMap.clear()
  })

  it('字号变化重新 fit 后，网格变了就下发 resize', async () => {
    const t = makeTerminal()
    // fit() 模拟：字号越大，同容器能容纳的列数越少
    const fitAddon = {
      fit: vi.fn(() => {
        t.cols = (t.options.fontSize as number) > 14 ? 60 : 80
        t.rows = (t.options.fontSize as number) > 14 ? 17 : 24
      }),
    }
    const onResized = vi.fn()
    watchTerminalConfig(t as unknown as Terminal, fitAddon as unknown as FitAddon, () => true, onResized)

    const settings = useSettingsStore()
    settings.settings.appearance.terminal.fontSize = 16
    await nextTick()

    expect(t.options.fontSize).toBe(16)
    expect(fitAddon.fit).toHaveBeenCalledTimes(1)
    expect(onResized).toHaveBeenCalledTimes(1)
  })

  it('fit 后网格未变则不打扰 PTY', async () => {
    const t = makeTerminal()
    const fitAddon = { fit: vi.fn() }  // 不改 cols/rows
    const onResized = vi.fn()
    watchTerminalConfig(t as unknown as Terminal, fitAddon as unknown as FitAddon, () => true, onResized)

    const settings = useSettingsStore()
    settings.settings.appearance.terminal.fontFamily = 'consolas'
    await nextTick()

    expect(t.options.fontFamily).toContain('Consolas')
    expect(fitAddon.fit).toHaveBeenCalledTimes(1)
    expect(onResized).not.toHaveBeenCalled()
  })

  it('终端不可见时既不 fit 也不下发', async () => {
    const t = makeTerminal()
    const fitAddon = { fit: vi.fn() }
    const onResized = vi.fn()
    watchTerminalConfig(t as unknown as Terminal, fitAddon as unknown as FitAddon, () => false, onResized)

    const settings = useSettingsStore()
    settings.settings.appearance.terminal.fontSize = 18
    await nextTick()

    expect(t.options.fontSize).toBe(18)  // 字号仍然生效，只是留到可见时再算网格
    expect(fitAddon.fit).not.toHaveBeenCalled()
    expect(onResized).not.toHaveBeenCalled()
  })
})

describe('终端背景（hexToRgba / resolveTerminalTheme / 动态生效）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    lsMap.clear()
  })

  it('hexToRgba：正常转换、透明度越界夹紧、非法 hex 回落透明', () => {
    expect(hexToRgba('#0d1117', 50)).toBe('rgba(13, 17, 23, 0.5)')
    expect(hexToRgba('#0d1117', 100)).toBe('rgba(13, 17, 23, 1)')
    // 闸门在 store 层，渲染层再夹一道防御：越界不变成负 alpha 也不报错
    expect(hexToRgba('#0d1117', 200)).toBe('rgba(13, 17, 23, 1)')
    expect(hexToRgba('red', 50)).toBe('rgba(0, 0, 0, 0)')
    expect(hexToRgba('#fff', 50)).toBe('rgba(0, 0, 0, 0)')  // 三位缩写不支持
  })

  it('resolveTerminalTheme：auto 背景透明，solid 写 rgba 且保留 ANSI 色字段', () => {
    const settings = useSettingsStore()
    // 默认 auto：背景透明跟随主题底色/全局背景图。
    // xterm 6 不认 transparent 关键字（会回落纯黑），所以透明用 rgba 形式表达。
    expect(resolveTerminalTheme().background).toBe('rgba(0, 0, 0, 0)')

    settings.settings.appearance.terminal.backgroundMode = 'solid'
    settings.settings.appearance.terminal.backgroundColor = '#1b3a26'
    settings.settings.appearance.terminal.backgroundOpacity = 80
    const theme = resolveTerminalTheme()
    expect(theme.background).toBe('rgba(27, 58, 38, 0.8)')
    // 只换 background，前景/ANSI 色盘不能丢
    expect(theme.foreground).toBe('#e6edf3')
    expect(theme.red).toBe('#f85149')
  })

  it('背景变化整体替换 theme 引用，且不触发 fit/resize 流程', async () => {
    const t = makeTerminal()
    const fitAddon = { fit: vi.fn() }
    const onResized = vi.fn()
    watchTerminalConfig(t as unknown as Terminal, fitAddon as unknown as FitAddon, () => true, onResized)

    const settings = useSettingsStore()
    settings.settings.appearance.terminal.backgroundMode = 'solid'
    settings.settings.appearance.terminal.backgroundColor = '#000000'
    settings.settings.appearance.terminal.backgroundOpacity = 100
    await nextTick()

    const theme = t.options.theme as { background?: string }
    expect(theme.background).toBe('rgba(0, 0, 0, 1)')
    // 背景不影响单元格尺寸：不能顺带 fit，否则多余 SIGWINCH 让 TUI 无谓重绘
    expect(fitAddon.fit).not.toHaveBeenCalled()
    expect(onResized).not.toHaveBeenCalled()
  })
})

describe('终端字色（自定义覆盖 / 实时生效）', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    lsMap.clear()
  })

  it('默认字色是标准方案 #e6edf3（不随主题漂移）；空串才是显式跟随主题', () => {
    const settings = useSettingsStore()
    // 默认固定为标准现代终端方案的字色，切主题不再改变
    expect(resolveTerminalTheme().foreground).toBe('#e6edf3')
    settings.settings.appearance.theme = 'atelier'
    expect(resolveTerminalTheme().foreground).toBe('#e6edf3')
    // 用户主动清空 = 跟随主题，此时才随色板变化
    settings.settings.appearance.terminal.foregroundColor = ''
    expect(resolveTerminalTheme().foreground).toBe('#e8e2d5')
  })

  it('自定义字色只覆盖 foreground，不动 ANSI white 与背景；非法值渲染层再挡一道', () => {
    const settings = useSettingsStore()
    settings.settings.appearance.terminal.foregroundColor = '#ffcc00'
    settings.settings.appearance.terminal.backgroundMode = 'solid'
    settings.settings.appearance.terminal.backgroundColor = '#1b3a26'
    settings.settings.appearance.terminal.backgroundOpacity = 80
    const theme = resolveTerminalTheme()
    expect(theme.foreground).toBe('#ffcc00')
    // ANSI white / red 属色板，不受正文色设置影响（\e[37m 仍是标准白）
    expect(theme.white).toBe('#e6edf3')
    expect(theme.red).toBe('#f85149')
    expect(theme.background).toBe('rgba(27, 58, 38, 0.8)')

    // 绕过 store 闸门直接写脏值时也不把非法串交给 xterm
    settings.settings.appearance.terminal.foregroundColor = 'red'
    expect(resolveTerminalTheme().foreground).toBe('#e6edf3')
  })

  it('字色变化整体替换 theme 且不触发 fit/resize', async () => {
    const t = makeTerminal()
    const fitAddon = { fit: vi.fn() }
    const onResized = vi.fn()
    watchTerminalConfig(t as unknown as Terminal, fitAddon as unknown as FitAddon, () => true, onResized)

    const settings = useSettingsStore()
    settings.settings.appearance.terminal.foregroundColor = '#00ff00'
    await nextTick()

    const theme = t.options.theme as { foreground?: string }
    expect(theme.foreground).toBe('#00ff00')
    expect(fitAddon.fit).not.toHaveBeenCalled()
    expect(onResized).not.toHaveBeenCalled()
  })
})
