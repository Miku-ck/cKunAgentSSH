/**
 * 主题令牌的静态验收（spec 2026-09-29-home-command-panel · 接缝 S4）
 *
 * 为什么在 CSS 上写测试：新主题是一组 `data-theme` 变量覆盖，**漏掉哪一条都不会
 * 编译报错**，只会在米纸底上留着一块深色值 —— 而这类缺陷恰好长在"没人截图看过"
 * 的角落里。所以把"覆盖集合"与文件头自己写下的约定变成断言，而不是靠人眼扫。
 */
import { describe, expect, it } from 'vitest'
// ?raw 由 vite/client 声明类型：本文件在 tsconfig.web 下检查，那里没有 node 类型，
// 读 node:fs 会让 typecheck 报错（测试跑在 vitest 的 node 环境里，两边不是一回事）。
import rawVariables from './variables.css?raw'
import rawGlobal from './global.css?raw'
import rawSshView from '../views/ssh/SshView.vue?raw'
import rawSshViewCss from '../views/ssh/ssh-view.css?raw'
import rawQuickCommandBar from '../components/ssh/QuickCommandBar.vue?raw'
import rawTitleBar from '../layouts/TitleBar.vue?raw'
import rawApprovalDock from '../components/agent/ApprovalDock.vue?raw'
import rawHomeComposer from '../components/home/HomeComposer.vue?raw'
import rawRunModes from '../utils/run-modes?raw'
import rawApprovalCard from './approval-card.css?raw'
import rawSettingsGroups from '../components/settings/panels/settings-groups.css?raw'
import rawSettingsPanelBase from '../components/settings/panels/settings-panel-base.css?raw'
import rawLiquidGlass from '../composables/useLiquidGlass.ts?raw'
import rawButton from './button.css?raw'

/**
 * 剥掉注释再断言（CSS 块注释与模板里的 HTML 注释）。
 *
 * 这些注释会解释"先前是 border: 1px solid"、"先前是 bottom: calc(100% + 6px)" ——
 * 而本文件的骨干断言恰恰是 not.toMatch 那些写法。不剥的话，一条写清楚了的说明
 * 就把自己的回归断言打红（第一次跑就撞上了）。声明与注释分开看，两边才都能好好写。
 */
const strip = (s: string) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/<!--[\s\S]*?-->/g, '')

const css = strip(rawVariables)
const globalCss = strip(rawGlobal)
const sshView = strip(rawSshView) + '\n' + strip(rawSshViewCss)
const quickCommandBar = strip(rawQuickCommandBar)
const titleBar = strip(rawTitleBar)
const approvalDock = strip(rawApprovalDock)
const homeComposer = strip(rawHomeComposer)
const runModes = strip(rawRunModes)

/** 共享样式表（不是某个组件内联的 <style> 块）：它们就是令牌层的直接消费方，
 *  所以单独按"裸引用"约束。留空字符串等于守卫恒真，故先钉住三份都真读到了东西
 *  —— vitest 的 css.include 是白名单，不在表里的 .css 用 ?raw 拿到的是空串。 */
const SHARED_STYLESHEETS: Record<string, string> = {
  'approval-card.css': strip(rawApprovalCard),
  'button.css': strip(rawButton),
  'settings-groups.css': strip(rawSettingsGroups),
  'settings-panel-base.css': strip(rawSettingsPanelBase),
}

/** 取某个 `[data-theme="x"]` 块的原文（到第一个 `}` 为止 —— 主题块内不嵌套规则） */
function blockOf(theme: string): string {
  const marker = `[data-theme="${theme}"]`
  const start = css.indexOf(marker)
  if (start < 0) throw new Error(`找不到主题块：${marker}`)
  const end = css.indexOf('}', start)
  return css.slice(start, end < 0 ? undefined : end)
}

const tokensOf = (block: string) =>
  [...block.matchAll(/(--[a-z0-9-]+)\s*:/g)].map(m => m[1]).sort()

const valueOf = (block: string, token: string) =>
  block.match(new RegExp(`${token}:\\s*([^;]+);`))?.[1]?.trim()

/** `:root` 里的默认值：令牌文件按 :root → 各主题块排序，首个命中即 :root */
const rootValueOf = (token: string) => valueOf(css, token)

/** 令牌被"读"了就算消费，带不带回落都一样读。回落本身不写：令牌与它的消费方
 *  同一批落地，`var(--x, 默认值)` 里的默认值是 :root 那条声明的第二份副本 ——
 *  改 :root 时它会静默留在后面，正是这轮一路在防的"两份定义"。 */
const readsVar = (src: string, token: string) =>
  new RegExp(`var\\(${token}[,)]`).test(src)

/** 找出「给 :root 令牌写回落值」的位置。按 :root 令牌表迭代，而不是手抄一枚枚清单：
 *  抄的那份只覆盖今天点名的几枚，第 N+1 枚加进 :root 时没有任何东西逼人登记。
 *  运行时注入的属性（--theme-gradient / --gradient-alpha / --chat-font-size /
 *  --rm-grid-cols / --app-bg-*）不在 :root 定义，它们行上的回落是**活**的（setProperty
 *  之前的那一次绘制要读得出东西），按 :root 迭代的写法天然放过。 */
function fallbackOffenders(sheets: Record<string, string>): string[] {
  const defined = tokensOf(css.match(/:root\s*\{[\s\S]*?\}/)![0])
  const hits: string[] = []
  for (const [file, src] of Object.entries(sheets)) {
    for (const token of defined) {
      if (new RegExp(`var\\(\\s*${token}\\s*,`).test(src)) hits.push(`${file} ${token}`)
    }
  }
  return hits
}

/** 取一条选择器规则的**声明体**（`{}` 内、不跨块）。
 *  直接用 `[\s\S]*?` 往后扫会一路读到下一条规则 —— 于是"这条规则里有 X"其实是
 *  "这之后的某处有 X"，断言就悄悄不再钉它声称的那件事了（本文件 :203 撞过）。 */
function ruleBlock(src: string, selector: string): string {
  const m = src.match(new RegExp(`${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*\\{([^}]*)\\}`))
  if (!m) throw new Error(`找不到规则：${selector}`)
  return m[1]
}

const atelier = blockOf('atelier')
const atelierTokens = tokensOf(atelier)

/** 全部组件与样式源码：令牌消费方与"强调色底上不许写死白字"这两条都要按全仓扫，
 *  手抄清单只会覆盖今天这几条，新增的第 7 条令牌不会被强制登记。 */
const SOURCE_FILES: Record<string, string> = Object.fromEntries(
  Object.entries(
    import.meta.glob('../**/*.{vue,css}', { query: '?raw', import: 'default', eager: true }),
  ).map(([path, raw]) => [path.replace(/^\.\./, 'frontend'), strip(raw as string)])
)
const ALL_SOURCES = Object.values(SOURCE_FILES).join('\n')

/** 历史遗留、本轮不追的孤儿令牌：变量表里定义了但全仓没人读。
 *  往里加东西等于认下一条新债，所以必须写清是 which 以及为什么。 */
const ORPHAN_TOKENS_ALLOWLIST: string[] = []

/** 上色的结构画布：纸纹必须落在这里，而不是 body（见 structural-canvas 用例）。
    首页里的消息流与审批面不在列 —— 它们长在首页这块浮层里，纸从首页透上来。 */
const STRUCTURAL_CANVASES: Record<string, string> = {
  '.ssh-view / .term-tabs': sshView,
  '.titlebar': titleBar,
  '.quick-command-bar': quickCommandBar,
}

/** 「不许把主题写死」这条约束的管辖区：**全部样式消费方**（components / views / layouts）。
 *  2026-12 从「终端页 + 设置」两族前缀白名单放开到整壳：agent / knowledge / chat /
 *  bot / schedules 此前在网外，同一个病灶（深色字面量抄进组件，切主题就糊）
 *  在这几族里仍有存量风险，白名单每漏一族就等于给那一族发豁免。
 *  按目录前缀扫，新文件自动在网内（颜色与字族两条断言同一张网）。
 *  唯一在网外的子树是 `frontend/styles/` —— 令牌定义处（variables.css 的渐变光斑、
 *  global.css 的液态玻璃字形底），那里写字面量是本分，不是违规。 */
const TOKENIZED_SCOPE = [
  'frontend/components/',
  'frontend/views/',
  'frontend/layouts/',
]

const scopedSources = () =>
  Object.entries(SOURCE_FILES).filter(([file]) =>
    TOKENIZED_SCOPE.some((prefix) => file.startsWith(prefix)),
  )

/** 一条声明的字族取值（`font-family:` 到本条声明结束）。跨行声明也认。 */
function fontFamilies(src: string): string[] {
  return [...src.matchAll(/(?:^|[;{])\s*font-family:\s*([^;}]*)/g)].map(m => m[1].trim())
}

describe('atelier（手记）主题的令牌覆盖', () => {
  it('浅色主题覆盖的令牌，手记一个都不能少', () => {
    // 少一条 = 那条在米纸底上仍是深色主题的值。深色底写死的 status-*/danger-*/
    // card-perm-* 搬到纸上不是"不好看"，是文字对比度直接不够读不出来。
    const missing = tokensOf(blockOf('light')).filter(t => !atelierTokens.includes(t))
    expect(missing).toEqual([])
  })

  it('--bg-* 与同名 --bg-*-solid 同值（variables.css 头部写死的约定）', () => {
    // global.css 的 [data-gradient="on"] 用 -solid 派生半透明版；两者不同值时
    // 渐变主题下的面板底与实色主题差一档，且不会有任何报错。
    for (const base of ['--bg-elevated', '--bg-input']) {
      expect(valueOf(atelier, `${base}-solid`), `${base}-solid 要与 ${base} 同值`)
        .toBe(valueOf(atelier, base))
    }
  })

  it('手记一律本地资源：整份令牌表里没有任何要联网才拿得到的引用', () => {
    // 预览稿实测 fonts.googleapis.com 不可达（ERR_CONNECTION_REFUSED），
    // 当时整套界面静默掉进回退字体。Electron 断网/离线分发是常态不是边缘场景。
    //
    // 断言按**风险形状**收窄，不再一刀切禁 `url(`：纸纹颗粒是一段内联 SVG
    // （`url("data:image/svg+xml,…")`），它零网络依赖，正是不该被这条规则误伤的
    // 东西。禁不掉的是"要联网才成立"的引用：@import / @font-face /
    // 指向协议或路径的 url() / 指向素材文件的 url()。
    expect(css).not.toMatch(/@import/)
    expect(css).not.toMatch(/@font-face/)
    expect(css).not.toMatch(/url\(\s*['"]?(?:https?:)?\/\//)
    expect(css).not.toMatch(/url\(\s*['"]?[^)]*\.(?:png|jpe?g|gif|webp|woff2?|ttf|otf|eot)\b/i)
  })

  it('纸纹必须是内联 data: SVG，不许换成素材路径', () => {
    // 上一条例子只说"不许有网络引用"，这条把正面形状钉住：换成 ../assets/grain.png
    // 依然过得了上一条，但打包/asar 路径一变就静默没有纹理。
    expect(valueOf(atelier, '--canvas-bg')).toContain('data:image/svg+xml')
  })

  it('字体栈以通用族收尾 —— 一个都没装时落到 serif/mono，而不是悄悄掉回无衬线', () => {
    expect(valueOf(atelier, '--font-sans')?.endsWith('serif')).toBe(true)
    expect(valueOf(atelier, '--font-mono')?.endsWith('monospace')).toBe(true)
    // --font-display 是标题字族，同一条规则管着它
    expect(valueOf(atelier, '--font-display')?.endsWith('serif')).toBe(true)
  })

  it('手记不写 --accent-primary / --accent-on / --accent-text：这几枚归 JS 管', () => {
    // applyAccent 在 documentElement 上 setProperty，内联样式压过 [data-theme] 块
    // —— 在主题里写强调色是一条永远不生效的声明（"亮的空开关"的同族）。
    // 朱砂因此做成一条强调色（Accent: verm），不是塞进主题令牌。
    // --accent-on（压在强调色底上的前景色）与 --accent-text（强调色当文字时的可读变体）
    // 同属这一族：它们必须由 ACCENT_MAP 与当前主题底色算出来。
    expect(atelierTokens).not.toContain('--accent-primary')
    expect(atelierTokens).not.toContain('--accent-primary-rgb')
    expect(atelierTokens).not.toContain('--accent-on')
    expect(atelierTokens).not.toContain('--accent-text')
  })

  it('新令牌在 :root 的默认值 = 补它们之前的行为（其余主题逐像素不变）', () => {
    // 这一组断言是"主题只加令牌、不动版面"这句承诺的机器版本：默认值一旦偏离
    // 今天的有效值，深色/浅色/森林等主题就会跟着变色，而没人会为此跑一遍截图。
    expect(rootValueOf('--canvas-bg')).toBe('var(--bg-base)')
    expect(rootValueOf('--card-foot-bg')).toBe('transparent')
    expect(rootValueOf('--card-foot-rule')).toBe('1px solid var(--divider-primary)')
    expect(rootValueOf('--font-display')).toBe('var(--font-sans)')
    expect(rootValueOf('--accent-on')).toBe('#ffffff')
    expect(rootValueOf('--accent-text')).toBe('var(--accent-primary)')
    // 遮罩默认值 = 旧行为的纯黑 34%（= 原 --bg-terminal #000 的 34% 混合），
    // 其余主题因此只改自己的那一条，深色主题逐像素不变
    expect(rootValueOf('--scrim')).toBe('rgba(0, 0, 0, 0.34)')
    // ::selection 今天就是「强调色 35% 透明」，改读令牌时这个表达式一个字都不能动
    expect(rootValueOf('--wash')).toBe('color-mix(in srgb, var(--accent-primary) 35%, transparent)')
    expect(globalCss).toMatch(/::selection\s*\{[^}]*background:\s*var\(--wash\)/)
  })

  it('每条令牌都有真实消费方（文件头维护约定：无消费方 = 失效设置项）', () => {
    // 扫全表而不是手抄清单：手抄的那份只覆盖今天这 6 条，第 7 条加进 :root 时
    // 没有任何东西会逼人登记它的消费方 —— 而这正是这条约定唯一防得住的东西。
    const defined = tokensOf(css.match(/:root\s*\{[\s\S]*?\}/)![0])
    const orphan = defined.filter(
      t => !readsVar(ALL_SOURCES, t) && !ORPHAN_TOKENS_ALLOWLIST.includes(t),
    )
    expect(orphan).toEqual([])
  })

  it('新令牌一律裸引用：`var(--x, 回落)` 是 :root 那条声明的第二份副本', () => {
    // 令牌与消费方同批落地，回落就永远不会被读到；它只在 :root 被改时留在后面。
    for (const token of ['--canvas-bg', '--wash', '--card-foot-bg', '--card-foot-rule', '--font-display', '--accent-on', '--accent-text', '--scrim']) {
      expect(ALL_SOURCES, `${token} 有消费方写了回落值`).not.toMatch(new RegExp(`var\\(${token},`))
    }
  })

  it('共享样式表里全部 :root 令牌一律裸引用（迭代令牌表，不抄清单）', () => {
    // 上一条按枚点名，approval-card.css 就带着 14 处 var() 回落躲过去了，而那些
    // 回落早已和 :root 分叉：--accent-cyan 是 #9cdcfe、回落写 #38bdf8，--danger-text
    // 是 #ff6b6b、回落写 #ef4444。分叉又读不到 = 假保险，所以这条扫**整张** :root 表。
    // 另外钉住"文件真读到了"：css.include 是白名单，漏一项就把空串当成"没有违规"。
    expect(Object.keys(SHARED_STYLESHEETS).sort()).toEqual([
      'approval-card.css',
      'button.css',
      'settings-groups.css',
      'settings-panel-base.css',
    ])
    for (const [file, src] of Object.entries(SHARED_STYLESHEETS)) {
      expect(src.length, `${file} 读到空串 —— vitest.config.ts 的 css.include 漏了它`)
        .toBeGreaterThan(80)
    }
    expect(fallbackOffenders(SHARED_STYLESHEETS)).toEqual([])
  })

  it('裸引用守卫自己会红（变异自检：解析类守卫绿着骗人比没有更糟）', () => {
    const target = SHARED_STYLESHEETS['approval-card.css']
    const mutated = {
      'approval-card.css': target.replace('.ap-code {', '.ap-code { color: var(--accent-cyan, #38bdf8);'),
    }
    expect(mutated['approval-card.css']).not.toBe(target)
    expect(fallbackOffenders(mutated)).toEqual(['approval-card.css --accent-cyan'])
  })

  it('强调色底上不许写死白字：全仓扫，前景只能读 --accent-on', () => {
    // 强调色板里有「白色」这枚（#ffffff），选中它时每条 `background: var(--accent-primary)`
    // 配 `color: #fff` 的规则都是白底白字 —— 按钮还在、字没了。--accent-on 由
    // applyAccent 按对比度算出来（见 appearance-tokens.contrastOnAccent）。
    // 这条按全仓扫：一处一处点名正是要防的"第二份清单"。
    const offenders: string[] = []
    for (const [file, src] of Object.entries(SOURCE_FILES)) {
      for (const m of src.matchAll(/([^{}]*)\{([^{}]*)\}/g)) {
        const [, sel, body] = m
        if (/background(?:-color)?:\s*var\(--accent-primary\)/.test(body)
          && /color:\s*(#fff\b|#ffffff|white)/.test(body)) {
          offenders.push(`${file} ${sel.trim().split('\n').pop()!.trim()}`)
        }
      }
    }
    expect(offenders).toEqual([])
  })

  it('终端页面那一族不许把颜色写成字面量：只能读令牌，或自报组件局部令牌', () => {
    // 这轮在终端页修的一整批（快捷命令条 #cccccc、补全浮层 #79c0ff、标题条 #4ade80
    // 与窗口按钮 #cccccc、确认框 hover 跳成 #4a8fe3、toast 四档 ANSI 色）都是同一个形状：
    // 深色主题的字面量抄进了组件，切到浅色/手记就糊成一片，而切强调色时它纹丝不动。
    // 漏一条不会编译报错，只会在米纸上留一块黑 —— 所以按目录前缀扫，新文件自动在网内。
    //
    // 唯一豁免的形状是"组件局部令牌的声明"（`--x: #hex`）：那是 GpuNvtopPanel 立的做法
    // —— 固定深色的终端复刻面板把调色板集中在一块并写明改色只改这里。写进属性值就没人
    // 再看第二遍，声明成局部令牌至少是一处可读、可核对的来源。
    const inScope = scopedSources()
    // 空串守卫：glob 没命中、或 ?raw 拿到的是空模块（vitest 的 css.include 是白名单）时，
    // offender 恒空 —— 那条断言就成了假的绿。逐个钉住"真读到了东西"。
    expect(inScope.length).toBeGreaterThan(20)
    const blank = inScope.filter(([, src]) => src.trim().length < 20).map(([file]) => file)
    expect(blank, '这些在网内的文件读到了空串').toEqual([])

    const offenders: string[] = []
    for (const [file, src] of inScope) {
      src.split('\n').forEach((line, i) => {
        if (!/#[0-9a-fA-F]{3,8}\b/.test(line)) return
        // 注释里提一句"先前是 #cccccc"是这仓的写法，不是违规（strip 只剥块注释与 HTML 注释，
        // TS 的 // 行注释得在这里自己跳过）
        if (/^\s*(\/\/|\*|\/\/\/)/.test(line)) return
        // 豁免形状一：CSS 自定义属性声明（组件局部调色板，GpuNvtopPanel 立的做法）
        if (/^\s*--[a-z0-9-]+\s*:/.test(line)) return
        // 豁免形状二：UPPER_SNAKE 命名常量 —— 同一件事的 JS 版本：一处声明、有名字、可核对，
        // 而不是把 hex 混进模板串/内联样式里。TERMINAL_UNDERLAY 这种算对比度的输入值属于这类。
        if (/^\s*(?:const|let)\s+[A-Z][A-Z0-9_]*\b\s*[:=]/.test(line)) return
        offenders.push(`${file}:${i + 1} ${line.trim()}`)
      })
    }
    expect(offenders).toEqual([])

    // 变异自检：解析器绿着骗人比没有更糟（同上方"裸引用守卫自己会红"一条做法）
    const hit = (l: string) => /#[0-9a-fA-F]{3,8}\b/.test(l)
      && !/^\s*(\/\/|\*|\/\/\/)/.test(l)
      && !/^\s*--[a-z0-9-]+\s*:/.test(l)
      && !/^\s*(?:const|let)\s+[A-Z][A-Z0-9_]*\b\s*[:=]/.test(l)
    expect(hit('  color: #cccccc;')).toBe(true)
    expect(hit('  border: 1px solid #2a2a2a;')).toBe(true)
    expect(hit('  font-family: var(--font-mono, monospace); color: #79c0ff;')).toBe(true)
    expect(hit('  // 先前是 #cccccc，现在读令牌')).toBe(false)
    expect(hit('  --nv-bg: #050505;')).toBe(false)
    expect(hit('const TERMINAL_UNDERLAY = \'#17181c\'')).toBe(false)
  })

  it('强调色只做填充/描边：文字一律读 --accent-text', () => {
    // --accent-primary 是交互底色（#0078d4 在白卡上只有 3.8:1），直接当文字会
    // 在 GitHub/浅色主题的小字号按钮上掉到 3.8–4.1:1。--accent-text 由
    // accentTextOn 按当前主题底算出 ≥4.5:1 的变体，填充与描边继续用原色。
    // 这条按全仓扫；`border-color` / `background-color` / `accent-color` 不算文字色。
    //
    // 曾有一处豁免：ConfirmDialog 的确认按钮走纯文字，读 --accent-primary。
    // 弹窗按钮统一到 .btn-outline 后，文字改读 --accent-text，豁免随之作废。
    const TEXT_ACCENT = /(?<![-\w])color:\s*var\(--accent-primary\)/
    const offenders: string[] = []
    for (const [file, src] of Object.entries(SOURCE_FILES)) {
      for (const m of src.matchAll(/([^{}]*)\{([^{}]*)\}/g)) {
        const [, sel, body] = m
        if (TEXT_ACCENT.test(body)) offenders.push(`${file} ${sel.trim().split('\n').pop()!.trim()}`)
      }
    }
    expect(offenders).toEqual([])

    // 变异自检：解析器绿着骗人比没有更糟
    expect(TEXT_ACCENT.test('.a { color: var(--accent-primary); }')).toBe(true)
    expect(TEXT_ACCENT.test('.a { border-color: var(--accent-primary); }')).toBe(false)
    expect(TEXT_ACCENT.test('.a { background-color: var(--accent-primary); }')).toBe(false)
  })

  it('已经存在的 --shadow-lg 不许再被抄成字面量', () => {
    // --shadow-lg 四套主题各有各的值（深色 0.4 纯黑 / 浅色 0.15 / 液态玻璃 0.16 动态 /
    // 手记 0.18 且带纸色底），
    // 而组件里抄的那几处 `0 8px 24px rgba(0,0,0,0.4)` 与深色那一档逐字相同 —— 抄的就是深色，
    // 切到米纸上会压出一块过重的黑影。和颜色同一条病：漏了不报错，只是不跟主题。
    // 只认 box-shadow 属性用法，variables.css 里那三条令牌声明本身不会被这条抓到。
    const COPIED = /box-shadow:\s*0 8px 24px\s+rgba\(/
    const offenders: string[] = []
    for (const [file, src] of Object.entries(SOURCE_FILES)) {
      src.split('\n').forEach((line, i) => {
        if (COPIED.test(line)) offenders.push(`${file}:${i + 1} ${line.trim()}`)
      })
    }
    // 债账（同 ORPHAN_TOKENS_ALLOWLIST 的纪律）：并行会话正拿着的文件。
    // 2026-10-13：SftpView.vue 的那处抄写随传输样式整体迁出而消失，豁免按本测试
    // 自己写下的口径删掉 —— 债还上之后这条若还挂着，就是在替已不存在的代码说话。
    const DEBT: string[] = []
    expect(offenders.filter((o) => !DEBT.some((d) => o.startsWith(d)))).toEqual([])

    // 变异自检：正则绿着骗人比没有更糟
    expect(COPIED.test('  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.4);')).toBe(true)
    expect(COPIED.test('  box-shadow: 0 8px 24px rgba(0,0,0,0.4);')).toBe(true)
    expect(COPIED.test('  box-shadow: var(--shadow-lg);')).toBe(false)
    expect(COPIED.test('  box-shadow: 0 4px 12px rgba(0, 0, 0, 0.4);')).toBe(false)
  })

  it('同一族里也不许把字族写成字面量：等宽只能读 --font-mono', () => {
    // 手记主题重写的是整套字族（--font-sans 落到 Georgia/宋体衬线、--font-mono 落到
    // Cascadia Mono），而组件里抄一句 `ui-monospace, Consolas, monospace` 或
    // `'JetBrains Mono', 'Fira Code', Consolas, monospace` 就绕过了它 —— 米纸衬线版面上
    // 独独一处工具名/模型 ID 是 Windows 控制台字。和颜色同一条病：漏了不报错，只是不跟主题。
    // 只认两种写法：`inherit`（跟着父级，本轮 .htt-btn 立的口径）与读字族令牌。
    // 所以按「令牌名里带 font」放行，字面量与回落仍拦。
    const FONT_TOKEN = /^(?:inherit|var\(--[a-z0-9-]*font[a-z0-9-]*\))$/
    const offenders: string[] = []
    for (const [file, src] of scopedSources()) {
      for (const value of fontFamilies(src)) {
        if (!FONT_TOKEN.test(value)) offenders.push(`${file} font-family: ${value}`)
      }
    }
    expect(offenders).toEqual([])

    // 变异自检：字面量与带回落的写法都要红（回落是 :root 那条声明的第二份副本）
    expect(fontFamilies('.a { font-family: ui-monospace, Consolas, monospace; }')).toEqual(['ui-monospace, Consolas, monospace'])
    expect(fontFamilies('.a { font-family: var(--font-mono, monospace); }')).toEqual(['var(--font-mono, monospace)'])
    expect(FONT_TOKEN.test('inherit')).toBe(true)
    expect(FONT_TOKEN.test('var(--font-mono)')).toBe(true)
    expect(FONT_TOKEN.test('var(--font-display)')).toBe(true)
    expect(FONT_TOKEN.test('monospace')).toBe(false)
  })

  it('历史弹窗遮罩读 --scrim：各主题自持色温，不许再借终端深底', () => {
    // 诊断现场：--bg-terminal 在浅色/手记里是 #17181c（终端专用深底），34% 叠在
    // 米纸 #f2ece1 上算出来是 rgb(168,164,158) 的冷灰 —— 打开历史记录就把整块
    // 任务台压成一块「蒙尘的灰板」。遮罩是浮层层的独立语义，色温必须由主题
    // 自己回答（手记是暖墨影，浅色是冷墨轻纱）。
    const dialog = SOURCE_FILES['frontend/components/home/HomeHistoryDialog.vue']
    expect(dialog, '没读到 HomeHistoryDialog.vue').toBeTruthy()
    expect(readsVar(dialog, '--scrim')).toBe(true)
    expect(dialog).not.toMatch(/var\(--bg-terminal\)/)

    for (const theme of ['light', 'atelier', 'liquid']) {
      expect(valueOf(blockOf(theme), '--scrim'), `${theme} 缺 --scrim`).toBeTruthy()
    }
    // 浅色与手记不许落回深色主题的纯黑重遮罩：纸上要的是墨影，不是压灰
    expect(valueOf(blockOf('light'), '--scrim')).toContain('0.16')
    expect(valueOf(blockOf('atelier'), '--scrim')).toContain('43, 39, 35')
  })

  it('纸纹落在上色的结构画布上，不是 body', () => {
    // body 的纸纹会被 .ssh-view{background:var(--bg-base)} 整片盖住（首页任务台是
    // 透明的，它背后正是 .ssh-view）。所以令牌必须由**真正上色的那一层**
    // 消费，否则 = 永远看不见的空开关。
    for (const [name, src] of Object.entries(STRUCTURAL_CANVASES)) {
      expect(src, `${name} 仍在直接画 --bg-base，纸纹到不了它`).not.toMatch(/background:\s*var\(--bg-base\)/)
      expect(readsVar(src, '--canvas-bg'), `${name} 必须改画 --canvas-bg`).toBe(true)
    }
    // 终端内容区必须仍是 --bg-terminal：ANSI 主题固定暗色，米纸上开终端前景不可读
    expect(sshView).toMatch(/background:\s*var\(--bg-terminal\)/)
    // 审批面反过来：它长在首页输入区上方，自己不能再画一层画布底（纸从首页透上来）
    expect(approvalDock).not.toMatch(/background:\s*var\(--canvas-bg/)
  })

  it('稿纸横线随 textarea 内部滚动（app 封顶 4 行，预览稿不封顶）', () => {
    // 背景默认 background-attachment: scroll = 钉在元素上。文字滚、线不滚 → 线与字
    // 错开，正是组件注释里声明要避免的那个失败。预览稿 grow() 无上限所以碰不到。
    expect(homeComposer).toMatch(/background-attachment:\s*local/)
  })

  it('UA 的灰色立体按钮 chrome 在 global.css 就被断掉', () => {
    // 没写 border/background 的 <button>，Chromium 给 rgb(240,240,240) 灰底 +
    // 2px outset 立体边。它不属于任何主题：首页 .htt-btn 与新建终端菜单四枚
    // .ntm-item 就是这么在蓝屏/米纸上露出一块系统灰的。逐类补 border:0 会把
    // 这个 bug 留给下一枚按钮，所以断根。
    expect(globalCss).toMatch(/button\s*\{[^}]*border:\s*0/ )
    expect(globalCss).toMatch(/button\s*\{[^}]*background:\s*transparent/)
  })

  it('审批图标按档位换记号，chip 的底是主题墨而不是固定深色档', () => {
    // 三档共用一张盾时，切到「自动审批」界面上什么都没变 —— 图标必须跟着档位走。
    // 记号表已上收到 run-modes（输入卡与运行通知区共用一份，改一处不漏另一处），
    // 按 PermissionModeKey 穷举（漏一档 = 编译错误），消费方必须真的读这张表而非自写图标。
    expect(runModes).toMatch(/PERM_MARKS: Record<PermissionModeKey,\s*string \| null>/)
    expect(homeComposer).toMatch(/PERM_MARKS\[permMode\.value\]/)
    expect(homeComposer).toMatch(/<path v-if="permMark" :d="permMark" \/>/)
    // chip 先前用 --bg-input（一个固定深色档），在浅一档的卡面上就是块更黑的补丁。
    // 现在压的是主题自己的墨：卡面是什么，它跟着是什么。
    const chip = ruleBlock(homeComposer, '.hcc-chip')
    expect(chip).toMatch(/background:\s*color-mix\(in srgb,\s*var\(--text-primary\)/)
    expect(chip).not.toMatch(/background:\s*var\(--bg-input\)/)
    expect(chip).not.toMatch(/border:\s*1px solid/)
  })

  it('底栏菜单朝上开：Composer 在滚动区之外，朝下会被窗口底边裁掉', () => {
    // Composer 固定在任务台底部，下方就是窗口边；它不在 .home-scroll 里，
    // 朝上展开不会被任何滚动容器裁切。
    expect(ruleBlock(homeComposer, '.hcc-menu')).toMatch(/bottom:\s*calc\(100% \+ 6px\)/)
    expect(ruleBlock(homeComposer, '.hcc-menu')).not.toMatch(/top:\s*calc\(100%/)
  })

  it('首页的控件不画自己的皮：底栏三枚与两个下拉都没有边框', () => {
    // .hcc-btn 先前是 background:var(--bg-base) + 1px 边框，而 --bg-base 比它坐在
    // 上面的卡面 --bg-elevated 还暗一档 → 卡上像挖了三个洞。现在透明底无边框，
    // 皮由 global.css 的 button reset 提供，卡面（含手记卡脚那道次级纸面）自然透上来。
    expect(ruleBlock(homeComposer, '.hcc-btn')).not.toMatch(/border:\s*1px/)
    expect(ruleBlock(homeComposer, '.hcc-btn')).not.toMatch(/background:\s*var\(--bg-base\)/)
    // 下拉同理：抬起来靠 shadow，不靠边框
    expect(ruleBlock(homeComposer, '.hcc-menu')).not.toMatch(/border:\s*1px solid/)
  })

  it('逐条放行只有一个决策位：卡只在输入区审批面里，不再有第二条队列', () => {
    // 同一条待决请求画两遍就是两把锁，而两张卡的能力可能不一样。
    // 审批面钉在输入区上方（ApprovalDock），逐条决策归 ApprovalCard，
    // 批量（作用于「这一批」）只是同侧的快捷结算。
    expect(approvalDock).toMatch(/import ApprovalCard from '\.\/ApprovalCard\.vue'/)
    expect(approvalDock).toMatch(/<ApprovalCard\b/)
    expect(approvalDock).toMatch(/settleAll/)
    // 审批面里出现 approve/deny 的逐条调用 = 绕过 useApprovalActions 的第二条通路
    expect(approvalDock).not.toMatch(/\bapprove\(/)
    expect(approvalDock).not.toMatch(/\bdeny\(/)
  })
})

describe('弹窗卡面统一', () => {
  it('所有模态弹窗共用一套卡面材质，灯箱例外', () => {
    // 39 个 role=dialog/alertdialog、28 种根类名，材质曾在 bg-base / bg-elevated /
    // bg-elevated-solid / canvas-bg 之间分叉（白名单内外更是两种观感）。
    // 统一收口到 global.css 的语义选择器：不透明画布底 + 墨线 + 大圆角 + 投影。
    expect(globalCss).toMatch(/\[role="dialog"\]:not\(\.chat-lightbox-dialog\),\s*\[role="alertdialog"\]\s*\{[^}]*\}/)
    for (const decl of [
      'background: var(--bg-base) !important',
      'border: 1px solid var(--border-default) !important',
      'border-radius: var(--radius-lg) !important',
      'box-shadow: var(--shadow-lg) !important',
    ]) {
      expect(globalCss).toContain(decl)
    }
    // 灯箱是图片查看器：图片自带圆角与投影，再套卡面就是框中框
    expect(globalCss).toContain(':not(.chat-lightbox-dialog)')
  })
})

describe('液态玻璃主题（liquid）：浅色材质 + 受控折射 + 动态机制', () => {
  const liquid = blockOf('liquid')

  it('覆盖浅色基准的全部令牌（漏一条就会在折射底上露出深色默认值）', () => {
    const missing = tokensOf(blockOf('light')).filter(t => !tokensOf(liquid).includes(t))
    expect(missing).toEqual([])
  })

  it('浅色档：画布不透明、光斑三色、文字深色、墨线描边', () => {
    const canvas = valueOf(liquid, '--canvas-bg') ?? ''
    expect(canvas.match(/radial-gradient/g)?.length).toBe(3)
    expect(canvas.trim().endsWith('var(--bg-base)')).toBe(true)
    expect(/^#[0-9a-f]{6}$/i.test(valueOf(liquid, '--bg-base') ?? '')).toBe(true)
    expect(valueOf(liquid, '--text-primary')).toBe('#1a2130')
    expect(valueOf(liquid, '--border-default')).toContain('30, 41, 59')
  })

  it('面板白基底够透（≤0.35），否则浅底光斑被洗成白卡', () => {
    const elevated = valueOf(liquid, '--bg-elevated') ?? ''
    const white = elevated.match(/rgba\(255,\s*255,\s*255,\s*([\d.]+)\)/)
    expect(white, '面板末层必须是半透明白基底').toBeTruthy()
    expect(Number(white![1])).toBeLessThanOrEqual(0.35)
  })

  it('输入框边框派生自强调色（不写死中性色）', () => {
    const border = valueOf(liquid, '--border-input') ?? ''
    expect(border).toContain('var(--accent-primary)')
    expect(border).toContain('color-mix')
  })

  it('动态机制与棱镜边缘令牌齐全：高光 / 阴影 / 折射强度 / 卡面磨砂 / 收边亮线', () => {
    for (const token of ['--liquid-sheen', '--sheen-x', '--sheen-y', '--shadow-dyn', '--liquid-card-blur', '--liquid-saturate', '--glass-edge-hi', '--glass-edge-low']) {
      expect(valueOf(liquid, token), `${token} 缺失`).toBeTruthy()
    }
    // 收边令牌必须在全局玻璃规则里真实消费（白定义 = 假厚度）
    for (const token of ['--glass-edge-hi', '--glass-edge-low']) {
      expect(globalCss, `${token} 无消费方`).toContain(`var(${token})`)
    }
  })

  it('卡面磨砂只覆盖静态卡片，实时刷新区零 blur', () => {
    const rules = [...globalCss.matchAll(/\[data-theme="liquid"\]([^{]+)\{([^}]*backdrop-filter[^}]*)\}/g)]
    // 托着弹窗的遮罩与卡面同档 8px（整窗大面积），单独在弹窗材质用例里钉；这里只管卡面名单
    const cardRules = rules.filter(([, selector, body]) => body.includes('--liquid-card-blur') && !selector.includes('-overlay'))
    expect(cardRules.length).toBeGreaterThan(0)
    for (const [, selector] of cardRules) {
      // L2 名单是显式 roster：新增页面级静态卡必须同时进 global.css 与这里，
      // 漏一边这条就会红（只改 CSS 不改 roster = 名单漂移无人知）。
      for (const s of ['.hcc', '.ap-card', '.dash-cards .card', '.dash-section', '.persona-card', '.channel-card',
        '.gp-panel', '.chat-composer', '.audit-table-wrap', '.art-table-wrap']) {
        expect(selector, `L2 名单缺 ${s}`).toContain(s)
      }
      // 精确到「单个选择器」比对而不是子串：.gp-panel 含 ".panel" 子串，
      // 但它不是布局容器 .panel；子串匹配会把正常入列的卡误判成违规
      const items = selector.split(',').map((s) => s.trim()
        .replace(/^\[data-theme="liquid"\]\s*/, '').replace(/::before$/, '').trim())
      for (const forbidden of ['.terminal', 'table', 'nvtop', '.hcc-menu', '.hcc-suggest', '.panel']) {
        expect(items.some((s) => s === forbidden || s.endsWith(` ${forbidden}`)), `${forbidden} 不得有卡面 blur`).toBe(false)
      }
      // blur 只能挂在 ::before 上：卡面本体带 backdrop-filter 就成为 Backdrop Root，
      // 卡内浮层菜单自己的 blur 整个失效（2026-11-29 实测：＋菜单底下输入框占位一字不糊地透上来）
      expect(selector).toContain('::before')
    }
    for (const card of ['.hcc', '.ap-card']) {
      expect(globalCss, `${card} 本体不得带 backdrop-filter`)
        .not.toMatch(new RegExp(`\\[data-theme="liquid"\\] ${card.replace('.', '\\.')} \\{[^}]*backdrop-filter`))
    }
    // .panel 是布局容器、没有自己的底色；在半透弹窗里再叠一层 backdrop-filter 会把
    // 弹窗白雾叠第二次，设置窗右栏 #fbfbfc / 左栏 #ebecee 硬色差（2026-11-30 用户反馈）
    expect(globalCss).not.toMatch(/\[data-theme="liquid"\] \.panel(?:::before)?[^{]*\{[^}]*backdrop-filter/)
  })

  it('弹窗与卡片同一材质：白雾 + 磨砂，磨砂落在遮罩上（用户 2026-11-29 反转 11-28 不透明卡面）', () => {
    const dialogRule = globalCss.match(/\[data-theme="liquid"\] \[role="dialog"\]:not\(\.chat-lightbox-dialog\),\s*\[data-theme="liquid"\] \[role="alertdialog"\] \{([^}]*)\}/)
    expect(dialogRule, '弹窗材质规则缺失').toBeTruthy()
    // 灯箱例外保留：图片查看器不套卡面
    expect(dialogRule![1]).toContain('background: var(--liquid-float-surface) !important')
    expect(dialogRule![1]).toContain('backdrop-filter: blur(var(--liquid-float-blur))')
    // 弹窗坐在自带 backdrop-filter 的遮罩里时，自己的 blur 被遮罩这个 Backdrop Root 挡住，
    // 必须把磨砂提到遮罩上；只用卡面那档（整窗大面积不能更重），且不吞掉 --scrim
    const maskRule = globalCss.match(/\[class\*="-overlay"\]:has\(\[role="dialog"\], \[role="alertdialog"\]\),\s*\[data-theme="liquid"\] \.bulk-modal-mask \{([^}]*)\}/)
    expect(maskRule, '遮罩磨砂规则缺失').toBeTruthy()
    expect(maskRule![1]).toContain('backdrop-filter: blur(var(--liquid-card-blur))')
    expect(maskRule![1]).not.toContain('background')
    // 旧的全局面板令牌 --liquid-blur 不复活（菜单与弹窗共用 --liquid-float-*）
    expect(tokensOf(liquid)).not.toContain('--liquid-blur')
  })

  it('浮层菜单磨砂：白雾 + blur，不是全透明（用户 2026-11-29 反馈菜单底下透字）', () => {
    for (const token of ['--liquid-float-blur', '--liquid-float-alpha', '--liquid-float-surface']) {
      expect(valueOf(liquid, token), `${token} 缺失`).toBeTruthy()
    }
    // 白雾面必须从 --bg-elevated-solid 派生（不写字面量白，跟随主题基底）
    expect(valueOf(liquid, '--liquid-float-surface')).toContain('var(--bg-elevated-solid) var(--liquid-float-alpha)')
    const rule = globalCss.match(/\[data-theme="liquid"\] \.hcc-menu,\s*\[data-theme="liquid"\] \.hcc-cascade-right \{([^}]*)\}/)
    expect(rule, '菜单磨砂规则缺失').toBeTruthy()
    expect(rule![1]).toContain('backdrop-filter: blur(var(--liquid-float-blur))')
    // 底色必须在菜单根上就地改写 --bg-elevated：组件的卡面底色与目录面粘顶搜索行才会一并对齐
    expect(rule![1]).toContain('--bg-elevated: var(--liquid-float-surface)')
    // 是玻璃不是白卡：白雾必须留透
    const alpha = parseFloat(valueOf(liquid, '--liquid-float-alpha')!)
    expect(alpha).toBeGreaterThanOrEqual(60)
    expect(alpha).toBeLessThan(90)
    // 浮层不走卡面那档轻磨砂（8px 挡不住正下方的文字）
    expect(parseFloat(valueOf(liquid, '--liquid-float-blur')!)).toBeGreaterThan(parseFloat(valueOf(liquid, '--liquid-card-blur')!))
  })

  it('锚定浮层名单齐全：知识库 / 设置 / 终端与文件页菜单和 Composer 菜单同档材质', () => {
    // roster 与 global.css 的 L1 扩面规则互锁：漏一边这条就红
    const rule = globalCss.match(/\[data-theme="liquid"\] \.ctx-menu,([\s\S]*?)\{([^}]*)\}/)
    expect(rule, 'L1 锚定浮层规则缺失').toBeTruthy()
    for (const s of ['.tab-ctx-menu', '.qc-ctx-menu', '.tof-menu', '.mru-switcher', '.ntm-menu',
      '.completion-popup', '.kgcm', '.kdm', '.knm', '.kbm .pane', '.kgp-tools-wrap .kgs',
      '.more-pop', '.outline-tip', '.df-panel', '.toast-item']) {
      expect(rule![1], `L1 名单缺 ${s}`).toContain(s)
    }
    expect(rule![2]).toContain('blur(var(--liquid-float-blur))')
    // 实时刷新区与控件下拉不入名单（前者零 blur，后者是控件不是卡）
    expect(rule![1]).not.toContain('.term-search-bar')
    expect(rule![1]).not.toContain('provider-dropdown')
  })

  it('动态规则只挂在浮层类上，不扩散到实时刷新区', () => {
    expect(globalCss).toMatch(/\.liquid-glass::before/)
    expect(globalCss).toMatch(/\.liquid-glass\.energized/)
    expect(globalCss).toMatch(/\.liquid-scroll-edge/)
    for (const forbidden of ['terminal', 'nvtop', '.hcc']) {
      const dynamicRules = [...globalCss.matchAll(/\[data-theme="liquid"\][^{]*\.liquid-(?:glass|scroll-edge)[^{]*\{[^}]*\}/g)]
      for (const [rule] of dynamicRules) expect(rule, `${forbidden} 不得挂动态机制`).not.toContain(forbidden)
    }
  })

  it('弹性形变只作用于浮层内小控件：整窗 scale 会让设置窗点击时抖动', () => {
    // 用户 2026-11-27 反馈"设置窗还是抖"：根因是 pointerdown 给整个
    // .settings-dialog 加 energized → 960px 弹窗 scale(.985) 缩一下再弹回。
    expect(globalCss).toMatch(/\.liquid-glass\s+\.liquid-control\.energized/)
    for (const [, selector, body] of [...globalCss.matchAll(/\[data-theme="liquid"\]([^{]+)\{([^}]*)\}/g)]) {
      if (/transform:\s*scale/.test(body)) expect(selector).toContain('.liquid-control')
    }
    // JS 侧也必须只标记控件，不再给浮层本体加 energized
    expect(rawLiquidGlass).toContain("const control = e.target.closest<HTMLElement>(CONTROL_SELECTOR)")
    expect(rawLiquidGlass).not.toContain("surfaceAt(e.target)?.classList.add('energized')")
  })

  it('高光与明暗采样合帧/去重：磨砂层上高频写入会持续重建合成层', () => {
    expect(rawLiquidGlass).toContain('requestAnimationFrame(flushPointer)')
    expect(rawLiquidGlass).toContain('cancelAnimationFrame(raf)')
    // pointerover 在浮层内跨子元素也会触发；不去重会让 body class 反复 toggle
    expect(rawLiquidGlass).toContain('surface.contains(e.relatedTarget)')
  })
})
