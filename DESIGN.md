# DESIGN.md — 界面开发规范（精简版）

cKunAgentSSH 前端（`frontend/`）的视觉 / 布局 / 交互 / 组件约定。**描述已落地的规则，不是设想。**
改界面前先读这里；权威出处见文末「参考」。

---

## RULES — 硬规则（逐条自查）

**必须做**
- 颜色一律走令牌 `var(--*)`；透明色用 `color-mix(in srgb, var(--token) N%, transparent)` 派生。
- 间距一律走 `--spacing-*` 偶数刻度（2/4/6/8/10/12/14/16/20/24，大留白只有 32/40/48 三档）；奇数值（1/3/5/7/9px）是光学微调，照写 px。空状态、整页内缩这类大块留白只取 32/40/48，不再各写 26/28/30/34/50。组件级别名：`--gutter` = `--padding` = `--spacing` = 16px（见 `spec-tokens.css`）。**页面 / 面板的横向内缩统一取 `--padding`（16px 档）**，不再各写 18px。
- 界面字号一律用 `rem` 跟随 `html { font-size }`（外观设置通过它缩放整壳）；消息正文仍读 `--chat-font-size`。
- 字族只读令牌：正文 `--font-sans`、命令/代码 `--font-mono`、标题 `--font-display`、手记衬线别名 `--font-spec`（= `--font-sans`，见 `spec-tokens.css`）。行高只读七档阶梯 `--line-height-*`（none 1 / tight 1.25 / snug 1.4 / normal 1.5 / relaxed 1.6 / loose 1.7 / pill 1.8），组件里不写裸数字或 px（px 行高不随外观设置的 html 字号缩放；唯一例外是纯图标钮的 `line-height: 0`——压掉行盒的光学微调，须就地注释）。字重常规三档 400 / 500 / 600（表头名与面板标题统一 600，500 只留给次要强调）；**700 只有两处合法**——无底色、靠字重撑重量的强调件（首页意图 chip，用户 2026-11-23 指定）与笺纸 Markdown 标题。
- 结构背景用 `--bg-base`，卡片/菜单/浮层用 `--bg-elevated`。**只有这两级**。弹窗是例外：所有 `role="dialog"`/`"alertdialog"`（灯箱除外）由 `global.css` 的语义选择器统一成 `--bg-base` 不透明卡面 + `--border-default` 墨线 + `--radius-lg` + `--shadow-lg`，组件里的分散材质声明会被 `!important` 压过；新增弹窗只管加 role，不要再各写一套背景。
- 按钮用 `styles/button.css` 的 `.btn-*`；面板用 `settings-panel-base.css`；审批卡用 `approval-card.css`。
- 空状态双向居中（容器 `flex:1` + 双向 flex center），单行文字说清「这里为什么是空的」。
- 模态承载内容（`Teleport to body` + `Transition` + `role="dialog"`/`aria-modal` + Esc 关闭 + 卸载清理监听）。
- 文字对比度 ≥ 4.5:1；终端底一律深色 `--bg-terminal`。
- 破坏性操作（删除/清空/断开/危险命令）走 `ConfirmDialog` 二次确认。
- 焦点保留 `:focus-visible`（全局 2px 强调色 outline）。
- 新增/删除令牌后跑校验（见文末）。

**禁止做**
- 组件里写字面量颜色 `#hex` / `rgba()`（例外：平台约定色，如 Windows 关窗红 `#e81123`，须注释）。
- 新增背景层级（panel / surface / sidebar 等中间层）。
- 在组件里写 `if (theme === 'x')` 分支——装饰差异写进令牌（默认值 = 旧行为，只在目标主题块给实值）。
- 手写 accent→前景色表（用 `--accent-on`）；手写强调色 hex（用 `ACCENT_MAP`）。
- 在 `[data-theme]` 里写 `--accent-primary`（内联样式压过主题块，永不生效）。
- 在主题块里改尺寸令牌（`--titlebar-h` 等属版面）。
- 抽屉式交互（本项目偏好居中弹窗）。历史记录已改为居中弹窗（`HomeHistoryDialog`），不再保留任何抽屉例外。**例外一：知识库页窄屏（≤860px）的笔记列表** —— 它是「左卡片盒 + 右笺纸」这套版式的收窄形态，列表必须能盖在笺上被叫出来；宽屏下它是常驻分栏，不是抽屉。**例外二：知识图谱页的右侧检视列**（2026-12-21 用户指定单页工作台）—— 图谱页固定为「左星表 / 中画布 / 右检视」三栏 + 底部状态条，选中节点在右栏原地展示摘要，不再叠弹窗；完整实体详情（编辑 / 合并 / 驳回）由检视列的「查看实体详情」按需打开。`KnowledgeDocPanel`/`KnowledgeEntityPanel` 的 `placement="side"` 变体保留给非嵌入场景，五档视图嵌入页面壳层（`embedded`）时统一走 `useKnowledgeGraphPanels` 汇总选中态，不允许某档缺接线或另起形态。
- 空状态里重复头部已有的主操作按钮；列表容器与空状态拆成两个同级空壳 div（会平分 `flex:1` 把居中顶偏）。
- 装饰性图标：标题、卡片头、空态、菜单项、带文字的按钮都不配图标（例外：执行落点菜单 kind 面行首图标、目录面的文件夹/＋ 行首图标，与落点 chip 同源，见 `HomeComposer.vue`；知识库头部「＋」菜单四项的类型图标，见 `KnowledgeNewMenu.vue`；笺纸段落悬浮菜单与段落手柄徽章的格式类型图标 —— H1/列表/待办/引用/表格每一项本身就是一个格式类型，手柄徽章直接可读当前块是什么，扫读必须分得清，见 `KnowledgeBlockMenu.vue` 与 `kb-icons.ts`）；**图标只留给三种情况** ——
  ① 纯图标控件（关闭/刷新/删除/密码可见性等，必须带 `title`/`aria-label`）；② 标签页的功能图标
  （终端显示器、Docker 鲸鱼、GitHub Octocat、SFTP 文件夹，窄屏隐藏文字时靠它识别）；
  ③ 状态指示（展开/折叠与下拉的箭头、文件类型、传输方向、命令补全种类）。
  关闭按钮用文字 `×`，不再画叉。
- 独立写 scoped `.btn`、或给共享令牌写回落值。

---

## 令牌速查

位置：[frontend/styles/variables.css](frontend/styles/variables.css)（`:root` 深色默认，各主题块只覆盖差值）。

**背景**：`--bg-base` 结构底 · `--bg-elevated` 唯一浮起层 · `--bg-input` 控件凹陷底 · `--bg-slider` 滑块轨道 · `--bg-terminal` 终端内容底（恒深）。**页面级画布只读 `--canvas-bg`**（liquid 下即三色光斑 + 实色底），组件不得自绘渐变背景——2026-12 收口：知识图谱彩色星云、机器人页侧栏/主区顶部强调光、知识库抽屉渐隐均已删除，全部收敛到 `--canvas-bg`。
> `--bg-x` 与 `--bg-x-solid` 必须同值；`[data-gradient="on"]` 从 `-solid` 派生半透明（必须引用 `-solid`，否则自引用失效变透明）。

**文字**：`--text-primary` 正文 · `--text-secondary` 次要 · `--text-tertiary` 最弱（≥4.5:1，已按主题加深）
**边框（三级各司其职，不混用）**：`--border-default` 浮层墨线（弹窗 / 灯箱卡面轮廓）· `--border-subtle` 常规轮廓（面板 / 卡片 / 控件盒子的四周边）· `--divider-primary` 发丝分隔线（头尾横线、数据行间、侧栏竖缝，含虚线）· `--border-input` 输入框描边。**轮廓不许写 `--divider-primary`**（2026-12 收口：全站 1px 单边界统一到 divider，盒子轮廓留在 default/subtle 两级）。强调脊（引用块 / diff / 提示条 / 激活页签下划线）统一 `2px`，不再写 3px。
**形状**：`--radius-xs/sm/md/lg/xl` = 2/4/6/8/10px（手记 1/2/3/4/5px） · `--radius-pill` = 999px · `--shadow-sm/lg` · `--transition-fast` = 150ms
**间距**：`--spacing-2/4/6/8/10/12/14/16/20/24` + 大留白 `--spacing-32/40/48`（px 绝对值，不随主题变；padding / margin / gap 专用）
**字体**：`--font-sans` 正文 · `--font-mono` 命令/代码 · 行高七档 `--line-height-none/tight/snug/normal/relaxed/loose/pill` = 1 / 1.25 / 1.4 / 1.5 / 1.6 / 1.7 / 1.8（手记把 `normal` 放宽到 1.7）· `--font-display` 标题 · `--font-spec` 手记衬线别名 · `--chat-font-size` 消息正文
**布局**：`--titlebar-h` = 32px · `--tabbar-h` = 34px · 控件高度只读 `--control-h` / `--control-h-sm` / `--control-h-xs`（32 / 28 / 24，按钮与输入框同档；只有标准档在 ≥1920 重定义为 xl=32，两个紧凑档不随断点长高）；图标方块、表格行高、状态条这类版面尺寸不进档，照写 px。18–22px 的嵌入式超小钮是与输入框/页签同排对齐的豁免档（`bm-trigger`、行内 `act` 等），不再向别处扩散。
**强调色**：`--accent-primary` / `--accent-primary-rgb` 单一事实源 · `--accent-on` 压强调色底的前景 · `--accent-cyan` 命令行/代码 · `--accent-indigo*` 聊天强调 · `--accent-green` / `--accent-orange` 落点选中记号与空状态
**语义**：`--status-info/success/warn/error/debug-*`、`--status-tag-*` · `--card-perm-*`/`--card-warn-border` 权限卡 · `--danger-bg/-border/-text` 危险 · `--metric-cool/warm/hot` 监控（<60 绿 / 60–80 黄 / >80 红） · `--tint-l/r/d` 隧道徽标
**知识库笺纸**（`components/knowledge/` 专用）：`--kb-zhu` 朱丝（当前卡片脊 / 高亮 / 主操作）· `--kb-teng` 藤紫（AI 参与）· `--kb-row` 版式节奏单位（缩进档 / 标题行高的基准；早期稿纸横格与朱丝竖栏装饰已按「干净版」清理，行高仍以它为节奏）。笺纸与抽屉复用两级背景与 `--text-*`，这三枚只补主题无关的身份；朱丝/藤紫按底色深浅换档（暗底提亮、浅底用原色）：`:root` 深色一档，浅色三主题 light / atelier / liquid 各覆盖一次。

**字号两套，别混**：界面基础字号 = `html { font-size }`（组件用 `rem` 跟随；13px 基准下 12px = 0.9231rem）；消息正文 = `--chat-font-size`。
页面标题另走 `--page-title-size`（同样以 rem 定义，随基准缩放）。
**字号网格（2026-12-11 收口）**：界面只用 0.7692 / 0.8462 / 0.9231 / 1 / 1.0769 / 1.2308rem（10/11/12/13/14/16px @13 基准），比 1.2308 更大的展示尺寸一律读新登的版面令牌 `--font-size-hero`（22）/ `--font-size-metric`（20）/ `--font-size-avatar`（23）/ `--font-size-avatar-lg`（32）；守卫只拦组件里的 px 字号。**已登记例外**：笺纸 `.doc-title` 的 `clamp(1.625rem, 3.4vw, 2.125rem)`（随面板宽缩放的手写大标题）、知识图谱的 `calc(var(--kg-zoom) * …)`（缩放系数派生，非固定值）、markdown.css 文档排版的 em/clamp 与 knowledge-blocks 的 h1–h3——均为内容排版而非控件字号。
**字距**：小号大写标签统一 `--letter-spacing-label`（0.5px，原 0.3/0.4/0.5/0.8px 四种记法并存）；大展示标题的 ±0.2~0.5px 紧排属光学微调，不并入。

---

## 主题系统

枚举 `Theme`（[appearance-tokens.ts](frontend/utils/appearance-tokens.ts)）：`dark`（默认，移除 `data-theme`）· `light` · `atelier`（手记）· `liquid`（液态玻璃·浅色仿真）。2026-12 起只保留这四档：退役键 `system` / `blue-screen` / `forest` / `mint` / `bee` / `coral` 的持久化值由 `asEnum` 闸门回落 `dark`（settings.test.ts 钉住）；`Accent` 里的 `forest/mint/bee/coral` 是强调色选项，不在删除之列。
强调色 `Accent`：`blue/purple/green/orange/white/forest/mint/bee/coral/verm`，hex 表 = `ACCENT_MAP`。

- 玻璃族只保留 `liquid` 一档。2026-10 删除「玻璃/晶白」（glass / glass-light）两档；2026-11 短暂登记的深空玻璃 `glass` 亦已删除。`glass` / `glass-light` 都是退役旧键，持久化的该值由 `asEnum` 闸门回落 `dark`（由 settings.test.ts 钉住）。旧版历史设计文档已随 docs/ 退役。
- 2026-11 `liquid`（液态玻璃·浅色仿真）：浅底三色光斑 + 半透白面板（白基底 α≤0.35，再高就把光斑洗成白卡）+ 墨线描边；`backdrop-filter` 强度走 `--liquid-card-blur`（卡面与弹窗遮罩 8px）/ `--liquid-float-blur`（浮层 22px）+ `--liquid-saturate`（150%），**仅作用于 `global.css` 的白名单：静态卡面、浮层菜单、弹窗及其遮罩**（终端/表格/命令卡等实时刷新区零 blur）。卡面的 blur 挂在 `::before` 上而不是卡面本体：带 backdrop-filter 的元素是 Backdrop Root，卡内的浮层菜单自己的 blur 会整个失效（2026-11-29 实测＋菜单底下透字）。磨砂名单以 `.hcc` / `.ap-card` 起家、2026-12 扩到页面级静态卡（roster 见下节）：`.panel` 没有自己的底色，是布局容器；在半透弹窗里再叠一层 backdrop-filter 会把弹窗白雾叠第二次，右栏与左栏出现硬色差（2026-11-30）。动态机制（指针高光 / 弹性激发 / 明暗翻转 / 阴影增减 / Scroll Edge 溶解）由 `useLiquidGlass` 以事件委托驱动，不改任何组件模板，只标记浮层类 `.liquid-glass`；切走主题即卸监听。这是 CSS/JS 行为近似，**不含 lensing 真折射**（Web 无对应 API），不要当作 Apple Liquid Glass 还原。
- **液态玻璃材质规范（2026-12 增厚，对齐 Apple Liquid Glass 观感）**：
  - 表面分三级：L1 浮层（弹窗 `[role|alertdialog]`、Composer 菜单/二级面板，以及全仓锚定菜单/气泡/明细面板——知识域 `.kgcm` / `.kdm` / `.knm` / `.kbm .pane` / `.kgp-tools-wrap .kgs` / `.more-pop` / `.outline-tip`，终端与文件页 `.ctx-menu` / `.tab-ctx-menu` / `.qc-ctx-menu` / `.tof-menu` / `.mru-switcher` / `.ntm-menu` / `.completion-popup`，Docker 明细 `.df-panel`，恒最顶层的全局 toast `.toast-item`）＝白雾 `--liquid-float-surface` + blur 22px + 收边；L2 静态卡＝色散 `--bg-elevated` + blur 8px（挂 `::before`）+ 收边；L3 内容容器（表格/树/终端/日志/编辑器）＝永不玻璃、实色。**2026-12 增厚同步扩了 L1/L2 覆盖面**：L1 名单从 Composer 两枚扩到上述锚定浮层（roster 由 `variables.test.ts` 互锁，新增锚定浮层要同时改 CSS 与名单）；L2 名单从 `.hcc` / `.ap-card` 两枚扩到页面级静态卡 `.dash-cards .card` / `.dash-section` / `.persona-card` / `.channel-card`（仪表盘卡与分区、bot 人设卡、渠道卡）与 bot 会话级进度面板 `.gp-panel` / 消息输入条 `.chat-composer`，以及事件流两张记录表卡 `.audit-table-wrap` / `.art-table-wrap`（轨迹页审计表、运行列表；都是自带 `--bg-elevated` 底、内含独立滚动区的静态卡）。排除项：`.term-search-bar` 等实时刷新区零 blur；表单下拉（`.provider-dropdown` / `.drive-dropdown` / `.bm-dropdown`）是控件不是卡；长列表行（历史项、隧道行）与布局容器 `.panel` 不入 L2 名单——前者逐行磨砂白烧合成，后者叠第二次白雾出硬色差。页面级底色一律读 `--canvas-bg`：知识图谱五档视图（星河 / 平面 / 星图 / 径向树 / 同心圆）与知识库页此前漏用 `--bg-base`，页头与画布之间会出现 flat 灰接缝，2026-12 一并收口。新增面板按级对号：浮层天然入列（useLiquidGlass 白名单），静态卡要在 `global.css` 的 blur 名单里登记并同步守卫。
  - 玻璃厚度靠四件套：半透基底（浮层白雾 78% / 卡面白 30%+三层色散）、磨砂分档（8/22px）、**棱镜收边 `--glass-edge-hi` / `--glass-edge-low`**（顶缘镜面亮线 + 底缘冷反光，一律 inset，不动组件墨线 border）、顶部镜面反射与指针高光（`.liquid-glass::before` 的 `--sheen-x/y`）。
  - 画布是玻璃的一部分：`--canvas-bg` 三色浓度与铺展要和玻璃透明度匹配——底太淡则玻璃发白（2026-12 前状态），底够浓玻璃才「透彩」。
  - 禁止：给 L3 任何区域加 `backdrop-filter`；用本体 backdrop-filter（Backdrop Root 陷阱）；把收边写成 `border-color` 覆盖（结构线归结构线，光学件归 inset）。

- 应用：根元素 `data-theme="<theme>"`；强调色由 `applyAccent()` 内联写 `--accent-primary/-rgb/--accent-on`。
- `--accent-on` 由 `contrastOnAccent()` 按 WCAG 相对亮度算（<3:1 换深字）。
- 动效开关 `[data-animation="false"]` + `prefers-reduced-motion` 已全局兜底——**新动效无需自己处理**。
- **新增主题**：`Theme` 加成员 → `variables.css` 加 `[data-theme="x"]` 块（覆盖背景/边框/文字/终端底/专用底；浅色系处理对比度与语义色转浅档）→ 补齐五处穷举表：`settings.ts` 的 `THEMES`、`AppearancePanel.vue` 的 `themeLabels`、`monaco-setup.ts` 的 `THEME_MAP`、`useTerminalConfig.ts` 的 `TERMINAL_THEMES`、`use-terminal-config.test.ts` 的 `TERMINAL_BG`（漏一处 typecheck 必红）；`settings.test.ts` 里点名旧键的回落断言若与新主题同名，需同步改。不动任何组件。

---

## 布局

```
App.vue (flex column, 100vh)
├── 背景层 (可选 .app-background-layer / .app-overlay-layer，勿用 z-index:-1)
├── TitleBar          高度 --titlebar-h (32px)，-webkit-app-region: drag / 交互元素 no-drag
└── SshView           .main (flex:1, relative, z-index:1)
    ├── 标签栏 .term-tabs  高度 --tabbar-h (34px)
    ├── .content-area  多页面 v-show 切换 + pageMounted() 惰性挂载
    └── QuickCommandBar (可选，终端态才占这 30px)
```

- 首页恒在、不可关闭，不占标签；运行过程长在首页下方（勿做成标签页）。
- AI 只有一个界面：首页任务台。顶栏「AI」入口与 `Ctrl+Shift+B` 都是回到任务台，
  不再另有一块右侧面板（2026-10-20 退役）。
- 浮层遮罩：一律 `var(--scrim)` + `blur(2px)`（随主题染色；浅色/手记主题下不会压出冷黑）。**z-index 只许引用 `variables.css` 的 `--z-*` 阶梯，不写裸数字**：`--z-menu` 900（页面下拉）→ `--z-dialog` 1000（普通弹窗）→ `--z-dialog-pop` 1100（弹窗内二级）→ `--z-alert` 1200（嵌套确认）→ `--z-modal` 2000（全局模态）→ `--z-modal-pop` 2100 → `--z-confirm` 3000 → `--z-menu-top` 9999（需盖住弹窗的右键菜单）→ `--z-palette` 10000（命令面板）→ `--z-toast` 11000（恒最顶层：被任何浮层盖住都等于没提示）。组件内的相对层叠（sticky 表头 / tab 内浮层，1~30）是局部关系，留在组件里不进阶梯。
- 设置弹窗：overlay 同上 `--scrim` + `blur(2px)`，`z-index: var(--z-modal)`；`dialog` `clamp(960px,90vw,1280px) × clamp(640px,88vh,860px)`，左导航 200px。确认框：宽 380px，`z-index: var(--z-confirm)`。过渡 `opacity .15s` + 内容 `scale(.96~.97)`。
- 历史记录弹窗：`width: min(560px, 100vw - 48px)`、`max-height: min(640px, 100vh - 96px)`，居中；overlay 读 `--scrim`（随主题染色）+ `blur(2px)`，`z-index: var(--z-modal)`。
- 浮层投影：一律 `var(--shadow-lg)`；控件级微投影用 `--shadow-sm`，组件里不另写 px 阴影。同一个弹窗家族里投影深浅不一，比“投影略轻”更难解释。
- 弹窗卡面（2026-11-28）：所有模态弹窗统一用不透明画布底（`--bg-base`）+ 清晰描边（`--border-default`），与 `.dt-dialog` 样板一致；磨砂半透明卡压在终端/表格上时，背后内容会透上来形成两层阅读对象。灯箱例外：图片查看器不套卡面。
- liquid 例外（2026-11-29 用户指定「弹窗跟卡片一致」）：该主题下弹窗改为白雾底 `--liquid-float-surface`（78% 白）+ 浮层磨砂，菜单（`.hcc-menu` / `.hcc-cascade-right`，不带 role）同材质。弹窗坐在自带 `backdrop-filter` 的遮罩里，遮罩就是 Backdrop Root，弹窗自己的 blur 磨不到窗口里真正在后面的内容 —— 11-28 那条「透上来」的根因在此。所以整窗磨砂落在托着 `role` 弹窗的遮罩上（`[class*="-overlay"]:has([role="dialog"])`，与卡面同档 8px），弹窗只负责白雾；其余主题遮罩仍是 `blur(2px)`。
- 断点边界：`grid.css` 的 `min-width` 断点是 768 / 992 / 1440 / 1920。组件里向下覆写同一断点时写 `@media (max-width: <断点> - 0.02px)`（如 `767.98px` / `991.98px`），否则临界宽度下上下两条同时成立；`min-width` 一侧永远写整数断点，不写 `.98`。
- 圆角：一根刻度走到底 —— `--radius-xs/sm/md/lg/xl` = 2/4/6/8/10px（手记 1/2/3/4/5px），完全圆头用 `--radius-pill`。圆形（头像/指示灯）直接写 `50%`：它表达形状而非档位，不算溢出令牌。档位少一档才叫系统：旧代码里的 1/2/3/5/7/9/10/12px 已按最近一档收口（默认主题下每处变化 ≤1px，唯一例外是 12px 收到 xl）。守卫 `styles/radius.guards.test.ts` 现在拦任何 `border-radius: <n>px`；要新档先加令牌再改，别在组件里就地发明数值。
- 执行落点浮层（首页 Composer 两枚 chip 的 select）：无边框（与卡面同色浮起 + `--shadow-lg`），不带动效。kind 面 224px / 行高 28；目录面按「项目选择器」密度 288px / 行高 32，搜索行与列表行共用同一条左网格（左对齐），行首图标 + 一行字 + 右侧勾选/箭头（见 `HomeComposer.vue`）。第二枚 chip 在本地已绑定目录时行首是一枚 ×（解绑回主目录，接替已撤掉的「不在项目中工作」行），与目录名、caret 贴成一颗 chip；不铺底（图 2 的灰底是 hover 态）。目录面（含工作树模式的仓库面）挂**第二枚 chip 的左缘**，不再从整排 chip 的左缘起开（2026-11-24）。
- 键盘焦点：全局 `:focus-visible` 给 2px 主色描边。滑块 `input[type="range"]` 与 `role="switch"` 另有一条 `!important` 底线 —— 它们的 `outline: none` 权重高于全局伪类，底线只为保证 Tab 到时看得见焦点。文本输入框不套这条：`:focus-visible` 对文本输入在鼠标点击时同样命中（IME/键盘输入），描边会盖掉组件自己的边框 + 淡泛光焦点。弹窗的 Tab 环形与「关闭后焦点还给触发器」走 [useModalFocusTrap.ts](frontend/composables/useModalFocusTrap.ts)（`activate()` / `deactivate()`）：容器带 `tabindex="-1"`，初始焦点位置靠 `initialFocus` 选择器。Esc 不在这份共享件里 —— 各弹窗的 Esc 优先级不同（编辑器要先问「未保存的更改」），自己管。弹窗叠层（编辑器上再压一个确认框）时，下层用 `suspend()` 让位、上层关掉后 `resume()`：两层都挂 window 监听的话，一次 Tab 会被两份环形各拦一次，焦点互相踢。
- 列表口径（2026-12-10 统一治理）：数据列左对齐，**操作列在单元格内居中**（`justify-content:center`）；行式清单（`.row-acts`/`.token-acts` 等 fit-content 贴尾组）维持贴右，它们是「行尾操作区」不是表格列。表头粘顶只用于**表格自身滚动**的容器（如审计 `.audit-table-wrap`：`position:sticky;top:0;z-index:1` + 不透明底色 `--bg-elevated-solid`，不许透底）；仪表盘 `.dash-body` 这类多卡共用一个页面级滚动容器的场景**不做** sticky——各卡表头会依次粘在同一顶线上相互覆盖（2026-12-10 复核裁决），要做得先把每卡独立成滚动容器。筛选输入聚焦给 `--accent-primary` 描边；空态水平居中，单色档 `--text-tertiary`，双色层级（图标 + 主句 secondary + 标题 primary）保留。
- 长列表渲染上限：Docker/K8s/SFTP 列表走 `ListRenderLimit` 截断（2000，超限时显示「已显示 n/N」提示条，不静默丢弃）。这是**显式例外**——这些行由远端命令一次性取回，真分页需后端配合；其余本地数据长列表仍应真分页。

---

## 组件约定

**按钮** [button.css](frontend/styles/button.css)：底座 `.btn`（高度 `--control-h` 走断点档、`padding 0 var(--padding)` / xl 放大档、`--radius-sm`、400 字重）。
**凡带文字标签的操作按钮一律有底**：底座材质 `--bg-input`（控件皮肤），悬停抬到 `color-mix(in srgb, var(--bg-elevated-solid) 45%, var(--bg-input))`、按下 70%（两不透明令牌混合，跨表面方向恒定）；语义只用字色与描边表达。**豁免档**保持透明底、靠 hover 显现：纯图标控件（`.icon-btn`/`.pane-btn`/`.act`/关闭 ×）、chip（`.hcc-*`/`.bulk-quick-btn`）、文字链接（`.link-btn`/`.mem-lnk`/`.ft-retry` 等）、菜单项、平台 chrome（标题栏/窗口键）、色板、折叠开关。新写组件按钮不得再出现透明底。
`.btn-outline` 描边底座（`--bg-elevated` 卡面 + `--border-default` 墨线 + `--text-primary`）—— **弹窗动作按钮统一用它**，取消/关闭裸用，主操作叠 `.btn-primary`、危险操作叠 `.btn-danger` 只换描边与字色，形状永远一致；不要给弹窗另写一套按钮类。
`.btn-primary` 业务主操作（主色文字 + 主色描边）· `.btn-danger` 不可逆（`--danger-bg` 危险底 + 危险文字 + 危险描边）· `.btn-ghost` 更弱（与底座同为控件底，仅字色弱一档）· `.btn-new` 实色主操作 · `.btn-sm` 紧凑（28px，规范小档）· `.btn-xs` 超紧凑（24px）· `.btn-pill` 页面头部工具条胶囊档（全圆头、透明底、字号锁 0.8462rem，不随 xl 断点放大）。
弹窗关闭钮统一用全局 `.modal-close`（button.css：24px 行内紧凑档、透明底 hover 显现），组件里只保留定位（如 `position:absolute` 钉角），不再各写一份尺寸 / 字号。2026-12-10 已把设置/SFTP/K8s/Docker/知识域等 16 处本地副本与 `.dp-close`/`.dk-close` 一并收敛；后两者降级为纯布局别名（`margin-left:auto;flex-shrink:0`），几何与悬停以 `.modal-close` 为准。
状态：hover 抬档（见上）/ active 70% / disabled `opacity:.45`。**实心 CTA 只用于入口级主操作：新增类动作（`.btn-new`）与远程状态条的「连接远程」；同一条内的「断开远程」用 `.btn-danger` 危险实底与之对偶。其余按钮的强调反馈走「字色 + 描边」或「底座上叠同色浅染」。**

**设置面板** [settings-panel-base.css](frontend/components/settings/panels/settings-panel-base.css)（`<style scoped src>` 引入）：`.panel` / `.panel-header`(h3 14/600 + `.panel-desc` 12 次要) / `.panel-body`(右 padding 4px) · `.setting-select`(28px) · `.retry-btn`。
**折叠分组** [settings-groups.css](frontend/components/settings/panels/settings-groups.css)（AgentPanel 专用）：`.grp` / `.grp-head` / `.grp-caret`(展开转 90°) / `.grp-body` · `.hint`(`.err`/`.muted`) · `.link-btn` · `.flag`(`.ok`/`.vio`)。
**清单面板** [settings-list.css](frontend/components/settings/panels/settings-list.css)（技能 / 插件 / 专家三页共用）：`.list-body` / `.list-bar`(`.list-count` + `.list-acts`) / `.list` > `.list-row`(`.row-main` > `.row-title` + `.row-desc`/`.row-meta`；`.row-acts`，`.sep` 隔开删除) / `.row-detail` · `.lbl`(`.ok`/`.warn`/`.vio`，无边框文字标签) · `.list-msg` / `.list-empty`。整页单清单不再套可折叠组头；行内只两级文字，标签不画胶囊。

**审批/权限卡** [approval-card.css](frontend/styles/approval-card.css)（`.ap-*`）：`.ap-card`(`--bg-elevated` + `--card-warn-border` + 10px) · `.ap-perm` 权限变体 · `.ap-code`(mono + `--accent-cyan`) · `.ap-risk.*` / `.ap-env.*` 徽章 · `.ap-actions` + `.ap-btn-{grant,always,session,deny}`（语义色是卡片独立的绿/青/灰，不随强调色）。宿主布局留 scoped，覆盖用「宿主类 + .ap-*」复合选择器。

**图标**：内联 SVG，`stroke="currentColor"` + `fill="none"`（自动适配主题）。尺寸：标题栏/标签 14 · 设置导航 16 · 卡内 15 · 按钮内 14。复用图标放 `frontend/components/icons/`。
现存图标只有三类：标签页功能图标、纯图标控件、类型/状态指示（文件类型、传输方向、命令补全种类）。Docker 入口与页面空态统一鲸鱼图形 —— 空态图形是本项目唯一的例外。

**文件类型图标**（上一条的唯一例外）[FileTypeIcon.vue](frontend/components/icons/FileTypeIcon.vue)：通用类型仍按描边画、颜色读 `--accent-*`；品牌类型（41 枚，simple-icons CC0 vendor 成常量）按填充画、颜色取公布品牌色且**刻意不随主题变**，靠一层 `color-mix(--text-primary 55%)` 的 `paint-order: stroke` 底衬在浅底/米纸上兜轮廓。判据单一来源 `frontend/components/icons/file-type-icons.ts`，扩展名与文件名只登记一次，别再往组件里抄清单。

**标签状态点**：6px 圆点，活动 `--accent-primary` / 重连中 `--status-warn-text` 脉冲 / 断连放弃 `--accent-red`；判据单一来源 `frontend/utils/tab-status.ts`（标签栏、溢出菜单、MRU 切换器三处共用）。

**目录**：`components/` 按域分 `common|ssh|agent|chat|home|settings|icons|knowledge`；逻辑 `composables/`；状态 `stores/`（Pinia）。

---

## 交互

Esc 关闭/取消 · Enter 确认（仅确认框）· Tab 补全 · `shift+Enter` 换行（可配置）。
hover/active 用 `--bg-hover`/`--bg-active`，过渡 `var(--transition-fast)`；`::selection` 用 `--wash`；滚动条 6px（thumb `--border-default`，hover `--text-tertiary`）。
轻提示用 Toast，阻塞决策用确认框/审批卡。全局快捷键监听必须 `onUnmounted` 清理。

---

## 校验

命令清单只在 [README §常用命令](README.md#常用命令) 维护一份（本文件不复制，避免两边漂移）。改完样式/令牌最少要过
`npm run typecheck` + `npm test`：`variables.test.ts` 是令牌消费方守卫，弹窗误用半透明 `--bg-*`
而不是 `--bg-*-solid` 会被它直接判红。

## 参考

[variables.css](frontend/styles/variables.css) · [global.css](frontend/styles/global.css) · [button.css](frontend/styles/button.css) · [approval-card.css](frontend/styles/approval-card.css) · [useAppearance.ts](frontend/composables/useAppearance.ts) · [appearance-tokens.ts](frontend/utils/appearance-tokens.ts) · [App.vue](frontend/App.vue) · [TitleBar.vue](frontend/layouts/TitleBar.vue) · [SshView.vue](frontend/views/ssh/SshView.vue) · [SettingsDialog.vue](frontend/components/common/SettingsDialog.vue)