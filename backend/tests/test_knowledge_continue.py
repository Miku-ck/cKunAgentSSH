"""段落级 AI 续写端点的契约：文档校验、模型缺失、输出净化、纯推理护栏。

LLM 调用本身用桩替换 —— 这里钉的是端点行为，不是模型：
1. 文档不存在 → 404；
2. 一个模型都没配 → 400 且提示去设置页；
3. 输出净化：围栏/结构记号被剥掉，超长被截断；
4. 请求永远 tools=[]（纯推理，本端点不可能执行任何操作）。
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database as db
from db.knowledge_schema import init_knowledge_schema
from knowledge import store
from routes.knowledge import router as knowledge_router
from routes.knowledge_ai import _sanitize_draft, router as knowledge_ai_router


@pytest.fixture
def client(base_db, monkeypatch):
    conn = db._get_conn()
    try:
        init_knowledge_schema(conn)
        conn.commit()
    finally:
        conn.close()
    store.reset_flags()
    app = FastAPI()
    app.include_router(knowledge_router, prefix="/api")
    app.include_router(knowledge_ai_router, prefix="/api")
    return TestClient(app)


def _doc(client, author_role_id=""):
    return client.post("/api/knowledge/docs", json={
        "title": "续写测试",
        "content": "# 续写测试\n\n正文一段。\n",
        "visibility": "global",
        "author_role_id": author_role_id,
    }).json()


def test_continue_returns_404_for_missing_doc(client):
    assert client.post(
        "/api/knowledge/docs/nope/continue",
        json={"text": "一段话"},
    ).status_code == 404


def test_continue_requires_a_model(client, monkeypatch):
    doc = _doc(client)
    monkeypatch.setattr(db, "get_default_model", lambda _mode: None, raising=False)
    monkeypatch.setattr(db, "list_models_config", lambda: [], raising=False)
    res = client.post(f"/api/knowledge/docs/{doc['id']}/continue", json={"text": "一段话"})
    assert res.status_code == 400
    assert "AI 模型" in res.json()["detail"]


def test_continue_calls_llm_with_empty_tools(client, monkeypatch):
    doc = _doc(client)

    captured = {}

    class FakeOut:
        content = "```这是续写的草稿\n第二行。\n```"

    class FakeLLM:
        def __init__(self, **kwargs):
            captured["init"] = kwargs

        async def call(self, **kwargs):
            captured["call"] = kwargs
            return FakeOut()

    import routes.knowledge_ai as mod

    class FakeCfg(dict):
        pass

    monkeypatch.setattr(db, "get_default_model", lambda _mode: {"id": "m1"}, raising=False)
    monkeypatch.setattr(mod, "_get_model_config", lambda _id: FakeCfg(
        base_url="http://example.invalid", api_key="k", model_id="fake-model", top_p=0.9,
    ))
    monkeypatch.setattr("agent.harness.llm_client.StreamLLMClient", FakeLLM)

    res = client.post(
        f"/api/knowledge/docs/{doc['id']}/continue",
        json={"text": "正文一段。", "heading": "续写测试"},
    )
    assert res.status_code == 200
    # 纯推理护栏：空工具面是不可执行操作的唯一保证
    assert captured["call"]["tools"] == []
    assert captured["call"]["enable_thinking"] is False
    # 净化：围栏与结构记号剥掉，压成单段
    assert res.json()["text"] == "这是续写的草稿 第二行。"


def test_sanitize_strips_marks_and_caps_length():
    raw = "```\n# 标题\n\n*强调* 与 > 引用\n```"
    draft = _sanitize_draft(raw)
    assert "#" not in draft and "*" not in draft and ">" not in draft
    assert len(draft) <= 400
    assert _sanitize_draft("   ") == ""


def test_role_style_hint_reads_kb_role_columns(client):
    """文风提示必须读 kb_roles 真实存在的列（style / tone）。

    曾读 personality / background —— 那是 cKunBot 人格的列，kb_roles 里没有，
    于是提示恒为空串，续写从来没带过文风。
    """
    from routes.knowledge_ai import _role_style_hint

    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO kb_roles (id, name, style, tone) VALUES (?,?,?,?)",
            ("role-style", "笔友", "短句", "克制"),
        )
        conn.commit()
    finally:
        conn.close()

    hint = _role_style_hint("role-style")
    assert "笔友" in hint
    assert "短句" in hint and "克制" in hint
    assert _role_style_hint(None) == ""
    assert _role_style_hint("role-missing") == ""
