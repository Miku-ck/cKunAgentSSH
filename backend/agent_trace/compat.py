"""兼容层：旧消息 ``agent_trace`` 快照的内存累加器。

``routes/agent.py`` 原先在 SSE 消费循环里内联约 80 行维护 ``run_trace_tool_calls``；
收拢到这里后，``routes/agent.py`` 只需持有一个累加器并把 ``accum.items`` 传给原有的
消息落库 / 情景记忆 / 反思函数。``items`` 列表对象原地修改、永不重绑定，保证调用方
提前保存的引用始终看到最新内容。快照字段与旧结构逐字段一致：
``id / tool / args / iteration / tc_id / result / success``，工具返回交付物元数据时
额外保留 ``artifact``（供历史消息回放渲染下载卡片）。
"""
from __future__ import annotations

from collections import deque
from typing import Any


class ToolTraceAccumulator:
    """旧消息 agent_trace.toolCalls 快照的轻量内存累加器（不落库、不触库）。"""

    def __init__(self) -> None:
        self.items: list[dict] = []
        self._seq = 0
        self._fifo: deque[int] = deque()
        self._by_tc: dict[str, int] = {}

    def on_event(self, event: dict[str, Any]) -> None:
        etype = event.get("type")
        if etype == "tool_call_start":
            self._seq += 1
            seq = self._seq
            self._fifo.append(seq)
            tc_id = str(event.get("tool_call_id") or "")
            if tc_id:
                self._by_tc[tc_id] = seq
            self.items.append({
                "id": str(seq),
                "tool": event.get("tool", ""),
                "args": event.get("args", {}),
                "iteration": event.get("iteration", 0),
                "tc_id": seq,
            })
        elif etype == "tool_call_result":
            seq = 0
            tc_id = str(event.get("tool_call_id") or "")
            if tc_id and tc_id in self._by_tc:
                seq = self._by_tc[tc_id]
                if seq in self._fifo:
                    self._fifo.remove(seq)
            elif self._fifo:
                seq = self._fifo.popleft()
            if not seq:
                return
            trace_result = event.get("result", "")
            if not isinstance(trace_result, str):
                trace_result = str(trace_result)
            for entry in reversed(self.items):
                if entry.get("tc_id") == seq and "result" not in entry:
                    entry["result"] = trace_result
                    entry["success"] = event.get("success", True)
                    if event.get("artifact"):
                        entry["artifact"] = event["artifact"]
                    break
