"""上下文条目的结构化描述元数据（投影层推导，纯函数，不修改协议原 message）。

区分两类事实：
- 协议原消息 ``input.messages[i]`` 只有 ``role`` / ``content`` 等真实字段；
- 本模块产出的 ``ctx_meta``（kind / form / sections / origin 等）供轨迹「来源」页
  以 JSON 展示，字段值只能来自已核实的 ``system_prompt_manifest`` 偏移清单或当前
  后端源码中核实过模板的文本前缀规则；定位不到注入模块时 ``origin=None``，绝不编造。
"""
from __future__ import annotations

import re
from typing import Any

_SYS_SPLIT_RE = re.compile(r"\n\n+")
_BRACKET_RE = re.compile(r"^\[([^\]\n]{1,24})\]")

# manifest key -> (ctx_kind, origin_module, 默认中文标签)
_MANIFEST_KIND_RULES: dict[str, tuple[str, str, str]] = {
    "time": ("time-context", "prompt_builder.py", "系统时间"),
    "task_nature": ("task-context", "prompt_builder.py", "任务性质"),
    "goal_plan": ("task-context", "prompt_builder.py", "当前目标与计划"),
    "profile": ("memory", "agent/memory/blocks.py", "画像与环境上下文"),
    "runtime_env": ("runtime-context", "agent/runtime_env.py", "运行环境"),
}

# 已核实业务模板的前缀规则：
# (前缀元组, ctx_kind, label, origin_modules 或 None（未定位具体注入模块）)
# origin 为多文件共同产出同一前缀时如实列出多个已核实文件，不随便挑一个冒充唯一出处。
_PREFIX_RULES: tuple[tuple[tuple[str, ...], str, str, str | None], ...] = (
    (("[可用技能目录]",), "skill", "可用技能目录", "skill_registry.py"),
    (("[已预加载技能提示]",), "skill", "已预加载技能提示", "skill_registry.py"),
    (("[相关记忆]",), "memory", "相关记忆", "agent/harness/bridle.py"),
    (("[系统时间]",), "time-context", "系统时间", "prompt_builder.py"),
    (("[任务性质]",), "task-context", "任务性质", "prompt_builder.py"),
    (("[目标机环境]",), "runtime-context", "目标机环境", "agent/host_profile.py"),
    (("[运行环境]",), "runtime-context", "运行环境", "agent/runtime_env.py"),
    (("[画像]",), "memory", "画像", "agent/memory/blocks.py"),
    (("[系统拦截]",), "guard-policy", "护栏拦截", "guards.py / gate.py / flow.py / driver_completion.py"),
    (("[系统提示]",), "guard-policy", "策略提醒", "agent/harness/driver.py / agent/harness/reins/flow.py"),
    # [系统策略提醒] 在历史分类里存在，但当前后端业务源码未找到对应注入模板：kind 按前缀归类，origin 如实为 None
    (("[系统策略提醒]",), "guard-policy", "策略提醒", None),
    (("[环境信息]",), "runtime-context", "环境信息", None),
    (("[意图引导]",), "runtime-guidance", "意图引导", "agent/harness/driver.py"),
    (("[工具调用纪律]",), "runtime-guidance", "工具调用纪律", "agent/harness/driver.py"),
    (("[渐进收集]",), "runtime-guidance", "渐进收集", "agent/harness/driver.py"),
    (("[计划模式]",), "runtime-guidance", "计划模式纪律", "agent/harness/reins/plan_mode.py"),
    (("[当前步骤]",), "task-context", "当前步骤", "agent/harness/reins/goal_plan.py"),
    (("[目标验收]",), "goal-check", "目标验收", "agent/harness/goal_plan_fsm.py"),
    (("[用户澄清结果]",), "clarification", "用户澄清结果", "agent/harness/reins/clarification.py"),
    (("一个澄清问题正在等待用户回答",), "clarification", "等待澄清回答", "agent/harness/reins/clarification.py"),
    (("[系统] 运行已从持久安全点恢复",), "recovery", "断点恢复", "agent/harness/harness.py"),
)


def _valid_manifest_entries(full: str, manifest: Any) -> list[dict[str, Any]]:
    """校验 manifest 偏移非重叠且落在 full 内；非法时返回空列表（不猜偏移）。"""
    if not isinstance(manifest, list) or not manifest or not full:
        return []
    out: list[dict[str, Any]] = []
    prev_end = 0
    for i, item in enumerate(manifest):
        if not isinstance(item, dict):
            return []
        s, e = item.get("start"), item.get("end")
        if not isinstance(s, int) or not isinstance(e, int):
            return []
        if (i == 0 and s != 0) or s < prev_end or e <= s or e > len(full):
            return []
        # 偏移清单是相对未合并 prompt 生成的；合并成 sys_full 后相邻段必须恰好隔一个 "\n\n"，
        # 否则说明中间发生过跳过空消息或尾部空白差异，偏移不可信，宁可回落 prefix 规则也不切错段。
        if out and (s - prev_end != 2 or full[prev_end:s] != "\n\n"):
            return []
        seg = full[s:e]
        if not seg.strip():
            return []
        out.append({"key": str(item.get("key") or "sec"), "label": str(item.get("label") or ""), "text": seg})
        prev_end = e
    return out


def _match_prefix(t: str, is_user_inject: bool) -> tuple[str, str, str | None] | None:
    for prefixes, kind, label, origin in _PREFIX_RULES:
        for p in prefixes:
            if t.startswith(p):
                return kind, label, origin
    if is_user_inject and re.match(r"^工具 \S+ 调用意图不明：", t):
        return "clarification", "工具意图不明澄清", "agent/harness/reins/clarification.py"
    return None


def _manifest_segment_meta(mkey: str, mlabel: str, norm: str) -> tuple[str, str, str]:
    """manifest 内段按 key 与子段前缀推导 ``(kind, label, origin)``。"""
    # [目标机环境] / [相关记忆] 常作为画像块或合并记忆嵌在 system 内，按子段真实前缀细分
    if norm.startswith("[目标机环境]"):
        return "runtime-context", "目标机环境", "agent/host_profile.py"
    if norm.startswith("[运行环境]"):
        return "runtime-context", "运行环境", "agent/runtime_env.py"
    if norm.startswith("[相关记忆]"):
        return "memory", "相关记忆", "agent/harness/bridle.py"
    if mkey in _MANIFEST_KIND_RULES:
        kind, origin, def_label = _MANIFEST_KIND_RULES[mkey]
        m = _BRACKET_RE.match(norm)
        label = m.group(1) if m else (mlabel or def_label)
        return kind, label or def_label, origin
    # 其余 manifest 段属于指令类（base_identity / custom_system / tool_discipline 等）
    return "instruction", (mlabel or mkey), "prompt_builder.py"


def build_context_meta(
    norm: str,
    *,
    role: str,
    round_no: int,
    sys_full: str,
    manifest: Any,
    is_user_inject: bool = False,
) -> dict[str, Any]:
    """为上下文段生成来源页展示的推导描述 JSON 对象。

    ``form`` 口径：首轮（round_no == 1）进入输入快照的段为 ``snapshot``；
    第 2 轮起运行中新出现的注入为 ``delta``。``role`` 传入真实消息角色。
    """
    t = norm.strip()
    form = "snapshot" if round_no <= 1 else "delta"
    kind = "unidentified"
    label = ""
    origin: str | None = None
    matched_by = "unmatched"
    sections: list[dict[str, str]] = []

    for entry in _valid_manifest_entries(sys_full, manifest):
        parts = [p.strip() for p in _SYS_SPLIT_RE.split(entry["text"]) if p.strip()]
        if t in parts:
            kind, label, origin = _manifest_segment_meta(entry["key"], entry["label"], t)
            sections = [{"key": entry["key"], "label": entry["label"]}]
            matched_by = "manifest"
            break

    if matched_by != "manifest":
        hit = _match_prefix(t, is_user_inject)
        if hit is not None:
            kind, label, origin = hit
            matched_by = "prefix"
        else:
            m = _BRACKET_RE.match(t)
            label = m.group(1) if m else "未识别上下文"

    return {
        "kind": kind,
        "form": form,
        "label": label,
        "role": role,
        "sections": sections,
        "origin": origin,
        "matched_by": matched_by,
        "round": round_no,
    }
