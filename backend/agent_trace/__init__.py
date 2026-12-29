"""智能体轨迹（Agent Trace）新方案域包 — Trace / Span / Event 三层模型。

设计口径：
- 独立存储域：表 ``trace_runs / trace_spans / trace_events / trace_blobs`` 经
  ``CREATE TABLE IF NOT EXISTS`` 幂等首用即建，**不进 database.py 的
  _SCHEMA_VERSION 迁移链**（先例：db/goal_plan_store.py）。
- 采集非阻塞、fail-open：有界内存队列 + 单后台线程批量落盘；观测异常绝不拖垮业务运行。
- 上下文传播：ContextVar 维护 Span 栈，LLM 调用直接插桩，工具/人工/护栏经
  TraceEvent 观察器翻译为 Span；父子树由 parent_id + seq 表达。
- 兼容不变：旧 GET /agent/runs、GET /agent/runs/{id}/trace、SSE AgentSSEEvent
  事件类型、messages.agent_trace 快照全部保持原契约。

注意：本包顶层与内部模块均不得 import agent.harness.* / agent.tools（启动导入守卫
tests/test_startup_critical_path.py 要求 `import main` 不拉起执行栈）。
"""
