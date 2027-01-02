"""
意图识别 — 基于 task 文本推断复杂度等级与任务类型，动态调整 reasoning 预算

设计目标：
- "真正的意图识别"：综合关键词、长度、结构信号、否定词等多维特征，而非单点关键词匹配
- 输出 (level, task_type, reasoning_budget, allow_planning_phase, guide_prompt) 五元组
- 额外输出 is_change：任务是否可能改变目标机 / 代码库状态，
  供运维方法论二选一注入（OPS_METHOD_READONLY / OPS_METHOD_CHANGE）
- Driver 根据结果动态调整每轮 LLM 调用的 reasoning 预算 + prompt 引导语

5 个复杂度等级：
  trivial  : 单步只读（"读 X 文件"、"列目录"）           → budget=256,  无规划
  simple   : 单步写（"创建 X"、"改 X 为 Y"）              → budget=512,  无规划
  moderate : 多步骤任务（"实现 X 功能"）                   → budget=2048, 无规划
  complex  : 复杂规划/重构（"重构 X 模块"、"重写 X"）     → budget=4096, 允许首轮规划
  debug    : 调试任务（"修复 bug"、"为什么 X 不工作"）    → budget=1024, 无规划（每步要看结果）
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

# 词典/预算/编译注册表 2026-12-02 拆往 agent/intention_lexicon.py（数据层叶子）：
# 本模块保留全部分类器逻辑；外部导入面经下面的模块属性保持 agent.intention 原路径。
from agent.intention_lexicon import (  # noqa: F401  -- 部分符号供外部经本模块取用
    _CHANGE_DISCIPLINE,
    _COMPILED_CHANGE,
    _COMPILED_COMPLEXITY,
    _COMPILED_CONVERSATION,
    _COMPILED_DEBUG,
    _COMPILED_IMPLEMENT,
    _COMPILED_MODIFY,
    _COMPILED_MULTI_STEP,
    _COMPILED_QUERY,
    _COMPILED_REFACTOR,
    _COMPILED_RESEARCH,
    _COMPILED_SIMPLIFY,
    _LEVEL_BUDGET,
    _LEVEL_GUIDE,
    _PATH_PATTERN,
    _any_match_wordbounded,
    _precompile_markers,
    _PreCompiled,
    _TYPE_BASE_CONF,
    _TYPE_CANDIDATES,
    IntentionLevel,
    TaskType,
)
from agent.document_intent import detect_document_operation, document_discipline_guide
from agent.intention_gathering import (  # noqa: F401 — 经原模块路径 re-export
    _READ_TOOLS,
    detect_batch_reading,
    get_progressive_gathering_guide,
)

@dataclass
class IntentionResult:
    """意图识别结果"""
    level: IntentionLevel
    task_type: TaskType
    reasoning_budget: Optional[int]   # None 表示不限制；int 表示 thinking token 上限
    allow_planning_phase: bool        # 是否允许首轮纯规划（不调工具）
    guide_prompt: str                 # 注入到 system_prompt 的引导语
    confidence: float = 0.7           # 识别置信度（0-1），用于日志/审计
    # 是否可能改变目标机 / 代码库状态（与 task_type 正交：task_type 描述任务性质，
    # is_change 描述"是否产生副作用"）。由 routes/agent.py 选用
    # OPS_METHOD_CHANGE / OPS_METHOD_READONLY 消费。
    is_change: bool = False
    # Phase 1 意图级联标记：多类型同分对峙 / 零信号长文本。True 时 driver 侧
    # intent_resolver 会先做一次 LLM 校准（必要时弹任务级澄清）；这是置信度
    # 第一次参与决策而非只进日志。高置信路径（绝大多数 run）恒为 False，零开销。
    ambiguous: bool = False
    # 结果来源："rules"（本地词典规则）| "llm"（低置信升级的结构化 LLM 校准）
    source: str = "rules"
    # 文档交付意图（与 TaskType 正交）：用户是否要求产出一份文档、文档类型
    # （md/txt/docx/pdf/xlsx/pptx，默认 md）以及可选标题提示。True 时 driver 才
    # 暴露 document_generate 工具并注入文档交付纪律；生成文档本身免审批。
    document_intent: bool = False
    document_type: Optional[str] = None
    document_title_hint: str = ""
    # 文档操作类型（P1 多轮）："generate"（新建，document_intent=True 时）|
    # "update"（基于会话最近产物修改/转格式）| "read"（读取已有产物）| ""。
    document_op: str = ""

    def to_dict(self) -> dict:
        return {
            "level": self.level.value,
            "task_type": self.task_type.value,
            "reasoning_budget": self.reasoning_budget,
            "allow_planning_phase": self.allow_planning_phase,
            "confidence": self.confidence,
            "is_change": self.is_change,
            "ambiguous": self.ambiguous,
            "source": self.source,
            "document_intent": self.document_intent,
            "document_type": self.document_type,
            "document_title_hint": self.document_title_hint,
            "document_op": self.document_op,
        }


# ──────────────────────────────────────────────────────────────────────────────
# 信号词典 / 等级预算与指南文案 / 预编译注册表：2026-12-02 拆往
# agent/intention_lexicon.py（数据层叶子，方向单向防环），经文件头部 import 反向引用。
# ──────────────────────────────────────────────────────────────────────────────

def _compute_effective_budgets(max_budget: Optional[int]) -> dict[IntentionLevel, Optional[int]]:
    """
    根据模型配置的 reasoning_tokens 上限，动态计算各等级的有效预算。

    策略：
    - 当 max_budget 未设置或较小时（<= 4096），使用默认的固定预算
    - 当 max_budget 较大时（如 262144），按比例放大各等级预算（只放大、不缩小，
      下限就是上面的固定值）：
      - trivial: max(256, max_budget * 0.1%)
      - simple: max(512, max_budget * 0.2%)
      - moderate: max(2048, max_budget * 5%)
      - complex: max(4096, max_budget * 50%)（允许深度推理）
      - debug: max(1024, max_budget * 10%)
    """
    if not max_budget or max_budget <= 4096:
        return _LEVEL_BUDGET

    # 大预算模型：按比例分配。取 max 而不是 min —— 配了更大的思考上限却把
    # trivial/simple 预算降到固定值以下（8192 时曾是 256→128、512→256）是反的。
    return {
        IntentionLevel.TRIVIAL: max(256, int(max_budget * 0.001)),
        IntentionLevel.SIMPLE: max(512, int(max_budget * 0.002)),
        IntentionLevel.MODERATE: max(2048, int(max_budget * 0.05)),
        IntentionLevel.COMPLEX: max(4096, int(max_budget * 0.5)),  # 复杂任务可用 50% 预算
        IntentionLevel.DEBUG: max(1024, int(max_budget * 0.1)),
    }


def classify(task: str, max_budget: Optional[int] = None) -> IntentionResult:
    """
    意图识别主入口

    Args:
        task: 用户原始任务文本
        max_budget: 模型配置的 reasoning_tokens 上限，用于动态调整各等级预算

    Returns:
        IntentionResult: 包含 level/task_type/budget/allow_planning/guide_prompt
    """
    # 动态预算：当模型配置了较大的 reasoning_tokens 时，按比例放大各等级预算
    # 对于 1M 上下文模型（reasoning_tokens=262144），complex 任务可使用 131072 tokens
    effective_budget = _compute_effective_budgets(max_budget)

    if not task or not task.strip():
        # 空任务兜底为 trivial
        return IntentionResult(
            level=IntentionLevel.TRIVIAL,
            task_type=TaskType.QUERY,
            reasoning_budget=effective_budget[IntentionLevel.TRIVIAL],
            allow_planning_phase=False,
            guide_prompt=_LEVEL_GUIDE[IntentionLevel.TRIVIAL],
            confidence=0.3,
        )

    text = task.lower()
    text_zh = task  # 中文匹配保留原文（lower 不影响中文）

    # 变更信号：命中运维变更动词（重启/删除/部署/安装/回滚…）
    has_change_signal = _any_match_wordbounded(_COMPILED_CHANGE, text, text_zh)

    # ── 0. 纯对话型任务识别（最高优先级，先判定）──
    # 短任务 + 命中对话 markers → 直接归为 CONVERSATION
    # 这样可以避免"你是什么模型"被误判为 trivial QUERY 并被引导去调工具
    # 注意：使用词边界匹配避免 "hello" 误命中 "hello.py" 等文件名
    # 例外：若任务同时命中强动作信号（debug/refactor/implement/modify/research），
    # 说明虽有问候词但本质是动作任务（如 "fix the hello bug"），不归为 CONVERSATION
    task_len = len(task)
    has_action_signal = (
        _any_match_wordbounded(_COMPILED_REFACTOR, text, text_zh)
        or _any_match_wordbounded(_COMPILED_DEBUG, text, text_zh)
        or _any_match_wordbounded(_COMPILED_IMPLEMENT, text, text_zh)
        or _any_match_wordbounded(_COMPILED_MODIFY, text, text_zh)
        or _any_match_wordbounded(_COMPILED_RESEARCH, text, text_zh)
        or has_change_signal
        # 只读动词与显式路径同样是动作信号。这里原先只看变更/调试类动词，于是
        # "hi list the processes on web-01"、"你好，帮我查看 /var/log/messages"
        # 因为不含变更动词就被判成 CONVERSATION —— 而 driver 对 CONVERSATION 直接
        # 清空工具表（_filter_tools_by_intention），这类带问候的请求于是物理上跑不了
        # 任何命令，模型只能凭训练印象作答（正是本模块立起来要避开的那个盲区）。
        # 纯寒暄仍然留在 CONVERSATION：它既没有查询动词也没有路径。
        or _any_match_wordbounded(_COMPILED_QUERY, text, text_zh)
        or bool(_PATH_PATTERN.search(task))
        # 数字启发：纯寒暄几乎不含数字，而运维信号（504/100%/端口/大小/时间）
        # 高频含数字。宁滥勿缺 —— 误伤一条含数字的闲聊只是多走一次普通判定，
        # 放进一条「在吗 服务器 504 了」则会让 CONVERSATION 快速路径物理清空
        # 工具表。这是词典之外的第二道兜底：词典永远列不全事故的表述方式。
        or any(ch.isdigit() for ch in task)
    )
    if (
        task_len < 60
        and not has_action_signal
        and _any_match_wordbounded(_COMPILED_CONVERSATION, text, text_zh)
    ):
        return IntentionResult(
            level=IntentionLevel.TRIVIAL,
            task_type=TaskType.CONVERSATION,
            reasoning_budget=effective_budget[IntentionLevel.TRIVIAL],
            allow_planning_phase=False,
            guide_prompt=(
                "思考预算：本任务为纯对话型问题，思考应极简（< 256 tokens）。"
                "**不要调用任何工具**，直接基于自身身份和能力简洁回答即可。"
                "不要做长篇规划，不要引用无关记忆或上下文。"
            ),
            confidence=0.95,
            is_change=False,  # 纯对话不产生副作用
        )

    # ── 1. 任务类型识别（命中计分 + 首现位置仲裁）──
    # 原实现是 elif 优先级链（refactor > debug > ... 先到先得），两组词典各命中
    # 一次时完全由固定优先级裁决：「评估这次重构的收益」（评估→research、
    # 重构→refactor）被判成 REFACTOR → complex + 首轮禁工具规划 + is_change
    # 三重误导。改为统计各组命中条目数，命中多者胜；同分按「在句中先出现的
    # 优先」—— 运维指令多为动词开头，首动词即主导意图（「评估这次重构的收益」
    # 评估在前 → research；「重构这个模块并分析影响」重构在前 → refactor）。
    # 仍同分（同位置几乎不可能）才回落到原优先级序（_TYPE_CANDIDATES 列表序）。
    task_type = TaskType.QUERY
    type_confidence = 0.5
    best_key = (0, 0)      # (命中数, 负首现位置)，元组取 max
    second_key = (0, 0)    # 次高分（暧昧判定用：与 best 同分 = 两类型对峙）
    best_hits = 0
    contended = 0          # 有命中的类型数（>1 说明信号暧昧）
    for candidate_type, compiled in _TYPE_CANDIDATES:
        hits, first = _match_stats(compiled, text_zh)
        if hits == 0:
            continue
        contended += 1
        key = (hits, -first)
        if key > best_key:
            second_key = best_key
            task_type = candidate_type
            type_confidence = _TYPE_BASE_CONF[candidate_type]
            best_key = key
            best_hits = hits
        elif key > second_key:
            second_key = key

    # confidence 真实化：原实现是按分支拍死的静态值，不反映匹配强度。
    # 命中越多越自信（cap +0.1）；多类型同时命中按冲突数折减，但不低于
    # 无命中时的默认 0.5 —— 暧昧信号不应表现为高置信。
    if best_hits > 0:
        type_confidence = min(0.95, type_confidence + min(0.1, 0.05 * (best_hits - 1)))
        if contended > 1:
            type_confidence = max(0.5, type_confidence - 0.05 * (contended - 1))

    # ── 1.5 意图暧昧标记（Phase 1 级联开关）──
    # 两类信号同分对峙（"评估这次重构的收益"：评估→research、重构→refactor 各 1 分）
    # 或零信号长文本（词典列不全所有表述，这在事故注释里已被证明是常态）→ 交给
    # driver 侧 LLM 校准裁决。命中分出高下（2:1 等）视为 decisive，不升级。
    # 注意 task_len 在前文 CONVERSATION 判定处已计算。
    second_hits = second_key[0]
    ambiguous = (
        (best_hits > 0 and contended >= 2 and best_hits == second_hits)
        or (best_hits == 0 and task_len >= 12)
    )

    # ── 2. 复杂度等级识别 ──
    # 起始等级由 task_type 决定，再由其他信号调整
    base_level = {
        TaskType.QUERY: IntentionLevel.TRIVIAL,
        TaskType.IMPLEMENT: IntentionLevel.MODERATE,
        TaskType.MODIFY: IntentionLevel.SIMPLE,
        TaskType.REFACTOR: IntentionLevel.COMPLEX,
        TaskType.DEBUG: IntentionLevel.DEBUG,
        TaskType.RESEARCH: IntentionLevel.MODERATE,
        TaskType.CONVERSATION: IntentionLevel.TRIVIAL,
    }[task_type]

    level = base_level
    level_confidence = type_confidence

    # 2.1 多步骤信号 → 提升到至少 moderate
    has_multi_step = _any_match_wordbounded(_COMPILED_MULTI_STEP, text, text_zh)
    if has_multi_step and level in (IntentionLevel.TRIVIAL, IntentionLevel.SIMPLE):
        level = IntentionLevel.MODERATE
        level_confidence = max(level_confidence, 0.75)

    # 2.2 复杂度信号 → 提升到 complex（只读查询只到 moderate）
    has_complexity = _any_match_wordbounded(_COMPILED_COMPLEXITY, text, text_zh)
    if has_complexity and level in (IntentionLevel.TRIVIAL, IntentionLevel.SIMPLE, IntentionLevel.MODERATE):
        # complex 的引导要求「首轮只做规划、不许调用工具」（见 _LEVEL_GUIDE）。
        # 只读查询没有数据无从规划 —— 抬到 complex 等于白烧一轮再拿 16 倍的思考预算，
        # 「查看整个目录的日志」这类提问需要的只是多走几步，不是先写计划。
        level = IntentionLevel.MODERATE if task_type == TaskType.QUERY else IntentionLevel.COMPLEX
        level_confidence = max(level_confidence, 0.8)

    # 2.3 长度信号（弱信号，仅作为提升依据，不单独降级）
    # task_len 已在前文（CONVERSATION 判定处）计算，此处复用
    if task_len > 500 and level in (IntentionLevel.TRIVIAL, IntentionLevel.SIMPLE):
        level = IntentionLevel.MODERATE
        level_confidence = max(level_confidence, 0.6)
    elif task_len > 1500 and level == IntentionLevel.MODERATE:
        level = IntentionLevel.COMPLEX
        level_confidence = max(level_confidence, 0.65)

    # 2.4 否定/简化信号 → 降一级（但不低于 trivial）
    # 注意：modify/implement 至少保持 simple（写操作不能降到 trivial）
    has_simplify = _any_match_wordbounded(_COMPILED_SIMPLIFY, text, text_zh)
    if has_simplify:
        new_level = _decrease_level(level)
        # 写操作类型不能降到 trivial（trivial 暗示只读）
        if task_type in (TaskType.MODIFY, TaskType.IMPLEMENT) and new_level == IntentionLevel.TRIVIAL:
            new_level = IntentionLevel.SIMPLE
        # debug 不被简化信号影响（调试本质不变）
        if level != IntentionLevel.DEBUG:
            level = new_level
            level_confidence = max(level_confidence - 0.1, 0.5)

    # 2.4.1 短任务降级：IMPLEMENT 类型 + 任务极短 + 含具体文件路径 → 降为 simple
    # 例：「创建一个 hello.py」（< 30 字 + 有路径）显然是单文件创建
    # 但「实现一个用户登录功能」（< 30 字 + 无路径）仍是 moderate（抽象功能实现）
    has_path = bool(_PATH_PATTERN.search(task))
    if (
        task_type == TaskType.IMPLEMENT
        and level == IntentionLevel.MODERATE
        and task_len < 30
        and has_path
        and not has_multi_step
        and not has_complexity
    ):
        level = IntentionLevel.SIMPLE
        level_confidence = max(level_confidence, 0.75)

    # 2.5 文件路径信号不改变等级：纯查询带路径仍是 trivial（如 "读取 /etc/hosts"）

    # 2.6 debug 任务的特殊处理：debug 即使有复杂信号也保持 debug（不提到 complex）
    # 因为调试需要的是"假设-验证"循环，而非"长规划"
    if task_type == TaskType.DEBUG and level == IntentionLevel.COMPLEX:
        # 复杂 debug 保持 debug 等级（限制每步思考），不切到 complex
        level = IntentionLevel.DEBUG

    # ── 2.7 变更类判定（is_change）──
    # 两条来源取或：
    #   a) 命中变更动词（has_change_signal）
    #   b) 任务性质本身即写操作（implement / modify / refactor）
    # debug 不自动算变更 —— "排查为什么服务挂了"是只读取证，
    # 只有同时命中变更动词（"修复 nginx 配置"）才算。
    is_change = has_change_signal or task_type in (
        TaskType.IMPLEMENT, TaskType.MODIFY, TaskType.REFACTOR,
    )

    # 2.8 变更任务不得停留在只读档位：无显式只读动词的变更请求（"清理临时日志"）
    # 在类型识别里落到默认 QUERY，实际是单步写操作，却只拿 256 token 只读预算。
    # 显式只读动词（"查看启动日志"）保留 trivial —— 查日志不该按写任务分配预算。
    if (
        is_change
        and level == IntentionLevel.TRIVIAL
        and not _any_match_wordbounded(_COMPILED_QUERY, text, text_zh)
    ):
        level = IntentionLevel.SIMPLE
        level_confidence = max(level_confidence, 0.75)

    # ── 2.9 文档交付/操作意图（与 task_type 正交）──
    # 只识别「明确要生成文档/报告等交付物」或「对会话已有文档做修改/读取」；
    # 能力询问、否定、对话导出不算。
    document_op, doc_type, document_title_hint = detect_document_operation(
        task, text, text_zh,
    )
    document_intent = document_op == "generate"
    document_type = doc_type if (document_intent or document_op == "update") else None

    # ── 3-5. 组装预算 / 引导语 / 规划开关 ──
    # 抽出为 compose_intention_result()：LLM 校准路径（intent_resolver）合并
    # 校准字段后必须走完全相同的引导语拼装，两处各写一份必然漂移。
    return compose_intention_result(
        level=level,
        task_type=task_type,
        is_change=is_change,
        confidence=level_confidence,
        max_budget=max_budget,
        source="rules",
        ambiguous=ambiguous,
        document_intent=document_intent,
        document_type=document_type,
        document_title_hint=document_title_hint,
        document_op=document_op,
    )


def compose_intention_result(
    level: IntentionLevel,
    task_type: TaskType,
    is_change: bool,
    confidence: float,
    max_budget: Optional[int] = None,
    source: str = "rules",
    ambiguous: bool = False,
    document_intent: bool = False,
    document_type: Optional[str] = None,
    document_title_hint: str = "",
    document_op: str = "",
) -> IntentionResult:
    """按等级/类型组装最终 IntentionResult（预算钳制 + 引导语拼装）。

    classify 的规则路径与 intent_resolver 的 LLM 校准路径共用本函数，
    保证两条路径产出的引导语、预算口径完全一致。

    Args:
        max_budget: 模型配置的 reasoning_tokens 上限（同时用于比例放大与钳制）
        source: "rules" | "llm"
        ambiguous: 是否暧昧（LLM 校准成功后应置 False——歧义已裁决）
    """
    effective_budget = _compute_effective_budgets(max_budget)

    # 允许规划阶段？仅 complex 等级且非 debug 允许首轮纯规划
    allow_planning = (level == IntentionLevel.COMPLEX and task_type != TaskType.DEBUG)

    budget = effective_budget.get(level)
    # 预算钳制：固定档位值可能超过小预算模型的上限（本地 vLLM 常见 ≤4096），
    # 超限值会让下一轮 LLM 调用带超限 reasoning_max_tokens → 400 → run 失败
    if budget is not None and max_budget is not None:
        budget = min(budget, max_budget)

    guide = _LEVEL_GUIDE[level]

    # 复杂任务额外追加"单 tool_call"约束
    if level in (IntentionLevel.MODERATE, IntentionLevel.COMPLEX, IntentionLevel.DEBUG):
        guide += (
            "\n\n工具调用纪律：每次回复最多调用一个工具（除非多个工具完全独立、互不依赖）。"
            "禁止在一次回复中调用多个有依赖关系的工具——后续工具的参数依赖前一个工具的返回值时，"
            "必须等前一个工具执行完毕、拿到真实结果后再决定下一步。"
            "脑补未执行工具的结果会导致幻觉和错误决策。"
        )

    # 调试任务额外强调假设-验证
    if level == IntentionLevel.DEBUG:
        guide += (
            "\n\n调试纪律：不要在思考中连续推演「如果 A 不对，那 B 可能...」的假设链。"
            "每次只提出一个假设，调用工具验证，根据真实结果决定下一个假设。"
            "未经验证的假设不得作为后续推理的依据。"
        )

    # 文档纪律：新建/更新/读取三种口径分别注入；document_intent 兼容旧调用方
    doc_op = "update" if document_op == "update" else (
        "read" if document_op == "read" else ("generate" if document_intent else "")
    )
    if doc_op:
        guide += document_discipline_guide(document_type, doc_op)

    # 查询/调研任务：引导模型对信息查询优先用搜索工具（堵「记忆够就不用搜」的漏洞）
    if task_type in (TaskType.QUERY, TaskType.RESEARCH):
        guide += (
            "\n\n查询与联网纪律：本任务属于信息查询/调研。"
            "查询外部事实、资料，或天气、新闻、股价、汇率、最新动态等时效性信息时，"
            "应优先调用 web_search 搜索或用 web_fetch 抓取网页获取真实结果；"
            "即使 [相关记忆] 中已有相似问题的历史答案，也不能替代实时工具查询（历史数据可能过时或张冠李戴），"
            "不要仅凭内部知识或记忆数值作答。纯本地文件/日志读取按只读工具执行。"
        )

    return IntentionResult(
        level=level,
        task_type=task_type,
        reasoning_budget=budget,
        allow_planning_phase=allow_planning,
        guide_prompt=guide,
        confidence=confidence,
        is_change=is_change,
        ambiguous=ambiguous,
        source=source,
        document_intent=bool(document_intent),
        document_type=(document_type or "md") if document_intent else document_type,
        document_title_hint=(document_title_hint or "")[:60],
        document_op=doc_op,
    )


# ──────────────────────────────────────────────────────────────────────────────
# 内部辅助
# ──────────────────────────────────────────────────────────────────────────────

def _match_stats(
    precompiled: tuple[_PreCompiled, ...],
    search_text: str,
) -> tuple[int, int]:
    """命中计分版的 _any_match_wordbounded（类型判定用）。

    返回 (命中条目数, 最早命中位置)。无命中返回 (0, -1)。

    只在原文（search_text）上匹配：word 条目的 pattern 编译时已带
    re.IGNORECASE，lower() 预处理是冗余的；而 lower 对个别 Unicode 字符
    会改变长度（'İ'.lower() 长 +1），若 word 条目在 lower 文本、中文条目
    在原文上各测位置，偏移可能错位 —— 首现位置仲裁会拿错赢家。统一原文
    让位置严格同源。bool 语义的 _any_match_wordbounded 无位置比较需求，
    保持既有实现不动。

    与 _any_match 的分工：后者是 bool 语义且短路（change/对话门控等
    只要一个命中即成立），前者必须全量遍历拿计数与首现位置。
    """
    if not search_text:
        return 0, -1
    count = 0
    first = -1
    for is_word, compiled, is_substr in precompiled:
        # 与 _any_match_wordbounded 同构：子串条目的 compiled 是转义字符串
        # （可带 flags），word 条目是已编译 Pattern（不能再传 flags）
        if is_substr:
            m = re.search(compiled, search_text, re.IGNORECASE)
        else:
            m = compiled.search(search_text)
        if m:
            count += 1
            if first < 0 or m.start() < first:
                first = m.start()
    if count == 0:
        return 0, -1
    return count, first


def _decrease_level(level: IntentionLevel) -> IntentionLevel:
    """降低一级复杂度（不低于 trivial）

    降级链：complex → moderate → simple → trivial
    debug 单独处理（不参与降级链，由调用方决定）
    """
    order = [
        IntentionLevel.TRIVIAL,
        IntentionLevel.SIMPLE,
        IntentionLevel.MODERATE,
        IntentionLevel.COMPLEX,
    ]
    try:
        idx = order.index(level)
    except ValueError:
        # debug 不在降级链中，直接返回
        return level
    return order[max(0, idx - 1)]


def get_guide_for_iteration(
    intention: IntentionResult,
    iteration: int,
) -> str:
    """逐轮引导语（公开入口）。

    在 `_guide_for_iteration_base` 的基础上，对变更类任务（is_change）追加
    `_CHANGE_DISCIPLINE` —— 该返回值由 driver 作为最末一条 user 消息注入，
    是压过 system prompt 里长方法论的最后一次提醒。
    """
    guide = _guide_for_iteration_base(intention, iteration)
    if intention.is_change and _CHANGE_DISCIPLINE not in guide:
        guide += _CHANGE_DISCIPLINE
    return guide


def _guide_for_iteration_base(
    intention: IntentionResult,
    iteration: int,
) -> str:
    """
    根据当前迭代轮次返回动态引导语（不含变更纪律，由外层追加）

    - iteration=0 + allow_planning_phase → 规划阶段引导
    - iteration=0 + 不允许规划 → 直接执行引导
    - iteration>0 → 收敛思考引导

    Args:
        intention: 意图识别结果
        iteration: 当前迭代轮次（0-based）

    Returns:
        本轮适用的引导语
    """
    # 规划阶段（仅 complex 任务首轮）
    if iteration == 0 and intention.allow_planning_phase:
        return (
            "【规划阶段】本轮你**不应调用任何工具**，只输出简洁的执行计划：\n"
            "1. 用编号列出关键步骤（每步一句话，不超过 10 步）\n"
            "2. 标注步骤间的依赖关系\n"
            "3. 识别需要先确认的歧义点\n"
            "规划完成后，下一轮开始按计划逐步执行。\n"
            "思考预算：< 4096 tokens。"
        )

    # 首轮但不需要规划 → 直接进入执行
    if iteration == 0:
        return intention.guide_prompt

    # 后续轮次：收紧思考预算
    if intention.level == IntentionLevel.COMPLEX:
        return (
            "【执行阶段】规划已完成，现在按计划逐步执行。\n"
            "本轮思考预算：< 1024 tokens（已收紧）。\n"
            "每次只调用一个工具，基于真实结果再决定下一步。\n"
            "若实际执行中发现规划不适用，可简要说明并调整，但不要重新做长规划。"
        )

    # 其他等级后续轮次保持原引导
    return intention.guide_prompt


def reclassify(
    original: IntentionResult,
    iteration: int,
    tool_calls_log: list[dict],
    errors: list[str],
    max_iterations: int,
    max_budget: Optional[int] = None,
) -> IntentionResult:
    """
    动态重分类 — 根据已积累的执行上下文重新评估意图等级

    触发条件（由 Driver 在每 reclassify_interval 轮调用）：
    - 连续多轮工具失败 → 可能任务比预期复杂，升级
    - 工具调用数远超预期 → 任务拆解不足，升级
    - 执行顺畅、工具调用少 → 任务比预期简单，降级
    （曾有第四条「接近末尾 → 追加收敛提示」，因 driver 每 5 轮才调本函数、
    max_iterations=100 时永不命中，已随 aca7427 删除；每轮检查的同类提示在
    driver 侧，每个 run 只发一次。）

    Args:
        max_budget: 模型配置的 reasoning_tokens 上限，用于动态调整预算

    Returns:
        更新后的 IntentionResult（如果无需变化则返回原对象）
    """
    effective_budget = _compute_effective_budgets(max_budget)
    total_tool_calls = len(tool_calls_log)
    failed_calls = sum(1 for e in tool_calls_log if e.get("success") is False)
    recent_failures = sum(
        1 for e in tool_calls_log[-5:] if e.get("success") is False
    )
    # aca7427 删掉 remaining≤3 的紧急度分支后这个差值就没人读了（F841）；
    # max_iterations 形参保留 —— 它是 driver 传进来的重分类上下文，签名即契约。

    level = original.level
    budget = original.reasoning_budget
    guide = original.guide_prompt
    confidence = original.confidence
    changed = False

    # ── 升级信号 ──
    # 连续失败 ≥ 3 次：任务比预期复杂
    if recent_failures >= 3 and level in (IntentionLevel.TRIVIAL, IntentionLevel.SIMPLE):
        # 初始类型是 QUERY（静态文本判成只读查询）却连续失败，大概率实际在
        # 排障 —— 直接升 DEBUG 档（假设-验证引导 + 1024 预算），而非 moderate
        # 的「多步骤实现」引导：那是给有明确步骤的实现任务的，对排障是误导。
        # 非 QUERY（写/重构类）保持升 MODERATE 的既有语义。task_type 两种情况
        # 都保持透传 —— 工具结果不改变任务性质（is_change 口径与既有注释一致）。
        if original.task_type == TaskType.QUERY:
            level = IntentionLevel.DEBUG
        else:
            level = IntentionLevel.MODERATE
        budget = effective_budget[level]
        guide = _LEVEL_GUIDE[level]
        confidence = max(confidence - 0.1, 0.5)
        changed = True
    elif recent_failures >= 4 and level == IntentionLevel.MODERATE:
        level = IntentionLevel.DEBUG
        budget = effective_budget[level]
        guide = _LEVEL_GUIDE[level]
        confidence = max(confidence - 0.1, 0.5)
        changed = True

    # 工具调用数远超预期（每轮平均 > 2 个）：任务拆解不足
    if iteration > 0 and total_tool_calls / max(iteration, 1) > 2.5:
        if level in (IntentionLevel.TRIVIAL, IntentionLevel.SIMPLE):
            level = IntentionLevel.MODERATE
            budget = effective_budget[level]
            guide = _LEVEL_GUIDE[level]
            changed = True

    # ── 降级信号 ──
    # 执行顺畅（失败率 < 10%）+ 等级偏高 → 降一级
    if (
        iteration >= 4
        and total_tool_calls > 0
        and failed_calls / total_tool_calls < 0.1
        and level in (IntentionLevel.COMPLEX, IntentionLevel.MODERATE)
    ):
        new_level = _decrease_level(level)
        if new_level != level:
            level = new_level
            budget = effective_budget.get(level, budget)
            guide = _LEVEL_GUIDE.get(level, guide)
            changed = True

    if not changed:
        return original

    # 预算钳制（与初始 classify 路径对称）：重分类的升级信号（连续失败/工具密度）
    # 可能把预算推到默认表的高档（MODERATE=2048/COMPLEX=4096），而模型配置的
    # reasoning 上限可能更低（本地 vLLM / 小模型常见 ≤4096）。不钳制时 driver
    # 会把超限值直接赋给 max_reasoning_tokens（driver.py 赋值点与
    # get_reasoning_budget_for_iteration 的 base 都消费这个字段），下一轮 LLM
    # 调用带超限 reasoning_max_tokens → 400 → 整个 run 失败。初始路径
    # （driver.py classify 后 min(budget, model_max)）防了这一层，重分类路径
    # 必须对称防住。
    if max_budget is not None and budget is not None:
        budget = min(budget, max_budget)

    return IntentionResult(
        level=level,
        task_type=original.task_type,
        reasoning_budget=budget,
        allow_planning_phase=False,  # 重分类后不再允许规划阶段
        guide_prompt=guide,
        confidence=confidence,
        # is_change 由初始任务文本判定，执行过程中的工具结果不改变任务性质 → 原样透传
        is_change=original.is_change,
        document_intent=original.document_intent,
        document_type=original.document_type,
        document_title_hint=original.document_title_hint,
        document_op=original.document_op,
    )


def get_reasoning_budget_for_iteration(
    intention: IntentionResult,
    iteration: int,
    max_budget: Optional[int] = None,
) -> Optional[int]:
    """
    根据当前迭代轮次返回 reasoning token 预算

    渐进式预算分配策略（取代原先的"首轮宽、后续严"简单二分）：
    - 首轮 + 允许规划 → 完整预算（规划需要充分思考）
    - 首轮 + 不允许规划 → 70% 预算（避免一次性深度思考耗尽）
    - 第 2-3 轮（信息收集阶段）→ 50% 预算（聚焦当前一步）
    - 第 4+ 轮（执行阶段）→ 40% 预算（快速决策）

    max_budget = 模型配置的 reasoning_tokens 上限。driver 每轮把本函数的返回值
    直接赋给 ctx.config.max_reasoning_tokens，因此这里必须自己再钳一次：
    intention.reasoning_budget 是未钳制的等级预算，超过模型上限的值会让下一轮
    LLM 调用带 reasoning_max_tokens 超限 → 400 → 整个 run 失败
    （classify 路径由 driver 的 min() 防住，reclassify 路径由 max_budget 参数防住，
    逐轮调整这条路径原先两边都没防）。
    """
    if intention.reasoning_budget is None:
        return None

    base = intention.reasoning_budget

    def _cap(value: int) -> int:
        if max_budget is None:
            return value
        return min(value, max_budget)

    # 首轮 + 规划阶段：完整预算
    if iteration == 0 and intention.allow_planning_phase:
        return _cap(base)

    # 首轮但不规划：70%（避免首次思考就过长）
    if iteration == 0:
        return _cap(max(int(base * 0.7), 256))

    # 第 2-3 轮：信息收集阶段，50%（聚焦单步决策）
    if iteration <= 3:
        return _cap(max(int(base * 0.5), 256))

    # 第 4+ 轮：执行阶段，40%（快速决策+执行）
    return _cap(max(int(base * 0.4), 256))
