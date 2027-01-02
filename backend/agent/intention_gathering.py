"""渐进式信息收集引导 — 从 intention.py 拆出的纯文案/计数叶子模块。

driver 与测试经 agent.intention 的原路径导入（re-export 保持兼容）。
"""
from __future__ import annotations

# ── 渐进式信息收集工具名（只读类）──
# 原集合只有 web_*，注释还写着「ssh 模式文件操作经 shell_exec，无法按名识别」—
# 那是拆包前的旧世界：ssh 模式现在有一批按名注册的只读工具，其中最常用的
# file_read/file_glob/file_grep 不在集合里，等于「一口气读 5 个文件」这个
# 最典型的批量读取形态永远触发不了渐进收集引导。
_READ_TOOLS = frozenset({
    "web_search", "web_fetch",
    "file_read", "file_glob", "file_grep", "log_read",
})


def detect_batch_reading(tool_calls: list, threshold: int = 3) -> bool:
    """
    检测 LLM 是否在一次回复中批量发起多个读取操作

    Args:
        tool_calls: LLMOutput.tool_calls 列表
        threshold: 触发阈值

    Returns:
        True 表示检测到批量读取，应注入渐进引导
    """
    read_count = sum(1 for tc in tool_calls if tc.name in _READ_TOOLS)
    return read_count >= threshold


def get_progressive_gathering_guide(iteration: int) -> str:
    """
    渐进式信息收集引导语

    当检测到 LLM 一次性发起多个读取操作时注入，引导它采用
    「先概览 → 判断 → 再深入」的策略。
    """
    if iteration <= 1:
        return (
            "\n\n[信息收集策略] 检测到你在一次性读取多个文件/目录。"
            "请采用渐进式收集策略：\n"
            "1. 先用 shell_exec（ls -la / find）获取目录结构概览\n"
            "2. 基于概览判断哪些文件真正相关\n"
            "3. 每次只看 1-2 个最相关的文件（head/tail 片段即可），看完评估是否足够\n"
            "4. 如果信息不够再看下一个，而不是一次性读完所有可能相关的文件\n"
            "\n批量读取会消耗上下文窗口，且很多文件读完后发现并不需要。"
        )
    else:
        return (
            "\n\n[信息收集策略] 你在执行阶段仍在一批次读取多个文件。"
            "请聚焦当前步骤真正需要的文件，读完后基于结果决定下一步，"
            "而不是预先读取所有可能相关的文件。"
        )
