# cKunAgentSSH

[简体中文](README.md) · [English](README.en.md)

SSH 智能运维终端，将连接管理、远程 / 本地终端、SFTP、Docker、Git、实时监控、定时任务、SSH 隧道、运维审计与 AI Agent 集中在一个 IDE 风格的桌面工作区。AI 可沿同一套主机连接执行运维操作，并受审批与审计约束；内置 cKunBot 个人机器人（人格化陪聊），与运维 Agent 共用模型配置与记忆底座但彼此隔离。

**前端**：Electron + Vue 3 + TypeScript　**AI 后端**：Python FastAPI　**发布目标**：Windows x64

[功能](#功能) · [技术栈](#技术栈) · [架构](#架构) · [项目结构与工程约定](#项目结构与工程约定) · [快速开始](#快速开始) · [打包与发布](#打包与发布) · [日志与排障](#日志与排障) · [接入网关](#接入网关)

## 功能

标题栏提供 11 个功能入口与设置页，作为应用全部能力的统一入口。

| 入口 | 页面 | 快捷键 | 说明 |
| --- | --- | --- | --- |
| AI | 首页任务台 | `Ctrl+Shift+B` | Agent 运行、审批与轨迹；徽章提示待审批 / 运行中 / 未读 |
| Docker | 远程 Docker | `Ctrl+Shift+6` | 容器、镜像、卷、网络 |
| K8s | K8s 集群 | `Ctrl+Shift+0` | 经 kubectl 查看 Pod / 工作负载 / 服务 / 节点 / 事件与扩缩容；依附远程 SSH 会话 |
| Git | Git 工具 | `Ctrl+Shift+7` | GitHub 加速与仓库管理 |
| SFTP | 文件传输 | `Ctrl+Shift+2` | 双栏文件管理与断点续传 |
| 终端 | 远程管理 | `Ctrl+Shift+1` | 远程 / 本地多标签终端 |
| 监控 | 监控仪表盘 | `Ctrl+Shift+3` | 主机与 GPU 指标 |
| 定时 | 定时任务 | `Ctrl+Shift+4` | 运维 / 日常双类型计划任务与失败诊断 |
| 隧道 | SSH 隧道 | `Ctrl+Shift+5` | TCP / SOCKS5 / Dynamic 转发 |
| 轨迹 | 运维轨迹 | `Ctrl+Shift+8` | 变更与 Agent 运行记录 |
| Bot | cKunBot 个人机器人 | `Ctrl+Shift+9` | 人格化陪聊、人格编辑、多渠道接入 |
| 知识库 | 知识库 | `Ctrl+Shift+K` | 知识库与知识图谱：文档入库、检索溯源、实体关系、多视角标注 |
| 设置 | 设置 | `Ctrl+,` | 模型、对话、外观、技能、Agent、记忆、运维 |

### AI 能力

应用内没有独立的「聊天模式」。任务台的对话与执行统一进入 Agent 运行端点（`POST /agent/run`，SSE），由后端完成意图判定、上下文装配、工具调用、审批与审计；结构化、提交信息、命令预测等辅助能力走各自的无状态轻量端点。

**任务台与运行过程**

- 任务台是 AI 的唯一对话界面：输入区承载目标主机、技能、文本附件与模型选择，输入区上方挂着结构化 goal/plan 进度面板（批准、重置、放弃）；运行中发送键变为停止键，草稿保留。
- 顶栏 AI 图标与 `Ctrl+Shift+B` 可在任意页面往返任务台；徽章按「待审批 > 运行中 > 未读」分级提示。
- 执行过程不刷屏：审批与澄清集中在输入框上方；常规运行状态与工具调用明细不在消息流展开，统一由运维轨迹页按 `run_id` 回放。消息流末尾的运行通知区只保留任务规划、警告、人工求助与错误。
- 支持思考链展示、Markdown 流式渲染、复制与会话历史；长会话分批渲染，避免一次性挂载全部消息。
- SSE 心跳与停顿检测并行：后端每 15 秒发送心跳，连续 90 秒收不到字节即判定连接停滞，不会把半截响应当作完成。

**Harness 与执行循环**

- ReAct 决策循环由 Harness 驱动，拦截器链覆盖技能注入、文件系统保护、循环检测、权限门、审计、动态步数预算、成本与墙钟熔断、置信度、反思与复盘、澄清、计划纪律。
- 步数预算按任务复杂度动态分配；临近上限时提示收敛，最后一次迭代物理禁用工具，避免「假完成」；结束前执行完成度校验与目标自检。
- 运行前只读探测目标机发行版、init、包管理器与登录身份，写入主机画像；任务性质（只读 / 可能变更）作为通用元数据前置注入，运维方法论随运维专家身份段全文注入。
- 运行结束或失败后触发反思；策略引擎依据近期完成度、效率、鲁棒性与成本演化迭代上限、温度与思考开关，并设边界防止震荡。后台心跳每 5 分钟对账记忆、修剪衰减，并将重复失败模式沉淀为经验候选。

**工具与远程执行**

- 35 个内置工具，覆盖 Shell 执行、联网检索、待办、技能加载、子 Agent、主机与进程观测、多会话巡检、服务管理、定时任务、日志读取与清理、远程文件读写编辑检索、图片查看、后台任务、记忆自编辑、Runbook 经验库、回滚快照还原与 Spec/Plan/Goal 文档落盘。
- 工具按风险等级（安全 / 中等 / 危险）标注，可在设置中按风险组启停。
- Agent 的远程操作经 WebSocket 反向通道 `/ws/bridge` 回到 Electron 主进程，再由 ssh2 执行；通道断开时 fail-closed，在途请求不重发。
- 权限与交付分离：权限卡决定「能不能执行」，交付卡决定「是否写入可见终端」，两者都只在审批坞出现。

**记忆系统**

- 混合检索：SQLite FTS5 的 BM25 与向量 KNN 经 RRF 融合；写入时按语义相似度去重，召回受注入预算约束。
- 常驻画像块保存用户偏好、Agent 规则与逐主机画像；主机画像来自只读探测并定期刷新。
- 记忆写入走后台任务队列，由 Reconciler 统一裁决新增、更新、删除或忽略；支持审计、历史回滚与长期未命中衰减。
- 设置页可浏览、检索、置顶、编辑、失效记忆，查看对账任务与画像块历史；排障经验可以 Runbook 形式沉淀并检索。

**权限与审批**

- 审批模式分「危险操作逐条确认」与「模型代判，拿不准仍弹卡」；审批坞按澄清、权限、终端交付的顺序排队。低风险且非生产环境的权限批次可一键全部批准，危险操作、生产环境与风险未知项必须逐条确认。
- 审批卡展示风险等级、目标主机、环境、完整命令、中文后果说明（模型生成时标注仅供参考）与写入 diff；操作分为允许本次、本会话允许、始终允许、拒绝。危险操作不提供「本会话允许」，只能单次授权或永久登记；显式拒绝在该轮运行内优先于任何缓存。
- 授权按主机限域：在测试机登记的命令不会自动在生产机免审。永久授权支持 TTL；「允许本次」严格绑定当前 `run_id`，不会泄漏给后续运行。
- 生产环境的危险操作在交互式会话中照常弹卡逐条确认，但只提供「允许本次」与「始终允许」，点「始终允许」才写入 allowlist，且不适用模型代判；无人值守运行（定时任务、无头执行、剧本）无法弹卡，只认预先登记的 allowlist。审批超时后待办保留且不会静默放行，批准后 AI 仍需重新发起同一命令。
- 结构化为任务补入写步骤时，自动审批会回退为逐条确认。

**目标 / 计划、澄清与结构化**

- 结构化 goal/plan 按会话落库（SQLite 三表）：模型用 `goal_propose` 提目标草案、`plan_propose` 提步骤计划，用户在进度面板批准 / 重置 / 放弃 —— 模型侧没有批准入口，`approved_by` 恒为用户。会话存在等待批准 / 已批准 / 执行中的计划时，本次 run 由服务端强制只读档（`permission_mode=plan`，不信任前端），写操作在审批之前即被硬性拦截。
- 意图不足时弹出多步澄清卡片，支持选项、自定义输入与跳过，避免带着错误假设执行；生产环境与非交互运行不触发澄清向导。
- 长指令可在发送前做一次结构化：不使用工具，只将原文拆解为明确步骤并补全运维字段，标注原文、推断、补全与新增内容；草稿绑定当前目标主机。采用与回退都由用户显式裁决，结构化失败不影响原草稿发送。

**模型管理**

- 支持本地 vLLM 与 OpenAI 兼容端点：DeepSeek、OpenAI、Qwen、Kimi、GLM、Xiaomi、Anthropic。
- 可测试连通性与延迟，分别设置全局默认与 SSH 场景默认；对话内可临时切换模型。缺少默认模型时后端会明确拒绝运行，而不是静默换用其他模型。
- 模型可配置上下文与输出上限、思考预算，并标记思考、视觉、工具调用能力；端点拒绝工具调用时自动降级为无工具模式。

**后处理与技能**

- 单轮对话结束后可自动生成会话标题、提取记忆、沉淀技能；技能生成每 3 轮触发一次且有数量上限，全部可在设置中关闭。
- 支持按触发词自动匹配已启用技能；内置 `linux-ops-triage`、`nginx-service-diagnose`、`ops-change-safety` 三套运维技能。

**专家与通用身份**

- 默认身份是通用 AI 助手；运维、研究、文案是可选专家包，领域不硬编码、可增删。
- 四个内置专家：通用（general，全继承默认）、运维专家（general_ops，运维角色 + 变更/只读方法论 + 运维工具纪律）、研究（research）、文案（copywriting）。研究与文案收紧到无执行工具、无插件、记忆限 global。
- 专家只能收紧不能放宽：工具/技能求交、权限取更严格者、迭代取 min、记忆 scope 只收缩；配置损坏 fail-closed。
- 未选专家时检测到运维信号（运维动作或运维名词）会在输入区上方弹非阻塞建议 chip，可「切换并重跑」或「忽略」；不静默切换。
- 无人值守：剧本（runbook）固定走运维专家；定时任务可绑专家，存量任务迁移时绑运维专家、新建默认通用。

**跨页面 AI 入口**

- **终端选区**：选中内容后点击悬浮按钮，将选区连同工作目录与最近命令预填到任务台。
- **批量命令**：多机执行前调用安全分类，判定失败按危险处理；结果并排对比后可送入任务台分析。
- **告警触发**：监控指标连续越限（阈值规则可配、按主机开关）自动发起带完整治理的诊断 run——审批、审计与成本熔断照常生效，结果落任务台会话；同异常带冷却期防风暴。
- **定时任务**：失败记录可一键预填 AI 诊断；巡检任务按约定输出 `[巡检结论]`，异常时写入记忆并按配置推送 webhook。
- **Git**：按选中文件的 diff 生成提交信息，失败时回退规则草稿。
- **命令预测**：Tab 补全可接入模型预测，默认关闭，可在外观设置中开启。

**审计与轨迹**

- Agent 的每次工具调用、审批与授权写入 SHA-256 哈希链，支持完整性校验、CSV 导出与归档。
- 运维轨迹按 `run_id` 归集主机、命令、退出码、结论与完整执行链；消息上的「轨迹」可直接定位到对应记录。
- 收尾时留有回滚快照的运行可在轨迹页一键回滚：以一次新的受治理运行执行反向操作（审批与审计照常），运行列表以「回滚」列标注可回滚项；生产环境回滚在交互式会话中照常弹卡确认。

### cKunBot 个人机器人

标题栏「Bot」入口（`Ctrl+Shift+9`）打开的虚拟陪伴角色子系统，与运维 Agent 完全隔离：它不执行命令、不调用工具，只在聊天里做一个有性格、有记性、有分寸的「人」。术语口径见 [CONTEXT.md](CONTEXT.md)，实现见 `backend/bot/` 与 `backend/routes/bot*.py`。

**人格与表达**

- **人格编辑器**：性格 / 背景 / 喜好雷区 / 记忆设定 / 互动示例 / 进阶玩法六个自由分区 + 头像、开场白、绑定模型；档位控件取值由服务端字典下发，前端不手抄文案。
- **默认人格**：内置人格在列表置顶、作为新渠道的兜底归属，并禁止删除；界面上以「默认」标记区分。
- **回复风格与思考开关**：人格级设定简洁 / 适中 / 长文三档与是否展示思考过程，风格档位随关系状态轴自动降档；本地会话在气泡上方提供可折叠的思考过程块，QQ 通道只取最终纯文本。
- **图片输入**：本地会话可随消息发送图片（单条最多 4 张），由多模态模型直接识图；历史消息以缩略图回显并可放大查看，QQ 通道维持纯文本。
- **头像体系**：服务端头像画廊与统一选择器，支持自定义用户头像与 QQ 会话的本地显示名 / 头像；未设置时以淡色首字占位。
- **表达 DNA**：句子长短、语气词、标点习惯、emoji、颜文字、表情包六个离散档 + 口头禅与自定义禁用词，把「说话方式」从形容词编译成可执行约束；输出侧再过一遍去 AI 味清洗。
- **表情包**：模型用独占一条的 `[表情:开心]` 标记「另发一张图」，内置两套「鲸鱼娘」——无字版 8 张（开心 / 害羞 / 无语 / 加油 / 委屈 / 困了 / 生气 / 喜欢）与梗短句版 8 张（好耶 / 诶嘿 / 服了 / 冲鸭 / 呜呜 / 困困 / 哼 / 贴贴），人格编辑器里按包分 tab 预览。本地气泡直接渲染图片；QQ 走富媒体上传后发送，微信仅在配置了公网回调地址时发图片 URL，发不出就回落同义颜文字。
- **诚实宪章**：不可编辑的 7 条底线（不谄媚、不编造记忆、不假装有身体、不执行命令等）永远压在提示词末尾并声明最高优先级；人格文本在保存时即拒绝覆盖类注入。

**关系与状态（0 次额外模型调用）**

- **关系阶段**：陌生 → 熟悉 → 亲近 → 默契，由只增不减的 score 按升温速度（慢热 / 正常 / 自来熟）缩放阈值推导，读时按半衰期衰减；UI 进度条与提示词同源，全项目只有一个阶段口径。
- **状态轴**：信任 / 亲密度 / 疙瘩 / 新鲜感 / 情绪 / 精力 / 耐心七轴，由「事件 → 增量」确定性推导（可重放、可单测），软饱和 + 事件冷却 + 向基线回归（精力带昼夜节律）；只喂档位词，不喂裸数字。
- **在场感**：hesitate（欲言又止）/ relief（别扭但在缓和）/ eager（兴冲冲）三种节奏由状态层推导，前端演出对应的打字动画与气泡投递节奏。

**记忆（保守衰减 + 自进化）**

- 11 类事实正则抽取（称呼 / 居住 / 生日 / 忌口 / 厌恶 / 喜好 / 职业 / 宠物 / 家人 / 习惯 / 计划），敏感信息整条不抽，用户可说「别记 / 忘掉 X」；覆盖类注入不得借抽取成为事实。
- 召回 = FTS + 单字重合 + 向量融合，三重注入门控（硬命中 / 情境门 / 旧事钩子）+ 7 天防复读；**被注入即回暖**，长期没被想起的按半衰期降权（地板 0.1，不删除），每人格 200 条硬上限、超限才按「最低热度 + 最旧」淘汰并留审计行——记忆在后台心跳里每轮维护一个人格，聊天热路径零阻塞。**群会话只召回这个群里落下过的事实**（候选池按来源会话筛），私聊里说的生日不会从她的群里冒出来；本地与单聊不筛，个人场景下「她记得你」是特性不是漏洞。

**主动性与多渠道**

- **主动性**：desire 由状态推导（关系不熟不打扰、话说一半最硬、有新鲜事想分享），四重抑制闸（最小间隔 / 静音窗 / 冷场指数冷却 / 每日配额）；开口内容由确定性选题器给出——上一轮喊累先问缓过来没有、近 3 天新记的事想分享、低概率翻一件旧事。
- **多渠道**：每个机器人独立线程与长连接（最多 8 个），QQ 已落地，平台差异收敛在 5 成员的 provider 协议里；凭据加密存储、接口永不回显；开机自动接回，单个失败不影响其余。回复按空行分条投递，条数用尽并回末条不吞字，多段消息携带递增 `msg_seq` 避免被平台去重丢弃。QQ 被动回复窗口发不出的「心里话」寄存 48h，等对方来消息时以「对了，」捎上。一个机器人同一时间绑一个人格，而人格在**每条入站消息到达时**才解析，所以在配置里换人格即时生效、不用断开重连；换完她在各群自动另起一条会话，旧会话留作可读，老人格也不再有权用这个账号主动开口。

### 知识库

标题栏「知识库」入口（`Ctrl+Shift+K`）打开的独立知识层：文档入库、检索溯源、知识图谱与角色视角。任务台 Agent 与 cKunBot 都只读同一份知识，两者互不调用（术语见 [CONTEXT.md](CONTEXT.md)）。知识落在独立的 `kb_*` 表里，**与 `memories` 零写入关系** —— 记忆会衰减、会被池修剪、会被「清空记忆」一次抹掉，而知识是长期资产，不交给那条回收逻辑。

**入库与切片**

- 四条来源：手动 Markdown、文件上传（文本 10MB / 二进制 20MB）、网页 URL 抓取、从历史会话抽取。
- 会话抽取只取 `user` / `assistant` 正文与成功工具调用的摘要，**思考过程（`reasoning`）一律不入库**，并过一遍 URL 与凭据脱敏。
- 网页抓取带 SSRF 防护（协议白名单 + 公网可路由判定 + 逐跳重定向校验）；正文优先 `trafilatura`，缺失时降级内置抽取。
- PDF / Word 的可选依赖缺失时**显式失败**并给出可执行的错误文案，绝不静默产出空文档。
- 切片按 Markdown 标题层级 → 段落 → 滑窗，标题路径本身成为检索特征与溯源锚；代码块整体保留 —— 切断命令等于知识失真。
- 向量化失败时 `embedding` 留空、仅 FTS 可检，**不造伪向量**。

**检索与溯源**

- 三路召回：FTS5 BM25、向量 KNN、图谱 1–2 跳邻居扩展；RRF 融合后按余弦下限与相对断层截尾，再按 token 预算裁剪。
- 图扩展种子匹配分两档：整串查询的 `norm_key` 等值优先，name / 别名的宽松 LIKE 兜底 —— 中文实体与 `nginx.conf` / `kube-system` 这类被切碎的标识符也能命中，别名查询（正文里没有的字样）只有图扩展一条通路能答。
- 每条命中带 `via`（`fts` / `vec` / `graph:1` / `graph:2`）与 `doc_id` / `heading` / 字符偏移，「查看出处」直接高亮原文区间 —— 这是知识相对记忆的核心增量，记忆只有一个来源字符串，做不到。
- 角色可见性在 SQL 层过滤（`visibility` + 角色白名单），不在 Python 侧后过滤：后过滤会让 `top_k` 缩水、RRF 排名失真。

**知识图谱**

- 混合抽取：确定性候选（词频 / PMI / 左右邻字熵 / 共现，零成本、可单测）先剪枝，再由 LLM 做实体归一化与关系判别；LLM 不可用时任务失败、候选停在 pending，**不硬写**。
- 消歧靠 `norm_key`（NFKC + 小写 + 去空白标点）唯一键做确定性合并，不调模型；相似实体只给合并建议，不自动合并。
- 合并与驳回一律写审计流水且**不物理删除**；全局实体 5000 / 关系 20000 硬上限，超限明确报错而不是静默丢弃。
- 图谱是手写 SVG 的力导向布局（零图库依赖、GPU 全禁），点击节点增量展开邻居；节点按角色着色，边粗细按关系权重。

**角色视角与画像（检索信号，知识库本身不做人格化）**

- **知识角色**是知识层的视角标注主体，独立于 cKunBot 的 `bot_personas`；「从人格复制」是一次性只读动作，运行时不建立依赖，所以零打通不被破坏。
- 视角标注不改变事实本身：文档记「谁说的」，实体记「站在什么视角」（角色 + 立场 + 权重，实体面板可直接写入与删除），图谱按角色过滤与着色 —— 库里始终一条事实、多条视角。
- 用户风格画像（用词 / 偏好 / 领域 / 风格）只作为检索与表达层的加权信号，由确定性统计增量更新，**全程 0 次 LLM**；后台 worker 按水位自调度（默认 5 分钟间隔，退避中的任务不重复入队），失败走指数退避且不拖垮消费循环；`pinned` 项永不衰减、不会被覆盖，每次变更留审计。

### 终端与文件

- **SSH 连接管理**：支持密码、私钥与 SSH Agent 认证；凭据经系统 safeStorage 加密后持久化，配置可导入导出。
- **远程终端**：ssh2 + xterm.js，支持 OSC 7 工作目录跟踪与 LS_COLORS。
- **本地终端**：node-pty 驱动 PowerShell、CMD、Git Bash 与 WSL。
- **SFTP**：断点续传、分块并发、心跳检测、错误分类；传输中心展示进度与历史，常用远端目录可保存为书签。
- **远程文件编辑**：内置 Monaco Editor，可直接编辑远端文件。
- **命令辅助**：Tab 键远程补全、历史命令模糊联想与执行次数徽标、自定义快捷命令栏。
- **多节点批量下发**：向多台活动会话并行执行命令，结果并排对比并高亮行级差异；生产环境或危险命令在执行前强制二次确认。
- **安全接入**：除直连外，可经自营 TLS 网关中转，支持 SPKI 证书固定、口令认证与失败限速锁定；网关为单文件、零依赖实现。

### 观测与自动化

- **监控仪表盘**：每 5 秒采集 CPU、内存、负载、磁盘、进程 TOP、监听端口与 GPU；提供趋势图。连续失败后自动转入后台重试，连接恢复后继续。
- **GPU 面板**：nvitop 风格逐卡视图，展示算力、显存、温度、功耗与进程，并标注占卡不干活、IO 等待、SWAP 已满等异常状态。
- **定时任务**：运维与日常双类型分区管理，日常任务内置每日摘要、周报素材与文件归档模板；倒计时、历史耗时与失败记录，执行历史以 Markdown 渲染并折叠展示、失败行默认展开；可由 Agent 执行巡检。
- **运维剧本**：结构化步骤（命令 + 说明，≤20 步）一键执行；每步一次无头运行并以标记行确定性判读，被拦截或失败即停并自动转 AI 诊断，执行历史与审计留痕。
- **SSH 隧道**：TCP 端口转发、SOCKS5 代理与 Dynamic 转发；规则持久化、状态机管理、端口冲突预检，隧道使用独立连接，不依赖终端会话。
- **Docker 管理**：通过远程 SSH 会话管理容器、镜像、卷与网络；支持容器详情、实时 stats、日志、镜像导出与加载、未用镜像清理与镜像拉取，危险操作二次确认并审计。
- **GitHub 加速**：镜像测速与收敛、hosts 精确写入与还原、自检与失效巡检。
- **Git 仓库管理**：双栏工作台，左侧按状态分组，右侧提供变更、分支与提交图谱；支持本地及远程仓库总览、批量获取、`pull --ff-only`、分支切换、按文件勾选提交、提交并推送、推送与打开终端；写操作确认后计入审计。
- **Git 三仓同步**：主仓 + 只读镜像（GitCode/Gitee/GitHub）的一致性巡检；逐远端 `ls-remote` 只比对 SHA 不下载对象，端点分一致/落后/分叉/探测失败四态；落后可快进补齐（`push --follow-tags`，逐家回报非原子），分叉只提供 `--ff-only` 合并、绝不强推；主仓可切换并持久化到注册表（version 2）。

### 体验与工程

- **键盘优先**：命令面板（`Ctrl+Shift+P`）、页面直达（`Ctrl+Shift+1..9`）与终端标签快捷键。
- **外观体系**：9 档主题 × 10 套强调色，支持渐变模式与方向配置。
- **Markdown 渲染管道**：消息与执行历史统一经 marked + highlight.js + DOMPurify 渲染；highlight.js 按需引入精选语言控制包体，已标注但未注册的语言按纯文本渲染，渲染失败降级为净化纯文本。
- **CI 门禁**：后端 pytest、后端 lint（ruff `F,E9`）、前端类型检查、前端单测、electron-vite 构建与网关字节漂移自检；完整顺序见下方「常用命令」。

## 技术栈

### 桌面端

| 层 | 技术 | 用途 |
| --- | --- | --- |
| 桌面框架 | Electron 35 | 桌面应用壳 |
| 前端 | Vue 3 + Vite 6 | 渲染进程 SPA |
| 状态管理 | Pinia | 全局状态与会话管理 |
| 代码编辑器 | Monaco Editor | 远程文件编辑 |
| 终端 | xterm.js + node-pty | 本地终端 |
| Markdown 渲染 | marked + highlight.js + DOMPurify | 消息流与执行历史渲染 |
| SSH | ssh2 | 远程终端、SFTP、隧道 |
| 构建 | electron-vite | 主进程 / 预加载 / 渲染进程构建 |
| 打包 | electron-builder | Windows dir 产物与 tar.gz 分发 |

### 后端

| 层 | 技术 | 用途 |
| --- | --- | --- |
| 框架 | Python 3.11+ / FastAPI | Agent 运行、记忆与模型管理 |
| ASGI | uvicorn | 运行 FastAPI |
| Agent 编排 | 自研 Harness | ReAct 循环、拦截器链、审批与工具执行 |
| LLM 客户端 | openai SDK | OpenAI 兼容协议（vLLM / Ollama / OpenAI 等） |
| 存储 | SQLite | 会话、记忆（FTS5 + 向量）、知识库与图谱（`kb_*`）、技能与审计 |

### 已知事项

- `backend/requirements.txt` 将 `openai` 约束在 `>=1.30.0,<2.0`：CI 与内嵌运行时装 1.x，开发机可能装 2.x。`backend/tests/test_ai_loop_core_regression.py` 把 `AsyncOpenAI` 换成假客户端，2.x 的真实接口面没有被测到；需拿真实 LLM 端点验证后，再决定放宽上限还是锁定开发环境。
- npm 审计要显式走官方源：仓库没有 `.npmrc`，用户级 registry 若指向未实现 `/-/npm/v1/security/*` 的镜像，`npm audit` 会返回 404；用 `npm audit --registry=https://registry.npmjs.org` 复现。发布面只有 `node-pty` 与 `ssh2`；dev 工具链升级单独安排，因为任何 `npm install` 都会触发 `scripts/rebuild-native.cjs` 的原生重编。

## 架构

```
┌──────────────────────────── Electron ────────────────────────────┐
│  Renderer (Vue 3)                 Main (Node.js)                 │
│  任务台 / 终端 / 编辑器            node-pty / ssh2 / BackendManager │
│  xterm.js / Pinia                        ▲                       │
│         │ HTTP / SSE                     │ WS /ws/bridge          │
└─────────┼────────────────────────────────┼───────────────────────┘
          ▼                                │
   Python FastAPI 后端 ────────────────────┘
   • Agent 运行（SSE，/agent/run）
   • Harness / 工具 / 审批
   • 记忆与审计（SQLite）
   • 模型配置与路由
          │
          ▼
   OpenAI 兼容 LLM 服务
```

**三条数据流：**

- **AI 运行**：Renderer → HTTP / SSE → Python FastAPI；对话与执行统一走 `/agent/run`，结构化、提交信息、命令预测等辅助能力走专用端点。
- **终端 / SSH / SFTP / 隧道**：Renderer → Electron IPC → node-pty / ssh2，不经过 Python。
- **Agent 远程执行**：Python 后端 → WebSocket 反向通道 `/ws/bridge` → Electron 主进程 → ssh2。通道断开时 fail-closed，在途请求不重发。

### 启动关键路径

后端与主进程都把重依赖延迟到首次使用：`openai` / `botpy` / `cryptography` 不出现在 `import main` 的导入图里，主进程的 node-pty `.node` 与 ssh2 由 `loadPty()` / `loadSsh2()` 按需加载。把它们写回模块级 import，单测与 typecheck 都不会变红，只有 `backend/tests/test_startup_critical_path.py` 会拦下 —— 这条不变量由该守卫单独守住。

## 项目结构与工程约定

```
cKunAgentSSH/
├── electron/              # 主进程：窗口、IPC、SSH/SFTP/PTY/隧道、后端与网关管理
├── src/                   # 渲染进程：页面、组件、composables、Pinia store、API
├── shared/                # 主进程 / 渲染进程 / 网关共享的纯逻辑与协议
├── backend/               # Python FastAPI：Agent、记忆、工具、路由与测试
│   ├── agent/             # Harness、记忆、工具、意图识别、反思演化、桥接转发
│   ├── routes/            # HTTP 路由（agent / chat / settings / skills / … / bot 系列）
│   └── tests/             # pytest 测试
├── gateway/               # TLS 接入网关（单文件、零依赖、独立部署）
├── scripts/               # dev / package / clean / ci-check / rebuild-native / prepare-runtime / deploy
├── resources/             # 应用与托盘图标
├── docs/                  # 设计与实施 spec（结构重构方案；不进发行包）
├── designs/               # UI 概念稿（本地产物，已被 .gitignore 忽略）
├── runtime/               # 内嵌 Python 运行时（本地制备，已被 .gitignore 忽略）
├── electron.vite.config.ts
├── electron-builder.yml
└── package.json
```

**目录职责边界**：`electron/`、`src/`、`shared/`、`backend/`、`gateway/`、`scripts/`、`resources/` 属构建与运行链路，目录名被配置、CI 与运行时路径硬编码引用（例如 `shared/` 有近百处跨层 import），不要随意重命名；`docs/`、`designs/` 是文档与概念稿，不进发行包；`runtime/`、`out/`、`dist/`、`node_modules/` 是可再生的本地产物。测试与守卫脚本刻意与被测文件同目录，由 `vitest.config.ts` 的 glob 收集，`src/styles/` 里的 `.ts` 即 CSS 守卫工具与测试，不是样式文件。前端视觉与组件硬规则见 [DESIGN.md](DESIGN.md)，术语口径见 [CONTEXT.md](CONTEXT.md)。结构重构方案见 [docs/structure-refactor-plan.md](docs/structure-refactor-plan.md)。

**命名与格式约定**（描述已落地的规则；存量不一致处不批量改名，新代码按此执行）：

| 对象 | 约定 | 示例 |
| --- | --- | --- |
| 目录 / TS 文件 | kebab-case | `electron/managers/backend-manager.ts`、`src/utils/transfer-conflict.ts` |
| Vue 组件文件 | PascalCase | `ConnectionModal.vue`、`K8sView.vue` |
| composable | `useXxx.ts` / `useXxx()`（该目录的既定特例） | `useSshNavigation.ts` |
| `src/stores/` 与 store id | kebab-case（新代码） | `server-monitor`、`ssh-ai` |
| Python 模块 / 函数 | snake_case | `bridge_relay.py`、`init_db()` |
| Python 类 / 常量 | PascalCase / UPPER_SNAKE | `ChannelRuntime`、`ALLOWLIST_PATH` |
| 前端测试 | 与被测文件同目录，`*.test.ts` | `src/utils/think-scrubber.test.ts` |
| 后端测试 | `test_<域>_<守卫什么>.py`，名字不写轮次或工单号 | `test_startup_critical_path.py` |
| 编码 / 缩进 | UTF-8；TS / Vue / JSON 2 空格，Python 4 空格 | 见 [.editorconfig](.editorconfig) |
| 行尾 | 新文件与新增内容用 LF；存量 CRLF / LF 混合，不做一次性转换 | 见 [.editorconfig](.editorconfig) |

**验证**：`npm run ci` 是本地完整门禁，依次跑后端 pytest、ruff `F,E9`、vue-tsc、vitest、electron-vite build 与网关字节漂移自检；`scripts/ci-check.sh` 与 `.github/workflows/ci.yml` 同源。改功能、命令或架构时，中英两份 README 必须逐节同步（见 [CONTEXT.md](CONTEXT.md)）。

## 快速开始

### 环境要求

- Node.js 20+
- Python 3.11+
- 可访问的 OpenAI 兼容 LLM 服务（vLLM / Ollama / OpenAI 等）

### 安装与启动

```bash
npm install
pip install -r backend/requirements.txt
npm run dev
```

后端测试依赖另行安装：

```bash
pip install -r backend/requirements-dev.txt
```

### 模型配置

首次启动不预填任何模型，请在 **设置 → 模型** 中添加端点并指定默认模型；未指定时 Agent 运行会被明确拒绝。

开发者或演示环境可在 `backend/.env` 中开启首启自动探测：

```bash
# 必填：首启探测（替换为你的 LLM 服务地址，勿在此处填写真实内网地址）
VLLM_BASE_URL=http://your-llm-host:9030/v1
# 可选：思考模型
VLLM_THINKING_URL=http://your-llm-host:9031/v1
# 可选：API Key
VLLM_API_KEY=EMPTY
```

### 常用命令

| 命令 | 说明 |
| --- | --- |
| `npm run dev` | 开发模式（Vite HMR + Electron） |
| `npm run dev:web` | 开发模式并监听 `0.0.0.0`（POSIX：`dev:web:unix`） |
| `npm run dev:backend` | 单独启动后端，默认监听 `0.0.0.0`；仅本机使用可追加 `-- --host 127.0.0.1` |
| `npm run prepare:runtime` | 制备内嵌 Python 运行时（下载 CPython + 装后端依赖到 `runtime/`） |
| `npm run build` | 构建生产版本 |
| `npm run typecheck` | 前端类型检查 |
| `npm test` | 前端单测（vitest） |
| `npm run test:backend` | 后端单测（pytest） |
| `npm run lint:backend` | 后端 lint 闸门（ruff `F,E9`：未用导入/未定义名/语法错；宽规则集存量告警不在门禁内，见 `backend/ruff.toml`） |
| `npm run ci` | 本地完整门禁，与 CI 检查项一致 |
| `npm run package` | 打包 Windows 产物与 tar.gz |
| `npm run clean` | 清理打包产物、中间配置与测试/lint 缓存 |
| `npm run preview` | 预览构建结果 |

## 打包与发布

```bash
npm run package
```

打包流程：

1. `electron-vite build` 生成 `out/`。
2. electron-builder 生成解包目录 `dist/win-unpacked/`。
3. `scripts/package.js` 压缩为 `dist/ckunagentssh-<version>-win32-x64.tar.gz`。

发布形态为 **tar.gz 解包直发**，不提供安装器。桌面与开始菜单快捷方式由应用首次启动时创建；解包目录移动后，应用按 exe 指纹自动重建失效快捷方式。

**内嵌 Python 运行时**：`npm run package` 默认要求仓库根目录存在 `runtime/`（Windows 为 `runtime/python.exe`，POSIX 为 `runtime/bin/python3`），并将其打入 `resources/python-runtime/`。缺少运行时时打包会失败；仅验证流水线时可使用 `npm run package -- --allow-missing-runtime`。`runtime/` 已被 `.gitignore` 忽略，需本地或 CI 准备。

本地制备只需一条命令：

```bash
npm run prepare:runtime
```

它从 python-build-standalone 取 `install_only_stripped` 的可重定位 CPython、解压到 `runtime/`，按 `backend/requirements.lock` 安装依赖（锁文件不存在时回退到区间版 `backend/requirements.txt`），并把 site-packages 字节码预编译成 `checked-hash`（否则 electron-builder 拷贝重写 mtime 会让 `.pyc` 整批失效，目标机首启重新编译）。CI 的 `Prepare embedded Python runtime` 一步调的就是同一个脚本，本地与流水线不会出现两套口径。重复执行是幂等的：解释器已在则只重跑依赖与字节码，`-- -Force` 才会重新下载解压。

GitHub 直连不稳（典型报错 `curl: (56) schannel: server closed abruptly`）时有两种走法：`npm run prepare:runtime -- -AssetUrl <镜像或代理地址>`，或先自己拿到资产再 `npm run prepare:runtime -- -Archive <本地 tar.gz>`。下载走 `curl -C -`，失败后直接重跑会接着续传。国内装的依赖可用 `PIP_INDEX_URL` 指向镜像。

其他说明：

- 图标：应用图标为 `resources/icon.png`；托盘优先使用 `resources/icon-tray.png`，缺失时回退整图。
- 代码签名：当前未配置证书。

## 日志与排障

日志位于 Electron `userData` 目录：

| 文件 | 内容 | 格式与轮转 |
| --- | --- | --- |
| `main.log` | 主进程及转发的渲染层 console | `[HH:MM:SS.mmm] [LEVEL] 消息`；单文件 5 MB，保留 `.1` / `.2` 共 3 份 |
| `electron-bridge.log` | Bridge 通道与远程命令执行错误 | ISO 时间戳；单文件 1 MB，超限轮转为 `.old` |

- Python 后端日志格式为 `%(asctime)s %(levelname)-7s %(name)s: %(message)s`，时间格式 `%H:%M:%S`，默认级别 `warning`；uvicorn 访问日志已关闭，避免健康检查刷屏。
- 开发期直接跑后端（`cd backend && python main.py`）时，`qq-botpy` 会按自己的配置在 `backend/` 下写 `botpy.log`，并按天轮转成 `botpy.log.<YYYY-MM-DD>`。这些是本地运行产物，已由 `.gitignore` 的 `*.log` 与 `*.log.[0-9-]*` 规则覆盖，不会进版本库。
- Python 后端日志出口会脱敏口令等敏感字段。`userData` 不可写时，主进程落盘静默停用，不影响应用运行。

## 接入网关

网关用于内网自建中转，独立于 Electron 打包链：

```bash
node gateway/hillgw.mjs --config gw.json    # 启动
node gateway/hillgw.mjs --hash <口令>        # 生成配置中的 passwordSha256
node gateway/hillgw.mjs --selftest          # 帧编解码与策略匹配自检
```

服务端证书与私钥由运维提供；客户端通过 SPKI 指纹固定校验服务端身份。

## License

[MIT](LICENSE)
