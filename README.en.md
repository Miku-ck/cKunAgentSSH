# cKunAgentSSH

[简体中文](README.md) · [English](README.en.md)

An SSH intelligent operations terminal that brings connection management, terminals, SFTP, Docker, Git, monitoring, scheduled tasks, SSH tunnels, audit trails, and an AI Agent into one desktop workspace. AI executes operations over the same host connections under approval and audit controls; local MCP plugins can extend its toolset through a consent flow under the same approval and audit controls; a built-in cKunBot companion shares model configuration and memory infrastructure with the operations Agent while staying isolated.

**Frontend**: Electron + Vue 3 + TypeScript　**AI Backend**: Python FastAPI　**Release Target**: Windows x64

## Features

| Entry | Page | Description |
| --- | --- | --- |
| AI | Task workspace | Agent runs, approvals, and execution traces |
| Docker | Remote Docker | Containers, images, volumes, networks |
| K8s | K8s clusters | Workloads, services, nodes via kubectl; per-kind parallel reads with active-tab priority |
| Git | Git tools | GitHub acceleration, repository management, three-repo sync |
| SFTP | File transfer | Dual-pane management, resumable transfers, Monaco remote editing; permission diagnostics with sudo write fallback |
| Terminal | Remote management | Multi-tab remote / local terminals |
| Monitor | Monitoring dashboard | Host and GPU metrics |
| Scheduled | Scheduled tasks | Ops / daily tasks and failure diagnosis |
| Tunnel | SSH tunnels | TCP / SOCKS5 / Dynamic forwarding |
| Traces | Operations traces | Changes and Agent run history |
| Bot | cKunBot companion | Persona chat, persona editor, multi-channel access |
| Knowledge / Graph | Knowledge base, knowledge graph | Document ingestion, search provenance, entity relations; single-page graph workbench (star list / canvas / inspector) with five projections (galaxy / star / flat / radial tree / concentric) |
| Settings | Settings | Models, chat, appearance, skills, Agent, memory, ops |

### AI Capabilities

- **Task workspace**: Conversations and execution share `POST /agent/run` (SSE), with target host, skills, attachments, model selection, and progress panels for Goal and unified dynamic plans (Plan).
- **Execution loop**: A Harness-driven ReAct loop with interceptors for skill injection, filesystem protection, loop detection, permission gating, audit, budgets, clarification, and plan discipline.
- **Tools and remote execution**: Built-in ops, file, search, memory, scheduling, and runbook tools switchable by risk level; remote operations return through `/ws/bridge` to the Electron main process and fail closed on disconnect.
- **Approvals and audit**: Approval cards decide by risk level, target host, and environment; grants are host-scoped with TTL; tool calls, approvals, and grants form a hash-chained audit log.
- **Memory and skills**: SQLite FTS5 + vector hybrid retrieval, host profiles, background reconciliation and decay, automatic skill matching, and expert packs that can only tighten policy.
- **MCP plugins**: Settings → Plugins installs local stdio MCP servers through a consent flow — verify the discovered tool list, confirm enablement, then individually confirm read-only tools. Plugin tools run locally with a boundary separate from remote SSH commands, always go through approval and audit, and never offer "always allow". `local_plugins/ops_expert/` ships a read-only ops diagnostic sample.
- **cKunBot**: Independent personas, expression style, relationship state, long-term memory, and local / QQ multi-channel access.
- **Knowledge base and graph**: Manual, upload, URL, and session ingestion; Markdown-aware chunking; FTS / vector / graph retrieval with provenance; hybrid graph extraction and five projections — galaxy (WebGL2), flat, star, radial tree, and concentric — inside a single-page workbench with search, filtering, locate, and inspection.
- **Operations features**: SFTP, Monaco remote editing (permission diagnostics with sudo write fallback), batch commands, monitoring and GPU panels, scheduled tasks, runbooks, SSH tunnels, Docker / K8s, Git repos and three-repo sync, multi-theme UI, and command palette.

### Usage Notes

- **Add a host**: open Remote Manager → New Connection; SSH and TLS forms share one dialog, with password or key authentication. Saved hosts are usable from Terminal, SFTP, Docker, and K8s pages; credentials stay in the main process and are never returned in plaintext by list APIs.
- **Configure a model**: no model is preconfigured on first launch — add an OpenAI-compatible endpoint and default model in Settings → Models. The Agent and cKunBot share this configuration but keep separate memories.
- **Run a task**: in the home task workspace choose a target host, skills, attachments, and model, then send. Confirm approval cards for risky operations; results and audit records are in the Traces page.
- **K8s page**: the remote host needs `kubectl` installed and a kubeconfig readable by the current user. Resource kinds are fetched in parallel and the active tab loads first; its spinner reflects only its own fetch. Limits are 12s per kubectl request and 15s per SSH exec.
- **SFTP remote editing**: when a save fails due to remote permissions, a diagnostic panel offers chmod or sudo write. The password is passed only to that `sudo -S` invocation via stdin — never written to disk or logs.
- **Knowledge graph**: switch between galaxy (WebGL2), star, flat, radial tree, and concentric projections in one workbench, with search, filtering, locate, and entity inspection. Clicking a note node opens its info panel; expanding entities into the graph is an explicit action.
- **MCP plugins**: in Settings → Plugins → Install from Local, pick a plugin's `server.py` and configure a local Python interpreter (with `mcp>=2.0,<3.0` installed). Follow the page's consent flow: verify the tool list, confirm enablement, confirm each read-only tool, then turn on the enable switch.
- **Shortcuts & command palette**: `Ctrl+Shift+P` opens the command palette, `Ctrl+Shift+B` returns to the home task workspace, `Ctrl+Shift+W` closes the active terminal session; hold `Ctrl` and tap `Tab` repeatedly to cycle recent terminal sessions, `Ctrl+1..9` selects a session directly; `Ctrl+Shift+1..9 / 0` switches Remote Manager / SFTP / Monitor / Scheduled / Tunnels / Docker / Git / Traces / Bot / K8s, with `Ctrl+Shift+K` Knowledge, `Ctrl+Shift+G` Knowledge Graph, and `Ctrl+,` Settings.
- **Startup**: the window appears only when the real UI is ready — there is no temporary loading page. A brief period with no window during a cold dev start is expected; check `main.log` if it persists.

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
├── frontend/             # Renderer: pages, components, composables, Pinia stores, API
├── shared/                # Cross-process pure logic and protocols
├── backend/               # FastAPI: Agent, memory, tools, routes, pytest tests
├── gateway/               # TLS gateway (single file, zero dependencies)
├── scripts/               # dev / package / clean / ci-check scripts
├── resources/             # App and tray icons
├── local_plugins/         # Local MCP plugin sample (ops_expert read-only ops diagnostics)
├── .github/workflows/     # CI pipeline (same gate set as scripts/ci-check.sh)
├── docs/                  # Historical structure plan docs (not packaged)
├── designs/               # Local UI concepts (ignored)
└── runtime/               # Embedded Python runtime (prepared locally, ignored)
```

See [AGENTS.md](AGENTS.md) for directory boundaries and naming, [CONTEXT.md](CONTEXT.md) for terminology, and [DESIGN.md](DESIGN.md) for UI rules. Do not rename `electron/`, `frontend/`, `shared/`, `backend/`, `gateway/`, `scripts/`, or `resources/` casually — they are referenced by configuration, CI, and runtime paths.

`backend/tests/_tmp/` (pytest scratch), `out/` (build output), and `__pycache__/` are regenerable local artifacts already covered by `.gitignore`. Interrupted test runs can leave GB-sized temporary databases there; `npm run clean` removes them along with other caches without touching `node_modules/`, `backend/.venv/`, `designs/`, or `runtime/`.

## Quick Start

Requirements: Node.js 20+, Python 3.11+, and an accessible OpenAI-compatible LLM service. `npm install` triggers `postinstall`, which rebuilds native modules such as `node-pty`.

```bash
npm install
python -m pip install -r backend/requirements.txt
npm run dev
```

- On Windows, if `python` resolves to the Microsoft Store stub, use a virtual environment and point `CKUN_PYTHON` at the real interpreter (for example `backend/.venv/Scripts/python.exe`); commands driven by `scripts/py.mjs` (`test:backend`, `lint:backend`, `warm:bytecode`, etc.) prefer this variable, while `npm run dev:backend` calls `python` directly and needs a virtual environment or a real interpreter on PATH.
- The dev renderer listens on `http://127.0.0.1:5555/` (`VITE_HOST=0.0.0.0` allows LAN access, see `npm run dev:web`).
- The app starts the backend automatically; to run it separately use `npm run dev:backend`, which listens on `0.0.0.0:7777` by default.

Backend test dependencies:

```bash
python -m pip install -r backend/requirements-dev.txt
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
| `npm run dev:backend` | Start backend only, listening on `0.0.0.0:7777`; edit the script to drop `--host 0.0.0.0` for local only |
| `npm run prepare:runtime` | Prepare embedded Python runtime (download CPython and install deps to `runtime/`) |
| `npm run build` | Build production bundle (main + renderer; renderer changes need this full build) |
| `npm run typecheck` | Frontend type check |
| `npm test` | Frontend unit tests (vitest, via `scripts/run-vitest.mjs`) |
| `npm run test:backend` | Backend unit tests (pytest, via `scripts/py.mjs`) |
| `npm run lint:backend` | Backend lint gate (ruff `F,E9`, via `scripts/py.mjs`) |
| `npm run ci` | Full local CI gate (backend tests/lint, frontend typecheck/unit/any/file-size, build, gateway selftest), matching CI checks |
| `npm run start:prod` | Start the app from the production build |
| `npm run preview` | Preview the build output |
| `npm run warm:bytecode` | Warm the Python bytecode cache |
| `npm run package` | Package Windows artifacts and tar.gz (runs `electron-vite build` first) |
| `npm run release:win` | Windows release script |
| `npm run clean` | Clean build artifacts, temp configs, Python caches, and `backend/tests/_tmp` leftovers (keeps dependencies and local design drafts) |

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

Common symptoms:

- The window does not appear immediately: during a cold dev start the real UI is still loading and the window is intentionally delayed; check `main.log` if it stays hidden.
- Python commands exit silently: the Microsoft Store stub swallows arguments on Windows; set `CKUN_PYTHON` to a real interpreter and retry.
- Renderer changes have no effect: confirm `out/renderer` was refreshed with a full `npm run build`; rebuilding only the main process does not update the renderer.

## Gateway

```bash
node gateway/hillgw.mjs --config gw.json    # Start
node gateway/hillgw.mjs --hash <password>   # Generate passwordSha256 for config
node gateway/hillgw.mjs --selftest          # Frame codec and policy self-test
```

Server certificates and keys are supplied by operations; the client verifies the server identity via SPKI pinning.

## Recent Changes & Maintenance

- **Features & structure**: SFTP remote editing now offers permission diagnostics with sudo write fallback; the temporary startup loading page was removed so the window appears only when the real UI is ready; K8s per-kind lists load in parallel with active-tab priority; the knowledge graph is a single-page workbench with five projections including galaxy (WebGL2); local MCP plugins are enabled through a consent flow under approval and audit.
- **Directory & config consolidation**: The renderer directory moved from `src/` to `frontend/`; build config, TS path alias, vitest whitelist, line-count baseline, cross-language guards, and both READMEs were updated in sync. Loopback address, default backend port, and Bridge WS path are now centralized in `shared/backend-endpoints.ts` (main/renderer) and `backend/config.py` (Python side) instead of scattered literals.
- **Cleanup & gates**: On 2026-12-24, ~1 GB of regenerable test scratch and build/bytecode caches was removed (`backend/tests/_tmp` alone was 971 MB). `npm run clean` now also clears `_tmp` and skips `.venv`. A static audit found no hits for backend `ruff F,E9`, unused TS imports, unreferenced functions, or byte-identical tracked files. The similar K8s / Docker context implementations are an intentional boundary (see the header comment in `frontend/components/ssh/k8s/context.ts`) and stay separate; manual diagnostics such as `scripts/profile-startup.mjs` are kept.
- **Commits & checks**: Commit messages follow `feat` / `fix` / `refactor` / `chore` plus a Chinese description, without mixing topics. Run `npm run ci` before committing (the same gate set as `.github/workflows/ci.yml`).

## License

[MIT](LICENSE)
