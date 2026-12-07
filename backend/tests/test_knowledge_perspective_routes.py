"""实体视角的读写端点（`kb_entity_perspectives` 经 routes/knowledge_roles.py 暴露）。

守一件曾真实漏掉的事：`roles.py` 早就有 `list_perspectives` / `set_perspective` /
`delete_perspective` 三个函数，但**没有任何路由暴露它们** —— 实体详情面板只读不写，
「还没有角色表达过观点」这句话永远成立。`kb_entity_perspectives` 是「知识角色 ↔ 知识
图谱」唯一的连接点，写入通路缺失等于这条边不存在。

钉住四件事：
1. PUT 之后 GET 能读到，且带 role_name（图谱着色与详情面板共用）；
2. 同 (entity, role) 再 PUT 是 UPSERT 覆盖，不是堆两行；
3. 实体或角色不存在 → 404（外键拒绝，fail-closed）；
4. DELETE 之后不再出现；删不存在的视角 → 404，不假装成功。
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database as db
from routes.knowledge_roles import router as knowledge_roles_router

ENTITY = "ke-1"
OTHER_ENTITY = "ke-2"
ROLE_A = "role-a"
ROLE_B = "role-b"


@pytest.fixture
def client(db_file):
    conn = db._get_conn()
    try:
        for eid, name in ((ENTITY, "nginx.conf"), (OTHER_ENTITY, "kube-system")):
            conn.execute(
                "INSERT INTO kb_entities (id, name, norm_key, status) VALUES (?,?,?, 'active')",
                (eid, name, name.replace(".", "").replace("-", "")),
            )
        for rid in (ROLE_A, ROLE_B):
            conn.execute(
                "INSERT INTO kb_roles (id, name, knowledge_scope) VALUES (?,?, 'all')",
                (rid, rid),
            )
        conn.commit()
    finally:
        conn.close()
    app = FastAPI()
    app.include_router(knowledge_roles_router, prefix="/api")
    return TestClient(app, raise_server_exceptions=False)


def _url(entity_id: str = ENTITY) -> str:
    return f"/api/knowledge/entities/{entity_id}/perspectives"


# ── 1. 写入后读得到 ─────────────────────────────────────────────────────────


def test_put_then_get_returns_the_perspective(client):
    r = client.put(_url(), json={"role_id": ROLE_A, "stance": "这是核心配置", "weight": 2.0})
    assert r.status_code == 200

    listed = client.get(_url()).json()["perspectives"]
    assert len(listed) == 1
    assert listed[0]["role_id"] == ROLE_A
    assert listed[0]["stance"] == "这是核心配置"
    assert listed[0]["weight"] == pytest.approx(2.0)


def test_perspective_carries_role_name(client):
    """带 role_name：前端直接显示角色名，不必再拉一次角色表。"""
    client.put(_url(), json={"role_id": ROLE_A, "stance": "x"})
    (p,) = client.get(_url()).json()["perspectives"]
    assert p["role_name"] == ROLE_A


def test_empty_perspectives_is_an_empty_list_not_an_error(client):
    """「还没有角色表达过观点」是正常空态，不能是 404 —— 否则前端分不清空与坏。"""
    r = client.get(_url())
    assert r.status_code == 200
    assert r.json()["perspectives"] == []


def test_two_roles_on_one_entity_coexist(client):
    client.put(_url(), json={"role_id": ROLE_A, "stance": "A 的看法"})
    client.put(_url(), json={"role_id": ROLE_B, "stance": "B 的看法"})
    got = {p["role_id"]: p["stance"] for p in client.get(_url()).json()["perspectives"]}
    assert got == {ROLE_A: "A 的看法", ROLE_B: "B 的看法"}


def test_perspectives_are_scoped_per_entity(client):
    client.put(_url(), json={"role_id": ROLE_A, "stance": "只属于 ke-1"})
    assert client.get(_url(OTHER_ENTITY)).json()["perspectives"] == []


# ── 2. UPSERT 语义 ──────────────────────────────────────────────────────────


def test_second_put_updates_instead_of_stacking(client):
    client.put(_url(), json={"role_id": ROLE_A, "stance": "旧看法", "weight": 1.0})
    client.put(_url(), json={"role_id": ROLE_A, "stance": "新看法", "weight": 3.0})
    (p,) = client.get(_url()).json()["perspectives"]
    assert p["stance"] == "新看法"
    assert p["weight"] == pytest.approx(3.0)


def test_empty_stance_is_allowed(client):
    """立场留空是合法状态（只登记「这个角色关注它」），不是校验失败。"""
    r = client.put(_url(), json={"role_id": ROLE_A, "stance": ""})
    assert r.status_code == 200


# ── 3. 不存在的实体 / 角色 fail-closed ──────────────────────────────────────


def test_unknown_entity_is_404(client):
    assert client.put(
        "/api/knowledge/entities/ke-nope/perspectives",
        json={"role_id": ROLE_A, "stance": "x"},
    ).status_code == 404


def test_unknown_role_is_404(client):
    """角色不存在必须拒绝：视角是「某角色对某实体的看法」，缺一头就没有意义。"""
    assert client.put(
        _url(), json={"role_id": "role-nope", "stance": "x"}
    ).status_code == 404


def test_role_id_is_required(client):
    assert client.put(_url(), json={"stance": "x"}).status_code == 422


def test_negative_weight_is_rejected(client):
    assert client.put(
        _url(), json={"role_id": ROLE_A, "stance": "x", "weight": -1.0}
    ).status_code == 422


# ── 4. 删除 ─────────────────────────────────────────────────────────────────


def test_delete_removes_the_perspective(client):
    client.put(_url(), json={"role_id": ROLE_A, "stance": "x"})
    assert client.delete(f"{_url()}/{ROLE_A}").status_code == 200
    assert client.get(_url()).json()["perspectives"] == []


def test_delete_only_touches_the_named_role(client):
    client.put(_url(), json={"role_id": ROLE_A, "stance": "A"})
    client.put(_url(), json={"role_id": ROLE_B, "stance": "B"})
    client.delete(f"{_url()}/{ROLE_A}")
    got = [p["role_id"] for p in client.get(_url()).json()["perspectives"]]
    assert got == [ROLE_B]


def test_delete_missing_perspective_is_404(client):
    """删不存在的视角不假装成功：否则前端会把「没删掉」显示成「已删除」。"""
    assert client.delete(f"{_url()}/{ROLE_A}").status_code == 404


# ── 5. 写入留审计 ───────────────────────────────────────────────────────────


def test_put_writes_audit(client):
    """视角是人工判断，必须留痕（同 roles 域其它写操作）。"""
    from knowledge import graph_store

    client.put(_url(), json={"role_id": ROLE_A, "stance": "x"})
    actions = [
        a["action"]
        for a in graph_store.list_audit(entity_type="kb_role", limit=50)
    ]
    assert "SET_PERSPECTIVE" in actions
