/**
 * 知识图谱渲染层的形状守卫 —— 三个文件的源码级约束。
 *
 * 为什么在源码上写测试：本项目 GPU 全禁（canvas / WebGL 不可用），图只能手写 SVG；
 * 而颜色字面量、裸 px 圆角、自带 backdrop-filter 这几样漏了都不会编译报错，只会在
 * 某个主题下糊成一片。按 ?raw 读源码断言（与 src/styles/variables.test.ts 同法：
 * tsconfig.web 下没有 node 类型，不能用 node:fs）。
 */
import { describe, expect, it } from 'vitest'
import rawView from './KnowledgeGraphView.vue?raw'
import rawPanel from './KnowledgeEntityPanel.vue?raw'
import rawBlocks from './KnowledgeBlocks.vue?raw'
import rawSheet from './KnowledgeSheet.vue?raw'
import rawComposable from '../../composables/useKnowledgeGraph.ts?raw'
import rawApi from '../../api/knowledge-graph.ts?raw'

/** 剥掉注释再断言：注释里解释「先前是 #cccccc」是这仓的写法，不该把自己的守卫打红 */
const strip = (s: string) => s
  .replace(/\/\*[\s\S]*?\*\//g, '')
  .replace(/<!--[\s\S]*?-->/g, '')
  .replace(/^\s*\/\/.*$/gm, '')

const SOURCES: Record<string, string> = {
  'KnowledgeGraphView.vue': strip(rawView),
  'KnowledgeEntityPanel.vue': strip(rawPanel),
  'useKnowledgeGraph.ts': strip(rawComposable),
  'knowledge-graph.ts': strip(rawApi),
}
const view = SOURCES['KnowledgeGraphView.vue']
const panel = SOURCES['KnowledgeEntityPanel.vue']
const composable = SOURCES['useKnowledgeGraph.ts']

const HEX = /#[0-9a-fA-F]{3,8}\b/
const RGB = /\brgba?\s*\(/
const LITERAL_RADIUS = /border-radius:\s*\d+px/

describe('知识图谱渲染层的形状守卫', () => {
  it('四份源码都真读到了（?raw 拿到空串时下面每条断言都会变成假的绿）', () => {
    for (const [file, src] of Object.entries(SOURCES)) {
      expect(src.length, `${file} 读到了空串`).toBeGreaterThan(400)
    }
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
      expect(src, `${file} 里有裸 px 圆角`).not.toMatch(LITERAL_RADIUS)
    }
    expect(LITERAL_RADIUS.test('  border-radius: 6px;')).toBe(true)
    expect(LITERAL_RADIUS.test('  border-radius: var(--radius-md);')).toBe(false)
    expect(LITERAL_RADIUS.test('  border-radius: 50%;')).toBe(false)
  })

  it('组件不自备卡面材质：卡面与图谱面都不带 backdrop-filter，遮罩只留标准那一处 blur(2px)', () => {
    for (const [file, src] of Object.entries(SOURCES)) {
      if (file === 'KnowledgeEntityPanel.vue') continue
      expect(src, `${file} 自带了 backdrop-filter`).not.toMatch(/backdrop-filter/)
    }
    // 遮罩那一处 blur(2px) 是 DESIGN.md「浮层遮罩一律 var(--scrim) + blur(2px)」的硬要求，
    // 由 scrim.guards.test.ts 全仓扫；这里钉的是「卡面本体不许再叠一层」——
    // 卡面材质归 global.css 的 [role="dialog"] 语义选择器
    expect(panel.match(/backdrop-filter/g)?.length ?? 0).toBe(1)
    const card = panel.match(/\.kep-dialog\s*\{([^}]*)\}/)?.[1] ?? ''
    expect(card, '卡面材质必须由 global.css 给').not.toMatch(/backdrop-filter|background:|box-shadow:/)
  })

  it('渲染只有 SVG：GPU 全禁，canvas / WebGL 一个都不许出现', () => {
    for (const [file, src] of Object.entries(SOURCES)) {
      expect(src.toLowerCase(), `${file} 里出现了 canvas / webgl`).not.toMatch(/canvas|webgl/)
    }
    expect(view).toMatch(/<svg\b/)
    expect(view).toMatch(/<line\b/)
    expect(view).toMatch(/<circle\b/)
    expect(view).toMatch(/<text\b/)
  })

  it('实体详情是居中弹窗：Teleport + Transition + 对话框语义 + Esc + 焦点环形 + 卸载清理', () => {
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
    // 关闭按钮用文字 ×，且纯图标控件的语义标签不能省
    expect(panel).toMatch(/class="kep-close"[^>]*title="关闭"[^>]*aria-label="关闭"/)
  })

  it('迭代循环用 rAF 驱动、收敛即停，卸载时必须取消', () => {
    expect(composable).toContain('requestAnimationFrame')
    expect(composable).toContain('cancelAnimationFrame')
    expect(composable).toContain('isSettled')
    expect(composable).toContain('onUnmounted')
    // 几何决策必须留在共享纯函数里，渲染层不许自己算力
    expect(composable).toContain("from '../../shared/knowledge-graph-layout'")
    expect(composable).toContain('stepLayout')
    expect(composable).toContain('layerByRole')
    expect(composable).toContain('cullToViewport')
    expect(composable).toContain('pinNode')
    expect(composable).toContain('expandNeighbors')
    expect(composable).not.toMatch(/Math\.random/)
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

  it('画布控件浮在右上角，不再留左侧空侧栏', () => {
    expect(view).toMatch(/class="kgv-tools"/)
    expect(view).not.toMatch(/class="kgv-side"/)
    const tools = view.match(/\.kgv-tools\s*\{([^}]*)\}/)?.[1] ?? ''
    expect(tools, '控件须绝对定位到画布右上角').toMatch(/position:\s*absolute/)
    expect(tools).toMatch(/top:\s*var\(--spacing-/)
    expect(tools).toMatch(/right:\s*var\(--spacing-/)
    // 两枚按钮仍由画布层直接调用，跨组件通信不算这里的事
    expect(view).toMatch(/@click="fitView"/)
    expect(view).toMatch(/@click="load"/)
  })
})
