/**
 * backend-endpoints.ts — 后端连接地址与端点路径的单一实现源（主进程与渲染端共享）。
 *
 * 背景：回环地址 `127.0.0.1`、`/api` 前缀、`/api/health` 与 `/ws/bridge` 原先分别在
 * electron/main.ts（Skills HTTP 转发）、electron/managers/backend-manager.ts（就绪探针）、
 * electron/managers/bridge-ws-client.ts（反向 WS 拨号）、frontend/api/base.ts（渲染层
 * API base）里各写一份字面量；改协议时漏一处，表现是「健康检查绿了但接口 404」或
 * 「桥接连不上」这类边界故障。
 *
 * Python 侧无法直接 import TS，对应常量集中在 backend/config.py（port / host / 路径）；
 * 两侧数值须保持一致，改任一侧都要同步另一侧。
 */

/** 后端默认端口（与 backend/config.py 的 DEFAULT_PORT、backend/main.py --port 一致） */
export const BACKEND_DEFAULT_PORT = 7777

/** 后端仅监听回环地址（含 API Key 与 SSH 凭据，不对局域网开放） */
export const LOOPBACK_HOST = '127.0.0.1'

/** HTTP API 前缀及健康探针相对路径 */
export const BACKEND_API_PREFIX = '/api'
export const HEALTH_PATH = '/health'

/** Agent 远程执行反向通道路径（与 backend/main.py 的 WS 路由一致） */
export const BRIDGE_WS_PATH = '/ws/bridge'

/** 拼出指向后端回环 HTTP API 的完整地址；path 需以 '/' 开头 */
export function backendApiUrl(port: number, path = ''): string {
  return `http://${LOOPBACK_HOST}:${port}${BACKEND_API_PREFIX}${path}`
}

/** 拼出主进程反向拨号后端的 Bridge WS 地址 */
export function backendWsUrl(port: number): string {
  return `ws://${LOOPBACK_HOST}:${port}${BRIDGE_WS_PATH}`
}
