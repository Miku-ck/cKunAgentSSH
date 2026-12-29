/**
 * HTTP 客户端 barrel — 访问场景与 URL 构建口径见 ./base.ts。
 *
 * ARCH-008 拆分：本文件退化为 barrel，全部 import 路径（'@/api/client'）零改动。
 * 按 api 对象分域：base（token/URL/request/错误规范化）/ core（会话模型设置）/
 * audit / sse（流式运行）/ agent（agent/调度/管理端）。
 * 注意：base 的 request/getBaseUrl 等协作函数此前是模块私有，随拆分成为可导入
 * 导出（vi.mock('@/api/client') 仍整模块拦截，测试语义不变）。
 */
export * from './base'
export * from './core'
export * from './audit'
export * from './sse'
export * from './agent'
export * from './rollback'
export * from './runbook'
export * from './trace'
