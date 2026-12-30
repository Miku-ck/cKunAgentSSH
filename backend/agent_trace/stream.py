"""消息流投影与 LLM 上下文增量计算（纯函数，不依赖 harness / DB）。

把 Trace Span 序列投影成前端「消息流」视图直接消费的行结构：
- 5 类标签：context（上下文）/ user（用户）/ assistant（助手）/ tool（工具）/ trim（裁剪·压缩）；
- 重复注入的上下文合并为 context_dup（前端逐条平铺显示）；
- 按真实 harness 消息形态识别：Bridle 首条合并 system（按 \\n\\n 分段）、
  Reins/护栏 ``role=user`` 的 ``[系统拦截]``/``[系统提示]`` 注入、``[上下文摘要]``、
  以及组装期非破坏性清理产生的 ``[工具结果已归档: ...]`` 占位；
- 朴素位置 diff 会在压缩/归档后误判，因此按「段落集合增量 + 文本去重集合」投影。
"""
from __future__ import annotations

import re

from .context_meta import build_context_meta
from .message_links import build_assistant_link, build_tool_link

STALE_ARCHIVE_PREFIX = "[工具结果已归档"
SUMMARY_PREFIX_BRACKET = "[上下文摘要]"

_BRACKET_RE = re.compile(r"^\[([^\]\n]{1,24})\]\s*")
_SYS_SPLIT_RE = re.compile(r"\n\n+")


def _msg_text(m: dict) -> str:
    c = m.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts = [str(p.get("text", "")) for p in c if isinstance(p, dict) and p.get("type") in (None, "text")]
        return "\n".join(p for p in parts if p)
    return "" if c is None else str(c)


def _sys_segments(msgs: list[dict]) -> list[str]:
    out: list[str] = []
    for m in msgs:
        if not isinstance(m, dict) or m.get("role") != "system":
            continue
        for seg in _SYS_SPLIT_RE.split(_msg_text(m)):
            s = seg.strip()
            if s:
                out.append(s)
    return out


def _strip_bracket(text: str) -> str:
    return _BRACKET_RE.sub("", text, count=1).strip() or text


def _classify_context(norm: str, is_user: bool = False) -> tuple[str, str, bool]:
    """返回 (why 短标签, 展示文本, 是否关键转向高亮)。"""
    if norm.startswith("[系统拦截]"):
        return "护栏拦截 · 纠偏注入", _strip_bracket(norm), True
    if norm.startswith(("[系统策略提醒]", "[系统提示]")):
        return "策略提醒 · 注入", _strip_bracket(norm), False
    if norm.startswith("[相关记忆]"):
        # 展示文本只留记忆条目正文：去掉列表符与内部 mem: 哈希前缀，跳过段内提醒说明行；
        # 完整原文仍在 ctx_delta 卡片 text 与 input.messages 中原样保留、可核对
        mem_lines: list[str] = []
        for ln in norm.split("\n")[1:]:
            s = ln.strip()
            if not s or (s.startswith("（") and s.endswith("）")):
                continue
            s = re.sub(r"^-\s*", "", s)
            s = re.sub(r"^\[mem:[^\]]+\]\s*", "", s)
            if s:
                mem_lines.append(s)
        body = "\n".join(mem_lines)
        return "相关记忆", body or _strip_bracket(norm), False
    if norm.startswith("[环境信息]") or "Current working directory" in norm:
        return "环境上下文", norm, False
    if norm.startswith("[系统] 运行已从持久安全点恢复"):
        return "断点恢复", _strip_bracket(norm), False
    m = _BRACKET_RE.match(norm)
    if m:
        # 左侧已有「上下文」胶囊，why 只保留段名短标签，不再拼「· 上下文」尾巴造成重复
        return m.group(1), _strip_bracket(norm), False
    return ("策略注入 · role=user" if is_user else "未标记段落"), norm, False


# harness/driver/reins 以 role="user" 注入系统引导或工具回执的真实前缀（逐条对照源码模板）：
# - [意图引导] / [工具调用纪律] / [渐进收集]：driver.py
# - [目标验收]：goal_plan_fsm.build_goal_self_check_prompt（driver 收尾自检注入）
# - [用户澄清结果]：reins/clarification.py（系统汇总的用户选择回执，非用户直接发言）
# - [系统] 运行已从持久安全点恢复：harness.py 断点恢复提示（匹配整句前缀防误伤）
_USER_INJECT_BRACKET_PREFIXES = (
    "[系统拦截]", "[系统提示]", "[系统策略提醒]", "[护栏",
    "[意图引导]", "[工具调用纪律]", "[渐进收集]", "[目标验收]", "[用户澄清结果]",
    "[计划模式]", "[当前步骤]",
)
_USER_SAFEPOINT_PREFIX = "[系统] 运行已从持久安全点恢复"
# 少数护栏/澄清提示未带方括号前缀（见 reins/clarification.py）
_USER_INJECT_PLAIN_PREFIXES = ("一个澄清问题正在等待用户回答",)
_USER_CLARIFY_INTENT_RE = re.compile(r"^工具 \S+ 调用意图不明：")


def _is_user_injection(content: str) -> bool:
    c = content.lstrip()
    if c.startswith(_USER_INJECT_BRACKET_PREFIXES) or c.startswith(_USER_SAFEPOINT_PREFIX):
        return True
    if c.startswith(_USER_INJECT_PLAIN_PREFIXES):
        return True
    return bool(_USER_CLARIFY_INTENT_RE.match(c))


def _ctx_key(norm: str) -> str:
    return " ".join(norm.split())


def _ctx_card_kind(why: str) -> str:
    """增量卡片标题（投影展示字段，非协议 kind）：去掉 why 尾部的「· 上下文」避免重复啰嗦。"""
    suffix = " · 上下文"
    return why[: -len(suffix)] if why.endswith(suffix) and len(why) > len(suffix) else why


# 上下文来源方推导：只给「已在当前后端源码中核实过注入模板」的前缀标明出处；
# [系统策略提醒]/[环境信息] 等历史分类前缀在业务代码中无注入点，如实标未定位，绝不编造模块名。
_ORIGIN_PREFIX_RULES: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("[系统时间]",), "prompt_time", "基础提示词组装 · 系统时间（prompt_builder.py）"),
    (("[任务性质]",), "task_nature", "基础提示词组装 · 任务性质（prompt_builder.py）"),
    (("[目标机环境]",), "host_profile", "主机环境探测文案（host_profile.py）"),
    (("[运行环境]",), "runtime_env", "运行环境执行面汇总（agent/runtime_env.py）"),
    (("[画像]",), "profile_blocks", "常驻画像块渲染（memory/blocks.py）"),
    (("[相关记忆]",), "memory_bridle", "检索记忆合并注入（harness/bridle.py）"),
    (("[意图引导]",), "driver_intent", "意图引导（harness/driver.py，role=user 注入）"),
    (("[工具调用纪律]", "[渐进收集]"), "driver_tool_guide", "工具纪律 / 渐进收集（harness/driver.py，role=user 注入）"),
    (("[目标验收]",), "goal_self_check", "目标完成自检（goal_plan_fsm.py，role=user 注入）"),
    (("[计划模式]",), "plan_discipline", "计划模式只读纪律（reins/plan_mode.py，role=user 注入）"),
    (("[当前步骤]",), "goal_current_step", "当前步骤提醒（reins/goal_plan.py，role=user 注入）"),
    (("[可用技能目录]", "[已预加载技能提示]"), "skill_rein", "技能目录 / 预加载提示（skill_registry.py，SkillRein 拼入 system）"),
    (("[用户澄清结果]", "一个澄清问题正在等待用户回答", "工具 "), "clarify_flow", "澄清流程回执 / 话术（reins/clarification.py，role=user 注入）"),
    (("[系统] 运行已从持久安全点恢复",), "safepoint_resume", "断点恢复提示（harness.py，role=user 注入）"),
    (("[系统拦截]",), "guard_block", "安全护栏 / 权限门 / 完成度校验（guards.py、gate.py、flow.py、driver_completion.py，role=user 注入）"),
    (("[系统提示]",), "policy_notice", "策略提醒（driver.py / reins/flow.py，role=user 注入）"),
)


def _context_origin(norm: str, is_user: bool = False) -> tuple[str, str]:
    """按文本前缀推导来源方（非模型消息原字段，供轨迹「来源」展示）。"""
    t = norm.lstrip()
    for prefixes, key, label in _ORIGIN_PREFIX_RULES:
        for p in prefixes:
            if t.startswith(p):
                if p == "工具 " and not re.match(r"^工具 \S+ 调用意图不明：", t):
                    continue
                return key, label
    if is_user:
        return "unidentified_user_inject", "策略注入（role=user；前缀未在当前后端源码定位到具体注入点）"
    return "unidentified_sys_seg", "系统提示词段落（role=system；未匹配到已知注入来源标签）"


def project_tool_only_stream(spans: list[dict], loop_alert: dict | None = None) -> list[dict]:
    """旧格式（无 LLM Span）或纯工具会话的消息流投影：只产工具行。"""
    loop_ids = set((loop_alert or {}).get("span_ids") or [])
    tools = sorted(
        (s for s in spans if s.get("span_type") == "tool"),
        key=lambda s: (s.get("seq", 0), s.get("start_ms", 0)),
    )
    out: list[dict] = []
    cur_round = 0
    step = 0
    for t in tools:
        meta = t.get("meta") or {}
        raw_it = meta.get("iteration")
        try:
            r = int(raw_it) + 1 if raw_it is not None else (cur_round or 1)
        except (TypeError, ValueError):
            r = cur_round or 1
        r = max(cur_round, r, 1)
        step = step + 1 if r == cur_round else 1
        cur_round = r
        out.append({
            "id": f"{t['span_id']}:tool:0", "kind": "tool",
            "span_id": t["span_id"], "iter": r, "step": step,
            "loop": t["span_id"] in loop_ids,
            "tool_meta": build_tool_link(t, list(tools)),
        })
    return out


def _is_plain_user_msg(m: dict) -> bool:
    """非护栏/策略注入、非摘要的真实用户文本消息。"""
    if m.get("role") != "user":
        return False
    c = _msg_text(m).strip()
    return bool(c) and not c.startswith(SUMMARY_PREFIX_BRACKET) and not _is_user_injection(c)


def project_trace_stream(
    spans: list[dict], loop_alert: dict | None = None, task_goal: str = "",
) -> tuple[list[dict], dict[str, dict]]:
    """投影消息流行与每个 LLM Span 的上下文增量（ctx_deltas[span_id]）。

    输入 spans 的 LLM ``input`` 需已解析（含 messages 列表）；``task_goal`` 为当前
    run 的提问文本（trace.goal），用于把 history 前缀中的历史提问与本次提问分开。
    返回值可直接放入 bundle JSON 返回前端。
    ``ctx_deltas[span_id] = {"items": [...], "total_msgs": N}``。
    """
    ordered = sorted(spans, key=lambda s: (s.get("seq", 0), s.get("start_ms", 0)))
    llms = [s for s in ordered if s.get("span_type") == "llm"]
    loop_ids = set((loop_alert or {}).get("span_ids") or [])
    if not llms:
        return project_tool_only_stream(ordered, loop_alert), {}

    llm_round_by_id = {s["span_id"]: i + 1 for i, s in enumerate(llms)}
    tools_by_round: dict[int, list[dict]] = {i + 1: [] for i in range(len(llms))}
    humans_by_round: dict[int, list[dict]] = {i + 1: [] for i in range(len(llms))}

    def owner_round(s: dict) -> int:
        pid = s.get("parent_id")
        if pid in llm_round_by_id:
            return llm_round_by_id[pid]
        chosen = 1
        for lm in llms:
            if lm.get("seq", 0) <= s.get("seq", 0) or lm.get("start_ms", 0) <= s.get("start_ms", 0):
                chosen = llm_round_by_id[lm["span_id"]]
            else:
                break
        return chosen

    for s in ordered:
        if s.get("span_type") == "tool":
            tools_by_round[owner_round(s)].append(s)
        elif s.get("span_type") == "human" and s.get("status") == "running":
            humans_by_round[owner_round(s)].append(s)

    stream: list[dict] = []
    ctx_deltas: dict[str, dict] = {}
    prev_msgs: list[dict] = []
    prev_summary: str | None = None
    seen_ctx: dict[str, int] = {}      # 归一化上下文文本 -> 首次出现轮次
    prev_user_counts: dict[str, int] = {}  # 上一轮 input 中真实 user 文本的多重集计数
    archived_keys: set[str] = set()
    counters: dict[str, int] = {}

    def push(item: dict, iter_no: int, step: int) -> dict:
        sid = item["span_id"]
        kind = item["kind"]
        key = f"{sid}:{kind}"
        n = counters.get(key, 0)
        counters[key] = n + 1
        full = {
            "id": f"{key}:{n}", "kind": kind, "span_id": sid,
            "iter": iter_no, "step": step, **item,
        }
        stream.append(full)
        return full

    for idx, lm in enumerate(llms):
        r = idx + 1
        inp = lm.get("input") if isinstance(lm.get("input"), dict) else {}
        raw_msgs = inp.get("messages") if inp and isinstance(inp.get("messages"), list) else []
        msgs = [m for m in raw_msgs if isinstance(m, dict)]
        # user 行 msg_index 必须指原始 input.messages 数组的真实下标（不受非 dict 过滤位移影响）
        orig_index_of = {id(m): pos for pos, m in enumerate(raw_msgs) if isinstance(m, dict)}
        meta = lm.get("meta") or {}
        comp_flag = bool(meta.get("compression_applied"))
        delta_items: list[dict] = []

        user_items: list[dict] = []
        trim_items: list[dict] = []
        sys_ctx_items: list[dict] = []
        user_ctx_items: list[dict] = []
        dup_entries: list[dict] = []

        # 1. 压缩摘要与压缩重试标记
        cur_summary: str | None = None
        for m in msgs:
            if m.get("role") == "user":
                c = _msg_text(m)
                if c.lstrip().startswith(SUMMARY_PREFIX_BRACKET):
                    cur_summary = c
                    break
        if (cur_summary and cur_summary != prev_summary) or comp_flag:
            summary_detail = (
                f"第 {r} 轮请求输入由 {len(prev_msgs)} 条消息重建为 {len(msgs)} 条，早期对话已合并为 [上下文摘要]。"
            )
            if comp_flag:
                summary_detail = "上下文超限触发强制压缩后重试。" + summary_detail
            # 卡片正文用摘要原文便于在 ctx 页签直接阅读
            cidx = len(delta_items)
            delta_items.append({
                "kind": "上下文压缩（本请求输入已重建）",
                "text": cur_summary or summary_detail, "warn": True,
            })
            trim_items.append({
                "kind": "trim", "trim_type": "context_compress", "title": "上下文压缩",
                "detail": summary_detail, "ctx_id": cidx, "span_id": lm["span_id"],
                "iter": r, "step": 0,
            })

        # 2. 陈旧工具结果裁剪（非破坏性占位归档）
        new_arch: list[str] = []
        for m in msgs:
            if m.get("role") != "tool":
                continue
            c = _msg_text(m)
            if not c.startswith(STALE_ARCHIVE_PREFIX):
                continue
            key = str(m.get("tool_call_id") or _ctx_key(c))
            if key not in archived_keys:
                archived_keys.add(key)
                new_arch.append(c)
        if new_arch:
            detail = (
                f"本次请求组装时，{len(new_arch)} 条较早的工具输出被替换为归档占位"
                "（非破坏性裁剪，完整输出仍保留在对应工具 Span 中）。"
            )
            cidx = len(delta_items)
            delta_items.append({
                "kind": "陈旧工具结果裁剪（非破坏性）", "text": detail, "warn": True,
            })
            trim_items.append({
                "kind": "trim", "trim_type": "stale_tool_clean", "title": "陈旧工具结果裁剪",
                "detail": detail, "ctx_id": cidx, "span_id": lm["span_id"],
                "iter": r, "step": 0,
            })

        # 3. system 段落：首轮基础提示词合并为「第一行」（iter=0，位于第 1 轮分隔线之前），
        # 不按空行拆成几十段刷屏；带标签的记忆/环境/护栏段与后续轮新增段落走上下文增量。
        prev_sys_set = {_ctx_key(p) for p in _sys_segments(prev_msgs)}
        sys_segs = _sys_segments(msgs)
        sys_full = "\n\n".join(
            t for t in (_msg_text(m) for m in msgs if isinstance(m, dict) and m.get("role") == "system") if t
        )
        prompt_manifest = inp.get("system_prompt_manifest") if inp else None
        if r == 1:
            base_segs = [s for s in sys_segs if not s.startswith(("[", "【"))]
            if base_segs:
                base_prompt_text = "\n\n".join(base_segs)
                cidx = len(delta_items)
                delta_items.append({"kind": "初始化系统提示词", "text": base_prompt_text})
                from .prompt_snapshot import build_system_snapshot_sections
                # 完整首轮 system 快照切段（供「系统」标签行的「系统提示词」页签直接消费；
                # 不影响 text/base_segs 既有口径与 ctx 增量联动）
                snapshot = build_system_snapshot_sections(
                    msgs, inp.get("system_prompt_manifest") if inp else None,
                )
                push({
                    "kind": "context", "why": "初始化系统提示词", "text": base_prompt_text,
                    "highlight": False, "ctx_id": cidx, "span_id": lm["span_id"],
                    "sys_sections": snapshot,
                }, 0, 0)
            # 首轮基础段已合并发射，后续只处理带标签段，避免二次出现
            sys_segs = [s for s in sys_segs if s.startswith(("[", "【"))]
        for seg in sys_segs:
            norm = seg
            if _ctx_key(norm) in prev_sys_set:
                continue
            key = _ctx_key(norm)
            why, disp, hl = _classify_context(norm)
            meta = build_context_meta(
                norm, role="system", round_no=r, sys_full=sys_full,
                manifest=prompt_manifest, is_user_inject=False,
            )
            # 无方括号段若精确命中 manifest 段（如工具使用纪律、自定义系统提示），用真实段名作短标题
            if why == "未标记段落" and meta.get("label") and meta["label"] != "未识别上下文":
                why = str(meta["label"])
            if key in seen_ctx:
                dup_entries.append({"text": disp, "why": why, "prev_iter": seen_ctx[key], "key": key})
                continue
            seen_ctx[key] = r
            cidx = len(delta_items)
            origin_key, origin_label = _context_origin(norm)
            delta_items.append({"kind": _ctx_card_kind(why), "text": norm, "role": "system"})
            sys_ctx_items.append({
                "kind": "context", "why": why, "text": disp, "highlight": hl,
                "ctx_id": cidx, "span_id": lm["span_id"], "iter": r, "step": 0,
                "origin": origin_key, "origin_label": origin_label, "ctx_meta": meta,
            })

        # 4. user 消息：注入型归上下文；真实用户输入只展示「本 run 的新输入」——
        # 首轮 input 同时含 history 历史提问与本次 task（同一轮新 run 的第 1 次 LLM 调用），
        # 不能把 history 里的上一轮提问也标成第 1 轮用户消息；后续轮按多重集配额算增量，
        # 保证用户再次发送同一句话（如连续两次「继续」）不会被文本去重吞掉。
        first_task_pos: int | None = None
        if r == 1:
            plain_positions = [i for i, m in enumerate(msgs) if _is_plain_user_msg(m)]
            goal_text = task_goal.strip()
            goal_hits = (
                [i for i in plain_positions if _msg_text(msgs[i]).strip() == goal_text]
                if goal_text else []
            )
            if goal_hits:
                first_task_pos = goal_hits[-1]
            elif plain_positions:
                first_task_pos = plain_positions[-1]

        consumed_user_counts: dict[str, int] = {}
        cur_user_counts: dict[str, int] = {}
        for m_pos, m in enumerate(msgs):
            if m.get("role") != "user":
                continue
            c = _msg_text(m).strip()
            if not c or c.startswith(SUMMARY_PREFIX_BRACKET):
                continue
            if _is_user_injection(c):
                key = _ctx_key(c)
                why, disp, hl = _classify_context(c, is_user=True)
                if key in seen_ctx:
                    dup_entries.append({"text": disp, "why": why, "prev_iter": seen_ctx[key], "key": key})
                    continue
                seen_ctx[key] = r
                origin_key, origin_label = _context_origin(c, is_user=True)
                meta = build_context_meta(
                    c, role=str(m.get("role") or "user"), round_no=r, sys_full=sys_full,
                    manifest=prompt_manifest, is_user_inject=True,
                )
                cidx = len(delta_items)
                delta_items.append({"kind": _ctx_card_kind(why), "text": c, "role": "user"})
                user_ctx_items.append({
                    "kind": "context", "why": why, "text": disp, "highlight": hl,
                    "ctx_id": cidx, "span_id": lm["span_id"], "iter": r, "step": 0,
                    "origin": origin_key, "origin_label": origin_label, "ctx_meta": meta,
                })
            else:
                cur_user_counts[c] = cur_user_counts.get(c, 0) + 1
                if r == 1:
                    if m_pos != first_task_pos:
                        continue
                elif consumed_user_counts.get(c, 0) < prev_user_counts.get(c, 0):
                    consumed_user_counts[c] = consumed_user_counts.get(c, 0) + 1
                    continue
                user_items.append({
                    "kind": "user", "text": c, "span_id": lm["span_id"], "iter": r, "step": 0,
                    "msg_index": orig_index_of.get(id(m), m_pos),
                })
        prev_user_counts = cur_user_counts

        # 按 input.messages 真实相对位置发射前置行：system 段（已合并置顶）在 user 消息之前，
        # 用户输入居中，role=user 注入段（追加在运行消息尾部）在用户输入之后；ctx_id 与发射顺序无关。
        for it in sys_ctx_items + user_items + trim_items + user_ctx_items:
            push(it, r, 0)

        # 5. 重复上下文分组（同轮相邻的重复项合成一行 context_dup）
        gi = 0
        while gi < len(dup_entries):
            group = [dup_entries[gi]]
            gi += 1
            while gi < len(dup_entries) and dup_entries[gi]["why"] == group[0]["why"]:
                group.append(dup_entries[gi])
                gi += 1
            push({
                "kind": "context_dup", "span_id": lm["span_id"],
                "count": len(group),
                "texts": [g["text"] for g in group],
                "whys": [g["why"] for g in group],
                "prev_iter": min(g["prev_iter"] for g in group),
            }, r, 0)

        # 6. 助手正文（只取该 LLM Span 的输出，避免与下一轮 input 里的历史 assistant 重复）
        out = lm.get("output")
        content = str(out.get("content") or "").strip() if isinstance(out, dict) else ""
        if content:
            asst_link = build_assistant_link(lm, llms[idx + 1:])
            push({
                "kind": "assistant", "span_id": lm["span_id"], "text": content,
                "asst_meta": asst_link,
            }, r, 1)

        # 7. 本轮工具调用（合并参数与结果展示由前端按 span_id 取 Span）
        for step_idx, t in enumerate(sorted(tools_by_round.get(r, []), key=lambda x: (x.get("seq", 0), x.get("start_ms", 0))), start=1):
            push({
                "kind": "tool", "span_id": t["span_id"], "loop": t["span_id"] in loop_ids,
                "tool_meta": build_tool_link(t, ordered),
            }, r, step_idx)

        # 8. 仍在挂起等待的人工审批/澄清（便于在消息流尾部直接看到卡点）
        for h in humans_by_round.get(r, []):
            h_in = h.get("input") if isinstance(h.get("input"), dict) else {}
            meta_h = h.get("meta") or {}
            is_clarify = meta_h.get("kind") == "clarification" or str(h.get("name", "")).startswith("clarify.")
            desc = str(h_in.get("message") or h_in.get("command") or h_in.get("tool") or h.get("name") or "")
            push({
                "kind": "context", "span_id": h["span_id"],
                "why": "等待澄清中" if is_clarify else "审批挂起中",
                "text": desc or "等待用户在 ApprovalDock 处理…",
                "highlight": True,
            }, r, 0)

        ctx_deltas[lm["span_id"]] = {"items": delta_items, "total_msgs": len(msgs)}
        prev_msgs = msgs
        if cur_summary is not None:
            prev_summary = cur_summary

    return stream, ctx_deltas


def collect_tool_schemas(spans: list[dict]) -> dict[str, dict]:
    """从同 trace 各轮 LLM Span 的 ``input.tools`` 汇总最新工具 Schema（按工具名去重）。"""
    schemas: dict[str, dict] = {}
    llms = sorted(
        (s for s in spans if s.get("span_type") == "llm"),
        key=lambda s: (s.get("seq", 0), s.get("start_ms", 0)),
    )
    for s in llms:
        inp = s.get("input")
        if not isinstance(inp, dict):
            continue
        tools = inp.get("tools")
        if not isinstance(tools, list):
            continue
        for t in tools:
            if not isinstance(t, dict):
                continue
            fn = t.get("function") if isinstance(t.get("function"), dict) else t
            name = fn.get("name")
            if not isinstance(name, str) or not name:
                continue
            params = fn.get("parameters") if isinstance(fn.get("parameters"), dict) else {}
            schemas[name] = {
                "name": name,
                "description": str(fn.get("description") or ""),
                "parameters": params,
            }
    return schemas
