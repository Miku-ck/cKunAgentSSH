"""图扩展种子实体的匹配口径（`knowledge/retrieve.py:_seed_entities`）。

守一件曾真实坏掉的事：`norm_key` 是「NFKC + lower + 去全部空白与标点」的**整串**
（`nginx.conf` → `nginxconf`），而 `tokenize` 产出的是**切碎的词**（`['nginx','conf']`）。
种子查询曾只用 `norm_key IN (tokens)` 等值匹配，于是只有「实体名恰好是单个英文缩写」
能命中 —— 中文实体（`变频器` vs `['变频','频器']`）与带点/连字符的运维标识
（抽取端 `candidates.py` 特意放宽正则去捞的 `nginx.conf` / `kube-system`）100% 落空，
三路召回里的图那一路在真实查询中恒空。

本文件钉住修复后的三档语义：
1. 精确命中（norm_key 等值）优先占住 SEED_MAX 名额；
2. 宽松命中（name / norm_key / aliases 的 LIKE）把被切碎的标识符与别名捞回来；
3. LIKE 必须转义 `%` / `_`，否则 `kube_system` 会当单字通配符匹配到别的串。
"""
from __future__ import annotations

import pytest

import database as db
from knowledge import retrieve
from knowledge.graph_store import norm_key


@pytest.fixture
def kb(base_db):
    from knowledge import store

    store.reset_flags()
    yield base_db
    store.reset_flags()


def _insert_entities(rows) -> None:
    """rows: [(id, name, norm_key, aliases_json, mention_count)]。"""
    conn = db._get_conn()
    try:
        conn.executemany(
            "INSERT INTO kb_entities (id, name, norm_key, aliases, mention_count, status) "
            "VALUES (?,?,?,?,?, 'active')",
            rows,
        )
        conn.commit()
    finally:
        conn.close()


def _seeds(query: str) -> "list[str]":
    from agent.memory.text import tokenize

    conn = db._get_conn()
    try:
        return retrieve._seed_entities(
            conn, tokenize(query)[: retrieve._SEED_TOKEN_LIMIT], whole=query
        )
    finally:
        conn.close()


# ── 1. 曾 100% 落空的三类实体现在能命中 ─────────────────────────────────────


@pytest.mark.parametrize(
    "query, entity_name",
    [
        ("nginx.conf", "nginx.conf"),          # 带点标识符
        ("kube-system", "kube-system"),        # 带连字符
        ("变频器", "变频器"),                    # 中文实体（2-gram 切碎）
        ("知识图谱", "知识图谱"),                 # 中文 4 字
        ("PLC", "PLC"),                        # 单 token 缩写（原本唯一能命中的）
    ],
)
def test_seed_matches_entities_tokenize_would_have_shattered(kb, query, entity_name):
    _insert_entities([("e-1", entity_name, norm_key(entity_name), "[]", 5)])
    assert _seeds(query) == ["e-1"]


def test_seed_matches_via_alias(kb):
    """别名命中：用户问「可编程控制器」也要能捞到 PLC。"""
    _insert_entities([("e-plc", "PLC", "plc", '["可编程控制器"]', 5)])
    assert _seeds("可编程控制器") == ["e-plc"]


def test_seed_matches_entity_inside_a_sentence(kb):
    """查询是一句话而不是裸实体名时，实体仍要能从句子里被捞出来。

    整串 norm_key 对不上（`重启nginx服务` ≠ `nginx`），此时只能靠 token 宽松档命中。
    """
    _insert_entities([("e-1", "nginx.conf", "nginxconf", "[]", 5)])
    assert _seeds("重启 nginx 服务需要看配置") == ["e-1"]


# ── 2. 精确命中优先 ─────────────────────────────────────────────────────────


def test_exact_hit_outranks_relaxed_hit(kb):
    """整串精确命中排在宽松命中之前，哪怕宽松命中提及数更高。

    曾真实踩过的坑：把 token 的 norm_key 也塞进精确档时，邻居实体 `nginx` 的 norm_key
    恰好等于 token `nginx` 的 norm_key，于是它被误判成精确命中并排到 `nginx.conf` 前面。
    精确档只用整串查询的 norm_key。
    """
    _insert_entities([
        ("e-relaxed", "nginx", "nginx", "[]", 999),        # 提及数高但只是宽松命中
        ("e-exact", "nginx.conf", "nginxconf", "[]", 1),    # 提及数低但整串精确命中
    ])
    assert _seeds("nginx.conf")[0] == "e-exact"


def test_token_norm_key_is_not_treated_as_exact(kb):
    """token 的 norm_key 不得进精确档：否则同为前缀的邻居会冒充精确命中。"""
    _insert_entities([
        ("e-neighbor", "nginx", "nginx", "[]", 999),
        ("e-exact", "nginx.conf", "nginxconf", "[]", 1),
    ])
    seeds = _seeds("nginx.conf")
    assert seeds[0] == "e-exact"
    assert seeds.index("e-exact") < seeds.index("e-neighbor")


def test_seed_count_capped_by_seed_max(kb):
    _insert_entities([
        (f"e-{i}", f"nginx{i}", f"nginx{i}", "[]", i) for i in range(20)
    ])
    assert len(_seeds("nginx")) <= retrieve.SEED_MAX


def test_merged_and_rejected_entities_are_not_seeds(kb):
    """墓碑不进图扩展：merged / rejected 的实体不能当种子。"""
    conn = db._get_conn()
    try:
        conn.executemany(
            "INSERT INTO kb_entities (id, name, norm_key, aliases, mention_count, status) "
            "VALUES (?,?,?,?,?,?)",
            [
                ("e-merged", "nginx", "nginx", "[]", 9, "merged"),
                ("e-rejected", "nginx.conf", "nginxconf", "[]", 9, "rejected"),
                ("e-active", "nginx.service", "nginxservice", "[]", 1, "active"),
            ],
        )
        conn.commit()
    finally:
        conn.close()
    assert _seeds("nginx") == ["e-active"]


# ── 3. LIKE 通配符必须转义 ──────────────────────────────────────────────────


def test_underscore_in_token_is_not_a_wildcard(kb):
    """`kube_system` 的下划线不能当单字通配符匹配到 `kubeXsystem`。"""
    _insert_entities([
        ("e-real", "kube_system", norm_key("kube_system"), "[]", 5),
        ("e-decoy", "kubeXsystem", norm_key("kubeXsystem"), "[]", 9),
    ])
    assert _seeds("kube_system") == ["e-real"]


def test_percent_in_token_is_not_a_wildcard(kb):
    _insert_entities([
        ("e-real", "100%", norm_key("100%"), "[]", 5),
        ("e-decoy", "1000", norm_key("1000"), "[]", 9),
    ])
    assert _seeds("100%") == ["e-real"]


def test_like_escape_helper():
    assert retrieve._like_escape("kube_system") == "kube\\_system"
    assert retrieve._like_escape("100%") == "100\\%"
    assert retrieve._like_escape("plain") == "plain"


# ── 4. 空输入 ───────────────────────────────────────────────────────────────


def test_no_tokens_yields_no_seeds(kb):
    _insert_entities([("e-1", "nginx", "nginx", "[]", 5)])
    assert _seeds("") == []
    assert _seeds("，。！") == []
