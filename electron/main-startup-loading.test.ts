/**
 * dev 启动「不露空窗、不亮 loading 页」契约守卫。
 *
 * 2026-12-22 用户口径：不要启动黑屏。窗口 show:false 保持隐藏，
 * 只有真实界面 ready-to-show 才 show；data: 深色 loading 页与兜底 show 全删。
 * 探活仍在 void 异步块后台并行，不阻塞 whenReady 主链。
 *
 * 本文件用源码文本断言钉住形状（与 main-gpu-switches.test.ts 同族，不启动 Electron）：
 * 阻止未来有人恢复 loading 页、或把兜底 show 加回来把未完成空窗推给用户。
 */
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

const mainSrc = readFileSync(new URL('./main.ts', import.meta.url), 'utf-8').replace(/\r\n/g, '\n')

describe('dev 启动不亮临时页，真实首帧才显示窗口', () => {
  it('data: loading 页与「正在启动」文案都已移除', () => {
    expect(mainSrc).not.toContain('devLoadingUrl')
    expect(mainSrc).not.toContain('data:text/html')
    expect(mainSrc).not.toContain('正在启动 cKunAgent')
    expect(mainSrc).not.toContain('首次启动需准备运行环境')
  })

  it('窗口 show:false，且没有兜底 show 把未完成空窗亮出来', () => {
    expect(mainSrc).toContain('show: false')
    expect(mainSrc).not.toContain('FALLBACK_SHOW_MS')
    expect(mainSrc).not.toContain('兜底显示窗口')
    const ready = mainSrc.slice(mainSrc.indexOf("mainWindow.on('ready-to-show'"), mainSrc.indexOf('did-finish-load'))
    expect(ready).toContain('mainWindow?.show()')
    expect(ready).not.toContain('setTimeout')
  })

  it('探活在 void 异步块里（不阻塞 whenReady 主链）', () => {
    const iProbe = mainSrc.indexOf('await waitForDevUrl(devUrl)')
    const window = mainSrc.slice(iProbe - 120, iProbe)
    expect(window).toContain('void (async () => {'), '探活必须在 fire-and-forget 的异步块中'
  })

  it('探活完成后仍 loadURL 真界面，保留防抢跑语义', () => {
    const iProbe = mainSrc.indexOf('await waitForDevUrl(devUrl)')
    const after = mainSrc.slice(iProbe, iProbe + 500)
    expect(after).toContain('loadURL(devUrl)')
    expect(after).toContain('perfMark(\'dev server probe done\')')
  })

  it('生产分支仍走 loadFile，不受 dev 改动影响', () => {
    expect(mainSrc).toMatch(/mainWindow\.loadFile\(join\(__dirname, '\.\.\/renderer\/index\.html'\)\)/)
  })
})

describe('perf 日志：默认一行汇总、明细需 CKUN_PERF=1（对齐后端）', () => {
  const perfSrc = readFileSync(new URL('./utils/perf-mark.ts', import.meta.url), 'utf-8').replace(/\r\n/g, '\n')

  it('perfMark 保留签名，明细受 CKUN_PERF 开关控制', () => {
    expect(perfSrc).toMatch(/export function perfMark\(name: string\): void/)
    expect(perfSrc).toContain("process.env.CKUN_PERF === '1'")
    expect(perfSrc).toContain('if (VERBOSE) console.log')
  })

  it('导出 logPerfSummary 且 main.ts 在启动编排结束后调用一次', () => {
    expect(perfSrc).toMatch(/export function logPerfSummary\(\): void/)
    expect(mainSrc).toContain('logPerfSummary()')
    expect(mainSrc).toContain('import { perfMark, logPerfSummary }')
  })
})
