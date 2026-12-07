"""知识库组织结构（文件夹 / 文档归属 / 画布）的存储与路由契约。

钉住四条不变量：
1. 文件夹里的文档计数**按角色可见性在 SQL 层裁剪** —— 白名单外的文档不能被计数
   泄露（`knowledge/acl.py` 纪律一的后过滤版在计数上一样会失真）。
2. 删文件夹时里面的文档与画布**回顶层**，不跟着删（用户摆好的内容不该被结构操作带走）。
3. 文档删除后归属行被清（`prune_orphan_doc_links`），不留给下一次渲染。
4. 画布卡片入参收敛：超量、超长、脏坐标、未知色调都不能炸掉保存。
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database as db
from db import knowledge_org as org
from db.knowledge_schema import init_knowledge_schema
from knowledge import ingest, store
from routes.knowledge import router as knowledge_router
from routes.knowledge_org import router as knowledge_org_router


@pytest.fixture
def client(base_db):
    conn = db._get_conn()
    try:
        init_knowledge_schema(conn)
        conn.commit()
    finally:
        conn.close()
    store.reset_flags()
    app = FastAPI()
    app.include_router(knowledge_router, prefix="/api")
    app.include_router(knowledge_org_router, prefix="/api")
    return TestClient(app)


def _doc(client, title="文档", visibility="global", author_role_id=""):
    return client.post("/api/knowledge/docs", json={
        "title": title,
        "content": f"# {title}\n\n正文。\n",
        "visibility": visibility,
        "author_role_id": author_role_id,
    }).json()


def _folder(client, name="归档"):
    return client.post("/api/knowledge/folders", json={"name": name}).json()


# ── 1. 文件夹 CRUD ──────────────────────────────────────────────────────────


def test_folder_crud_roundtrip(client):
    folder = _folder(client, "  归档   资料 ")
    assert folder["name"] == "归档 资料"  # 首尾空白与连续空格收敛
    assert folder["open"] == 1

    listed = client.get("/api/knowledge/folders").json()
    assert [f["id"] for f in listed["folders"]] == [folder["id"]]
    assert listed["doc_folders"] == {}

    patched = client.patch(f"/api/knowledge/folders/{folder['id']}", json={"open": False}).json()
    assert patched["open"] == 0

    assert client.delete(f"/api/knowledge/folders/{folder['id']}").json()["deleted"] is True
    assert client.get("/api/knowledge/folders").json()["folders"] == []
    assert client.patch("/api/knowledge/folders/nope", json={"open": True}).status_code == 404


def test_folder_name_is_validated(client):
    assert client.post("/api/knowledge/folders", json={"name": "   "}).status_code == 400
    assert client.post("/api/knowledge/folders", json={"name": "名" * 61}).status_code == 400


# ── 2. 归属与计数 ───────────────────────────────────────────────────────────


def test_doc_can_be_filed_and_unfiled(client):
    doc = _doc(client)
    folder = _folder(client)
    assert client.put(f"/api/knowledge/docs/{doc['id']}/folder",
                      json={"folder_id": folder["id"]}).status_code == 200

    listed = client.get("/api/knowledge/folders").json()
    assert listed["doc_folders"] == {doc["id"]: folder["id"]}
    assert listed["folders"][0]["doc_count"] == 1

    client.put(f"/api/knowledge/docs/{doc['id']}/folder", json={"folder_id": None})
    assert client.get("/api/knowledge/folders").json()["doc_folders"] == {}


def test_filing_rejects_unknown_folder_and_doc(client):
    doc = _doc(client)
    assert client.put(f"/api/knowledge/docs/{doc['id']}/folder",
                      json={"folder_id": "nope"}).status_code == 400
    assert client.put("/api/knowledge/docs/nope/folder",
                      json={"folder_id": None}).status_code == 404


def test_folder_count_respects_role_visibility(client):
    """白名单外的文档不能被文件夹计数泄露。"""
    conn = db._get_conn()
    try:
        conn.execute(
            "INSERT INTO kb_roles(id, name, knowledge_scope) VALUES ('r1', '角色一', 'whitelist')"
        )
        conn.commit()
    finally:
        conn.close()
    visible = _doc(client, title="公开文档")
    hidden = _doc(client, title="私有文档", visibility="role", author_role_id="r1")
    folder = _folder(client)
    for doc in (visible, hidden):
        client.put(f"/api/knowledge/docs/{doc['id']}/folder", json={"folder_id": folder["id"]})

    # 不带 role_id：只放行 global
    assert client.get("/api/knowledge/folders").json()["folders"][0]["doc_count"] == 1
    # 带角色：白名单没授权这篇 role 文档，仍不可见
    assert client.get("/api/knowledge/folders?role_id=r1").json()["folders"][0]["doc_count"] == 1

    conn = db._get_conn()
    try:
        conn.execute("INSERT INTO kb_role_docs(role_id, doc_id) VALUES ('r1', ?)", (hidden["id"],))
        conn.commit()
    finally:
        conn.close()
    assert client.get("/api/knowledge/folders?role_id=r1").json()["folders"][0]["doc_count"] == 2


def test_deleting_folder_keeps_its_items(client):
    doc = _doc(client)
    folder = _folder(client)
    client.put(f"/api/knowledge/docs/{doc['id']}/folder", json={"folder_id": folder["id"]})
    canvas = client.post("/api/knowledge/canvases", json={
        "title": "画布", "folder_id": folder["id"],
    }).json()

    client.delete(f"/api/knowledge/folders/{folder['id']}")

    assert client.get(f"/api/knowledge/docs/{doc['id']}").status_code == 200
    assert client.get("/api/knowledge/folders").json()["doc_folders"] == {}
    assert client.get(f"/api/knowledge/canvases/{canvas['id']}").json()["folder_id"] is None


def test_orphan_links_are_pruned_after_doc_delete(client):
    doc = _doc(client)
    folder = _folder(client)
    client.put(f"/api/knowledge/docs/{doc['id']}/folder", json={"folder_id": folder["id"]})
    client.delete(f"/api/knowledge/docs/{doc['id']}")

    listed = client.get("/api/knowledge/folders").json()
    assert listed["doc_folders"] == {}
    assert listed["folders"][0]["doc_count"] == 0


# ── 3. 画布 ─────────────────────────────────────────────────────────────────


def test_canvas_crud_roundtrip(client):
    canvas = client.post("/api/knowledge/canvases", json={
        "title": "排查记录",
        "nodes": [{"id": "k1", "x": 24, "y": 32, "text": "先看日志"}],
    }).json()
    assert canvas["nodes"][0]["text"] == "先看日志"

    listed = client.get("/api/knowledge/canvases").json()["items"]
    assert listed[0]["node_count"] == 1
    assert "nodes" not in listed[0]  # 列表不拉全文

    patched = client.patch(f"/api/knowledge/canvases/{canvas['id']}", json={
        "title": "排查记录（改）",
        "nodes": [
            {"id": "k1", "x": 40, "y": 48, "text": "先看日志", "tone": "teng"},
            {"id": "k2", "x": -5, "y": "abc", "text": "再看指标", "tone": "unknown"},
        ],
    }).json()
    assert patched["title"] == "排查记录（改）"
    assert [n.get("tone") for n in patched["nodes"]] == ["teng", None]
    assert patched["nodes"][1]["x"] == 0.0 and patched["nodes"][1]["y"] == 0.0

    assert client.delete(f"/api/knowledge/canvases/{canvas['id']}").json()["deleted"] is True
    assert client.get(f"/api/knowledge/canvases/{canvas['id']}").status_code == 404


def test_canvas_move_to_top_is_distinct_from_untouched(client):
    folder = _folder(client)
    canvas = client.post("/api/knowledge/canvases", json={
        "title": "画布", "folder_id": folder["id"],
    }).json()
    # 不带 folder_id / move_to_top：原样保留
    assert client.patch(f"/api/knowledge/canvases/{canvas['id']}",
                        json={"title": "改名"}).json()["folder_id"] == folder["id"]
    # move_to_top：移回顶层
    assert client.patch(f"/api/knowledge/canvases/{canvas['id']}",
                        json={"move_to_top": True}).json()["folder_id"] is None


def test_canvas_input_is_bounded(client):
    assert client.post("/api/knowledge/canvases", json={"title": "  "}).status_code == 400
    assert client.post("/api/knowledge/canvases", json={
        "title": "画布", "nodes": [{"text": "x"}] * (org.MAX_NODES + 1),
    }).status_code == 400
    canvas = client.post("/api/knowledge/canvases", json={
        "title": "画布", "nodes": [{"text": "字" * (org.MAX_NODE_TEXT_CHARS + 50)}],
    }).json()
    assert len(canvas["nodes"][0]["text"]) == org.MAX_NODE_TEXT_CHARS


def test_canvas_never_enqueues_jobs(client):
    """画布不进切片 / 向量 / 抽取：建画布不该投任何 job。"""
    conn = db._get_conn()
    try:
        before = conn.execute("SELECT COUNT(*) FROM kb_jobs").fetchone()[0]
    finally:
        conn.close()
    client.post("/api/knowledge/canvases", json={"title": "画布", "nodes": [{"text": "随手记"}]})
    conn = db._get_conn()
    try:
        after = conn.execute("SELECT COUNT(*) FROM kb_jobs").fetchone()[0]
    finally:
        conn.close()
    assert after == before


# ── 4. 存储层直连（不经路由）────────────────────────────────────────────────


def test_store_prunes_and_normalizes_directly(base_db):
    conn = db._get_conn()
    try:
        init_knowledge_schema(conn)
        conn.commit()
    finally:
        conn.close()

    folder = org.create_folder("直连")
    assert org.update_folder(folder["id"], name="直连改")["name"] == "直连改"
    assert org.update_folder("nope", name="x") is None

    canvas = org.create_canvas("画布", nodes=[{"text": "a"}, "脏数据", 3])
    assert len(canvas["nodes"]) == 1  # 非 dict 的卡片被丢掉，不炸整次保存

    assert org.set_doc_folder("ghost-doc", folder["id"]) is True
    assert org.prune_orphan_doc_links() == 1
    assert org.doc_folder_map() == {}
    assert org.delete_canvas(canvas["id"]) is True
    assert org.delete_canvas(canvas["id"]) is False
