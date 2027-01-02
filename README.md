# cKunAgentSSH

[简体中文](README.md) · [English](README.en.md)

SSH 智能运维终端，将连接管理、终端、SFTP、Docker、Git、实时监控、定时任务、SSH 隧道、运维审计与 AI Agent 集中在一个桌面工作区。AI 可沿同一套主机连接执行运维操作，并受审批与审计约束；支持经同意流安装本地 MCP 插件扩展工具能力，同样受审批与审计约束；内置 cKunBot 个人机器人，与运维 Agent 共用模型配置和记忆底座但彼此隔离。

**前端**：Electron + Vue 3 + TypeScript　**AI 后端**：Python FastAPI　**发布目标**：Windows x64

## 功能

| 入口 | 页面 | 说明 |
| --- | --- | --- |
| AI | 首页任务台 | Agent 运行、审批与轨迹 |
| Docker | 远程 Docker | 容器、镜像、卷、网络 |
| K8s | K8s 集群 | 经 kubectl 查看工作负载、服务与节点；按资源类型并行取数，当前页签优先加载 |
| Git | Git 工具 | GitHub 加速、仓库管理与三仓同步 |
| SFTP | 文件传输 | 双栏文件管理、断点续传、Monaco 远程编辑；权限不足可弹窗诊断并 sudo 提权写入 |
| 终端 | 远程管理 | 远程 / 本地多标签终端 |
| 监控 | 监控仪表盘 | 主机与 GPU 指标 |
| 定时 | 定时任务 | 运维 / 日常计划任务与失败诊断 |
| 隧道 | SSH 隧道 | TCP / SOCKS5 / Dynamic 转发 |
| 轨迹 | 运维轨迹 | 变更与 Agent 运行记录 |
| Bot | cKunBot 个人机器人 | 人格化陪聊、人格编辑、多渠道接入 |
| 知识 / 图谱 | 知识库、知识图谱 | 文档入库、检索溯源、实体关系；图谱为单页工作台（星表 / 画布 / 检视列），支持星河 / 星图 / 平面 / 径向树 / 同心圆五档投影 |
| 设置 | 设置 | 模型、对话、外观、技能、Agent、记忆、运维 |

### AI 能力

- **任务台**：对话与执行统一进入 `POST /agent/run`（SSE）；支持目标主机、技能、附件、模型选择，以及 Goal 与统一动态计划（Plan）进度面板。
- **执行循环**：Harness 驱动 ReAct 循环，包含技能注入、文件保护、循环检测、权限门、审计、预算熔断、澄清与计划纪律等拦截器。
- **工具与远程执行**：内置运维、文件、检索、记忆、定时、Runbook 等工具，按风险分级启停；远程操作经 `/ws/bridge` 回到 Electron 主进程执行，断线 fail-closed。
- **审批与审计**：审批卡按风险等级、目标主机与环境决定放行；授权按主机限域并支持 TTL；工具调用、审批与授权写入哈希审计链。
- **记忆与技能**：SQLite FTS5 + 向量混合检索、主机画像、后台对账与衰减；支持技能自动匹配与专家配置包（只能收紧不能放宽）。
- **MCP 插件**：设置 → 插件支持从本地安装 stdio MCP server，按「验证工具清单 → 确认启用 → 逐项只读确认」同意流生效；插件工具在本机执行，与远程 SSH 命令边界独立，每次调用仍走审批与审计，不提供「始终允许」。仓库 `local_plugins/ops_expert/` 提供只读运维诊断插件样例。
- **cKunBot**：独立人格、表达风格、关系状态与长期记忆，支持本地会话与 QQ 等多渠道接入。
- **知识库与图谱**：支持手动、上传、URL、历史会话四种入库来源；按 Markdown 结构切片，FTS / 向量 / 图谱三路召回并带溯源；知识图谱支持混合抽取、实体关系与星河（WebGL2）/ 平面 / 星图 / 径向树 / 同心圆五档视图，单页工作台内完成搜索、筛选、定位与检视。
- **运维能力**：SFTP、Monaco 远程编辑（权限不足时可诊断并用 sudo 提权写入）、批量命令、监控与 GPU 面板、定时任务、运维剧本、SSH 隧道、Docker / K8s、Git 仓库与三仓同步、多主题外观与命令面板。

### 使用说明

- **连接主机**：进入「远程管理」页点「新增连接」，支持 SSH / TLS 两种页签与密码 / 密钥认证；保存后即可在终端、SFTP、Docker、K8s 等页面选择这台主机。连接凭据由主进程保管，列表接口不返回明文。
- **配置模型**：首次启动不预填模型，到「设置 → 模型」添加 OpenAI 兼容端点并指定默认模型；Agent 与 cKunBot 共用这份配置但记忆互相隔离。
- **发起任务**：在首页任务台选择目标主机、技能、附件与模型后发送；涉及风险操作时按审批卡确认，运行结果与审计记录在「轨迹」页查看。
- **K8s 页**：远端主机需已安装 `kubectl` 且当前用户可读取 kubeconfig。列表按资源类型并行取数，当前页签优先加载、转圈只看当前页签；单条 kubectl 请求 12s、SSH exec 15s 超时。
- **SFTP 远程编辑**：保存时若远端报权限不足，会弹出诊断面板，可选调整权限或用 sudo 输入密码写入；密码只作为当次 `sudo -S` 的标准输入传给远端，不落盘、不进入日志。
- **知识图谱**：在「知识 / 图谱」页的同一工作台里切换星河（WebGL2）、星图、平面、径向树、同心圆五种投影，支持搜索、筛选、定位与实体检视；点笔记节点可查看信息并显式展开实体到图。
- **MCP 插件**：「设置 → 插件 → 从本地安装」选择插件的 `server.py` 并配置本机 Python 解释器（需安装 `mcp>=2.0,<3.0`）；按页面提示依次验证工具清单、确认启用、逐项确认只读后再打开启用开关。
- **快捷键与命令面板**：`Ctrl+Shift+P` 打开命令面板，`Ctrl+Shift+B` 回首页任务台，`Ctrl+Shift+W` 关闭当前终端会话；`Ctrl+Tab` 按住 Ctrl 连点切换最近终端会话，`Ctrl+1..9` 直选终端会话；`Ctrl+Shift+1..9 / 0` 依次切换远程管理、SFTP、监控、定时、隧道、Docker、Git、轨迹、Bot、K8s，`Ctrl+Shift+K` 知识库、`Ctrl+Shift+G` 知识图谱、`Ctrl+,` 设置。
- **启动体验**：窗口在真实界面就绪后才显示（无临时启动页）；dev 冷启动期间可能短暂看不到窗口，属预期行为，可查看 `main.log` 确认进度。

## 技术栈

### 桌面端

| 层 | 技术 | 用途 |
| --- | --- | --- |
| 桌面框架 | Electron 35 | 桌面应用壳 |
| 前端 | Vue 3 + Vite 6 | 渲染进程 SPA |
| 状态管理 | Pinia | 全局状态与会话管理 |
| 编辑器 / 终端 | Monaco Editor + xterm.js + node-pty | 远程编辑与本地终端 |
| SSH / 渲染 | ssh2 + marked + highlight.js + DOMPurify | 远程连接与消息渲染 |
| 构建与打包 | electron-vite + electron-builder | 构建与 Windows 分发 |

### 后端

| 层 | 技术 | 用途 |
| --- | --- | --- |
| 框架 | Python 3.11+ / FastAPI + uvicorn | Agent 运行、记忆与模型管理 |
| Agent 编排 | 自研 Harness | ReAct 循环、拦截器、审批与工具执行 |
| LLM 客户端 | openai SDK | OpenAI 兼容协议 |
| 存储 | SQLite | 会话、记忆、知识库与图谱、技能与审计 |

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
   • 知识库 / 模型配置
          │
          ▼
   OpenAI 兼容 LLM 服务
```

- **AI 运行**：Renderer → HTTP / SSE → FastAPI；辅助能力（结构化、提交信息、命令预测等）走独立无状态端点。
- **终端 / SSH / SFTP / 隧道**：Renderer → Electron IPC → node-pty / ssh2，不经过 Python。
- **Agent 远程执行**：Python → `/ws/bridge` → Electron 主进程 → ssh2。

## 项目结构与约定

```
cKunAgentSSH/
├── electron/              # 主进程：窗口、IPC、SSH/SFTP/PTY/隧道、后端与网关管理
├── frontend/             # 前端渲染进程：页面、组件、composables、Pinia store、API
├── shared/                # 跨进程共享的纯逻辑与协议
├── backend/               # FastAPI：Agent、记忆、工具、路由与 pytest 测试
├── gateway/               # TLS 接入网关（单文件、零依赖、独立部署）
├── scripts/               # dev / package / clean / ci-check 等脚本
├── resources/             # 应用与托盘图标
├── local_plugins/         # 本地 MCP 插件样例（ops_expert 只读运维诊断）
├── .github/workflows/     # CI 流水线（与 scripts/ci-check.sh 同一检查集）
├── docs/                  # 历史结构方案等文档，不进发行包
├── designs/               # 本地 UI 概念稿（已忽略）
└── runtime/               # 内嵌 Python 运行时（本地制备，已忽略）
```

目录职责与命名格式见 [AGENTS.md](AGENTS.md)；术语口径见 [CONTEXT.md](CONTEXT.md)；界面硬规则见 [DESIGN.md](DESIGN.md)。`electron/`、`frontend/`、`shared/`、`backend/`、`gateway/`、`scripts/`、`resources/` 被配置、CI 与运行时路径引用，不要随意重命名。

`backend/tests/_tmp/`（pytest 临时工作区）、`out/`（构建产物）、`__pycache__/` 等均为可再生的本地产物，已由 `.gitignore` 覆盖；其中测试被中断时可能残留 GB 级临时库，执行 `npm run clean` 会连同其他缓存一并清除，不会触碰 `node_modules/`、`backend/.venv/`、`designs/` 与 `runtime/`。

## 快速开始

环境要求：Node.js 20+、Python 3.11+、可访问的 OpenAI 兼容 LLM 服务。`npm install` 会触发 `postinstall` 重建 `node-pty` 等原生模块。

```bash
npm install
python -m pip install -r backend/requirements.txt
npm run dev
```

- Windows 上若 `python` 指向应用商店存根，可用虚拟环境并设置 `CKUN_PYTHON` 指向真实解释器（如 `backend/.venv/Scripts/python.exe`）；`scripts/py.mjs` 驱动的命令（`test:backend`、`lint:backend`、`warm:bytecode` 等）按此变量优先选解释器，而 `npm run dev:backend` 直接调用 `python`，需在虚拟环境中运行或确保真实解释器在 PATH。
- dev 渲染层固定监听 `http://127.0.0.1:5555/`（`VITE_HOST=0.0.0.0` 可局域网访问，对应 `npm run dev:web`）。
- 后端默认由应用自动拉起；单独调试可执行 `npm run dev:backend`，默认监听 `0.0.0.0:7777`。

后端测试依赖：

```bash
python -m pip install -r backend/requirements-dev.txt
```

首次启动不预填模型，请在 **设置 → 模型** 添加端点并指定默认模型。演示环境可在 `backend/.env` 配置首启探测（占位符请替换为真实地址，勿提交）：

```bash
VLLM_BASE_URL=http://your-llm-host:9030/v1
VLLM_THINKING_URL=http://your-llm-host:9031/v1
VLLM_API_KEY=EMPTY
```

## 常用命令

| 命令 | 说明 |
| --- | --- |
| `npm run dev` | 开发模式（Vite HMR + Electron） |
| `npm run dev:web` | 开发模式并监听 `0.0.0.0`（POSIX：`dev:web:unix`） |
| `npm run dev:backend` | 单独启动后端，默认监听 `0.0.0.0:7777`；仅本机可在脚本中去掉 `--host 0.0.0.0` |
| `npm run prepare:runtime` | 制备内嵌 Python 运行时（下载 CPython 并安装依赖到 `runtime/`） |
| `npm run build` | 构建生产版本（主进程 + 渲染层；只改主进程时也要跑完整构建才能刷新渲染层） |
| `npm run typecheck` | 前端类型检查 |
| `npm test` | 前端单测（vitest，经 `scripts/run-vitest.mjs`） |
| `npm run test:backend` | 后端单测（pytest，经 `scripts/py.mjs`） |
| `npm run lint:backend` | 后端 lint 闸门（ruff `F,E9`，经 `scripts/py.mjs`） |
| `npm run ci` | 本地完整门禁（后端测试/lint、前端类型/单测/any/行数、构建与网关自检），与 CI 检查项一致 |
| `npm run start:prod` | 以生产构建启动应用 |
| `npm run preview` | 预览构建结果 |
| `npm run warm:bytecode` | 预热 Python 字节码缓存 |
| `npm run package` | 打包 Windows 产物与 tar.gz（前置自动 `electron-vite build`） |
| `npm run release:win` | Windows 发布脚本 |
| `npm run clean` | 清理打包产物、临时配置、Python 缓存与 `backend/tests/_tmp` 测试残留（不动依赖与本地设计稿） |

## 打包与发布

```bash
npm run package
```

流程：`electron-vite build` 生成 `out/` → electron-builder 生成 `dist/win-unpacked/` → 压缩为 `dist/ckunagentssh-<version>-win32-x64.tar.gz`。发布形态为 **tar.gz 解包直发**，不提供安装器；桌面与开始菜单快捷方式由应用首次启动创建。

内嵌 Python 运行时要求仓库根存在 `runtime/`，缺失时打包失败；仅验证流水线可加 `-- --allow-missing-runtime`。本地执行 `npm run prepare:runtime` 制备。

## 日志与排障

日志位于 Electron `userData` 目录：

| 文件 | 内容 | 格式与轮转 |
| --- | --- | --- |
| `main.log` | 主进程及转发的渲染层 console | `[HH:MM:SS.mmm] [LEVEL] 消息`，单文件 5 MB，保留 3 份 |
| `electron-bridge.log` | Bridge 通道与远程命令执行错误 | ISO 时间戳，单文件 1 MB，轮转为 `.old` |

Python 后端默认级别 `warning`，日志出口会脱敏口令等敏感字段；开发期直接运行后端时 `qq-botpy` 写入的 `botpy.log` 已被 `.gitignore` 覆盖。

常见现象：

- 点开应用后短暂没有窗口：dev 冷启动时真实界面尚未就绪，窗口按设计延迟显示；若长时间不出窗，查 `main.log` 而非等待启动页。
- `python` 相关命令无输出或立刻返回：Windows 应用商店存根会吞掉参数，设置 `CKUN_PYTHON` 指向真实解释器后重试。
- 改了渲染层代码但运行效果不变：确认 `out/renderer` 已刷新（完整 `npm run build`），仅重建主进程不会带入渲染层改动。

## 接入网关

```bash
node gateway/hillgw.mjs --config gw.json    # 启动
node gateway/hillgw.mjs --hash <口令>        # 生成配置中的 passwordSha256
node gateway/hillgw.mjs --selftest          # 帧编解码与策略匹配自检
```

服务端证书与私钥由运维提供；客户端通过 SPKI 指纹固定校验服务端身份。

## 主要变更与维护

- **近期功能与结构**：SFTP 远程编辑支持权限诊断与 sudo 提权写入；移除启动临时加载页，窗口仅在真实界面就绪后显示；K8s 多类列表按类拆开并行取数、当前页签优先加载；知识图谱收敛为单页工作台并提供星河（WebGL2）等五档投影；本地 MCP 插件经同意流启用并纳入审批与审计。
- **目录与配置集中**：渲染层目录由 `src/` 迁移为 `frontend/`，构建配置、TS 路径别名、vitest 白名单、行数基线、跨端守卫与中英文档同步更新；后端回环地址、默认端口与 Bridge WS 路径集中到 `shared/backend-endpoints.ts`（主进程 / 渲染端）与 `backend/config.py`（Python 侧），消除散落字面量。
- **清理与门禁**：2026-12-24 清理可再生测试临时产物与构建/字节码缓存约 1 GB（其中 `backend/tests/_tmp` 971 MB），并将 `_tmp` 纳入 `npm run clean`、排除 `.venv` 不下探；静态审计确认后端 `ruff F,E9`、前端未使用导入、完全未引用函数与纳管重复文件均无命中。`K8s` / `Docker` 页面底座的相似实现为有意边界（见 `frontend/components/ssh/k8s/context.ts` 头注释），不合并；`scripts/profile-startup.mjs` 等人工诊断脚本保留。
- **提交与检查**：改动遵循 `feat` / `fix` / `refactor` / `chore` + 中文描述，不混提；提交前运行 `npm run ci`（与 `.github/workflows/ci.yml` 同一检查集）。

## License

[MIT](LICENSE)
