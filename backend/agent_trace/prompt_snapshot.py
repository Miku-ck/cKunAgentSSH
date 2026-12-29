"""首轮 system 消息结构化切段（纯函数）：优先用组装清单偏移，缺失时按段落启发式降级。

输入 ``msgs`` 为某个 LLM Span 的 ``input.messages``（Bridle ``normalize_system_messages``
已把 system_prompt + [相关记忆] 合并为置顶首条 system 消息，``\n\n`` 连接）。
清单偏移以 ``ctx.system_prompt`` 起点为 0，后续 Reins（如 SkillRein）只在末尾追加，
因此清单覆盖区之后的剩余尾部再按 ``\n\n`` 切为追加段即可完整还原首轮 system 全文。
"""
from __future__ import annotations

import re
from typing import Any

_SYS_SPLIT_RE = re.compile(r"\n\n+")
_TAG_RE = re.compile(r"^(?:\[([^\]\n]{1,24})\]|【([^】\n]{1,24})】)")

DYNAMIC_KEYS = frozenset({"time", "task_nature", "profile", "related_memory"})

_KNOWN_PREFIXES: list[tuple[str, str, str]] = [
    ("专家角色设定", "expert_identity", "专家身份设定"),
    ("工具使用效率", "tool_discipline", "工具使用纪律"),
    ("记忆使用", "memory_guide", "记忆使用"),
    ("任务拆分", "task_split", "任务拆分"),
    ("子 Agent", "subagent_guide", "子 Agent"),
    ("输出格式", "output_format", "输出格式"),
    ("本任务为纯对话型问题", "conversation_boundary", "对话边界"),
    ("插件工具安全约束", "plugin_policy", "插件安全约束"),
    ("远程运维方法（只读任务）", "ops_readonly", "远程运维方法（只读）"),
    ("远程运维方法（变更任务）", "ops_change", "远程运维方法（变更）"),
    ("运维方法选择", "ops_method_select", "运维方法选择"),
    ("运维工具映射", "ops_tool_map", "运维工具映射"),
    ("探测命令规则", "ops_probe_rules", "探测命令规则"),
    ("长任务规则", "ops_longtask", "长任务规则"),
]


def _text_of(m: dict) -> str:
    c = m.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts = [str(p.get("text", "")) for p in c if isinstance(p, dict) and p.get("type") in (None, "text")]
        return "\n".join(p for p in parts if p)
    return "" if c is None else str(c)


def _label_for_segment(seg: str) -> tuple[str, str, bool]:
    m = _TAG_RE.match(seg)
    if m:
        tag = m.group(1) or m.group(2)
        key = "related_memory" if tag == "相关记忆" else f"tag:{tag}"
        return key, tag, True
    for prefix, key, label in _KNOWN_PREFIXES:
        if seg.startswith(prefix):
            return key, label, False
    if seg.startswith("你是"):
        return "identity", "角色与身份", False
    head = seg.split("：", 1)[0].strip()
    if 2 <= len(head) <= 14 and "：" in seg[:18]:
        return f"p:{head}", head, False
    short = seg[:12] + ("…" if len(seg) > 12 else "")
    return "seg", short or "提示段", False


def _is_valid_manifest(manifest: Any, full: str) -> bool:
    if not isinstance(manifest, list) or not manifest:
        return False
    prev_end = 0
    for i, item in enumerate(manifest):
        if not isinstance(item, dict):
            return False
        s, e = item.get("start"), item.get("end")
        if not isinstance(s, int) or not isinstance(e, int):
            return False
        if i == 0 and s != 0:
            return False
        if s < prev_end or e <= s or e > len(full):
            return False
        if not full[s:e].strip():
            return False
        prev_end = e
    return True


def build_system_snapshot_sections(msgs: list[dict], manifest: Any = None) -> list[dict[str, Any]]:
    """返回 ``[{key, label, text, dynamic}]``，覆盖完整首轮 system 消息文本。"""
    texts = [_text_of(m) for m in msgs if isinstance(m, dict) and m.get("role") == "system"]
    full = "\n\n".join(t for t in texts if t)
    if not full.strip():
        return []

    sections: list[dict[str, Any]] = []
    tail_start = 0
    if _is_valid_manifest(manifest, full):
        for item in manifest:
            s, e = int(item["start"]), int(item["end"])
            key = str(item.get("key") or "sec")
            label = str(item.get("label") or key)
            sections.append({
                "key": key, "label": label, "text": full[s:e],
                "dynamic": key in DYNAMIC_KEYS,
            })
            tail_start = e

    # 清单未覆盖的尾部（SkillRein 追加技能段、Bridle 追加的 [相关记忆] 等）或无清单时的全量降级
    tail = full[tail_start:] if sections else full
    for seg in _SYS_SPLIT_RE.split(tail.strip()):
        seg = seg.strip()
        if not seg:
            continue
        key, label, dyn = _label_for_segment(seg)
        sections.append({"key": key, "label": label, "text": seg, "dynamic": dyn})
    return sections
