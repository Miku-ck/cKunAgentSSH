"""依赖方向铁律：`knowledge/*` 是中立存储，两个消费方单向依赖它。

守三件事：
1. `knowledge/*` 不 import `bot.*` / `agent.tools.*` / `routes.*`（反向依赖会把
   运维 Agent 与 cKunBot 两条线上域重新耦在一起）；
2. `knowledge/*` 不碰记忆域的 `agent.memory.{mstore,retriever}` —— 记忆检索不查
   知识表，知识检索不查 memories；
3. `bot/knowledge_note.py` 不调 Agent 工具、不调 LLM —— `bot/state.py` 的根基是
   「0 次额外模型调用」，知识注入只能把切片原样递给模型。
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
KNOWLEDGE_DIR = BACKEND / "knowledge"
BOT_NOTE = BACKEND / "bot" / "knowledge_note.py"

_FORBIDDEN_PREFIXES = ("bot", "routes", "agent.tools")
_FORBIDDEN_MEMORY = ("agent.memory.mstore", "agent.memory.retriever")


def _imports(path: Path) -> "list[str]":
    """模块里出现的全部被导入模块名（相对导入按包内模块名忽略）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: "list[str]" = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            names.append(node.module or "")
    return names


def _knowledge_files() -> "list[Path]":
    return sorted(p for p in KNOWLEDGE_DIR.rglob("*.py"))


def _all_names(path: Path) -> "set[str]":
    """AST 里出现过的全部标识符（属性名 / 调用名 / 导入别名）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: "set[str]" = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            names |= {a.asname or a.name for a in node.names}
        elif isinstance(node, ast.Import):
            names |= {a.asname or a.name.split(".")[0] for a in node.names}
    return names


# ── 1. knowledge/* 的依赖方向 ───────────────────────────────────────────────


def test_knowledge_package_has_files():
    assert _knowledge_files(), "knowledge 包里必须有 .py 可扫"


@pytest.mark.parametrize(
    "path", _knowledge_files(), ids=lambda p: p.name
)
def test_knowledge_never_imports_bot_routes_or_tools(path):
    bad = [
        m for m in _imports(path)
        if any(m == p or m.startswith(p + ".") for p in _FORBIDDEN_PREFIXES)
    ]
    assert bad == [], f"{path.name} 反向依赖: {bad}"


@pytest.mark.parametrize(
    "path", _knowledge_files(), ids=lambda p: p.name
)
def test_knowledge_never_reaches_into_memory_tables(path):
    """知识检索不查 memories：mstore / retriever 是记忆域的读写入口。"""
    bad = [m for m in _imports(path) if m in _FORBIDDEN_MEMORY]
    assert bad == [], f"{path.name} 越界依赖记忆域: {bad}"


def _sql_literals(path: Path) -> "list[str]":
    """模块里长得像 SQL 的字符串字面量（只查这些，避免把 docstring 里的边界说明算进来）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and ("SELECT " in node.value.upper() or "FROM " in node.value.upper())
    ]


def test_retrieve_only_touches_knowledge_tables():
    """检索层的 SQL 只出现 kb_* 表名（防止把 memories 悄悄接进召回）。"""
    source = (KNOWLEDGE_DIR / "retrieve.py").read_text(encoding="utf-8")
    for table in ("kb_entities", "kb_relations", "kb_mentions"):
        assert table in source
    sql = " ".join(_sql_literals(KNOWLEDGE_DIR / "retrieve.py"))
    for forbidden in ("memory_fts", "memories_vec", "FROM memories", "FROM memory_jobs"):
        assert forbidden.lower() not in sql.lower()
    assert "mstore." not in source


def test_retrieve_does_not_decay_or_touch_use_count():
    """知识永不衰减：检索层不许出现记忆域的淘汰/衰减入口。"""
    names = _all_names(KNOWLEDGE_DIR / "retrieve.py")
    for forbidden in ("decay_memories", "trim_pools", "retire_all_unpinned", "use_count"):
        assert forbidden not in names


# ── 2. bot 侧不做二次合成 ───────────────────────────────────────────────────


def test_bot_knowledge_note_does_not_import_agent_tools():
    bad = [
        m for m in _imports(BOT_NOTE)
        if m == "agent.tools" or m.startswith("agent.tools.")
    ]
    assert bad == []


def test_bot_knowledge_note_does_not_call_llm():
    """0 次额外模型调用：注入通道里不许出现 llm_adapter / chat_stream。"""
    source = BOT_NOTE.read_text(encoding="utf-8")
    names = _all_names(BOT_NOTE)
    for forbidden in ("llm_adapter", "chat_stream", "chat_completion", "openai"):
        assert forbidden not in names
        assert forbidden not in source


def test_bot_knowledge_note_does_not_invoke_tool_registry():
    names = _all_names(BOT_NOTE)
    for forbidden in (
        "ToolRegistry", "create_registry", "ToolContext", "BaseTool", "ToolResult",
    ):
        assert forbidden not in names


def test_bot_knowledge_note_depends_on_knowledge_only():
    """消费方向是 bot.knowledge_note → knowledge/*，别反向把知识层拖进 bot。"""
    imported = set(_imports(BOT_NOTE))
    assert "knowledge" in imported
    assert not any(m == "bot" or m.startswith("bot.") for m in imported)
    names = _all_names(BOT_NOTE)
    assert {"kb_retrieve", "kb_acl"} <= names


def test_chat_service_inserts_knowledge_note_next_to_memory_note():
    """插入点：知识 note 与 memory_note 相邻，且各自独立成一条 system 消息。"""
    source = (BACKEND / "bot" / "chat_service.py").read_text(encoding="utf-8")
    assert "from bot import knowledge_note as knowledge_note_mod" in source
    memory_at = source.index("if memory_note:")
    knowledge_at = source.index("knowledge_note = await knowledge_note_mod.build(")
    assert memory_at < knowledge_at
    assert source.count('messages.append({"role": "system", "content": knowledge_note})') == 1


# ── 3. 人格开关与 scope 的 fail-closed ──────────────────────────────────────


def _enable_knowledge(persona_id: str) -> None:
    """直接开列（绕开 HTTP，只为测注入侧的读行为）。"""
    import database as db

    conn = db._get_conn()
    try:
        conn.execute(
            "UPDATE bot_personas SET knowledge_enabled = 1 WHERE id = ?", (persona_id,)
        )
        conn.commit()
    finally:
        conn.close()


def test_knowledge_enabled_is_writable_through_update_bot_persona(base_db):
    """开关必须有写路径：只有列没有写入口，等于功能永远打不开。"""
    import database as db

    persona = db.create_bot_persona(name="晚风")
    assert int(persona["knowledge_enabled"]) == 0

    on = db.update_bot_persona(persona["id"], knowledge_enabled=True)
    assert int(on["knowledge_enabled"]) == 1
    off = db.update_bot_persona(persona["id"], knowledge_enabled=False)
    assert int(off["knowledge_enabled"]) == 0


def test_migration_adds_knowledge_enabled_column(base_db):
    """`bot_personas.knowledge_enabled` 由 db/migrate.py 幂等补列，默认关。"""
    import database as db

    conn = db._get_conn()
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(bot_personas)").fetchall()}
    finally:
        conn.close()
    assert "knowledge_enabled" in cols

    persona = db.create_bot_persona(name="晚风")
    assert int(persona.get("knowledge_enabled") or 0) == 0, "升级不得悄悄打开知识注入"


@pytest.mark.asyncio
async def test_note_is_empty_when_persona_switch_is_off(base_db):
    import database as db
    from bot import knowledge_note

    persona = db.create_bot_persona(name="晚风")
    assert await knowledge_note.build(persona["id"], "nginx 怎么重启") == ""


@pytest.mark.asyncio
async def test_note_is_empty_when_scope_is_none(base_db):
    """scope='none' 是显式「不读知识」：不能回落成 all，也不得调检索。"""
    import database as db
    from bot import knowledge_note

    persona = db.create_bot_persona(name="晚风")
    _enable_knowledge(persona["id"])
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO kb_roles (id, name, knowledge_scope, source_persona_id) "
            "VALUES ('kr-none', '只读文档', 'none', ?)",
            (persona["id"],),
        )
        conn.commit()
    finally:
        conn.close()
    assert await knowledge_note.build(persona["id"], "nginx 怎么重启") == ""


@pytest.mark.asyncio
async def test_note_returns_independent_knowledge_section(base_db, monkeypatch):
    """开关打开 + scope 可读 → 一条以 [知识] 开头的独立 system 消息。"""
    import database as db
    from bot import knowledge_note
    from knowledge import retrieve

    persona = db.create_bot_persona(name="晚风")
    _enable_knowledge(persona["id"])
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO kb_roles (id, name, knowledge_scope, source_persona_id) "
            "VALUES ('kr-ok', '运维', 'all', ?)",
            (persona["id"],),
        )
        conn.commit()
    finally:
        conn.close()

    async def _fake_injection(query, *, role_id="", embed_client=None, **kwargs):
        assert role_id == "kr-ok"
        return ["[kb:kc-1] (排障) 重启 nginx 服务"]

    monkeypatch.setattr(retrieve, "retrieve_for_injection", _fake_injection)
    note = await knowledge_note.build(persona["id"], "nginx 怎么重启")
    assert note.startswith("[知识]")
    assert "[kb:kc-1]" in note
