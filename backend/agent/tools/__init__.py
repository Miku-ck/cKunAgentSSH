"""
工具注册中心 — BaseTool / ToolResult / ToolRegistry

所有工具继承 BaseTool，通过 ToolRegistry 注册。
ToolRegistry 生成 OpenAI function calling 格式的 tools 参数，
并负责工具执行（含权限检查由 Hook 层拦截）。
"""
from dataclasses import dataclass, field
from typing import Optional
import asyncio
import contextlib
import logging
import threading

from agent.harness.contracts import ErrorType

logger = logging.getLogger(__name__)


@dataclass
class ToolResult:
    """工具执行结果"""
    success: bool
    output: str
    error: str = ""
    priority: str = "normal"  # 优先级：high（错误/关键）/ normal（常规）/ low（噪声）
    # 可见终端模式：非空时表示命令需交付到可见终端（前端写入 PTY/SSH）后由驱动挂起等待，
    # 结构: {"tool_id": str, "command": str, "session_id": str, "requires_confirm": bool}
    pending_delivery: Optional[dict] = None
    # 执行边界给出的错误分类（ErrorType.value）；未标注时分类器回退关键字判定
    error_kind: Optional[str] = None
    retryable: Optional[bool] = None
    # 交付物元数据（如 document_generate 生成的文档 id/文件名/下载链接）；
    # 非空时随 tool_call_result 透传到 SSE，供前端渲染交付物卡片。
    artifact: Optional[dict] = None


@dataclass
class ToolMeta:
    """工具元数据 — 用于权限判断和成本控制"""
    risk_level: str = "safe"        # safe / moderate / dangerous
    timeout: float = 30.0           # 默认超时（秒）
    cacheable: bool = False         # 结果是否可缓存
    reversible: bool = True         # 操作是否可逆
    # 审查 MINOR：同一调用重复执行是否产生相同结果（只读/覆盖写）。
    # 仅 idempotent 工具允许 TRANSIENT 错误自动重试 — 非幂等工具
    # （write/shell/delete/move/spawn_subagent）重试会放大副作用
    # （命令双跑、写入两次、子 Agent 双启动）。默认 False（安全方向）。
    idempotent: bool = False
    # 问题 5：per-action 风险覆盖。当调用 args 中指定了特定 action 时，
    # PermissionGate 在 prod 环境按此处声明的风险等级处理（默认按 risk_level）。
    # 例如 service_manage 工具 risk_level=moderate，但 stop/restart 在 prod
    # 环境应视为 dangerous（需每次授权），而非 session 级缓存。
    destructive_actions: frozenset[str] = field(default_factory=frozenset)


class BaseTool:
    """所有工具的基类"""
    name: str = ""
    description: str = ""
    parameters: dict | None = None
    meta: ToolMeta | None = None
    # bound_command 返回的命令是否含模型自由文本（schedule_op 的 command 槽位）。
    # True  → safety.classify_command（含「未知动词默认审批」，与 shell_exec 同口径）
    # False → safety.classify_constructed_command（纯代码模板，动词不由模型选，
    #         套用默认审批会把写 /tmp/x.txt 这类普通操作也判 dangerous）
    bound_command_is_free_form: bool = False

    def __init__(self):
        # 深拷贝类级 dict/meta，避免子类类级赋值的 dict 在实例间共享
        # （子类 class ReadFileTool(BaseTool): parameters = {...} 所有实例拿到同一对象）
        import copy
        if self.parameters is not None and type(self) is not BaseTool:
            # 只有子类实例才深拷贝——基类属性保持 None 不变
            self.parameters = copy.deepcopy(self.parameters)
        if self.parameters is None:
            self.parameters = {}
        if self.meta is not None and type(self) is not BaseTool:
            self.meta = copy.deepcopy(self.meta)
        if self.meta is None:
            self.meta = ToolMeta()

    async def execute(self, context: "ToolContext", **kwargs) -> ToolResult:
        """执行工具，子类必须实现"""
        raise NotImplementedError

    @classmethod
    def bound_command(cls, args: dict) -> str | None:
        """本工具将要真实执行的 shell 命令（供内容级安全判定与命令级授权键）。

        默认 None = 不参与（判定退回工具级 ToolMeta.risk_level）。适用于自身不接收
        自由命令、但内部拼出 shell 串落地的工具 — 否则 `file_write(path=
        /root/.ssh/authorized_keys)` 只按 moderate 放行，而等价的重定向写法会被
        safety.classify_command 判 hardline，同一副作用两种结论。

        约定：由 execute() 实际使用的同一个 `*_cmd` 模板函数派生（模板与提取器同处
        一文件，防漂移），自由文本槽位原样返回、自身模板的 payload 用占位符。
        """
        return None


@dataclass
class ToolContext:
    """工具执行上下文 — 传入工具的运行时信息"""
    ssh_session_id: str = ""        # SSH 会话 ID（SSH 模式）
    conversation_id: str = ""
    agent_run_id: str = ""
    operation_id: str = ""
    # 审查修复（P2 E6）：子 Agent / spawn_subagent 需要向主 Agent 的
    # CostTracker 上报 LLM token 用量（原实现子 Agent 调用的 token 完全丢失）。
    # None 表示无追踪器（如无头定时调度 run）
    cost_tracker: object | None = None
    # 可见终端模式：True 时 shell_exec 不 headless 执行，而是登记待交付到可见终端
    visible_terminal: bool = False
    # 目标环境标记（test/prod）— 生产高风险命令需确认
    environment: str = "test"
    # 侦察子 Agent 的治理通道（spawn_subagent 专用，harness.run 注入）：
    # 携带主 run 的 (reins, saddle) 引用，让子 Agent 自己 ReAct 循环里的每次工具
    # 调用过【同一套】PRE/POST 拦截器与 Saddle 沙箱 —— 权限/内容级判定/审计链
    # 全部复用主链路实例，不复制第二套判定（两套判定必然漂移）。
    # None = 无治理（老调用方 / 单测直连工具）：spawn_subagent 据此拒绝启动，
    # 绝不降级成免审路径。
    governance: object | None = None
    # 专家限定的记忆可见范围。None = 沿用 context_scopes 的既有口径；
    # [] = 明确不读任何记忆（与 None 语义不同，不能被 `or` 合并掉）。
    memory_scopes: list[str] | None = None
    # run 级共享环境绑定状态（与 RunContext.metadata["env_binding"] 同一个 dict 引用）：
    # ssh_connect 等改变执行目标会话的工具写入 pending_session，由 POST_TOOL_CALL 的
    # SessionBindingRein 消费并原地更新 RunContext.ssh_session_id / environment。
    env_binding: Optional[dict] = None
    # 本轮 RunContext.metadata 共享引用（Saddle 注入）：plan_write / plan_step 读写
    # 计划执行标记（_plan_touched_in_run / _plan_dirty 等）。None = 直连工具未注入。
    metadata: Optional[dict] = None


def _schema_type_ok(schema_type: str, value) -> bool:
    """Return True if *value* matches the JSON Schema *schema_type*.

    Covers the subset actually used by cKunAgent tools: string/integer/number/
    boolean/array/object. ``integer`` deliberately rejects ``bool`` (``True`` is
    JSON true, but also Python ``int`` — LLM 偶尔传 ``true`` 当 ``1`` 不应静默通过).
    """
    if schema_type == "string":
        return isinstance(value, str)
    if schema_type == "boolean":
        return isinstance(value, bool)
    if schema_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if schema_type == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if schema_type == "array":
        return isinstance(value, list)
    if schema_type == "object":
        return isinstance(value, dict)
    return True


def _schema_type_name(schema_type: str) -> str:
    return {
        "string": "字符串", "integer": "整数", "number": "数字",
        "boolean": "布尔", "array": "数组", "object": "对象",
    }.get(schema_type, schema_type)


def _actual_type_name(value) -> str:
    if isinstance(value, bool):
        return "布尔"
    if isinstance(value, int):
        return "整数"
    if isinstance(value, float):
        return "数字"
    if isinstance(value, str):
        return "字符串"
    if isinstance(value, list):
        return "数组"
    if isinstance(value, dict):
        return "对象"
    return type(value).__name__


def _validate_value(schema: dict | None, value, path: str) -> list[str]:
    """Recursively validate *value* against JSON Schema subset *schema*.

    Returns a list of concise Chinese error strings (valid ⇒ empty list).
    """
    if not isinstance(schema, dict) or not schema:
        return []

    errs: list[str] = []
    schema_type = schema.get("type")

    # 类型检查失败就不下钻（避免一串误导性错误）
    if schema_type and not _schema_type_ok(schema_type, value):
        errs.append(
            f"{path} 类型应为 {_schema_type_name(schema_type)}，"
            f"实际为 {_actual_type_name(value)}"
        )
        return errs

    # enum（string/integer 都可能出现）
    if "enum" in schema and value not in schema["enum"]:
        errs.append(f"{path} 取值 {value!r} 不在允许范围 {schema['enum']}")

    # 数值约束
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errs.append(f"{path} 应 ≥ {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errs.append(f"{path} 应 ≤ {schema['maximum']}")

    # 字符串长度
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errs.append(f"{path} 长度应 ≥ {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errs.append(f"{path} 长度应 ≤ {schema['maxLength']}")

    # 数组
    if isinstance(value, list) and schema_type == "array":
        if "minItems" in schema and len(value) < schema["minItems"]:
            errs.append(f"{path} 至少 {schema['minItems']} 项")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errs.append(f"{path} 至多 {schema['maxItems']} 项")
        items_schema = schema.get("items")
        if items_schema:
            for i, item in enumerate(value):
                errs.extend(_validate_value(items_schema, item, f"{path}[{i}]"))

    # 对象（重点：required / additionalProperties / 递归 properties）
    if isinstance(value, dict) and schema_type == "object":
        props = schema.get("properties") or {}
        required = schema.get("required") or []

        # a) 缺少必填字段（有 properties 声明且含 required 才检查）
        missing = [k for k in required if k not in value]
        if missing:
            errs.append(f"缺少必填字段 {missing}")

        # b) additionalProperties:false → 拦截一切未声明字段。
        #    显式 false 才收紧；缺省或 true 按 JSON Schema 兜底语义放行（向后兼容
        #    不声明 additionalProperties 的老工具 / 只声明 {} 的测试桩）。
        if schema.get("additionalProperties") is False:
            extra = set(value) - set(props)
            if extra:
                errs.append(
                    f"非法字段 {sorted(extra)}"
                    f"（工具仅接受字段 {sorted(props) or '（无）'}）"
                )

        # c) 递归已声明字段
        for k, sub_schema in props.items():
            if k in value:
                errs.extend(_validate_value(sub_schema, value[k], f"{path}.{k}"))

    return errs


def validate_args(parameters: dict | None, args: dict, tool_name: str = "") -> list[str]:
    """Validate tool call *args* against its JSON Schema *parameters*.

    Returns a list of human-readable error strings. Empty ⇒ valid.
    """
    if not parameters:
        return []
    return _validate_value(parameters, args, "$")


def build_correct_usage_example(parameters: dict | None, tool_name: str) -> str:
    """Build a minimal correct-usage JSON snippet from the schema's required fields."""
    import json
    if not parameters or parameters.get("type") != "object":
        return ""
    props = parameters.get("properties") or {}
    required = parameters.get("required") or []
    sample: dict = {}
    for k in required[:3]:
        sub = props.get(k, {})
        if "enum" in sub:
            sample[k] = sub["enum"][0]
        else:
            sample[k] = {
                "string": "<文本>", "integer": 1, "boolean": False,
                "array": [], "number": 0, "object": {},
            }.get(sub.get("type", ""), "<值>")
    return json.dumps(sample, ensure_ascii=False) if sample else ""


# 统一硬时限：ToolMeta.timeout 是工具声明的业务时限，注册表再罩一层 deadline。
# 留一点余量是为了让工具自己的 asyncio.timeout（如 web_fetch）先触发、保留其更具体
# 的报错；硬时限只兜底那些没自己做时限的工具，避免一次调用钉死整个 run。
_TOOL_TIMEOUT_MARGIN_RATIO = 0.05
_TOOL_TIMEOUT_MARGIN_CAP_S = 1.0
# 取消后给工具 finally 的回收窗口；超时本身不能变成无限等待。
_TOOL_CLEANUP_GRACE_S = 2.0


def _consume_task_result(task: asyncio.Task) -> None:
    """回收被放弃任务的异常，避免事件循环末尾冒出未取用的异常告警。"""
    if task.cancelled():
        return
    with contextlib.suppress(Exception):
        task.exception()


def _hard_timeout_s(timeout_s: float) -> float:
    """把工具声明的时限换算成注册表硬 deadline（带小余量）。"""
    try:
        base = float(timeout_s)
    except (TypeError, ValueError):
        base = 30.0
    if base <= 0:
        base = 30.0
    margin = min(_TOOL_TIMEOUT_MARGIN_CAP_S, max(0.1, base * _TOOL_TIMEOUT_MARGIN_RATIO))
    return base + margin


async def _execute_with_deadline(
    tool: BaseTool, context: "ToolContext", args: dict, timeout_s: float,
) -> ToolResult:
    """在硬时限内执行工具；到点取消协程、等待清理完成，返回失败结果。

    不用裸 `await tool.execute(...)`：工具内部可能起子进程 / SSH 通道，超时后若只抛
    TimeoutError 而不 await 取消完成，finally 来不及跑，资源会悬空。用独立 task +
    shield 是为了把「外层取消」和「工具自身超时」两条路径都收口到这里。
    """
    deadline = _hard_timeout_s(timeout_s)
    task = asyncio.create_task(tool.execute(context=context, **args))
    task.add_done_callback(_consume_task_result)
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=deadline)
    except asyncio.TimeoutError:
        task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=_TOOL_CLEANUP_GRACE_S)
        except asyncio.TimeoutError:
            logger.error("工具 %s 超时后清理超过 %.1fs，放弃等待（可能有悬空资源）",
                         tool.name, _TOOL_CLEANUP_GRACE_S)
        except asyncio.CancelledError:
            # 工具响应取消时自身抛 CancelledError，这是清理正常的信号；
            # 只有外层 run 真的被取消才继续向外抛，不能把用户中断吞掉。
            cur = asyncio.current_task()
            if cur is not None and cur.cancelling():
                raise
        except Exception:
            logger.debug("工具 %s 取消清理阶段异常", tool.name, exc_info=True)
        logger.warning("工具 %s 执行超过 %.1fs，已取消并回收", tool.name, deadline)
        return ToolResult(
            success=False,
            output="",
            error=(f"工具 {tool.name} 执行超过 {timeout_s:g}s 已超时，执行已取消"
                   "（部分副作用可能已发生）"),
            priority="high",
            error_kind=ErrorType.TRANSIENT.value,
        )
    except asyncio.CancelledError:
        # 外层 run 被取消：取消必须传给工具，并等它的 finally 跑完再向外抛
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(asyncio.shield(task), timeout=_TOOL_CLEANUP_GRACE_S)
        raise


class ToolRegistry:
    """工具注册中心"""

    def __init__(self):
        self._tools: dict[str, BaseTool] = {}
        self._lock = threading.RLock()  # 线程安全

    def register(self, tool: BaseTool) -> None:
        """注册工具"""
        if not tool.name:
            raise ValueError("工具必须定义 name 属性")
        with self._lock:
            self._tools[tool.name] = tool
        logger.info("注册工具: %s (risk=%s)", tool.name, tool.meta.risk_level)

    def unregister(self, name: str) -> None:
        """注销工具"""
        with self._lock:
            if name in self._tools:
                del self._tools[name]

    def get(self, name: str) -> BaseTool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools.keys())

    def schemas(self) -> list[dict]:
        """获取工具 schema 列表"""
        with self._lock:
            snapshot = list(self._tools.values())

        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                }
            }
            for tool in snapshot
        ]

    async def execute(self, name: str, args: dict, context: ToolContext) -> ToolResult:
        """执行工具调用。

        进入工具自身的 execute 之前先用 parameters 对 args 做一次 schema 校验：
        缺失必填字段 / 多余字段 / 类型不对 / enum 越界 / 数值越界都会被拦截，错误信息里
        带一个「正确用法」最小示例，模型看到就知道怎么改（few-shot 式错误回返，不进
        上下文）。校验留在这层而非 BaseTool.execute，是为了不干扰个别工具自定义的参数
        检查（如 job_run 对 command/shell 关键字段的显式拒绝语义）。
        """
        tool = self._tools.get(name)
        if not tool:
            return ToolResult(
                success=False, output="", error=f"未知工具: {name}",
                error_kind=ErrorType.INVALID_ARGS.value,
            )

        ve = validate_args(tool.parameters, args or {}, name)
        if ve:
            example = build_correct_usage_example(tool.parameters, name)
            msg = (
                f"工具 `{name}` 参数校验失败：{'；'.join(ve)}。"
                + (f"示例：{example}" if example else "")
            )
            logger.info("参数校验拒绝 %s: %s", name, ve)
            return ToolResult(
                success=False, output="", error=msg,
                error_kind=ErrorType.INVALID_ARGS.value,
            )

        try:
            return await _execute_with_deadline(
                tool, context, args or {}, getattr(tool.meta, "timeout", 30.0),
            )
        except Exception as e:
            logger.exception("工具 %s 执行异常", name)
            return ToolResult(
                success=False, output="", error=str(e),
                error_kind=ErrorType.FATAL.value,
            )


def create_registry() -> ToolRegistry:
    """创建工具注册中心，注册全部内置工具（work/ide 移除后 mode 轴已坍缩）"""
    # 时序契约（⚠️ 勿提前到模块顶层）：builtin/* 反向 import 本包的 BaseTool，
    # 顶层互拉会形成导入环。此处惰性导入时本包已完整初始化，BaseTool 必然
    # 已定义 —— 任何新工具模块也必须遵循「只在包外函数体内 import 本包」。
    from agent.tools.builtin import register_builtin_tools

    registry = ToolRegistry()
    register_builtin_tools(registry)
    return registry
