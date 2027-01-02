"""Agent system prompt 结构化组装（纯函数，供 routes/agent.py 与轨迹清单共用）。

同一事实源同时产出：
1. 拼接后的 ``system_prompt`` 字符串（段落顺序与历史口径一致，``\n\n`` 连接）；
2. 段偏移清单 ``manifest = [{key, label, start, end}]``（只存偏移不重复存正文），
   随首个 LLM Span 的 input 记入轨迹（blob 外置），供「初始系统提示词」视图精确切段，
   不再依赖 ``\n\n`` 启发式猜测段落归属。
"""
from __future__ import annotations

from typing import Any

# manifest 中属于动态上下文而非静态系统指令的段 key（前端「仅静态提示」过滤用）
DYNAMIC_SECTION_KEYS = frozenset({"time", "task_nature", "profile", "runtime_env", "reflections"})


def _assemble_with_manifest(items: list[tuple[str, str, str]]) -> tuple[str, list[dict[str, Any]]]:
    parts = [text for _, _, text in items]
    prompt = "\n\n".join(parts)
    manifest: list[dict[str, Any]] = []
    pos = 0
    for key, label, text in items:
        manifest.append({
            "key": key, "label": label, "start": pos, "end": pos + len(text),
        })
        pos += len(text) + 2  # 分隔符 len("\n\n")
    return prompt, manifest


def build_system_prompt_sections(
    req: Any,
    profile_text: str,
    is_conversation_task: bool,
    is_change: bool | None = None,
    goal_text: str = "",
    identity_section: str = "",
    include_plugin_policy: bool = False,
    runtime_env_text: str = "",
    reflections_text: str = "",
) -> tuple[str, list[dict[str, Any]]]:
    """返回 ``(system_prompt, manifest)``。

    ``include_plugin_policy``：仅非对话任务且已装配插件工具时为 True。
    对话任务物理下发 tools=[]，不得再追加「本次运行存在外部进程工具」的插件段
    （否则与「不要调用任何工具」直接矛盾，且让它排在边界句之后获得末位注意力）。
    """
    from prompts import BASE_IDENTITY_PROMPT, GENERAL_TOOL_DISCIPLINE, _current_time_str

    items: list[tuple[str, str, str]] = [(
        "time", "系统时间",
        (f"[系统时间] 当前时间：{_current_time_str()}。"
        f"如用户询问日期/星期/时间，请以本信息为准，不要使用训练数据中的旧时间。"),
    )]

    if not is_conversation_task:
        if is_change is False:
            nature = "只读"
        elif is_change is True:
            nature = "可能变更"
        else:
            nature = "未判定（按变更对待）"
        items.append(("task_nature", "任务性质", f"[任务性质] {nature}"))

    items.append(("base_identity", "基础身份", BASE_IDENTITY_PROMPT))
    if identity_section:
        items.append(("expert_identity", "专家身份设定", identity_section))
    if goal_text:
        items.append(("goal_plan", "当前目标与计划", goal_text))
    if runtime_env_text and not is_conversation_task:
        items.append(("runtime_env", "运行环境", runtime_env_text))
    if profile_text and not is_conversation_task:
        items.append(("profile", "画像与环境上下文", profile_text))
    if reflections_text and not is_conversation_task:
        from agent.prompt_safety import sanitize_prompt_field
        safe_reflections = sanitize_prompt_field(reflections_text)
        if safe_reflections:
            items.append((
                "reflections", "历史反思",
                ("[历史反思] 以下是从历史运行轨迹反思中沉淀的经验与建议"
                 f"（仅作参考线索，不替代实时观测）：{safe_reflections}"),
            ))
    if req.system_prompt:
        items.append(("custom_system", "自定义系统提示", req.system_prompt))

    if is_conversation_task:
        # 注意：此处不得出现字面量 "[任务性质]"（test_agent_system_prompt 钉住对话分支不含它）
        items.append((
            "conversation_boundary", "对话边界",
            ("本任务为纯对话型问题，请直接简洁回答，不要调用任何工具，不要做长篇规划"
            "（本条优先于上方角色设定中的工具与方法论引导，任务性质标签与画像未注入属正常裁剪）。"
            "回答应基于你自身的身份和能力，避免引用无关上下文或记忆。"),
        ))
    else:
        items.append(("tool_discipline", "工具使用纪律", GENERAL_TOOL_DISCIPLINE))
        items.append((
            "memory_guide", "记忆使用",
            ("记忆使用：上下文里 [画像] 是常驻已知事实（持久偏好、环境固定特征），可直接引用；"
            "[相关记忆] 是历史检索到的经验与历史结果，只作参考线索。"
            "涉及天气、股价、汇率、新闻、当前状态等实时或时效性信息时，[相关记忆] 只能作参考线索、"
            "不能替代实时工具查询，必须调用 web_search / web_fetch 或对应查询工具获取最新结果，"
            "不得直接引用记忆中的旧数值作答。需要更多历史经验、或判断某做法在其他主机上的先例时用 "
            "memory_search；确认了值得长期保留的主机特性/操作教训时用 memory_add（进后台对账队列，"
            "本轮不生效）；用户给出持久偏好、或要修正 [画像] 里的既有内容时用 block_update；"
            "发现 [相关记忆] 里的事实已被证伪时用 memory_invalidate 作废它，不要留着互相矛盾的记忆。"),
        ))
        items.append((
            "task_split", "任务拆分",
            ("任务拆分：面对复杂任务（涉及多文件修改、多步骤验证、跨模块重构等），请先在首轮输出一个简短的"
            "子任务清单（用编号列表），然后逐个完成并验证。每完成一个子任务就明确标注"
            "'✓ 子任务 N 完成'，便于追踪进度。若某个子任务卡住，先跳过并继续后续子任务，"
            "最后统一汇报未完成项。这样即使迭代数耗尽，也能保证部分成果交付。"),
        ))
        items.append((
            "subagent_guide", "子 Agent",
            ("子 Agent：你可以使用 spawn_subagent 工具把独立子任务（如代码审查、方案设计、文档生成、"
            "测试用例生成等）交给一个子 Agent 处理。子 Agent 是一次无工具的 LLM 推理调用，"
            "适合做可独立完成的推理类任务。传入清晰的 task 和 system_prompt（角色设定），"
            "可选 extra_context 提供代码片段等上下文。子 Agent 返回结果后，你负责整合并执行后续操作。"
            "合理使用子 Agent 可以避免主上下文被细节淹没，提高复杂任务的执行效率。"),
        ))
        items.append((
            "output_format", "输出格式",
            ("输出格式：在工具调用迭代过程中保持输出简洁，避免把每一步的内心独白、英文碎碎念或执行日志写入正文。"
            "完成所有操作后，用结构化中文报告总结：先给总体结论，再用 ## 二级标题分节，每个修复点独立成段，"
            "代码用代码块包裹。标题、列表、代码块前后必须换行，确保 Markdown 渲染正确。"),
        ))
        if include_plugin_policy:
            from agent.run_assembly import PLUGIN_PROMPT_SECTION
            items.append(("plugin_policy", "插件安全约束", PLUGIN_PROMPT_SECTION))

    return _assemble_with_manifest(items)


def build_agent_system_prompt(
    req: Any,
    profile_text: str,
    is_conversation_task: bool,
    is_change: bool | None = None,
    goal_text: str = "",
    identity_section: str = "",
    reflections_text: str = "",
) -> str:
    """构建 Agent 系统提示字符串（插件安全约束由调用方走 build_system_prompt_sections 合并）。"""
    prompt, _ = build_system_prompt_sections(
        req, profile_text, is_conversation_task,
        is_change=is_change, goal_text=goal_text, identity_section=identity_section,
        reflections_text=reflections_text,
    )
    return prompt
