/**
 * GPU 渲染开关的契约守卫（2026-12-16 解禁后的反向钉住）。
 *
 * 证据链（ADR 0001 定案记录在 git history 的 docs/adr/0001-no-unconditional-gpu-disable.md，
 * 该文件已于 2026-10-22 随 docs/ 退役，可用 `git show f6797735:docs/adr/...` 读原文）：
 *   - 76956f2/9ed8b12（2026-10-14）以「本机 GPU 驱动与 Electron v35 不兼容」为由引入三个
 *     渲染开关，但当晚「删开关导致启动失败」的推断即被证伪：恢复开关后应用仍同死，
 *     裸 electron.exe（零仓库代码）同样 0x80000003 静默早退。
 *   - ADR 0001 定案（f6797735，2026-10-16）：真因是机器层 HVCI（内存完整性）拦截 Chromium
 *     浏览器进程的 V8 JIT（早于任何应用 JS），与三个开关无关、也与仓库代码无关；
 *     「该不该无条件禁 GPU 渲染」被明确留为未决议题。
 *   - 2026-12-16 用户裁决解禁：三个渲染开关移除，知识图谱星河档（KnowledgeGalaxyView）
 *     以 WebGL2 渲染；个别机器若真出现 GPU 兼容问题，按该机器单独记录，不做全量预防。
 *
 * 本守卫只表达一件事：三个渲染开关必须保持不存在——未经裁决不得加回；
 * disable-gpu-disk-cache 与 disable-gpu-sandbox 的既有裁决不变。
 *
 * 手法与 electron/app-user-model-id.test.ts 同族：读源码文本做契约校验，不启动 Electron。
 */
import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

const mainSrc = readFileSync(new URL('./main.ts', import.meta.url), 'utf-8').replace(/\r\n/g, '\n')

/** 抓出 main.ts 里所有 appendSwitch 的开关名，便于报错时直接给出实际清单 */
const appendedSwitches = [...mainSrc.matchAll(/appendSwitch\('([^']+)'\)/g)].map((m) => m[1])

describe('主进程不得无条件禁用 GPU 渲染（2026-12-16 已裁决解禁）', () => {
  it('三个渲染开关必须不存在，未经裁决不得加回', () => {
    const banned = ['disable-gpu', 'disable-gpu-compositing', 'disable-software-rasterizer']
    const present = banned.filter((s) => appendedSwitches.includes(s))
    expect(
      present,
      `GPU 渲染开关已于 2026-12-16 裁决移除（ADR 0001 定案：当年启动崩溃真因是机器层 HVCI，` +
        `与开关无关）。若某台机器真出现 GPU 兼容问题，按该机器单独记录并单独裁决，` +
        `不要全量预防。实际开关: ${appendedSwitches.join(', ')}`,
    ).toEqual([])
  })

  it('disable-gpu-disk-cache 保留；disable-gpu-sandbox 保持移除', () => {
    // disable-gpu-disk-cache：有明确实测依据（GPU 进程写不进缓存目录的权限错误），保留。
    expect(appendedSwitches).toContain('disable-gpu-disk-cache')
    // disable-gpu-sandbox：2026-10-26 单独裁决后移除（main.ts GPU 开关区注释有完整证据链）。
    // 反向钉住——除非补出具体崩溃/兼容证据并走单独裁决，不允许把它顺手加回来。
    expect(
      appendedSwitches.includes('disable-gpu-sandbox'),
      `disable-gpu-sandbox 已于 2026-10-26 裁决移除（GPU 子进程沙箱应启用），不要未经裁决加回。实际开关: ${appendedSwitches.join(', ')}`,
    ).toBe(false)
  })
})
