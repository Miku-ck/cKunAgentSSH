/**
 * 知识图谱渲染层的形状守卫 —— 各文件的源码级约束。
 *
 * 为什么在源码上写测试：四档既有视图钉死手写 SVG（GPU 已于 2026-12-16 解禁，WebGL 仅
 * 星河档 KnowledgeGalaxyView 使用、不进本守卫的 SOURCES 枚举）；而颜色字面量、裸 px 圆角、
 * 自带 backdrop-filter 这几样漏了都不会编译报错，只会在某个主题下糊成一片。
 * 按 ?raw 读源码断言（与 frontend/styles/variables.test.ts 同法：
 * tsconfig.web 下没有 node 类型，不能用 node:fs）。
 */
import { describe, expect, it } from 'vitest'
import rawView from './KnowledgeGraphView.vue?raw'
import rawViewCss from './knowledge-graph-view.css?raw'
import rawPage from './KnowledgeGraphPage.vue?raw'
import rawPageCss from './knowledge-graph-page.css?raw'
import rawInspector from './KnowledgeGraphInspector.vue?raw'
import rawStar from './KnowledgeStarGraph.vue?raw'
import rawStarCss from './knowledge-star-graph.css?raw'
import rawConcentric from './KnowledgeConcentric.vue?raw'
import rawConcentricCss from './knowledge-concentric.css?raw'
import rawConcentricCore from '../../utils/knowledge-concentric-core.ts?raw'
import rawRadial from './KnowledgeRadialTree.vue?raw'
import rawRadialCore from '../../utils/knowledge-radial-core.ts?raw'
import rawStarCore from '../../utils/knowledge-star-core.ts?raw'
import rawPanel from './KnowledgeEntityPanel.vue?raw'
import rawDocPanel from './KnowledgeDocPanel.vue?raw'
import rawSettings from './KnowledgeGraphSettings.vue?raw'
import rawContextMenu from './KgNodeContextMenu.vue?raw'
import rawBlocks from './KnowledgeBlocks.vue?raw'
import rawSheet from './KnowledgeSheet.vue?raw'
import rawComposable from '../../composables/useKnowledgeGraph.ts?raw'
import rawPanels from '../../composables/useKnowledgeGraphPanels.ts?raw'
import rawLimits from '../../composables/knowledge-graph/limits.ts?raw'
import rawFetchers from '../../composables/knowledge-graph/fetchers.ts?raw'
import rawEmptyCopy from '../../composables/knowledge-graph/empty-copy.ts?raw'
import rawOrbitViewport from '../../composables/useOrbitViewport.ts?raw'
import rawDrawer from './KnowledgeDrawer.vue?raw'
import rawSearchHits from './KnowledgeSearchHits.vue?raw'
import rawSettingsStore from '../../stores/knowledge-graph-settings.ts?raw'
import rawApi from '../../api/knowledge-graph.ts?raw'

/** 剥掉注释再断言：注释里解释「先前是 #cccccc」是这仓的写法，不该把自己的守卫打红 */
const strip = (s: string) => s
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/^\s*\/\/.*$/gm, '')

const SOURCES: Record<string, string> = {
  'KnowledgeGraphView.vue': strip(rawView),
  'knowledge-graph-view.css': strip(rawViewCss),
  'KnowledgeGraphPage.vue': strip(rawPage),
  'knowledge-graph-page.css': strip(rawPageCss),
  'KnowledgeGraphInspector.vue': strip(rawInspector),
  'KnowledgeStarGraph.vue': strip(rawStar),
  'knowledge-star-graph.css': strip(rawStarCss),
  'KnowledgeConcentric.vue': strip(rawConcentric),
  'knowledge-concentric.css': strip(rawConcentricCss),
  'KnowledgeEntityPanel.vue': strip(rawPanel),
  'KnowledgeDocPanel.vue': strip(rawDocPanel),
  'KnowledgeGraphSettings.vue': strip(rawSettings),
  'KgNodeContextMenu.vue': strip(rawContextMenu),
  'useKnowledgeGraph.ts': strip(rawComposable),
  'useKnowledgeGraphPanels.ts': strip(rawPanels),
  'knowledge-graph-settings.ts': strip(rawSettingsStore),
  'knowledge-graph.ts': strip(rawApi),
}
const view = SOURCES['KnowledgeGraphView.vue']
/** 视图样式已外链（行数门禁）；CSS 断言一律打在 viewCss 上，并靠「view 真的 src 外链了它」防脱钩 */
const viewCss = SOURCES['knowledge-graph-view.css']
const page = SOURCES['KnowledgeGraphPage.vue']
const pageCss = SOURCES['knowledge-graph-page.css']
/** 星图视图：纯 SVG，与平面视图同进全量扫；样式同样外链，断言打在 starCss 上 */
const star = SOURCES['KnowledgeStarGraph.vue']
const starCss = SOURCES['knowledge-star-graph.css']
/** 径向树视图 + 其纯几何核心：单独挂变量做契约断言 */
const radial = strip(rawRadial)
const radialCore = strip(rawRadialCore)
/** 同心圆：层级组收尾档，与径向树同分工（几何入纯函数核心，组件只画） */
const concentric = strip(rawConcentric)
const concentricCss = SOURCES['knowledge-concentric.css']
const concentricCore = strip(rawConcentricCore)
const orbitViewport = strip(rawOrbitViewport)
const drawer = strip(rawDrawer)
const searchHits = strip(rawSearchHits)
/** 星图（分子群）的纯几何核心：与径向树 core 同分工，契约断言单独挂变量 */
const starCore = strip(rawStarCore)
const panel = SOURCES['KnowledgeEntityPanel.vue']
const docPanel = SOURCES['KnowledgeDocPanel.vue']
const settingsPanel = SOURCES['KnowledgeGraphSettings.vue']
const contextMenu = SOURCES['KgNodeContextMenu.vue']
const composable = SOURCES['useKnowledgeGraph.ts']
/** 面板 / 右键菜单接线：平面与星图共用的一份，面板语义断言打在它上面 */
const panels = SOURCES['useKnowledgeGraphPanels.ts']
const settingsStore = SOURCES['knowledge-graph-settings.ts']
const api = SOURCES['knowledge-graph.ts']
/** 拆出的两个模块：规模闸（limits）与读接口拉取器（fetchers） */
const limits = strip(rawLimits)
const fetchers = strip(rawFetchers)

const HEX = /#[0-9a-fA-F]{3,8}\b/
const RGB = /\brgba?\s*\(/


describe('知识图谱渲染层的形状守卫', () => {
  it('每份源码都真读到了（?raw 拿到空串时下面每条断言都会变成假的绿）', () => {
    for (const [file, src] of Object.entries(SOURCES)) {
      expect(src.length, `${file} 读到了空串`).toBeGreaterThan(300)
    }
    expect(limits.length, 'limits.ts 读到了空串').toBeGreaterThan(50)
    expect(fetchers.length, 'fetchers.ts 读到了空串').toBeGreaterThan(300)
  })

  it('没有颜色字面量：只读 var(--*)，透明走 color-mix', () => {
    for (const [file, src] of Object.entries(SOURCES)) {
      expect(src, `${file} 里有 #hex`).not.toMatch(HEX)
      expect(src, `${file} 里有 rgb()/rgba()`).not.toMatch(RGB)
    }
    // 变异自检：解析类守卫绿着骗人比没有更糟
    expect(HEX.test('  color: #cccccc;')).toBe(true)
    expect(HEX.test('  stroke: var(--accent-primary);')).toBe(false)
    expect(RGB.test('  background: rgba(0, 0, 0, 0.34);')).toBe(true)
    expect(RGB.test('  background: color-mix(in srgb, var(--bg-base) 20%, transparent);')).toBe(false)
  })

  it('圆角只走令牌，不许就地发明 px 档位', () => {
    for (const [file, src] of Object.entries(SOURCES)) {
      expect(src, `${file} 里有裸 px 圆角`).not.toMatch(/border-radius:\s*\d+px/)
    }
  })

  it('组件不自备卡面材质：卡面与图谱面都不带 backdrop-filter，遮罩只留标准那一处 blur(2px)', () => {
    for (const [file, src] of Object.entries(SOURCES)) {
      if (file === 'KnowledgeEntityPanel.vue' || file === 'KnowledgeDocPanel.vue') continue
      expect(src, `${file} 自带了 backdrop-filter`).not.toMatch(/backdrop-filter/)
    }
    // 遮罩那一处 blur(2px) 是 DESIGN.md「浮层遮罩一律 var(--scrim) + blur(2px)」的硬要求，
    // 由 scrim.guards.test.ts 全仓扫；这里钉的是「卡面本体不许再叠一层」——
    // 卡面材质归 global.css 的 [role="dialog"] 语义选择器。两个知识面板各恰一处（遮罩）
    expect(panel.match(/backdrop-filter/g)?.length ?? 0).toBe(1)
    expect(docPanel.match(/backdrop-filter/g)?.length ?? 0).toBe(1)
    const card = panel.match(/\.kep-dialog\s*\{([^}]*)\}/)?.[1] ?? ''
    expect(card, '卡面材质必须由 global.css 给').not.toMatch(/backdrop-filter|background:|box-shadow:/)
    const docCard = docPanel.match(/\.kdp-dialog\s*\{([^}]*)\}/)?.[1] ?? ''
    expect(docCard, '文档面板卡面材质必须由 global.css 给').not.toMatch(/backdrop-filter|background:|box-shadow:/)
  })

  it('四档既有视图渲染只有 SVG：canvas / WebGL 仅许出现在星河档（不在本枚举）', () => {
    for (const [file, src] of Object.entries(SOURCES)) {
      // `--canvas-bg` 是背景令牌名，不是 GPU API —— 禁令只拦 canvas / WebGL 渲染调用
      expect(src.toLowerCase(), `${file} 里出现了 canvas / webgl`).not.toMatch(/canvas(?!-bg)|webgl/)
    }
    expect(view).toMatch(/<svg\b/)
    expect(view).toMatch(/<line\b/)
    expect(view).toMatch(/<circle\b/)
    expect(view).toMatch(/<text\b/)
    // 星图是纯 SVG 星球（旋转投影画在 path/line/circle/text 上，canvas 已退役）
    expect(star).toMatch(/<svg\b/)
    expect(star).toMatch(/<line\b/)
    expect(star).toMatch(/<circle\b/)
    expect(star).toMatch(/<text\b/)
  })

  it('实体详情面板：Teleport + Transition + 对话框语义 + Esc + 焦点环形 + 卸载清理', () => {
    expect(panel).toMatch(/<Teleport\s+to="body">/)
    expect(panel).toMatch(/<Transition\b/)
    expect(panel).toMatch(/role="dialog"/)
    expect(panel).toMatch(/aria-modal="true"/)
    expect(panel).toMatch(/aria-labelledby="kep-title"/)
    expect(panel).toMatch(/tabindex="-1"/)
    expect(panel).toMatch(/composables\/useModalFocusTrap/)
    expect(panel).toContain('activate()')
    expect(panel).toContain('deactivate()')
    expect(panel).toContain("e.key !== 'Escape'")
    expect(panel).toContain('onUnmounted')
    expect(panel).toContain("window.removeEventListener('keydown', onKeydown, true)")
    // 展示形态可切换：默认居中，星图侧 placement="side" 贴右竖向（2026-12-15 用户指定）
    expect(panel).toMatch(/placement\?: 'center' \| 'side'/)
    expect(panel).toMatch(/withDefaults\(defineProps/)
    // 竖着的：高度撑满可用视口且必须放开基础的 max-height，否则被钳回居中弹窗尺寸
    expect(panel).toMatch(/\.kep-overlay\.is-side \.kep-dialog \{[^}]*max-height: none/)
    // 破坏性操作一律二次确认
    expect(panel).toContain('useConfirm')
    expect(panel).toContain('mergeEntity')
    expect(panel).toContain('rejectEntity')
    expect(panel).toContain('rejectRelation')
  })

  it('带文字的按钮里没有图标：图标只留给纯图标控件 / 标签页 / 状态指示', () => {
    for (const [file, src] of Object.entries(SOURCES)) {
      for (const m of src.matchAll(/<button\b[^>]*>([\s\S]*?)<\/button>/g)) {
        const inner = m[1]
        const text = inner.replace(/<[^>]*>/g, '').trim()
        if (!text) continue
        expect(inner, `${file} 的文字按钮「${text}」里带了图标`).not.toMatch(/<svg\b|<img\b|<i\b/)
      }
    }
    // 关闭按钮用文字 ×，且纯图标控件的语义标签不能省。
    // 2026-12-10 起本地 kep-close 已收敛为全局 .modal-close（DESIGN.md 组件约定）。
    expect(panel).toMatch(/class="modal-close"[^>]*title="关闭"[^>]*aria-label="关闭"/)
  })

  it('迭代循环用 rAF 驱动、收敛即停，卸载时必须取消', () => {
    expect(composable).toContain('requestAnimationFrame')
    expect(composable).toContain('cancelAnimationFrame')
    expect(composable).toContain('isSettled')
    expect(composable).toContain('onUnmounted')
    // 几何决策必须留在共享纯函数里，渲染层不许自己算力
    expect(composable).toContain("from '../../shared/knowledge-graph-layout'")
    expect(composable).toContain('stepLayout')
    expect(composable).toContain('colorIndexByGroup')
    expect(composable).toContain('cullToViewport')
    expect(composable).toContain('pinNode')
    expect(composable).toContain('expandNeighbors')
    expect(composable).not.toMatch(/Math\.random/)
  })

  it('节点按实体类型着色，档位表与后端取值域同序', () => {
    // 分组就是 entity.type；笔记节点走 'doc' 青色专档
    expect(composable).toMatch(/group:\s*e\.type\s*\|\|\s*'concept'/)
    expect(composable).toMatch(/group:\s*'doc'/)
    // 档位表顺序错位不会报错，只会让整张图颜色错位 —— 这里钉住它与后端一致
    expect(api).toMatch(/person',\s*'org',\s*'product',\s*'host',\s*'concept',\s*'command',\s*'config/)
    // 左下角图例/提示小字已按用户口径整体移除（2026-12-09）：颜色语义靠「点节点看面板」
    // 与 hover 承接，这里反向钉住不许复活
    expect(view).not.toMatch(/kgv-legend|kgv-hints|typeLegend/)
    // 脏类型走中性档；笔记节点走青色专档
    // （样式断言一律打在 viewCss 上：视图样式已外链，靠下一条断言防脱钩）
    expect(view).toContain('knowledge-graph-view.css')
    expect(view).toContain("'kg-cx'")
    expect(viewCss).toContain('.kg-c6')
    expect(viewCss).toMatch(/\.kg-doc\s*\{[^}]*--kg-role:\s*var\(--accent-cyan\)/)
  })

  it('证据行给的是文档标题而不是内部 id，且能跳回笺纸', () => {
    // 曾直接渲染 m.doc_id（kd-xxxx…），用户看不出是哪篇笔记
    expect(panel).toContain('mentionWhere')
    expect(panel).toContain('m.doc_title')
    expect(panel).not.toMatch(/\{\{\s*m\.heading\s*\|\|\s*m\.doc_id\s*\}\}/)
    // 跳转走跨页 store，且必须先关掉自己（Teleport 到 body，切页后仍盖在新页上）
    expect(panel).toContain('useKnowledgeDocFocusStore')
    expect(panel).toContain('docFocus.focus(docId)')
    expect(panel).toMatch(/docFocus\.focus\(docId\)\s*\n\s*requestClose\(\)/)
  })

  it('滚轮缩放只改 viewBox，不动节点坐标', () => {
    expect(view).toMatch(/:viewBox="viewBoxAttr"/)
    expect(composable).toContain('function zoomAt')
    // 缩放与拖拽都走世界坐标换算，不许把节点坐标整体乘缩放
    expect(composable).not.toMatch(/\.x \*=|\.y \*=/)
  })

  it('正文异步加载：编辑器同时监听 docId 与 content，内容到达时重建块', () => {
    const blocks = strip(rawBlocks)
    // 只监听 docId 会在 contentSeed 异步到达时停在空态（曾导致笔记正文空白）
    expect(blocks).toMatch(/watch\(\(\) => \[props\.docId, props\.content\]/)
    expect(blocks).toMatch(/parseKbMarkdown\(props\.content\)/)
    // 预览卡走浮起层令牌，朱红只作点缀，不许满底朱红误读成错误提示
    const sheet = strip(rawSheet)
    const tip = sheet.match(/\.outline-tip\s*\{([^}]*)\}/)?.[1] ?? ''
    expect(tip, '预览卡底色须走浮起层令牌').toMatch(/background:\s*var\(--bg-elevated\)/)
    expect(tip).not.toMatch(/background:\s*var\(--kb-zhu\)/)
  })

  it('单页工作台：左星表 / 中画布 / 右检视，投影控件收进画布右上角', () => {
    // 页头整条移除：左轨星表、中央画布、右侧常驻检视列，底部一条状态条
    expect(page).not.toMatch(/class="kgp-head"/)
    expect(page).toMatch(/class="kgp-rail"/)
    expect(page).toMatch(/class="kgp-stage"/)
    expect(page).toMatch(/class="kgp-tools"/)
    expect(page).toMatch(/class="kgp-status"/)
    expect(page).toContain('KnowledgeGraphInspector')
    // 投影档位改为画布右上角分段按钮，不再用下拉
    expect(page).toMatch(/v-for="v in VIEWS"/)
    expect(page).toMatch(/:aria-pressed="viewMode === v\.id"/)
    expect(page).not.toMatch(/<select|<optgroup/)
    // 适应画布/重新加载收进画布右上角纯图标按钮；显示设置面板只管参数，不再重复这两个动作
    expect(page).not.toMatch(/class="btn btn-sm"/)
    expect(settingsPanel).not.toMatch(/emit\('fit'\)|emit\('reload'\)/)
    expect(page).toMatch(/@click="fitOrReset\(\)"/)
    expect(page).toMatch(/@click="reload\(\)"/)
    expect(page).toMatch(/function fitOrReset/)
    // 缩放百分比已按用户口径移除（2026-12-09）：页头不再有 kgp-zoom，反向钉住不许复活
    expect(page).not.toMatch(/kgp-zoom/)
    // 视图经 defineExpose 把画布控制交给页面，自己不再带工具条
    expect(view).toMatch(/defineExpose\(\{ fitView, reload, zoomPercent, locateNode, graphCounts, matchCount, nodeDirectory, playEntrance \}\)/)
    expect(view).not.toMatch(/kgv-tools/)
    // 实体/文档双视角已退役：任何一侧都不许残留切换逻辑
    expect(view).not.toMatch(/setMode|KgMode|'is-on'/)
    expect(composable).not.toMatch(/setMode|KgMode|mode\.value/)
    // 三种选中挂三种面板：笔记 → 文档面板 / 文件夹 → 文档面板的文件夹档 / 实体 → 实体面板
    // 嵌入页面壳层（embedded）时面板由右栏检视列统一承载，视图自身不再叠弹窗
    expect(view).toMatch(/defineProps<\{ embedded\?: boolean \}>\(\)/)
    expect(view).toMatch(/v-if="!embedded && !selectedDoc && !selectedFolder && selectedEntity"/)
    expect(view).toMatch(/v-if="!embedded && selectedDoc"/)
    expect(view).toMatch(/v-else-if="!embedded && selectedFolder"/)
    expect(view).toMatch(/:folder="selectedFolder"/)
  })

  it('统一图默认画「文件夹 + 文档」：一律实线，语义靠颜色与透明度分（2026-12-14 假线不要）', () => {
    // 用户口径：默认按文件夹和文档名成图；文件夹节点由文档行推导（后端只回含可见文档的文件夹）
    expect(composable).toMatch(/group:\s*'folder'/)
    expect(composable).toMatch(/containEdgeId/)
    expect(viewCss).toMatch(/\.kgv-node\.is-foldernode\s*\{[^}]*--kg-role:\s*var\(--kb-zhu\)/)
    expect(viewCss).toMatch(/\.kg-folder\s*\{[^}]*--kg-role:\s*var\(--kb-zhu\)/)
    // 只画真实的线（2026-12-14 用户口径：假线不要）：平面视图全文不许出现虚线/点线，
    // 语义差异转由颜色（提及黄、从属淡）与透明度（共现 0.62、弱置信 0.55）承担
    expect(viewCss).not.toMatch(/stroke-dasharray/)
    expect(viewCss).toMatch(/\.kgv-edge\.is-cooc\s*\{[^}]*opacity:\s*0\.62/)
    expect(viewCss).toMatch(/\.kgv-edge\.is-weak\s*\{[^}]*opacity:\s*0\.55/)
    expect(view).toContain('共现 ')
    // 从属边是纯结构关系：弱化细线，不与共现/提及抢注意力
    expect(viewCss).toMatch(/\.kgv-edge\.is-contain\s*\{[^}]*color-mix/)
    // 提及是导航通路：黄色实线 + 「提及」，既不是语义关系也不是共现统计
    expect(viewCss).toMatch(/\.kgv-edge\.is-mention\s*\{[^}]*stroke:\s*var\(--accent-yellow\)/)
    expect(view).toMatch(/\? '提及' : ''/)
    // 笔记节点是青色环 + 半透明填充 + 青芯，与实心球实体节点、朱红文件夹环区分
    expect(viewCss).toMatch(/\.kgv-node\.is-docnode\s*\{[^}]*--kg-role:\s*var\(--accent-cyan\)/)
    // 后端给了共现实体名就不能丢：只显示「共现 n」用户没法判断这条边是不是噪音
    expect(view).toContain('shared_names')
    expect(view).toContain('<title v-if="e.tip">')
    expect(api).toContain('shared_names: string[]')
  })

  it('点笔记节点看实体信息：文档面板承接，展开到图是显式动作', () => {
    // 点选文档节点只高亮邻居，不再自动往图里灌实体（灌图改为面板按钮）
    expect(limits).toMatch(/export const MAX_DOC_ENTITIES = 50/)
    expect(composable).toContain('async function expandDoc')
    expect(composable).toMatch(/docEntities\(docId, \{ limit: MAX_DOC_ENTITIES \}\)/)
    expect(composable).toMatch(/docRelations\(docId\)/)
    expect(composable).toContain('appendDocGraph')
    expect(composable).toContain('appendEntityDocs')
    expect(composable).toContain('fetchEntityDocs')
    expect(composable).toContain('mentionEdgeId')
    // 面板：Teleport 弹窗范式，列出文档提到的实体，能跳笺纸也能展开
    expect(docPanel).toMatch(/<Teleport\s+to="body">/)
    expect(docPanel).toContain('role="dialog"')
    expect(docPanel).toContain('useModalFocusTrap')
    expect(docPanel).toContain('docEntities')
    expect(docPanel).toContain("emit('navigate'")
    expect(docPanel).toContain("emit('expand')")
    expect(docPanel).toContain('docFocus.focus(props.doc.id)')
    expect(docPanel).toMatch(/placement\?: 'center' \| 'side'/)
    // 竖着的：高度撑满可用视口且必须放开基础的 max-height，否则被钳回居中弹窗尺寸
    expect(docPanel).toMatch(/\.kdp-overlay\.is-side \.kdp-dialog \{[^}]*max-height: none/)
    // 视图挂了面板，且实体侧「补提及笔记」的路径仍在
    expect(view).toContain('KnowledgeDocPanel')
    expect(view).toMatch(/@expand="expandSelectedDoc"/)
    // 四档视图详情面板形态统一：贴右竖向（平面此前居中，2026-12-15 起对齐星图）
    expect(view).toMatch(/<KnowledgeDocPanel[\s\S]{0,200}placement="side"/)
    expect(view).toMatch(/<KnowledgeEntityPanel[\s\S]{0,200}placement="side"/)
    expect(api).toContain('docRelations')
    // 一次补多少有闸：文档侧 50 个实体、实体侧 24 篇笔记，须低于后端路由 cap
    expect(limits).toMatch(/export const MAX_ENTITY_DOCS = 24/)
    expect(fetchers).toMatch(/entityDocs\(entityId, \{ limit: MAX_ENTITY_DOCS \}\)/)
    // 三个拉取器在 fetchers 域，composable 只调不实现
    expect(fetchers).toContain('fetchEntityGraph')
    expect(fetchers).toContain('fetchDocGraph')
    expect(fetchers).toContain('fetchEntityDocs')
    expect(composable).toContain("from './knowledge-graph/fetchers'")
  })

  it('显示设置：孤立过滤只动渲染层不动 layout，滑杆 100 = 现状倍率', () => {
    // 参数口径在 store（页头与画布跨分支共享的唯一事实源）
    expect(settingsStore).toMatch(/showIsolated = ref\(false\)/)
    expect(settingsStore).toMatch(/nodeSize = ref\(100\)/)
    expect(settingsStore).toMatch(/textOpacity = ref\(100\)/)
    expect(settingsStore).toMatch(/lineWeight = ref\(100\)/)
    expect(settingsStore).toMatch(/edgeLength = ref\(100\)/)
    expect(settingsStore).toMatch(/gravity = ref\(100\)/)
    expect(settingsStore).toMatch(/sizeFactor = computed\(\(\) => nodeSize\.value \/ 100\)/)
    expect(settingsStore).toMatch(/weightFactor = computed\(\(\) => lineWeight\.value \/ 100\)/)
    expect(settingsStore).toContain('resetDefaults')
    // 孤立过滤只作用在渲染 computed：开关来回切不重排布局
    expect(composable).toContain('const visibleLayout = computed')
    expect(composable).toContain('const hiddenIsolated = computed')
    expect(composable).toMatch(/const render = computed\(\(\) => \{\s*const full = visibleLayout\.value/)
    // 半径只乘显示系数；文本透明度经 CSS 变量下发（100% = 1 = 现状）
    expect(view).toMatch(/radiusOf\(n\.weight\) \* sizeFactor/)
    expect(view).toMatch(/'--kg-text-opacity': settings\.textFactor/)
    expect(viewCss).toMatch(/\.kgv-node text\s*\{[^}]*opacity:\s*var\(--kg-text-opacity, 1\)/)
    expect(viewCss).toMatch(/\.kgv-edge-label\s*\{[^}]*opacity:\s*var\(--kg-text-opacity, 1\)/)
    expect(view).toMatch(/strokeOf\(e\.weight\) \* weightFactor/)
    // P2 布局物理参数：倍率缩放共享件默认值，100% 时传 undefined（= 旧版逐位一致）；
    // 参数变化要唤醒收敛即停的 rAF 循环
    expect(composable).toMatch(/const layoutOpts = computed<LayoutOptions \| undefined>/)
    expect(composable).toMatch(/KG_LAYOUT_DEFAULTS\.springLength \* \(settings\.edgeLength \/ 100\)/)
    expect(composable).toMatch(/KG_LAYOUT_DEFAULTS\.centerPull \* \(settings\.gravity \/ 100\)/)
    expect(composable).toMatch(/stepLayout\(layout\.value, layoutOpts\.value\)/)
    expect(composable).toMatch(/watch\(\[\(\) => settings\.edgeLength, \(\) => settings\.gravity\], \(\) => schedule\(\)\)/)
    // 面板是非模态浮层：无对话框语义、无焦点陷阱（modal-focus 守卫按 role=dialog 反向扫）
    expect(settingsPanel).not.toMatch(/role="dialog"|aria-modal|useModalFocusTrap/)
    expect(settingsPanel).toMatch(/type="range"/)
    expect(settingsPanel).toMatch(/settings\.lineWeight/)
    expect(settingsPanel).toMatch(/settings\.edgeLength/)
    expect(settingsPanel).toMatch(/settings\.gravity/)
    // 开关语义（role=switch）住在共享件 ToggleSwitch 里，面板只管读写 store
    expect(settingsPanel).toContain('ToggleSwitch')
    expect(settingsPanel).toMatch(/:model-value="settings\.showIsolated"/)
    // 星河坞站显示项入面板（2026-12-21）：仅星河档挂载时出现，形态 / 连线 / 漂移 / 星名
    // 全部读写 store —— 坞站（独立使用）与面板共用一份口径，不允许出现第二个写入路径
    expect(settingsPanel).toMatch(/v-if="galaxy"/)
    expect(settingsPanel).toMatch(/settings\.galaxyMode = m\.id/)
    expect(settingsPanel).toMatch(/settings\.galaxyEdgeMode = e\.id/)
    expect(settingsPanel).toMatch(/:model-value="settings\.galaxyOrbit"/)
    expect(settingsPanel).toMatch(/:model-value="settings\.galaxyLabels"/)
    expect(page).toMatch(/:galaxy="viewMode === 'galaxy'"/)
    // 页头入口：显示按钮 + 面板挂页头（锚在页头下缘），meta 行含「已隐藏」
    expect(page).toMatch(/settingsOpen = !settingsOpen/)
    expect(page).toContain('KnowledgeGraphSettings')
    expect(page).toMatch(/已隐藏/)
  })

  it('名称筛选 + 左轨目录树：不匹配降透明不删节点，folder:<id> 走机器格式', () => {
    // 命中集与匹配语义在 composable（视图与星表同一份口径）
    expect(composable).toMatch(/const matchedIds = computed/)
    expect(composable).toContain("const folderPrefix = 'folder:'")
    expect(viewCss).toMatch(/\.kgv-node\.is-filtered\s*\{[^}]*opacity: 0\.18/)
    expect(viewCss).toMatch(/\.kgv-edge\.is-filtered\s*\{[^}]*opacity: 0\.18/)
    // 两端都不命中的边才淡出：留一端当「路标」
    expect(view).toMatch(/!matched\.has\(e\.source\) && !matched\.has\(e\.target\)/)
    // 左轨星表：搜索框 + 星座筛选 + 目录树（导航二合一），按知识库目录分组展示
    expect(page).toMatch(/class="kgp-filter-input"/)
    expect(page).toMatch(/class="kgp-tree"/)
    // 星座筛选不再单独占一列（与目录重复）：文件夹行内嵌筛选按钮，同一份列表兼做导航与筛选
    expect(page).toMatch(/class="kgp-tree-filter"/)
    expect(page).toMatch(/function soloFolder/)
    expect(page).toMatch(/function folderActive/)
    expect(page).toMatch(/const MAX_HIT_ITEMS = KG_MAX_NODES/)
    // 目录式分组：文件夹作组头（可定位文件夹节点）、笔记缩进挂组下、未归档兜底。
    // 实体不进导航 —— 导航只列结构节点（文件夹+笔记），实体信息走点画布节点看检视列
    expect(page).toMatch(/const hitGroups = computed/)
    expect(page).toMatch(/const treeItems = computed/)
    expect(page).toMatch(/const folderRows = computed/)
    expect(page).toMatch(/class="kgp-tree-row is-folder"/)
    expect(page).toMatch(/class="kgp-tree-row is-doc"/)
    expect(page).toMatch(/header: '未归档'/)
    expect(page).toMatch(/it\.kind !== 'entity'/)
    expect(page).not.toMatch(/header: '实体'/)
    expect(page).toMatch(/function onRowClick/)
    expect(page).toMatch(/graphRef\.value\?\.locateNode/)
    // 键盘：Ctrl+F 与 / 聚焦筛选框
    expect(page).toMatch(/e\.key\.toLowerCase\(\) === 'f'/)
    expect(page).toMatch(/e\.key === '\/'/)
    // composable 提供 locateNode：居中该节点并按类型走选中路径
    expect(composable).toContain('function locateNode')
    // 非平面视图下导航有源且有定位：数据/计数读 activeRef（各视图 expose 同名同型），
    // 定位统一走 svgViewRef.focusNode（四档同型：居中）；选中另走 selection.select 汇总到检视列
    expect(page).toMatch(/const activeRef = computed/)
    expect(page).toMatch(/activeRef\.value\?\.nodeDirectory/)
    expect(page).toMatch(/svgViewRef\.value\?\.focusNode\(id\)/)
    expect(page).toMatch(/selection\.select\(id\)/)
    expect(page).toMatch(/const svgViewRef = computed/)
    expect(star).toMatch(/function focusNode/)
    expect(star).toMatch(/nodeDirectory, graphCounts, matchCount, focusNode,/)
    // focusNode 本体不许碰 selectNode（点击选中是合法的，导航定位不许洗牌）
    const focusBody = star.match(/function focusNode\([\s\S]*?\n\}/)?.[0] ?? ''
    expect(focusBody.length, 'focusNode 函数体没读到').toBeGreaterThan(0)
    expect(focusBody).not.toContain('selectNode')
  })

  it('径向树视图：层级组第一档，页头契约与另几视图同型', () => {
    // 页头档位由 VIEWS 表驱动；radialRef 经 svgViewRef 参与导航定位与复位分支
    expect(page).toContain('KnowledgeRadialTree')
    expect(page).toMatch(/viewMode\.value === 'radial' \? radialRef\.value/)
    expect(page).toMatch(/else svgViewRef\.value\?\.resetView\(\)/)
    // 「适应画布」「重新加载」必须先把显示设置还原默认，再复位视口/重拉数据
    expect(page).toMatch(/function fitOrReset\(\) \{[^}]*settings\.resetDefaults\(\)/)
    expect(page).toMatch(/function reload\(\) \{[^}]*settings\.resetDefaults\(\)/)
    // 几何在纯函数核心（与星图 core 同分工）：组件不自己算力，核心不许有随机性
    expect(radial).toMatch(/layoutRadialTree\(/)
    expect(radialCore).toMatch(/export function layoutRadialTree/)
    expect(radialCore).not.toMatch(/Math\.random/)
    // 组件 expose 同名同型：导航/计数/复位/定位对三种视图无差别可用
    expect(radial).toMatch(/nodeDirectory, graphCounts, matchCount, focusNode,/)
    // 径向树不是骨架：点节点弹详情面板，接线与形态和另三档同源同形（不允许缺面板）
    expect(radial).toMatch(/useKnowledgeGraphPanels\(graph\)/)
    expect(radial).toMatch(/const activeId = computed\(\(\) => selectedId\.value \?\? ''\)/)
    expect(radial).toMatch(/placement="side"/)
    expect(radial).toMatch(/function focusNode/)
    // 左下角提示小字的口径对第三种视图同样适用：不许带提示区
    expect(radial).not.toMatch(/kgr-hints/)
    // 径向树只画 SVG：canvas / webgl 不许出现（GPU 已解禁但本档钉死 SVG；背景令牌名 --canvas-bg 除外）
    expect(radial.toLowerCase()).not.toMatch(/canvas(?!-bg)|webgl/)
    // 筛选复用 composable 的 matchedIds，不在组件里重写匹配判据
    expect(radial).toMatch(/matchedIds\.value/)
    expect(radial).not.toMatch(/filterText\.trim\(\)/)
    // 对齐另两档：不跑物理循环、视口共享、右键菜单/文字透明度同一套
    expect(radial).toMatch(/useKnowledgeGraph\(\{ physics: false \}\)/)
    expect(radial).toMatch(/useOrbitViewport\(/)
    expect(radial).toMatch(/<KgNodeContextMenu/)
    expect(radial).toMatch(/@contextmenu\.prevent\.stop="onNodeContextMenu\(\$event, n\)"/)
    expect(radial).toMatch(/:style="\{ '--kg-text-opacity': settings\.textFactor \}"/)
    expect(radial).toMatch(/opacity: var\(--kg-text-opacity, 1\)/)
    // 定位用本视图坐标系的 centerOn，而不是面板 composable 的力导向坐标
    const radialLocate = radial.match(/function locateNode\([\s\S]*?\n\}/)?.[0] ?? ''
    expect(radialLocate).toContain('centerOn(n.x, n.y)')
  })

  it('同心圆：层级组收尾档，几何入纯函数核心且只画 SVG', () => {
    // 档位表由 VIEWS 驱动（五档并列），加档只动 VIEWS
    expect(page).toContain("id: 'concentric'")
    expect(page).toMatch(/const VIEWS = \[/)
    expect(page).toMatch(/<button[\s\S]{0,160}v-for="v in VIEWS"/)
    // 按钮值过白名单再落 ref：事件给的是字符串，不裸收
    expect(page).toMatch(/const VIEW_IDS = new Set<string>/)
    // 挂载分支与 activeRef / svgViewRef 都把这一档接进去
    expect(page).toMatch(/<KnowledgeConcentric v-else-if="viewMode === 'concentric'"/)
    expect(page).toMatch(/viewMode\.value === 'concentric' \? concentricRef\.value/)
    // 几何在纯函数核心（与 radial/star core 同分工）：组件不自己算力，核心不许有随机性
    expect(concentric).toMatch(/layoutConcentric\(/)
    expect(concentricCore).toMatch(/export function layoutConcentric/)
    expect(concentricCore).not.toMatch(/Math\.random/)
    // 组件 expose 同名同型：导航/计数/复位/定位对各视图无差别可用
    expect(concentric).toMatch(/nodeDirectory, graphCounts, matchCount, focusNode,/)
    // 同心圆同样补齐详情面板：与另三档同一套接线、同一种贴右竖向形态
    expect(concentric).toMatch(/useKnowledgeGraphPanels\(graph\)/)
    expect(concentric).toMatch(/const activeId = computed\(\(\) => selectedId\.value \?\? ''\)/)
    expect(concentric).toMatch(/placement="side"/)
    // 只画 SVG：本档钉死 SVG（GPU 已解禁，WebGL 仅星河档；背景令牌名 --canvas-bg 除外）；样式外链，断言打在 CSS 上
    expect(concentric.toLowerCase()).not.toMatch(/canvas(?!-bg)|webgl/)
    expect(concentric).toMatch(/<line\b/)
    expect(concentric).toMatch(/<circle\b/)
    expect(concentric).toMatch(/<text\b/)
    expect(concentric).toMatch(/<style scoped src="\.\/knowledge-concentric\.css"><\/style>/)
    // 角色色走 variables.css 的外提别名（各视图共用一份口径），不在组件里各抄一遍
    expect(concentricCss).toMatch(/\.kgc-node\.is-root\s*\{[^}]*--kgc-role:\s*var\(--kg-role-root\)/)
    expect(concentricCss).toMatch(/\.kgc-node\.is-folder\s*\{[^}]*--kgc-role:\s*var\(--kg-role-folder\)/)
    expect(concentricCss).toMatch(/\.kgc-node\.is-doc\s*\{[^}]*--kgc-role:\s*var\(--kg-role-doc\)/)
    // 筛选复用 composable 的 matchedIds，不在组件里重写匹配判据
    expect(concentric).toMatch(/matchedIds\.value/)
    expect(concentric).not.toMatch(/filterText\.trim\(\)/)
    // 对齐另两档：不跑物理循环、视口共享、右键菜单/文字透明度同一套
    expect(concentric).toMatch(/useKnowledgeGraph\(\{ physics: false \}\)/)
    expect(concentric).toMatch(/useOrbitViewport\(/)
    expect(concentric).toMatch(/<KgNodeContextMenu/)
    expect(concentric).toMatch(/@contextmenu\.prevent\.stop="onNodeContextMenu\(\$event, n\)"/)
    expect(concentric).toMatch(/:style="\{ '--kg-text-opacity': settings\.textFactor \}"/)
    expect(concentricCss).toMatch(/opacity: var\(--kg-text-opacity, 1\)/)
    const concentricLocate = concentric.match(/function locateNode\([\s\S]*?\n\}/)?.[0] ?? ''
    expect(concentricLocate).toContain('centerOn(n.x, n.y)')
  })

  it('星图视图：SVG 手写分子群，按文件夹分「分子」，双轴自转悬停即停', () => {
    // 档位：星图独立一档且是默认；分段按钮由 VIEWS 表 v-for 产出
    expect(page).toContain('KnowledgeStarGraph')
    expect(page).toMatch(/<button[\s\S]{0,160}v-for="v in VIEWS"/)
    expect(page).toMatch(/viewMode = ref<ViewMode>\('star'\)/)
    expect(page).not.toMatch(/sphere|Sphere/)
    // 簇键：文件夹节点归自己，笔记归所属文件夹，实体跟第一个提及它的笔记走
    expect(star).toContain('layoutMolecules(')
    expect(star).toMatch(/map\.set\(d\.id, d\.folder_id \|\| ''\)/)
    // 星图不跑力导向：物理循环的结果一帧也用不上，却会每帧换新数组把整张图拖进重渲
    expect(star).toMatch(/useKnowledgeGraph\(\{ physics: false \}\)/)
    // 公转 + 簇内自转都是 rAF 驱动的常速增量，卸载必须取消；尊重减少动态与动效开关
    expect(star).toMatch(/requestAnimationFrame\(loop\)/)
    expect(star).toMatch(/cancelAnimationFrame\(rafId\)/)
    expect(star).toMatch(/prefers-reduced-motion/)
    const loopBody = star.match(/function loop\([\s\S]*?\n\}/)?.[0] ?? ''
    expect(loopBody, 'loop 函数体没读到').toContain('pointerInside.value')
    expect(loopBody).toContain('dragging.value')
    expect(loopBody).toContain('spinClock += dt')
    // 拖拽即转场景：场景里没有钉点，旧版拖拽钉点的状态不许残留
    expect(star).not.toMatch(/pinned/)
    // 双轴变换：先簇内自转（相位 + 倾角），再全局公转；导航平移走 viewOffset
    expect(star).toMatch(/rotatePoint\(b\.u, spin \+ c\.spinPhase, c\.tilt\)/)
    expect(star).toMatch(/rotatePoint\(world, y, p\)/)
    expect(star).toMatch(/projectWorld\(/)
    expect(star).toMatch(/const viewOffset = ref/)
    expect(star).toMatch(/viewOffset\.value = \{ x: -mark\.x, y: -mark\.y \}/)
    expect(star).toMatch(/resetView[\s\S]{0,120}viewOffset\.value = \{ x: 0, y: 0 \}/)
    // 节点可单独拖：按 drag.id 分流（节点走 nudgeNodeByPointer，空白才转场景）；
    // 偏移存投影平面系（viewBox 像素）、持久保留、渲染时叠加在最终坐标上
    expect(star).toMatch(/const nodeOffsets = reactive\(new Map<string, Vec3>\(\)\)/)
    expect(star).toMatch(/function nudgeNodeByPointer\(d: DragState, e: PointerEvent\): void/)
    expect(star).toMatch(/nudgeNodeByPointer\(d, e\)/)
    expect(star).toMatch(/clampNudge\(/)
    // 限幅自适应全屏：半径取画面自身尺寸，节点可拖到画布任意位置、不被分子簇拴住
    expect(star).toMatch(/const limit = Math\.hypot\(viewBox\.value\.width, viewBox\.value\.height\) \/ 2/)
    expect(star).not.toMatch(/NUDGE_LIMIT_RATIO/)
    expect(star).toMatch(/pr\.x \+ ox \+ \(off\?\.x \?\? 0\)/)
    expect(star).toMatch(/pr\.y \+ oy \+ \(off\?\.y \?\? 0\)/)
    // 拖拽态必须有兜底出口：指针捕获保证 pointerup 必达，失焦再兜一层，
    // 否则拖出窗口松手会让 drag 永挂、dragging 永真，星图僵死且之后拖不动
    expect(star).toMatch(/setPointerCapture\?\.\(/)
    expect(star).toMatch(/releasePointerCapture/)
    expect(star).toMatch(/window\.addEventListener\('blur', onPointerCancel\)/)
    // 系统取消手势（pointercancel）也走纯收束，不得复用会产惯性/当点击的 onPointerUp
    expect(star).toMatch(/window\.addEventListener\('pointercancel', onPointerCancel\)/)
    // 松手惯性只接管场景拖拽；衰减到阈值以下归零（loop 体内）
    expect(loopBody).toMatch(/inertia\.vx \* dt/)
    expect(loopBody).toMatch(/Math\.exp\(-INERTIA_DECAY \* dt\)/)
    // 拖动态：模板挂 is-nudge、baseNodes 胶囊对拖拽节点常显
    expect(star).toMatch(/n\.id === nudgeId \? 'is-nudge' : ''/)
    expect(starCss).toMatch(/\.kgs-node\.is-nudge \.kgs-body\s*\{[^}]*stroke-width:\s*3/)
    // 多分子散布就是全部场景：大球轮廓件与经纬参照线已随「单星球」口径退役
    expect(star).not.toMatch(/kgs-globe|kgs-ring/)
    expect(star).not.toContain('rings')
    expect(starCss).not.toMatch(/kgs-globe|kgs-ring/)
    // 背面减淡压前后景
    expect(starCss).toMatch(/\.kgs-node\.is-back\s*\{[^}]*opacity: 0\.35/)
    expect(starCss).toMatch(/\.kgs-edge\.is-back\s*\{[^}]*opacity: 0\.1/)
    // 画家算法：节点按深度降序绘制（远先近后）；标签只贴正面
    expect(star).toMatch(/b\.depth - a\.depth/)
    expect(star).toMatch(/const front = p\.z <= 0/)
    // 分子几何在纯函数核心（与径向树 core 同分工）：组件不自己算力，核心不许有随机性
    expect(starCore).toMatch(/export function layoutMolecules/)
    expect(starCore).toMatch(/export function moleculeExtent/)
    expect(starCore).toMatch(/export function clampNudge/)
    expect(starCore).toMatch(/export function projectWorld/)
    expect(starCore).not.toMatch(/Math\.random/)
    // 分子式体积球：defs 十档径向渐变 + 共享 stop 混色规则，扁平内芯已退役
    expect(star).toMatch(/<radialGradient/)
    expect(star).toMatch(/--kg-stop/)
    expect(starCss).toMatch(/\.kgs-body\s*\{[^}]*fill:\s*url\(#kgb-/)
    expect(starCss).toMatch(/\.kgs-ball-hi\s*\{[^}]*stop-color:\s*color-mix\(in srgb, var\(--kg-stop\) 45%, var\(--kg-shade-hi\)\)/)
    expect(starCss).toMatch(/\.kgs-ball-lo\s*\{[^}]*stop-color:\s*color-mix\(in srgb, var\(--kg-stop\) 55%, var\(--kg-shade-lo\)\)/)
    expect(starCss).not.toMatch(/kgs-core/)
    // 边棍化：世界单位宽度乘档（--kg-w 由组件逐边下发），四种线型不动
    expect(starCss).toMatch(/\.kgs-edge\s*\{[^}]*stroke-width:\s*calc\(var\(--kg-w/)
    // 标签与节点同色（混主色保 4.5:1 对比度），关键节点垫描边胶囊
    expect(starCss).toMatch(/\.kgs-node text\s*\{[^}]*fill:\s*color-mix\(in srgb, var\(--kg-role\) 75%, var\(--text-primary\)\)/)
    // -solid 档：liquid 的 --bg-elevated 是多层玻璃渐变，SVG fill/color-mix 都不吃 gradient
    expect(starCss).toMatch(/\.kgs-pill\s*\{[^}]*fill:\s*var\(--bg-elevated-solid\)/)
    expect(starCss).not.toMatch(/fill:\s*var\(--bg-elevated\)/)
    expect(starCss).not.toMatch(/color-mix\(in srgb, var\(--bg-elevated\)/)
    expect(star).toMatch(/<rect\b/)
    // 只画真实的线（2026-12-14 用户口径：假线不要）：星图全文不许出现虚线/点线，
    // 语义差异转由颜色（提及黄、从属淡）与透明度（共现 0.62、弱置信 0.55）承担
    expect(starCss).not.toMatch(/stroke-dasharray/)
    expect(starCss).toMatch(/\.kgs-edge\.is-mention\s*\{[^}]*stroke:\s*var\(--accent-yellow\)/)
    expect(starCss).toMatch(/\.kgs-edge\.is-cooc\s*\{[^}]*opacity:\s*0\.62/)
    expect(starCss).toMatch(/\.kgs-edge\.is-weak\s*\{[^}]*opacity:\s*0\.55/)
    expect(starCss).toMatch(/\.kgs-edge\.is-contain\s*\{[^}]*color-mix/)
    expect(star).toContain('共现 ')
    expect(star).toMatch(/\? '提及' : ''/)
    expect(star).toContain('shared_names')
    // 筛选降透明不删节点，与平面视图同档
    expect(starCss).toMatch(/\.kgs-node\.is-filtered\s*\{[^}]*opacity: 0\.18/)
    expect(star).toMatch(/!matched\.has\(e\.source\) && !matched\.has\(e\.target\)/)
    // 左下角提示小字的口径对星图同样适用：不许带提示区
    expect(star).not.toMatch(/kgs-hints|kgs-legend/)
  })

  it('右键节点菜单：按类型分档、动作全走既有 API，盖住弹窗用 --z-menu-top', () => {
    expect(view).toMatch(/@contextmenu\.prevent\.stop="onNodeContextMenu\(\$event, n\)"/)
    expect(view).toContain('KgNodeContextMenu')
    // 菜单挂在 Teleport 上（fixed 定位 + 视口翻转），z 层必须压过 --z-modal 弹窗
    expect(contextMenu).toMatch(/<Teleport\s+to="body">/)
    expect(contextMenu).toMatch(/z-index:\s*var\(--z-menu-top\)/)
    // 非模态浮层：role=menu 而非 dialog，不进 modal-focus 清单
    expect(contextMenu).toMatch(/role="menu"/)
    expect(contextMenu).not.toMatch(/role="dialog"|useModalFocusTrap/)
    // 三档菜单项：笔记（打开/展开/按文件夹筛/按名称筛）、文件夹（筛/清）、实体（详情/按名称筛）
    expect(contextMenu).toContain('打开这篇笔记')
    expect(contextMenu).toContain('展开实体到图')
    expect(contextMenu).toContain('按文件夹筛选')
    expect(contextMenu).toContain('筛选此文件夹的笔记')
    expect(contextMenu).toContain('清除筛选')
    expect(contextMenu).toContain('查看实体详情')
    // 筛选条件写入 settings 的机器格式；名称筛选直接填节点名（接线在共用的 panels 里）
    expect(panels).toMatch(/settings\.filterText = `folder:\$\{folderId\}`/)
    expect(panels).toMatch(/settings\.filterText = text/)
    // Esc / 点外部都要能关
    expect(contextMenu).toContain("e.key !== 'Escape'")
    expect(contextMenu).toContain('onPointerDown')
  })

  it('文件夹节点点击给从属清单：复用文档面板的文件夹档，数据全在前端 containById', () => {
    // 同一组件两档：doc | folder 二选一；清单行点击导航到图中的笔记节点
    expect(docPanel).toMatch(/folder\?: \{ id: string; name: string; docs: KgDocNode\[\] \} \| null/)
    expect(docPanel).toContain("emit('navigate-doc', d.id)")
    expect(docPanel).toContain('该文件夹暂无可见笔记')
    expect(docPanel).toMatch(/<footer v-if="!isFolder" class="kdp-foot">/)
    // 视图推导从属清单（共用 panels），导航复用 locateNode（居中 + 选中）
    expect(panels).toMatch(/const selectedFolder = computed/)
    expect(view).toMatch(/@navigate-doc="locateNode"/)
    // 清单数据来自前端从属边表，不发请求
    expect(panels).toMatch(/for \(const c of containById\.value\.values\(\)\)/)
    // 星图视图的面板与右键菜单语义必须与平面视图一模一样：两个视图都从同一份接线取
    expect(star).toContain('useKnowledgeGraphPanels')
    expect(star).toMatch(/v-if="!embedded && !selectedDoc && !selectedFolder && selectedEntity"/)
    expect(star).toMatch(/v-if="!embedded && selectedDoc"/)
    expect(star).toMatch(/v-else-if="!embedded && selectedFolder"/)
    // 星图侧：信息面板不挡画面中心，贴右竖向展示（平面视图仍居中）
    expect(star).toMatch(/<KnowledgeDocPanel[\s\S]{0,160}placement="side"/)
    expect(star).toMatch(/<KnowledgeEntityPanel[\s\S]{0,160}placement="side"/)
    expect(star).toMatch(/:folder="selectedFolder"/)
    expect(star).toMatch(/@contextmenu\.prevent\.stop="onNodeContextMenu\(\$event, n\)"/)
    expect(star).toMatch(/@expand="expandSelectedDoc"/)
  })

  it('播放布局动画：一次性入场演出，只动 opacity 且被全局动效开关兜底', () => {
    // 页头「播放」按钮已按用户口径移除（2026-12-09）：playEntrance 仍留在 view 的
    // defineExpose 里（保留重播能力），但页头不再有入口 —— 这里反向钉住不许复活
    expect(page).not.toMatch(/playEntrance/)
    expect(view).toMatch(/function playEntrance\(\)/)
    expect(view).toMatch(/'is-playing': playing/)
    expect(view).toMatch(/'--kg-i': i/)
    expect(view).toMatch(/'--kg-stagger': `\$\{staggerMs\}ms`/)
    // 动画本体在外链 CSS：节点错峰浮现、边整体随后；backwards 填充让延迟期间先隐形
    expect(viewCss).toMatch(/@keyframes kgv-enter\s*\{/)
    expect(viewCss).toMatch(/\.kgv-svg\.is-playing \.kgv-node\s*\{[^}]*animation-delay:\s*calc\(var\(--kg-i, 0\) \* var\(--kg-stagger/)
    expect(viewCss).toMatch(/\.kgv-svg\.is-playing \.kgv-edge,\s*\.kgv-svg\.is-playing \.kgv-edge-label\s*\{[^}]*animation-delay:\s*calc\(var\(--kg-nodes/)
    // 只许动 opacity：transform 会跟节点定位的 translate 打架，位移类动画一律不上
    expect(viewCss).toMatch(/@keyframes kgv-enter\s*\{[^}]*opacity[^}]*\}/)
    expect(viewCss).not.toMatch(/kgv-enter[^}]*transform/)
  })

  it('文档共现图的请求上限必须与后端 /knowledge/graph/docs 的 le=400 对齐', () => {
    // 曾因复用实体图的 KG_MAX_NODES=600 触发路由层 422，图谱页整页加载失败
    expect(limits).toMatch(/export const KG_MAX_DOCS = 400/)
    expect(fetchers).toMatch(/docGraph\(\{ limit: KG_MAX_DOCS \}\)/)
    expect(fetchers).not.toMatch(/docGraph\(\{[^}]*limit: KG_MAX_NODES/)
  })

  it('超限提示真的能亮：追加被规模闸截断要留标记，渲染期不再逐帧重建目录与命中集', () => {
    // 只看长度的话，追加路径的闸恰好卡在上限上、超限判定恒假，用户永远看不到提示
    expect(composable).toContain('const capped = ref(false)')
    expect(composable).toMatch(/const overLimit = computed\(\(\) => capped\.value/)
    expect(composable).toContain('function nodeRoom')
    expect(composable).toContain('function edgeRoom')
    // 底座图同样要过闸：只给追加路径设闸，O(n²) 布局照样炸
    expect(composable).toContain('let truncated = docs.length > KG_MAX_NODES')
    expect(composable).toContain('capped.value = truncated')
    // 左下角提示小字已按用户口径移除（2026-12-09），overLimit 只在 composable 留状态：
    // 闸还在（追加被截断有标记），只是不再有可见提示 —— 反向钉住不许在 view 里复活
    expect(view).not.toContain('v-if="overLimit"')
    // 迭代每帧换新 nodes 数组：目录与命中集只能读三张 id 表，否则收敛前每帧整份重建
    expect(composable).toContain('const connectedIds = shallowRef')
    expect(composable).toContain('function setLayout')
    expect(composable).not.toContain('connectedIdsOf')
  })

  it('空态两级 / 切档过渡 / hover 反馈：美化收口不许塌回单行灰字', () => {
    // 文案单点维护：四档共用一份空态文案，漏改一档就会文案漂移
    expect(rawEmptyCopy.length, 'empty-copy.ts 读到了空串').toBeGreaterThan(50)
    expect(rawEmptyCopy).toContain('KG_EMPTY_TITLE')
    expect(rawEmptyCopy).toContain('KG_EMPTY_LOADING')
    expect(rawEmptyCopy).toContain('KG_EMPTY_SUB')
    for (const src of [view, star, radial, concentric]) {
      expect(src, '视图没有消费 empty-copy').toContain('knowledge-graph/empty-copy')
      expect(src).toMatch(/-empty-title/)
      expect(src).toMatch(/-empty-sub/)
    }
    // 切档一次性淡入：挂载区带 key，动画重放不依赖组件内部状态
    expect(page).toMatch(/class="kgp-view" :key="viewMode"/)
    expect(pageCss).toMatch(/@keyframes kgp-view-in/)
    // 平面 hover 与其余三档对齐：光晕抬起 + 主球填实，不放大（放大是选中专属）
    expect(view).toMatch(/n\.id === hoverId\.value \? 'is-hover'/)
    expect(viewCss).toMatch(/\.kgv-node\.is-hover \.kgv-halo/)
    expect(viewCss).toMatch(/\.kgv-node\.is-hover \.kgv-body/)
    // 星表选中行：2px 主色强调脊
    expect(pageCss).toMatch(/box-shadow: inset 2px 0 0 var\(--accent-primary\)/)
  })

  it('轨道视图共用视口与搜索命中组件：行为只有一份，抽屉只负责接线', () => {
    // 视口：尺寸观测 / Esc 监听成对清理，空白点击与居中只留一份实现
    expect(orbitViewport).toMatch(/export function useOrbitViewport/)
    expect(orbitViewport).toMatch(/observer\?\.disconnect\(\)/)
    expect(orbitViewport).toMatch(/window\.removeEventListener\('keydown', onKeydown\)/)
    expect(orbitViewport).toMatch(/options\.onBlankClick\(\)/)
    expect(orbitViewport).toMatch(/pan\.value = \{ x: -x, y: -y \}/)
    // 搜索命中单点：卡片渲染在子组件，抽屉仅转接 select 并带上 chunk_id 定位
    expect(searchHits).toMatch(/pick: \[hit: KnowledgeSearchHit\]/)
    expect(drawer).toMatch(/<KnowledgeSearchHits/)
    expect(drawer).toMatch(/@pick="onHit"/)
    expect(drawer).toMatch(/emit\('select', h\.doc_id, 'doc', h\.chunk_id\)/)
  })
})
