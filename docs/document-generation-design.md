# 文档生成功能设计方案

> 状态：草案 v2（2026-12-31）  
> 范围：智能体文档交付全链路（意图识别 → 生成/更新 → 受控存储 → 渲染/读取 → 消息级交付 → 历史回放）  
> 关联现状：P0 文档意图 + Markdown/txt/docx/xlsx/pptx 生成 + 受控下载 + 消息级交付卡片已落地；本方案在此基础上重新梳理目标架构与后续完善项。

---

## 1. 背景与问题回顾

### 1.1 已落地能力

| 能力 | 现状 |
|---|---|
| 文档意图识别 | `IntentionResult` 新增正交字段 `document_intent / document_type / document_title_hint`；规则词典 + LLM 校准；未指定格式默认 `md`；文档意图强制 `REACT_DIRECT`，免规划审批 |
| 工具暴露 | 仅 `document_intent=true` 时向模型暴露 `document_generate`；生成工具 `risk_level=safe` 自动放行 |
| 生成格式 | `md / txt / docx / pdf / xlsx / pptx`；Office 三格式由标准库 `ooxml.py` 渲染真实 OOXML；PDF 由可选依赖 reportlab 渲染（缺失时显式拒绝并提示改用 docx/md） |
| 受控存储 | 目录 `~/.ckunagentic/documents`（`CKUN_DOCUMENTS_DIR` 可覆盖）；12 位 hex doc id；文件名 `{id}__{安全标题}{ext}`；上限 200k 字符 / 2MB |
| 读取 | `document_read` 读取 docx/xlsx/pptx（受控目录 id 或本地路径）；知识库解析复用 `ooxml.extract_document_text` |
| 交付与回放 | `tool_call_result` 携带 `artifact`；前端助手消息下渲染持久下载卡片，走带鉴权的 `downloadDocument(docId)`；旧消息内部路径兜底隐藏并还原卡片 |

### 1.2 实际运行暴露的问题

以一次“杭州三日游方案”实际运行为例，暴露出以下体验与设计问题：

1. **内部路径暴露给用户**：工具曾把 `/api/documents/{id}/download` 作为文本返回给模型，模型直接贴进回复；即使现在已改为卡片交付，产物契约里仍携带磁盘 `path`，存在内部路径泄露面。
2. **交付入口不稳定**：早期卡片只在运行期面板存在，历史回放丢失；旧消息里裸路径不可点击、缺鉴权与绝对地址。
3. **内容质量参差**：搜索来源为聚合跳转页，模型主要依赖标题/摘要；门票、开放时间、预算缺少可执行细节，容易泛泛而谈。
4. **缺少文档生命周期**：只能“新建一份”，没有版本、更新、列表、预览、配额/清理；多轮“把刚才的文档改成 Word / 加一节预算”无法自然承接。
5. **契约与索引不完整**：产物元数据只散落在消息 `agent_trace` 中，没有统一索引；“我的产物”类入口无法实现，也无法统计生成/下载成功率。

---

## 2. 设计目标与非目标

### 2.1 目标

1. **意图准确且克制**：只在用户确实要求“产出文档交付物”时触发；排除能力询问、否定、对话导出、纯代码任务；默认 Markdown，支持明确格式。
2. **交付体验对齐主流智能体**：文件是结构化产物实体，消息里是持久可点击卡片；模型只做摘要，不输出内部 API 路径或磁盘路径。
3. **生成内容可执行**：先收集真实事实再组织正文；结构化格式按约定渲染；长文档可分段推进；明确标注不确定信息。
4. **安全边界清晰**：受控目录、防穿越、体积/长度上限、鉴权下载、公开产物契约不泄露本地绝对路径。
5. **生命周期完整**：支持更新/重新生成/版本、预览、列表与清理，不把“文档”做成一次性附件。
6. **可回放、可观测、可测试**：SSE、消息快照、历史回放口径一致；生成与下载可追踪；关键行为有单测/守卫测试。

### 2.2 非目标

- 不做“任意路径写入”或让模型直接操作本地文件系统。
- 不做“对话导出成文档”的伪装入口（与文档交付意图正交，明确排除）。
- 不新增独立 `TaskType` 枚举来表达文档意图（保持与任务类型正交）。
- P0/P1 不引入重量级 Office 依赖；P2 起 PDF 通过可选依赖 reportlab 提供，缺失依赖时显式拒绝（不静默降级），不打包进基础依赖。
- 不做在线协同编辑/云盘同步（留作远期可选）。

---

## 3. 核心原则

1. **意图正交**：`document_intent` 是独立维度，不改写 `task_type`；路由只做“交付直达”适配。
2. **单一事实源**：
   - 意图词典/排除规则只在 `intention_lexicon.py` + `document_intent.py`；
   - 产物元数据只在 `document_store.py` / 产物索引定义；
   - 格式能力只在 `document_store.FORMAT_EXT` + `ooxml.py`；
   - 前端交付卡片只在 `DocumentArtifacts.vue`。
3. **模型只负责内容，UI 负责交付**：工具返回给模型的是文件名/格式/大小/要点提示，不返回下载 URL；下载入口由前端卡片承载。
4. **受控边界**：写只进受控目录，读只认 doc id 或明确允许的路径；公开契约不出现本地绝对路径。
5. **失败可解释**：不支持的格式、超限、空内容、写入失败都返回明确中文原因，并给替代方案（如“改用 docx/md”）。

---

## 4. 总体架构

```text
用户输入
  │
  ▼
意图识别 (intention.py)
  ├─ 规则判定 detect_document_intent()  → document_intent / type / title_hint
  └─ LLM 校准 intent_resolver.py        → 合并/纠正字段
  │
  ▼
路由 (intent_router.py)
  └─ document_intent=true → REACT_DIRECT (document_deliverable_direct)
  │
  ▼
Driver / 工具面
  ├─ _filter_tools_by_intention()：仅文档意图暴露 document_generate
  ├─ document_generate：校验 → document_store.save_document() → ooxml.render_document()
  ├─ document_read / (P1) document_update / document_list
  └─ 工具结果：给模型“文件名+格式+大小+交付提示”，结构化 artifact 单独走 payload
  │
  ▼
SSE tool_call_result { artifact }
  │
  ├─ 前端运行期：agentStore 累积 ToolCallEntry.artifact
  ├─ 消息固化：agentTrace.toolCalls[].artifact（前端快照 + 后端 compat 快照）
  └─ 历史回放：MessageItem 收集 artifact → DocumentArtifacts.vue 渲染下载卡
  │
  ▼
下载：GET /api/documents/{id}/download（鉴权 + Content-Disposition + 受控解析）
```

### 模块职责

| 模块 | 职责 |
|---|---|
| `backend/agent/intention.py` | 意图结果字段、分类入口、文档纪律注入、重分类透传 |
| `backend/agent/intention_lexicon.py` | 文档动作/名词/否定/格式/标题词典与统一匹配函数 |
| `backend/agent/document_intent.py` | 文档意图判定、排除规则、默认格式、标题提示、纪律文案 |
| `backend/agent/intent_resolver.py` | LLM 校准与字段合并 |
| `backend/agent/intent_router.py` | 文档交付直达路由 |
| `backend/agent/harness/driver.py` | 工具过滤、工具调用、`tool_call_result.artifact` 透传 |
| `backend/agent/tools/builtin/document_tools.py` | `document_generate` / `document_read` 及后续更新/列表工具 |
| `backend/agent/document_store.py` | 受控目录、命名清洗、格式/大小限制、id 解析、产物元数据 |
| `backend/ooxml.py` | 纯标准库 OOXML 渲染与文本提取 |
| `backend/routes/documents.py` | 下载路由与 MIME/文件名响应 |
| `frontend/utils/document-artifacts.ts` | 从消息快照/旧文本收集交付物、隐藏内部路径 |
| `frontend/components/chat/DocumentArtifacts.vue` | 消息下持久交付卡片与鉴权下载 |
| `frontend/components/chat/MessageItem.vue` | 展示层接入卡片与路径隐藏 |

---

## 5. 意图与路由设计

### 5.1 判定模型

```text
document_intent = 有文档动作 AND 有文档名词/格式
                  AND NOT 否定表达
                  AND NOT 纯询问（无请求限定）
                  AND NOT 对话导出
                  AND NOT 代码任务
```

- **动作词**：生成、写、整理、做、输出、导出为、制作、起草等。
- **名词/格式**：文档、报告、方案、手册、说明、README、Word、Excel、PPT、Markdown、docx/xlsx/pptx 等。
- **排除**：
  - 否定：不要生成、不用写文档等；
  - 能力询问：“能不能生成文档？”“怎么生成文档？”；
  - 对话导出：“把聊天记录导出成文档”；
  - 代码任务：写代码/README 属于代码仓库任务的场景需按上下文区分（现有规则排除代码任务）。
- **默认格式**：未明确格式 → `md`。
- **标题提示**：从“生成一个《X》文档 / 生成 X 方案”提取，截断 60 字；未提取到时由模型在 `title` 入参中自行命名。

### 5.2 路由

- `document_intent=true` → `REACT_DIRECT`，`reason_codes=["document_deliverable_direct"]`，跳过规划审批门，避免“生成一份文档”被误判为复杂变更任务。
- 工具面：非文档意图隐藏 `document_generate`，防止模型在普通问答中“顺手生成文件”。
- 不新增 `TaskType`，保持统计口径与现有路由统计兼容。

### 5.3 多轮场景（P1 新增）

| 用户输入 | 期望行为 |
|---|---|
| “把刚才那份杭州方案改成 Word” | 识别为文档修改/转换意图，读取上一产物或允许模型重新生成 docx，保留标题与内容主体 |
| “在刚才文档里加一节预算明细” | 通过 `document_update` 或重新生成新版本，保留原 doc id 的版本链 |
| “打开/读一下我刚生成的文档” | 暴露 `document_read`，按当前会话最近 artifact id 读取 |
| “把刚才文档发我/下载” | 不调用工具，前端已有卡片可直接下载；可回复指向卡片 |

> 实现建议：在意图层新增“文档操作类型”派生字段（如 `document_op: create | update | convert | read`，仅内部使用，不新增 TaskType），或在 driver 中按会话最近 artifact 注入上下文；优先用最小字段实现，避免污染现有契约。

### 5.4 澄清策略

- 格式不明确：默认 `md`，不打断用户；回复中说明“已按 Markdown 生成，可改 Word/Excel/PPT”。
- 用户要求 PDF：支持生成；中文字体/依赖不可用时明确说明原因并提示可改用 docx/md 交付。
- 标题不明确：由模型根据任务命名，不单独追问。
- 只有在“内容主题完全不明确”时才走现有澄清机制（复用现有 clarification 通道，不新增弹窗）。

---

## 6. 工具设计

### 6.1 `document_generate`（现状 + 完善）

**入参**

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `title` | string | 是 | 标题，用于元数据与文件名 |
| `content` | string | 是 | 完整正文；按格式约定组织 |
| `format` | enum | 否 | `md/txt/docx/xlsx/pptx`，默认 `md` |
| `filename` | string | 否 | 建议文件名（不含路径，扩展名自动补齐） |

**返回给模型的文本（不暴露 URL）**

```text
文档已生成：{filename}
格式：{format} · 大小：{x.x} KB · 标题：{title}
界面会在回复下方展示下载卡片。请简要说明文档内容要点，并告知用户可点击下方卡片下载；
不要在回复中输出内部 API 路径或下载链接。
```

**结构化 artifact（仅给前端/持久化）**

```ts
interface AgentDocumentArtifact {
  id: string              // 12 位 hex
  title: string
  format: 'md' | 'txt' | 'docx' | 'xlsx' | 'pptx'
  filename: string
  size_bytes: number
  download_url: string    // /api/documents/{id}/download
  created_at?: number     // 建议补齐
  version?: number        // P1 版本链
}
```

**完善点**

1. **移除 `path` 字段出公开契约**：`save_document` 返回的磁盘绝对路径仅后端内部使用，SSE / 消息快照 / 前端类型一律不包含。
2. 工具描述强调：先收集事实、再组织正文；不要只把正文粘在回复里；不输出内部路径。
3. 失败返回明确中文原因：空标题/空内容/格式不支持/超长/超体积/写入失败。
4. 超长文档（P1）：当正文接近上限或模型输出受限时，采用“先提纲、分节生成、合并落盘”的策略；工具层保留字符/体积硬上限兜底。

### 6.2 `document_read`（现状）

- 支持 `document_id`（受控目录）或 `path`（本地 .docx/.xlsx/.pptx）；`max_chars` 默认 12000、上限 50000。
- 与 `file_read` 分工：Markdown/纯文本走 `file_read`，Office 二进制走 `document_read`。
- 完善点（P1）：支持按当前会话最近 artifact 读取；返回中提示文档标题/格式，便于模型续写。

### 6.3 `document_update`（P1 新增）

**目的**：多轮修改不产生“找不到上一份”的割裂。

- 入参：`document_id`（P1 实现为可省略：省略时取当前会话最近一份未删除产物）、`content`（新正文，可选，省略沿用原文）、`title` / `format`（可选转换）、`filename`（可选）。
- 行为：校验 doc id 存在 → 新版本落盘（新 id 或同 id + version，见 §8）→ 返回新 artifact；旧版本保留可回滚。
- 约束：仍走受控目录与长度/体积上限；不允许任意路径。

### 6.4 `document_list`（P1 新增，可选）

- 列出当前会话/当前用户最近产物（id、标题、格式、大小、时间），供“我之前的文档呢/继续改上一篇”使用。
- 仅返回公开字段，不返回磁盘路径。

### 6.5 内容语法约定（渲染契约）

| 格式 | 输入约定 | 渲染结果 |
|---|---|---|
| `md` | 标准 Markdown | UTF-8 原样保存 |
| `txt` | 纯文本 | UTF-8 原样保存 |
| `docx` | Markdown 标题/列表/表格/加粗/段落 | Word 标题层级、列表、表格、加粗 |
| `xlsx` | Markdown 表格 / CSV / TSV / JSON 数组 | 工作表单元格；首行作表头 |
| `pptx` | `---` 或 `#/##` 分页，`-` 开头为要点 | 多页幻灯片（标题 + 要点） |

> 约定需在工具 description 与文档纪律中保持一致；超出语法能力的复杂排版（图片、图表、公式、合并单元格）明确不支持，避免“生成了但渲染走样”。

---

## 7. 产物模型与存储

### 7.1 产物实体

文件是独立实体，消息只是引用入口。建议产物契约区分两层：

**公开层（SSE/前端/API）**

```json
{
  "id": "542e3a6942a8",
  "title": "杭州三日游方案",
  "format": "md",
  "filename": "杭州三日游方案.md",
  "size_bytes": 3955,
  "download_url": "/api/documents/542e3a6942a8/download",
  "created_at": 1798707075,
  "version": 1
}
```

**内部层（仅后端存储/索引）**

```json
{
  "storage_path": "C:/Users/.../.ckunagentic/documents/542e3a6942a8__杭州三日游方案.md",
  "sha256": "...",
  "conversation_id": "...",
  "run_id": "...",
  "source": "document_generate",
  "deleted_at": null
}
```

> 当前 `save_document` 直接返回 `path` 并随 artifact 透传，属于需要收口的泄露面：P1 第一步在工具层剥离 `path`。

### 7.2 目录与索引

- **文件存储**：继续使用受控目录；`{doc_id}__{安全标题}{ext}`。
- **元数据索引（P1）**：SQLite 新增 `documents` 表（或复用既有产物表，按现有 DB 迁移机制）：
  - `id` 主键、`conversation_id`、`run_id`、`title`、`format`、`filename`、`size_bytes`、`sha256`、`version`、`parent_id`、`created_at`、`deleted_at`
  - 文件系统仍是内容事实源；索引缺失时可扫描目录兜底。
- **兼容**：旧消息没有索引行时，继续走 `agentTrace.toolCalls[].artifact` 与正文兜底还原；新写入同时落索引。

### 7.3 安全边界

| 风险 | 措施 |
|---|---|
| 路径穿越 | doc id 严格 `^[0-9a-f]{12}$`；`resolve_document` 校验解析路径在受控根目录内；拒绝符号链接越界 |
| 任意写 | 工具不接受输出路径，只接受 title/content/format/filename；filename 取 basename 并清洗 |
| 内部路径泄露 | 公开 artifact 不含 `path`；回复文本不输出内部 URL；前端兜底隐藏历史内部路径 |
| 体积/资源滥用 | 内容上限 200k 字符 / 文件上限 2MB；P1 增加生成频率与存储配额 |
| 下载越权 | 下载接口复用现有 API 鉴权；P1 可增加短期签名 URL（可选） |
| 文件类型 | 固定 MIME 映射；下载响应 `Content-Disposition` 用安全文件名 |

### 7.4 生命周期与清理（P1）

- 保留策略：默认保留最近 30 天 / 最多 200 份 / 总容量 200MB，可经环境变量 `CKUN_DOCUMENTS_RETENTION_DAYS` / `CKUN_DOCUMENTS_MAX_COUNT` / `CKUN_DOCUMENTS_MAX_BYTES` 覆盖。
- 清理任务：后台循环启动后延迟首跑、随后每 6 小时清理过期/超量/超容量文件与索引行；被清理产物在卡片下载时返回 404 并提示“文档不存在或已失效”。
- 用户删除：“我的产物”支持删除（文件 + 索引软删除）；消息里的卡片下载失败时提示“文档不存在或已失效”。

---

## 8. 渲染与解析设计

### 8.1 OOXML 能力矩阵

| 能力 | docx | xlsx | pptx | 说明 |
|---|---|---|---|---|
| 标题/段落 | ✅ | — | ✅（分页标题） | Markdown 标题映射 |
| 列表/要点 | ✅ | — | ✅ | `-` 开头 |
| 表格 | ✅ | ✅ | — | Markdown 表格/CSV/TSV/JSON |
| 加粗/斜体/行内代码 | ✅ | — | — | 行内 `**` / `*` / ```code``` |
| 有序列表/分隔线 | ✅ | — | — | `1.` 编号与 `---` |
| 多工作表/表头样式/列宽/数值类型 | — | ✅ | — | `## Sheet` 或标题分节 |
| 幻灯片层级/备注页 | — | — | ✅ | 缩进要点层级与 `>`/备注: 演讲者备注 |
| 图片/图表/公式 | ❌ | ❌ | ❌ | 明确不支持，需在纪律中说明 |
| 文本提取 | ✅ | ✅ | ✅ | `extract_document_text`，供 document_read/知识库 |

### 8.2 PDF 能力（P2 已落地）

- **生成**：`agent/pdf_render.py` 使用 reportlab Platypus 渲染 Markdown 标题/列表/表格/段落；中文字体优先注册系统 TTF/TTC（msyh/simsun/simhei/Noto CJK/PingFang），失败回退 `UnicodeCIDFont("STSong-Light")`。
- **可选依赖**：`reportlab>=4.0` 写入 `backend/requirements-optional.txt`；缺失依赖或无可注册中文字体时抛 `PdfUnavailableError`，工具明确提示安装 reportlab 或改用 docx/md，不静默降级。
- **读取**：`document_store.read_document_text` 使用 pypdf 提取文本，缺失依赖/加密/损坏/无文本显式抛 ValueError；预览接口在 PDF 文本不可读时仍返回元数据（前端走鉴权 blob 内嵌 iframe 预览，失败回退“下载查看”）。
- **边界**：正文长度上限 100k 字符；复杂排版（图表/公式/合并单元格）仍不支持。

### 8.3 解析复用

- `document_read`、知识库解析（`.xlsx/.pptx`）统一调用 `ooxml.extract_document_text`，不各自维护提取逻辑。
- `docx` 读取当前走既有解析链（python-docx 依赖）与纯标准库提取并存时需明确主路径，避免行为分叉（P1 收口）。

---

## 9. 交互与交付设计

### 9.1 消息级交付卡片（已落地，继续收口）

- 位置：助手消息气泡下方，独立于消息操作栏。
- 内容：文件名、格式标签、大小、下载按钮。
- 下载：前端 `downloadDocument(docId)` 带鉴权头拉 blob，按 `Content-Disposition` 保存；不暴露内部路径。
- 历史回放：从 `agentTrace.toolCalls[].artifact` 还原；旧消息无 artifact 时从工具结果/正文兜底解析。
- 展示兜底：隐藏正文中的 `/api/documents/{id}/download` 路径与开头多余空行；复制按钮复制清理后的正文。

### 9.2 预览与再编辑（P1）

- 点击卡片打开预览（Markdown 渲染 / Office 提示下载或简单文本预览）。
- 预览弹窗内提供“让 AI 修改”（带入 doc id 发起新轮次）与“另存为/下载”。
- 多产物时消息下按生成顺序展示多张卡片。

### 9.3 “我的产物”（P1，可选）

- 入口：首页/侧栏产物列表（参考 WorkBuddy 产物区、TRAE 产物空间）。
- 展示：按时间倒序的产物卡片，支持筛选格式、搜索标题、下载、删除、继续编辑。
- 数据源：`documents` 索引表；无索引旧数据可从消息快照回填或扫描目录。

---

## 10. SSE 与持久化契约

### 10.1 事件

- `tool_call_result` 可携带 `artifact`（公开层字段）；`intention` 事件携带文档意图字段（`document_intent/document_type/document_title_hint`）。
- 约束：`artifact` 字段只增不改；公开契约禁止出现 `path`。

### 10.2 两条持久化路径

| 路径 | 位置 | 内容 |
|---|---|---|
| 前端本地快照 | `localStorage` 消息 `agentTrace.toolCalls[].artifact` | 运行完成时由 `agentStore.snapshot()` 固化 |
| 后端消息快照 | `messages.agent_trace` JSON | `routes/agent.py` 用 `ToolTraceAccumulator` 收集并落库，`compat.py` 保留 `artifact` |

- 历史加载：`mapBackendRows` 把 `agent_trace` 归一为 `agentTrace`，消息组件统一收集。
- 兼容策略：旧消息无 `artifact` 字段时走前端兜底解析（工具结果文本/正文路径）；不要求数据库迁移。

---

## 11. 提示词与模型纪律

1. **意图引导**（`document_discipline_guide`）：
   - 先收集真实事实与上下文；内容多时先提纲再分节；
   - 完整正文必须调用 `document_generate`，不要只在回复粘贴全文；
   - 成功后只说明文件名、格式与要点，引导用户点击下方卡片下载，不输出内部路径/链接；
   - 不支持格式说明限制并改用可用格式。
2. **工具描述**：明确格式输入约定（docx 标题/列表/表格、xlsx 表格/CSV/JSON、pptx 分页要点），以及“不要输出内部路径”。
3. **回复模板建议**：

```text
已为你生成 **{标题}**（{格式}，{大小}），包含：
- {要点 1}
- {要点 2}
...
可点击下方卡片下载；如需调整内容或转为 Word/Excel/PPT，告诉我即可。
```

4. **事实与来源**：涉及价格、开放时间、政策等易变信息时，优先使用检索结果并标注“以官方为准”；后续可在产物中增加来源列表（P2）。

---

## 12. 可观测性与测试

### 12.1 可观测性

- Trace span：`intention.classify`（含文档字段/route）、`document_generate`（入参/结果/artifact）、`document_read`。
- 指标建议（P1）：文档意图命中率/误判率、生成成功率、生成耗时、失败原因分布、下载成功率、平均文档大小。
- 审计：生成/下载记录写入既有 audit 通道（如需）。

### 12.2 测试矩阵

| 层级 | 覆盖点 |
|---|---|
| 后端单测 | 文档意图词典/否定/询问/导出/代码排除；格式归一化与标题提取；生成工具空值/格式/超限/穿越；存储命名与解析；OOXML 渲染与文本提取往返；下载路由 200/404/MIME；`ToolTraceAccumulator` 保留 artifact |
| 后端契约 | `intention` 字段、`tool_call_result.artifact`、SSE 投影、历史消息 `agent_trace` |
| 前端单测 | `collectDocumentArtifacts`（新/旧消息/去重）、`stripDocumentDownloadPaths`、store 快照固化 artifact、`downloadDocument` 鉴权与文件名解析 |
| 前端守卫 | 消息下持久卡片存在、运行通知区不重复渲染、旧路径隐藏、模板不手抄消息类型 |
| E2E/手动 | “帮我生成杭州旅游方案文档” → 卡片可下载 → 刷新/切会话回放仍在 → 旧消息路径不显示 → 改 Word（P1） |

---

## 13. 分阶段计划

### P0（已完成，现状基线）

- 文档意图识别 + 默认 Markdown + 文档意图直达路由；
- `document_generate`（md/txt/docx/xlsx/pptx，受控目录、safe 免审批）；
- `document_read`（Office 读取）；
- 受控下载路由；
- SSE artifact 透传、消息级持久下载卡片、旧消息内部路径隐藏与兜底还原；
- 相关测试与门禁通过。

### P1（进行中：交付闭环）

1. ✅ **契约收口**（已落地）：`save_document` 内部仍返回 `path`/`sha256`，对外一律经 `public_artifact()` 剥离；公开 artifact 补 `created_at` / `version` / `parent_id`。
2. ✅ **多轮文档操作**（已落地）：`intention.py` 新增 `document_op`（`generate|update|read|""`），`document_intent` 语义保持「新建交付物」不变；`document_update` 支持改正文/标题/格式转换并生成新版本（旧版保留），`document_id` 省略时取当前会话最近产物；`document_read` 同样支持省略 `document_id` 读最近产物与 md/txt。
3. ✅ **产物索引与列表**：`db/document_index.py`（`documents` 表，独立存储域）+ `GET /api/documents` + `DELETE /api/documents/{id}`（删文件 + 索引软删除）+ 首页「我的产物」弹窗（搜索/格式筛选/继续编辑/下载/删除）。
4. ✅ **预览与继续编辑**：消息卡片点击预览（`GET /api/documents/{id}/preview`，md 渲染 / Office 纯文本提取 / PDF 鉴权 blob 内嵌 iframe）；预览接口附加结构化预览块与版本历史；预览内“让 AI 修改”带入 doc id 发起新轮次。
5. ✅ **生命周期**：保留天数/数量/容量配额与后台清理任务（`agent/document_cleanup.py`）。
6. ✅ **长文档策略**：`document_draft_create / document_draft_section / document_draft_status / document_draft_finalize` 提纲 → 分节生成 → 合并落盘；草稿按会话持久化，失败可续跑。

### P2（能力增强）

1. ✅ PDF 生成落地（reportlab 可选依赖 + 中文字体回退 + 缺失显式拒绝 + 前端内嵌预览）；
2. 模板化（周报/方案/会议纪要/巡检报告）与字段约束；
3. 来源引用与事实校验提示；
4. 分享链接/保存到知识库；
5. 格式转换（md ↔ docx / xlsx / pptx）。

---

## 14. 验收标准

### P1 验收

- [x] 任意生成事件的 SSE、消息快照、前端类型中不再出现磁盘 `path`（`public_artifact` 统一剥离；前端 `AgentDocumentArtifact` 无 `path` 字段）。
- [ ] 生成 → 刷新 → 切会话 → 历史回放，下载卡片始终可见且可成功下载（待实机走查）。
- [x] 旧消息（无 `artifact` 字段）仍能通过兜底显示卡片，正文不再出现内部下载路径（`document-artifacts.test.ts` 守卫）。
- [x] “把刚才的文档改成 Word / 加一节内容”能基于上一产物生成新版本，旧版本可访问（`test_document_multiturn.py` 覆盖）。
- [x] 产物列表能看到所有已生成文档；删除后消息卡片明确提示失效（后端 list/delete + 404→“文档不存在或已失效”提示 + “我的产物”UI 入口已落地）。
- [x] 超限、非法格式、非法 doc id、越权下载均有明确中文错误且不泄露路径。
- [x] 现有后端/前端测试与门禁（`typecheck`、`check-file-size`、`check-any`）通过（本轮定向回归 387+65 项与前端 8 项通过）。

---

## 15. 风险与开放问题

| 问题 | 影响 | 建议 |
|---|---|---|
| 产物索引与消息快照双写一致性 | 列表与消息卡片可能不一致 | 以索引为主、消息快照为回放缓存；删除时同步标记；提供兜底扫描 |
| 长文档一次性生成受模型输出上限约束 | 内容被截断或质量下降 | P1 引入分节生成与合并，工具层保留硬上限 |
| Office 复杂排版不支持 | 用户期望 Word/PPT 精美排版时落空 | 在工具描述与回复中明确支持范围，模板化优先于复杂渲染 |
| PDF 中文渲染成本 | 依赖/字体/离线分发问题 | 可选依赖 reportlab，缺失时显式拒绝并提示改用 docx/md；系统字体不可用时回退 STSong-Light |
| 多轮修改的“当前文档”指向歧义 | 多产物会话可能改错对象 | 优先取最近一次 artifact；必要时用标题/序号澄清 |
| 历史旧消息兜底解析依赖文本格式 | 工具文案变化可能影响解析 | 新数据以结构化 artifact 为准，旧兜底只做兼容 |

---

## 16. 涉及模块清单

**后端**
- `backend/agent/intention.py` / `intention_lexicon.py` / `document_intent.py`
- `backend/agent/intent_resolver.py` / `intent_router.py`
- `backend/agent/harness/driver.py` / `telemetry.py`
- `backend/agent/tools/builtin/document_tools.py`
- `backend/agent/document_store.py`
- `backend/ooxml.py`
- `backend/routes/documents.py`
- `backend/agent_trace/compat.py`
- `backend/db/`（P1 产物索引表）

**前端**
- `frontend/api/sse.ts` / `frontend/api/agent.ts`
- `frontend/stores/agent.ts`
- `frontend/utils/document-artifacts.ts`
- `frontend/components/chat/MessageItem.vue`
- `frontend/components/chat/DocumentArtifacts.vue`
- `frontend/components/agent/AgentRunPanel.vue`
- 预览/产物列表组件（P1）

**测试**
- `backend/tests/test_document_intent.py`
- `backend/tests/test_office_documents.py`
- `frontend/utils/document-artifacts.test.ts`
- `frontend/components/agent/route-strategy-badge.test.ts`
- `frontend/stores/agent.test.ts`
- 新增 P1 产物索引/更新/预览相关测试
