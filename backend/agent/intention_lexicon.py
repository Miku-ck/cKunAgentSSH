"""
意图识别 — 信号词典与预编译注册表（数据层）。

2026-12-02 自 intention.py 拆出（大文件纪律）：enums + 各任务类型 marker 词典 +
预编译注册表（_COMPILED_*）+ 任务候选/置信表 + 等级预算与指南文案。本文件是
叶子数据层（只依赖 stdlib），intention.py 持有全部分类器逻辑并反向引用这里的
编译产物；外部导入面（flow/driver/routes/契约测试）经 intention.py 的模块属性
保持原路径不变。方向必须单向：本文件不得 import intention，否则拆分制造出
当初要消灭的环。
"""

from __future__ import annotations

import re

from enum import Enum

from typing import Optional

class IntentionLevel(str, Enum):
    TRIVIAL = "trivial"
    SIMPLE = "simple"
    MODERATE = "moderate"
    COMPLEX = "complex"
    DEBUG = "debug"


class TaskType(str, Enum):
    QUERY = "query"          # 纯查询/只读
    IMPLEMENT = "implement"  # 新功能
    MODIFY = "modify"        # 修改既有代码
    REFACTOR = "refactor"    # 重构
    DEBUG = "debug"          # 调试
    RESEARCH = "research"    # 调研/分析
    CONVERSATION = "conversation"  # 纯对话（问候/身份/能力询问/闲聊），不调工具、不查记忆

# ──────────────────────────────────────────────────────────────────────────────
# 信号词典（中文优先，含少量英文同义词）
# ──────────────────────────────────────────────────────────────────────────────

# 强信号：明确指示任务类型（按优先级从高到低匹配）
_REFACTOR_MARKERS = [
    "重构", "重写", "改造", "重新设计", "重新组织", "结构优化",
    "refactor", "rewrite", "restructure",
]
_IMPLEMENT_MARKERS = [
    "实现", "新增", "添加", "创建一个", "做一个", "开发",
    "implement", "add ", "create a", "build a",
]
_DEBUG_MARKERS = [
    "修复", "解决", "bug", "报错", "错误", "异常", "不工作", "失败", "为什么",
    "排查", "诊断", "定位", "无法", "不能", "卡住", "卡死",
    # 事故口语词：CONVERSATION 快速路径曾漏掉「在吗，服务器挂了」——
    # 「挂了」不在任何词典、无路径无数字 → 判成纯对话 → 工具被物理清空，
    # 智能体只能对生产故障幻觉应答。宁滥勿缺：多收的代价只是把一条闲聊
    # 推去调工具，漏收的代价是对着事故说「你好呀」。
    # down 走词边界匹配（"download"/"shutdown" 不误命中）；500 不收（数字
    # 太通用，"等 500ms" 会误命中），错误码只收 502/503/504 这类身份强的。
    "挂了", "宕机", "崩了", "崩溃", "爆了", "连不上", "连接不上",
    "拒绝连接", "访问被拒绝", "被拒绝", "connection refused",
    "down", "502", "503", "504",
    "fix", "debug", "error", "exception", "broken", "why ",
]
_RESEARCH_MARKERS = [
    "分析", "调研", "评估", "审查", "review", "检查", "explain", "理解",
]
_QUERY_MARKERS = [
    "读取", "列出", "查看", "显示", "show ", "list ", "cat ", "看一下", "查看一下",
    # 只读动词的高频口语形态。缺一条就被纯对话快速路径吞掉，而 driver 对
    # CONVERSATION 清空工具表 —— "你好，看下磁盘" 于是物理上跑不了任何命令。
    # 刻意不收 "what is"/"see"：前者命中身份询问（"what is your name"），
    # 后者是闲聊高频词（"nice to see you"），代价是把纯对话推去调工具。
    "看下", "看看", "查下", "查查", "查询", "统计",
    "check", "inspect", "verify", "status", "look at", "how many", "how much",
]
_MODIFY_MARKERS = [
    "修改", "改为", "改成", "替换", "更新", "调整", "改一下", "改下", "rename",
]

# 变更信号：任务可能改变目标机 / 代码库状态（文件、服务、包、权限、版本库）
# 与 TaskType 正交 —— task_type 说"做什么性质的事"，is_change 说"有没有副作用"。
# 判定偏保守（宁滥勿缺）：误判为变更的代价是多说一段影响说明；
# 漏判的代价是变更命令只拿到只读方法论 → 代价不对称。
# 注意：_any_match_wordbounded 对纯 ASCII 词做词边界匹配（"rm" 不命中 "confirm"，
# "start" 不命中 "start.sh"），故英文标记一律不带尾随空格，否则退化为子串匹配。
_CHANGE_MARKERS = [
    # 服务 / 进程生命周期
    "重启", "停止", "启动", "关掉", "关闭服务", "杀掉", "杀死", "重新加载",
    "restart", "stop", "start", "reload", "kill",
    # 文件 / 配置变更
    # 注意：不收录"执行/运行/run/exec" —— "执行 df -h" 也是纯只读，
    # 而"运行部署脚本"已被"部署"命中，无需借助通用动词。
    "删除", "删掉", "移除", "清理", "清空", "覆盖", "写入", "新建",
    "重命名", "移动", "改配置", "修复",
    "rm", "mv", "cp", "chmod", "chown", "mkdir", "truncate", "fix",
    # 部署 / 发布 / 容量与数据
    "部署", "发布", "上线", "回滚", "回退", "扩容", "缩容", "迁移", "备份", "恢复",
    "deploy", "rollback", "scale",
    # 包管理 / 提权
    "安装", "卸载", "升级", "降级", "apt-get", "yum", "dnf", "apk",
    "install", "uninstall", "upgrade", "sudo",
    # 版本控制
    "提交", "推送", "合并", "拉取",
    "commit", "push", "pull", "merge", "rebase", "checkout", "reset",
]

# 纯对话信号：问候/身份询问/能力询问/闲聊 — 不需要工具、不需要记忆、不需要规划
# 优先级最高（先判定，避免被其他 markers 误吞）
_CONVERSATION_MARKERS = [
    # 身份询问
    "你是什么", "你是谁", "你叫什么", "你的名字", "你是哪个", "你用的是",
    "什么模型", "哪个模型", "模型是什么", "你是ai", "你是机器人",
    "你是gpt", "你是claude", "你是qwen", "你是llama", "你是glm",
    "what are you", "who are you", "which model", "what model",
    # 能力询问
    "你能做什么", "你会什么", "你能帮我", "可以做什么", "擅长什么",
    "有什么功能", "能干什么", "what can you do",
    # 问候/闲聊
    "你好", "您好", "hi", "hello", "hey", "早上好", "下午好", "晚上好",
    "谢谢", "感谢", "thanks", "thank you", "再见", "拜拜", "bye",
    "在吗", "在不在", "你是真的", "你是真人",
]

# 否定/简化信号：与上面的强信号结合，降低复杂度
_SIMPLIFY_MARKERS = [
    "只是", "仅仅", "快速", "简单", "只改", "只读", "just ", "simply ", "only ",
]

# 结构信号：暗示多步骤/需要规划
# 注意：中文条目走的是子串匹配（_any_match_wordbounded 只对纯 ASCII 做词边界），
# 所以单字「先」会命中「优先/领先/率先」，"调整任务优先级" 曾被判成多步骤
_MULTI_STEP_MARKERS = [
    "然后", "接着", "第一步", "第二步", "第三步", "首先", "其次", "最后",
    "步骤", "phase", "step 1", "step 2",
]

# 复杂度提升信号：暗示需要全局思考
# 同上，中文按子串匹配 —— 「系统/所有/全部」在运维提问里是日常词
# （"查看系统负载""列出所有进程"），命中它们会把只读查询抬成 complex，
# 白付一轮「只规划不调工具」的开销，故此处只留真正指向全局改造的短语。
# 「整个」「全量」同理已删：「查看整个 /var/log 目录」「统计全量容器」
# 都是只读批量查询，命中只会把 trivial 抬成 moderate（256→2048 预算）
# 还附带「每次最多一个工具」纪律 —— 对批量统计是逆优化（渐进收集引导
# 反而鼓励先概览后批量）。「模块」「架构」「性能优化」保留：指代码结构
# 时确实是全局改造信号。
_COMPLEXITY_MARKERS = [
    "模块", "架构", "性能优化",
    "整个项目", "整个目录",
]

# 文件路径信号：暗示需要操作文件系统
_PATH_PATTERN = re.compile(r"[a-zA-Z0-9_\-/\\]+\.[a-zA-Z]{1,8}")

# ── 文档生成意图信号（与 TaskType 正交：识别"要不要产出文档 + 什么类型"）──
# 判定口径：必须同时命中「文档动作」与「文档名词/格式」，再排除否定/能力询问/
# 对话导出/代码任务。不新增 TaskType 枚举值，保持既有 7 类与路由契约稳定。
_DOC_ACTION_MARKERS = [
    "生成", "撰写", "编写", "起草", "写一份", "写一个", "写个", "写一篇", "帮我写",
    "写", "整理成", "整理为", "汇总成", "总结成", "输出一份", "出一份", "做一份",
    "制作", "generate", "write", "draft", "compose", "produce", "prepare",
]
_DOC_NOUN_MARKERS = [
    "文档", "报告", "方案", "手册", "指南", "说明书", "白皮书", "计划书", "总结",
    "纪要", "备忘录", "readme", "sop", "runbook", "wiki", "技术方案", "设计方案",
    "巡检报告", "分析报告", "评估报告", "排查报告",
    "word", "docx", "pdf", "excel", "xlsx", "ppt", "pptx", "markdown", "txt",
]
_DOC_NEGATION_MARKERS = [
    "不要生成", "不用生成", "不需要生成", "别生成", "无需生成",
    "不要写", "不用写", "不需要写", "别写", "无需写",
    "不要输出", "不需要文档", "不需要报告", "不用文档",
    "don't write", "do not write", "no need to generate", "without generating",
    "导出对话", "导出聊天", "导出消息", "对话导出", "聊天记录导出",
]
_DOC_QUESTION_RE = re.compile(
    r"(能不能|可不可以|能否|是否可以|是否支持|有没有.{0,8}(生成|写|输出)|"
    r"支持.{0,8}(生成|写|输出)|能.{0,8}(生成|写|输出)|可以.{0,8}(生成|写|输出)|"
    r"会.{0,8}(生成|写|输出)|怎么.{0,8}(生成|写|输出)|如何.{0,8}(生成|写|输出)|"
    r"怎样.{0,8}(生成|写|输出))"
)
_DOC_REQUEST_QUALIFIERS = (
    "帮我", "给我", "请帮", "一份", "一个", "一篇", "这篇", "根据", "关于",
    "整理", "总结", "把", "将", "撰写", "起草", "编写",
)
_DOC_FORMAT_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("docx", ("docx", "word")),
    ("pdf", ("pdf",)),
    ("xlsx", ("xlsx", "excel", "电子表格", "工作簿", "spreadsheet")),
    ("pptx", ("pptx", "ppt", "幻灯片", "演示文稿")),
    ("md", ("markdown", "md")),
    ("txt", ("txt", "纯文本", "文本文件")),
)
_DOC_TITLE_RE = re.compile(
    r"《([^》]{1,60})》|(?:名为|标题为|题为|叫做)\s*[「『\"']?([^\s，。,.!?！？「」『』\"']{1,60})"
)

# ── 多轮文档操作信号（P1：基于会话最近产物的修改/转换 update 与读取 read）──
# 判定口径比生成更严：必须同时具备「指代（刚才/那份/文档 id）」+「操作动词」+
# 「文档名词或格式」，避免把普通代码修改/日志查询误判成文档操作。
_DOC_OP_VERBS = [
    "改成", "改为", "改一下", "改下", "改", "修改", "调整", "更新", "润色", "优化",
    "重写", "改写", "重命名", "改名", "补充", "追加", "续写", "扩展", "扩充",
    "加上", "加一节", "加一段", "加一章", "加个", "删掉", "删除", "删除一节", "去掉",
    "转换", "转成", "转为", "导成", "导出为", "导出成",
    "change", "modify", "update", "revise", "convert", "add a section",
]
_DOC_OP_READ_VERBS = [
    "读一下", "读一读", "读读", "阅读", "打开", "预览", "看一下", "看看", "查看",
    "通读", "念一下", "读出",
    "read", "open", "preview", "show",
]
_DOC_OP_READ_QUESTION_RE = re.compile(
    r"(写了?(什么|啥)|什么内容|内容是(什么|啥)|内容呢|里面(写|有)了?(什么|啥)|"
    r"讲的?了?(什么|啥)|说(了)?什么)"
)
_DOC_OP_DEICTIC_MARKERS = [
    "刚才", "刚刚", "刚生成", "刚写", "刚做", "上一份", "上一个", "上一篇", "上一条",
    "前面", "上面", "上述", "这份", "那份", "这个文档", "那个文档", "该文档", "此文档",
    "这个报告", "那份报告", "这个方案", "那份方案", "这个表格", "那份表格",
    "生成的文档", "生成的报告", "生成的那份", "之前那份", "之前那份文档",
    "previous document", "last document", "the document above", "just generated",
]
_DOC_OP_ID_RE = re.compile(r"(?<![0-9a-zA-Z])[0-9a-f]{12}(?![0-9a-zA-Z])")


# ──────────────────────────────────────────────────────────────────────────────
# 预算/引导配置
# ──────────────────────────────────────────────────────────────────────────────

# 各等级默认预算（thinking tokens）
_LEVEL_BUDGET: dict[IntentionLevel, Optional[int]] = {
    IntentionLevel.TRIVIAL: 256,
    IntentionLevel.SIMPLE: 512,
    IntentionLevel.MODERATE: 2048,
    IntentionLevel.COMPLEX: 4096,
    IntentionLevel.DEBUG: 1024,
}

# 各等级引导语（注入到 system_prompt 末尾）
_LEVEL_GUIDE: dict[IntentionLevel, str] = {
    IntentionLevel.TRIVIAL:
        "思考预算：本任务为简单只读或对话型操作，思考应极简（< 256 tokens）。"
        "**区分对话与查询**：纯对话问题（如身份、问候、能力询问）直接简洁回答，不要调用工具；"
        "查询信息类任务（问天气、新闻、股价、资料、实时数据或外部事实）应优先调用对应工具"
        "（联网信息优先 web_search / web_fetch）获取真实结果，不要凭记忆或内部知识直接作答；"
        "基于结果简短回答即可，不要做长篇规划。",
    IntentionLevel.SIMPLE:
        "思考预算：本任务为单步写操作，思考应简洁（< 512 tokens），"
        "明确目标路径与改动内容后直接执行，避免冗余推演。",
    IntentionLevel.MODERATE:
        "思考预算：本任务为多步骤实现，每轮思考应聚焦当前一步（< 2048 tokens），"
        "执行一步看结果再决定下一步，不要一次性在脑中走完所有步骤。"
        "每次只调用一个工具；若多个工具互不依赖可并行，但禁止基于未执行工具的想象结果做后续决策。",
    IntentionLevel.COMPLEX:
        "思考预算：本任务为复杂规划/重构，首轮允许较长思考（< 4096 tokens）做整体规划，"
        "但**首轮规划阶段不要调用工具**，只输出步骤清单。"
        "从第二轮起，每步思考必须收敛到 < 1024 tokens，逐步执行并基于真实结果决策。"
        "禁止在一次回复中调用多个有依赖关系的工具。",
    IntentionLevel.DEBUG:
        "思考预算：本任务为调试，每步思考应聚焦当前观察（< 1024 tokens）。"
        "调试的本质是「假设-验证-修正」，每步先提出假设→调用工具验证→基于结果修正假设，"
        "禁止在脑中连续推演多个未验证的假设。",
}

# 变更纪律（is_change=True 时追加到逐轮引导）
# 为什么不只靠 system prompt 里的 OPS_METHOD_CHANGE：driver 把本函数的返回值
# 作为**最后一条 user 消息**注入，是注意力最强的位置；而系统提示里的完整方法论
# 在长上下文中会被稀释。只读任务短路了，变更任务需要在尾部再钉一次。
_CHANGE_DISCIPLINE = (
    "\n\n[变更纪律] 本任务会改变目标机状态：动手前先用只读工具确认现状，"
    "执行前说明做什么 / 影响范围 / 是否可逆 / 如何回滚，"
    "一次只做一个变更并立即验证，目标含糊时先列出候选等用户确认。"
)

# classify() 对同一组 marker 列表调用 _any_match_wordbounded 约 8 次（每级任务类型判断一次），
# 每次 70+ 个 marker 各自 re.compile + re.search 是纯粹的重复开销。
# 编译后的 (is_word, compiled_or_escaped, is_regex) 元组在模块生命周期内缓存。
_PreCompiled = tuple[bool, re.Pattern | str, bool]


def _precompile_markers(markers: list[str]) -> tuple[_PreCompiled, ...]:
    """模块加载时一次性预编译 marker 正则/子串描述符。

    返回值可被 _any_match_wordbounded 复用，消除每次调用的 re.compile 开销。
    """
    result: list[_PreCompiled] = []
    for m in markers:
        w = m.strip()
        if not w:
            continue
        # 含空格或非 ASCII 字母数字 _：直接 substring 匹配（短语足够特异）
        if ' ' in w or not re.fullmatch(r'[A-Za-z0-9_]+', w):
            result.append((False, re.escape(w), True))  # (非整词, 转义文本, 走substring)
            continue
        # 纯 ASCII 字母数字：前后不能是字母数字或常见代码/文件名分隔符
        pattern = (
            rf'(?<![A-Za-z0-9._/\\()\-]){re.escape(w)}'
            rf'(?![A-Za-z0-9._/\\()\-])'
        )
        result.append((True, re.compile(pattern, re.IGNORECASE), False))
    return tuple(result)


def _any_match_wordbounded(
    precompiled: tuple[_PreCompiled, ...],
    text: str,
    search_text: str,
) -> bool:
    """词边界感知的 marker 匹配（避免英文 marker 误命中文档名/代码片段）。

    纯 ASCII 字母数字 marker 走词边界匹配（'list' 不命中 'list()'），
    含空格/中文/连字符 marker 走子串匹配。intention.py 与 document_intent.py
    共用这一份实现（经本叶子模块导入，避免两份逻辑漂移）。
    """
    if not text:
        return False
    for is_word, compiled, is_substr in precompiled:
        if is_substr:
            if re.search(compiled, search_text, re.IGNORECASE):
                return True
        elif compiled.search(text):
            return True
    return False


# 全量 marker 预编译：覆盖 classify / reclassify / _any_match_wordbounded 全部调用点
_COMPILED_REFACTOR = _precompile_markers(_REFACTOR_MARKERS)
_COMPILED_IMPLEMENT = _precompile_markers(_IMPLEMENT_MARKERS)
_COMPILED_DEBUG = _precompile_markers(_DEBUG_MARKERS)
_COMPILED_RESEARCH = _precompile_markers(_RESEARCH_MARKERS)
_COMPILED_QUERY = _precompile_markers(_QUERY_MARKERS)
_COMPILED_MODIFY = _precompile_markers(_MODIFY_MARKERS)
_COMPILED_CHANGE = _precompile_markers(_CHANGE_MARKERS)
_COMPILED_CONVERSATION = _precompile_markers(_CONVERSATION_MARKERS)
_COMPILED_SIMPLIFY = _precompile_markers(_SIMPLIFY_MARKERS)
_COMPILED_MULTI_STEP = _precompile_markers(_MULTI_STEP_MARKERS)
_COMPILED_COMPLEXITY = _precompile_markers(_COMPLEXITY_MARKERS)
_COMPILED_DOC_ACTION = _precompile_markers(_DOC_ACTION_MARKERS)
_COMPILED_DOC_NOUN = _precompile_markers(_DOC_NOUN_MARKERS)
_COMPILED_DOC_NEGATION = _precompile_markers(_DOC_NEGATION_MARKERS)
_COMPILED_DOC_FORMATS: tuple[tuple[str, tuple[_PreCompiled, ...]], ...] = tuple(
    (fmt, _precompile_markers(list(markers))) for fmt, markers in _DOC_FORMAT_MARKERS
)
_COMPILED_DOC_OP_VERBS = _precompile_markers(_DOC_OP_VERBS)
_COMPILED_DOC_OP_READ_VERBS = _precompile_markers(_DOC_OP_READ_VERBS)
_COMPILED_DOC_OP_DEICTIC = _precompile_markers(_DOC_OP_DEICTIC_MARKERS)

# 任务类型候选表：命中计分制使用。列表顺序即「同分且同首现位置」时的
# 回落优先级（与改造前的 elif 链一致：refactor > debug > research >
# implement > modify > query）。
_TYPE_CANDIDATES: tuple[tuple[TaskType, tuple[_PreCompiled, ...]], ...] = (
    (TaskType.REFACTOR, _COMPILED_REFACTOR),
    (TaskType.DEBUG, _COMPILED_DEBUG),
    (TaskType.RESEARCH, _COMPILED_RESEARCH),
    (TaskType.IMPLEMENT, _COMPILED_IMPLEMENT),
    (TaskType.MODIFY, _COMPILED_MODIFY),
    (TaskType.QUERY, _COMPILED_QUERY),
)

# 各类型的基础置信度（沿用原 elif 链拍定的档位；classify 会再按命中数
# 加成、按类型冲突数折减，见 classify 第 1 步）
_TYPE_BASE_CONF: dict[TaskType, float] = {
    TaskType.REFACTOR: 0.9,
    TaskType.DEBUG: 0.85,
    TaskType.RESEARCH: 0.75,
    TaskType.IMPLEMENT: 0.8,
    TaskType.MODIFY: 0.75,
    TaskType.QUERY: 0.8,
}

