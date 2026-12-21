# cKunAgentSSH

[简体中文](README.md) · [English](README.en.md)

An SSH intelligent operations terminal that brings connection management, terminals, SFTP, Docker, Git, monitoring, scheduled tasks, SSH tunnels, audit trails, and an AI Agent into one desktop workspace. AI executes operations over the same host connections under approval and audit controls; a built-in cKunBot companion shares model configuration and memory infrastructure with the operations Agent while staying isolated.

**Frontend**: Electron + Vue 3 + TypeScript　**AI Backend**: Python FastAPI　**Release Target**: Windows x64

## Features

| Entry | Page | Description |
| --- | --- | --- |
| AI | Task workspace | Agent runs, approvals, and execution traces |
| Docker | Remote Docker | Containers, images, volumes, networks |
| K8s | K8s clusters | Workloads, services, nodes via kubectl |
| Git | Git tools | GitHub acceleration, repository management, three-repo sync |
| SFTP | File transfer | Dual-pane file management and resumable transfers |
| Terminal | Remote management | Multi-tab remote / local terminals |
| Monitor | Monitoring dashboard | Host and GPU metrics |
| Scheduled | Scheduled tasks | Ops / daily tasks and failure diagnosis |
| Tunnel | SSH tunnels | TCP / SOCKS5 / Dynamic forwarding |
| Traces | Operations traces | Changes and Agent run history |
| Bot | cKunBot companion | Persona chat, persona editor, multi-channel access |
| Knowledge / Graph | Knowledge base, knowledge graph | Document ingestion, search provenance, entity relations; single-page graph workbench (star list / canvas / inspector) with five projections |
| Settings | Settings | Models, chat, appearance, skills, Agent, memory, ops |

### AI Capabilities

- **Task workspace**: Conversations and execution share `POST /agent/run` (SSE), with target host, skills, attachments, model selection, and goal/plan progress.
- **Execution loop**: A Harness-driven ReAct loop with interceptors for skill injection, filesystem protection, loop detection, permission gating, audit, budgets, clarification, and plan discipline.
- **Tools and remote execution**: Built-in ops, file, search, memory, scheduling, and runbook tools switchable by risk level; remote operations return through `/ws/bridge` to the Electron main process and fail closed on disconnect.
- **Approvals and audit**: Approval cards decide by risk level, target host, and environment; grants are host-scoped with TTL; tool calls, approvals, and grants form a hash-chained audit log.
- **Memory and skills**: SQLite FTS5 + vector hybrid retrieval, host profiles, background reconciliation and decay, automatic skill matching, and expert packs that can only tighten policy.
- **cKunBot**: Independent personas, expression style, relationship state, long-term memory, and local / QQ multi-channel access.
- **Knowledge base and graph**: Manual, upload, URL, and session ingestion; Markdown-aware chunking; FTS / vector / graph retrieval with provenance; hybrid graph extraction and five projections — galaxy (WebGL2), flat, star, radial tree, and concentric — inside a single-page workbench with search, filtering, locate, and inspection.
- **Operations features**: SFTP, Monaco remote editing, batch commands, monitoring and GPU panels, scheduled tasks, runbooks, SSH tunnels, Docker / K8s, Git repos and three-repo sync, multi-theme UI, and command palette.

## Tech Stack

### Desktop

| Layer | Technology | Purpose |
| --- | --- | --- |
| Shell | Electron 35 | Desktop application shell |
| Frontend | Vue 3 + Vite 6 | Renderer SPA |
| State | Pinia | Global state and conversations |
| Editor / terminal | Monaco Editor + xterm.js + node-pty | Remote editing and local terminals |
| SSH / rendering | ssh2 + marked + highlight.js + DOMPurify | Remote connections and message rendering |
| Build / package | electron-vite + electron-builder | Build and Windows distribution |

### Backend

| Layer | Technology | Purpose |
| --- | --- | --- |
| Framework | Python 3.11+ / FastAPI + uvicorn | Agent runtime, memory, and model management |
| Orchestration | In-house Harness | ReAct loop, interceptors, approvals, tool execution |
| LLM client | openai SDK | OpenAI-compatible protocol |
| Storage | SQLite | Conversations, memory, knowledge base and graph, skills, audit |

## Architecture

```
┌──────────────────────────── Electron ────────────────────────────┐
│  Renderer (Vue 3)                 Main (Node.js)                 │
│  Task / Terminal / Editor        node-pty / ssh2 / BackendManager │
│  xterm.js / Pinia                        ▲                       │
│         │ HTTP / SSE                     │ WS /ws/bridge          │
└─────────┼────────────────────────────────┼───────────────────────┘
          ▼                                │
   Python FastAPI backend ─────────────────┘
   • Agent runs (SSE, /agent/run)
   • Harness / tools / approvals
   • Memory and audit (SQLite)
   • Knowledge base / model config
          │
          ▼
   OpenAI-compatible LLM service
```

- **AI runs**: Renderer → HTTP / SSE → FastAPI; helper features (structuring, commit messages, command prediction) use separate stateless endpoints.
- **Terminal / SSH / SFTP / tunnels**: Renderer → Electron IPC → node-pty / ssh2, bypassing Python.
- **Agent remote execution**: Python → `/ws/bridge` → Electron main process → ssh2.

## Project Structure & Conventions

```
cKunAgentSSH/
├── electron/              # Main process: window, IPC, SSH/SFTP/PTY/tunnel, backend & gateway
├── src/                   # Renderer: pages, components, composables, Pinia stores, API
├── shared/                # Cross-process pure logic and protocols
├── backend/               # FastAPI: Agent, memory, tools, routes, pytest tests
├── gateway/               # TLS gateway (single file, zero dependencies)
├── scripts/               # dev / package / clean / ci-check scripts
├── resources/             # App and tray icons
├── docs/                  # Design and historical plan docs (not packaged)
├── designs/               # Local UI concepts (ignored)
└── runtime/               # Embedded Python runtime (prepared locally, ignored)
```

See [AGENTS.md](AGENTS.md) for directory boundaries and naming, [CONTEXT.md](CONTEXT.md) for terminology, and [DESIGN.md](DESIGN.md) for UI rules. Do not rename `electron/`, `src/`, `shared/`, `backend/`, `gateway/`, `scripts/`, or `resources/` casually — they are referenced by configuration, CI, and runtime paths.

## Quick Start

Requirements: Node.js 20+, Python 3.11+, and an accessible OpenAI-compatible LLM service.

```bash
npm install
pip install -r backend/requirements.txt
npm run dev
```

Backend test dependencies:

```bash
pip install -r backend/requirements-dev.txt
```

No model is preconfigured on first launch. Add an endpoint and default model in **Settings → Models**. For demo environments, first-launch probing can be configured in `backend/.env` (replace placeholders with real values; never commit):

```bash
VLLM_BASE_URL=http://your-llm-host:9030/v1
VLLM_THINKING_URL=http://your-llm-host:9031/v1
VLLM_API_KEY=EMPTY
```

## Commands

| Command | Description |
| --- | --- |
| `npm run dev` | Development mode (Vite HMR + Electron) |
| `npm run dev:web` | Development mode listening on `0.0.0.0` (POSIX: `dev:web:unix`) |
| `npm run dev:backend` | Start backend only, listening on `0.0.0.0`; append `-- --host 127.0.0.1` for local only |
| `npm run prepare:runtime` | Prepare embedded Python runtime (download CPython and install deps to `runtime/`) |
| `npm run build` | Build production bundle |
| `npm run typecheck` | Frontend type check |
| `npm test` | Frontend unit tests (vitest) |
| `npm run test:backend` | Backend unit tests (pytest) |
| `npm run lint:backend` | Backend lint gate (ruff `F,E9`) |
| `npm run ci` | Full local CI gate, matching CI checks |
| `npm run package` | Package Windows artifacts and tar.gz |
| `npm run clean` | Clean build artifacts, temp configs, and test caches |
| `npm run preview` | Preview the build output |

## Packaging & Release

```bash
npm run package
```

Flow: `electron-vite build` creates `out/` → electron-builder creates `dist/win-unpacked/` → compression produces `dist/ckunagentssh-<version>-win32-x64.tar.gz`. Releases are **unpacked tar.gz archives** with no installer; desktop and Start Menu shortcuts are created on first launch.

The embedded Python runtime requires `runtime/` at the repo root; packaging fails without it. Add `-- --allow-missing-runtime` only for pipeline verification, or run `npm run prepare:runtime` locally.

## Logs & Troubleshooting

Logs live in the Electron `userData` directory:

| File | Content | Format & Rotation |
| --- | --- | --- |
| `main.log` | Main process and forwarded renderer console | `[HH:MM:SS.mmm] [LEVEL] message`, 5 MB per file, 3 files kept |
| `electron-bridge.log` | Bridge channel and remote command errors | ISO timestamps, 1 MB per file, rotated to `.old` |

The Python backend defaults to `warning` level and redacts credentials in logs. When running the backend directly in development, `qq-botpy` writes `botpy.log`, which is already covered by `.gitignore`.

## Gateway

```bash
node gateway/hillgw.mjs --config gw.json    # Start
node gateway/hillgw.mjs --hash <password>   # Generate passwordSha256 for config
node gateway/hillgw.mjs --selftest          # Frame codec and policy self-test
```

Server certificates and keys are supplied by operations; the client verifies the server identity via SPKI pinning.

## License

[MIT](LICENSE)
