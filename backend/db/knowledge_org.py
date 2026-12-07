"""知识库组织结构存储 —— 文件夹 / 文档归属 / 画布。

与 `knowledge/store.py` 的分工：那边管「知识库里有什么」（文档、切片、向量、图谱），
这边只管「知识库怎么摆」（笔记归到哪个文件夹、画布上卡片放在哪）。**本模块的数据
不参与切片、向量化与检索** —— 画布卡片是自由文本，不该被当成知识切片喂进召回。

工程约定（与 `db/run_checkpoints.py` 同风格）：
- 建表在 `db/knowledge_schema.py`（kb_* 全域，幂等、每次启动补齐、不进版本守卫）；
  本模块只做 CRUD，不自己建表。
- SQL 全部静态字面量，外部输入一律参数绑定；不拼接 SQL。
- 连接复用 `db._conn._get_conn()`；全部同步函数（调用方自行 `asyncio.to_thread`）。
- **刻意不建外键**：文档删除走 `knowledge.store.delete_document`，级联会把用户摆好
  的结构静默带走；孤儿归属行由 `prune_orphan_doc_links()` 显式清。
- 依赖方向：本模块只 import `db.*`，不 import `knowledge.*` / `routes.*`
  （`knowledge/*` 允许 import `db/*`，反向禁止）。
"""
from __future__ import annotations

import json
import logging
from typing import Any, Optional

from db._conn import _get_conn
from db._util import _new_id, _now

logger = logging.getLogger(__name__)

__all__ = [
    "KnowledgeOrgError",
    "MAX_NAME_CHARS",
    "MAX_NODES",
    "MAX_NODE_TEXT_CHARS",
    "list_folders",
    "create_folder",
    "update_folder",
    "delete_folder",
    "set_doc_folder",
    "doc_folder_map",
    "prune_orphan_doc_links",
    "list_canvases",
    "get_canvas",
    "create_canvas",
    "update_canvas",
    "delete_canvas",
]

MAX_NAME_CHARS = 60
MAX_NODES = 200
MAX_NODE_TEXT_CHARS = 2000
MAX_COORD = 4000.0
# 卡片色调只有两种：默认朱丝、藤紫（AI 参与）。其它值一律当默认。
_TONES = ("teng",)

# update_canvas 的「没传这个字段」哨兵：None 是合法值（把画布移回顶层），不能用它兼表「不修改」。
_UNSET = object()


class KnowledgeOrgError(ValueError):
    """入参不合法（路由层映射成 400）。"""


# ── 清洗 ─────────────────────────────────────────────────────────────────────


def _clean_name(name: Any, *, what: str = "名称") -> str:
    text = " ".join(str(name or "").split())
    if not text:
        raise KnowledgeOrgError(f"{what}不能为空")
    if len(text) > MAX_NAME_CHARS:
        raise KnowledgeOrgError(f"{what}不能超过 {MAX_NAME_CHARS} 个字符")
    return text


def _clean_nodes(nodes: Any) -> list[dict]:
    """画布卡片列表 → 落库形状。脏数据一律收敛，不让一条坏卡片炸掉整次保存。"""
    if nodes is None:
        return []
    if not isinstance(nodes, list):
        raise KnowledgeOrgError("画布卡片必须是数组")
    if len(nodes) > MAX_NODES:
        raise KnowledgeOrgError(f"一张画布最多 {MAX_NODES} 张卡片")
    out: list[dict] = []
    for raw in nodes:
        if not isinstance(raw, dict):
            continue
        node = {
            "id": str(raw.get("id") or _new_id()),
            "x": _clean_coord(raw.get("x")),
            "y": _clean_coord(raw.get("y")),
            "text": str(raw.get("text") or "")[:MAX_NODE_TEXT_CHARS],
        }
        tone = str(raw.get("tone") or "")
        if tone in _TONES:
            node["tone"] = tone
        out.append(node)
    return out


def _clean_coord(value: Any) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return 0.0
    if num != num:  # NaN：json 里塞不进去，直接归零
        return 0.0
    return round(min(MAX_COORD, max(0.0, num)), 2)


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _loads(raw: Any) -> list:
    if isinstance(raw, list):
        return raw
    try:
        value = json.loads(raw if isinstance(raw, str) else "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


# ── 文件夹 ───────────────────────────────────────────────────────────────────


def list_folders() -> list[dict]:
    """全部文件夹（按 sort_order → created_at 稳定排序）。

    **不含任何计数**：文档计数要按角色可见性在 SQL 层裁剪（见 `knowledge/acl.py`
    纪律一），那是路由层的活；本模块不知道 role_id 是什么，也不该知道。
    """
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT id, name, open, sort_order, created_at, updated_at"
            " FROM kb_folders ORDER BY sort_order, created_at, id"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def create_folder(name: str) -> dict:
    """新建文件夹，排在现有文件夹之后。"""
    clean = _clean_name(name, what="文件夹名")
    now = _now()
    folder_id = _new_id()
    conn = _get_conn()
    try:
        nxt = conn.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 FROM kb_folders").fetchone()[0]
        conn.execute(
            "INSERT INTO kb_folders(id, name, open, sort_order, created_at, updated_at)"
            " VALUES (?, ?, 1, ?, ?, ?)",
            (folder_id, clean, int(nxt), now, now),
        )
        conn.commit()
    finally:
        conn.close()
    return {"id": folder_id, "name": clean, "open": 1, "sort_order": int(nxt),
            "created_at": now, "updated_at": now}


def update_folder(folder_id: str, *, name: Optional[str] = None,
                  open: Optional[bool] = None) -> Optional[dict]:
    """改名 / 折叠。文件夹不存在返回 None（路由层 404）。"""
    fields: list[str] = []
    params: list = []
    if name is not None:
        fields.append("name = ?")
        params.append(_clean_name(name, what="文件夹名"))
    if open is not None:
        fields.append("open = ?")
        params.append(1 if open else 0)
    if not fields:
        return _get_folder(folder_id)
    fields.append("updated_at = ?")
    params.append(_now())
    params.append(str(folder_id))
    conn = _get_conn()
    try:
        cur = conn.execute(
            f"UPDATE kb_folders SET {', '.join(fields)} WHERE id = ?", params
        )
        conn.commit()
        if cur.rowcount == 0:
            return None
    finally:
        conn.close()
    return _get_folder(folder_id)


def _get_folder(folder_id: str) -> Optional[dict]:
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT id, name, open, sort_order, created_at, updated_at"
            " FROM kb_folders WHERE id = ?",
            (str(folder_id),),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def delete_folder(folder_id: str) -> bool:
    """删文件夹：里面的文档与画布**回顶层**，不跟着删。"""
    fid = str(folder_id)
    conn = _get_conn()
    try:
        cur = conn.execute("DELETE FROM kb_folders WHERE id = ?", (fid,))
        if cur.rowcount == 0:
            conn.commit()
            return False
        conn.execute("DELETE FROM kb_doc_folders WHERE folder_id = ?", (fid,))
        conn.execute("UPDATE kb_canvases SET folder_id = NULL WHERE folder_id = ?", (fid,))
        conn.commit()
        return True
    finally:
        conn.close()


# ── 文档归属 ─────────────────────────────────────────────────────────────────


def set_doc_folder(doc_id: str, folder_id: Optional[str]) -> bool:
    """把文档放进文件夹 / 移回顶层（folder_id=None）。文件夹不存在抛 KnowledgeOrgError。"""
    did = str(doc_id)
    conn = _get_conn()
    try:
        if folder_id is None:
            conn.execute("DELETE FROM kb_doc_folders WHERE doc_id = ?", (did,))
            conn.commit()
            return True
        exists = conn.execute(
            "SELECT 1 FROM kb_folders WHERE id = ?", (str(folder_id),)
        ).fetchone()
        if not exists:
            raise KnowledgeOrgError("文件夹不存在")
        conn.execute(
            "INSERT INTO kb_doc_folders(doc_id, folder_id) VALUES (?, ?)"
            " ON CONFLICT(doc_id) DO UPDATE SET folder_id = excluded.folder_id",
            (did, str(folder_id)),
        )
        conn.commit()
        return True
    finally:
        conn.close()


def doc_folder_map() -> dict[str, str]:
    """doc_id → folder_id 全量映射（抽屉渲染一次拿齐，不为每张卡片打一次请求）。"""
    conn = _get_conn()
    try:
        rows = conn.execute("SELECT doc_id, folder_id FROM kb_doc_folders").fetchall()
        return {r["doc_id"]: r["folder_id"] for r in rows}
    finally:
        conn.close()


def prune_orphan_doc_links() -> int:
    """清掉指向已删文档的归属行（文档删除走 knowledge.store，不经过本模块）。"""
    conn = _get_conn()
    try:
        cur = conn.execute(
            "DELETE FROM kb_doc_folders WHERE doc_id NOT IN (SELECT id FROM kb_documents)"
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


# ── 画布 ─────────────────────────────────────────────────────────────────────


def list_canvases() -> list[dict]:
    """画布列表（不含 nodes，只给 node_count —— 列表页不拉全文）。"""
    conn = _get_conn()
    try:
        rows = conn.execute(
            "SELECT id, title, folder_id, nodes_json, created_at, updated_at"
            " FROM kb_canvases ORDER BY updated_at DESC, id"
        ).fetchall()
    finally:
        conn.close()
    out = []
    for row in rows:
        item = dict(row)
        nodes = _loads(item.pop("nodes_json", "[]"))
        item["node_count"] = len(nodes)
        out.append(item)
    return out


def get_canvas(canvas_id: str) -> Optional[dict]:
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT id, title, folder_id, nodes_json, created_at, updated_at"
            " FROM kb_canvases WHERE id = ?",
            (str(canvas_id),),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    item = dict(row)
    item["nodes"] = _loads(item.pop("nodes_json", "[]"))
    return item


def create_canvas(title: str, *, folder_id: Optional[str] = None,
                  nodes: Any = None) -> dict:
    clean_title = _clean_name(title, what="画布标题")
    clean_nodes = _clean_nodes(nodes)
    now = _now()
    canvas_id = _new_id()
    conn = _get_conn()
    try:
        if folder_id is not None:
            exists = conn.execute(
                "SELECT 1 FROM kb_folders WHERE id = ?", (str(folder_id),)
            ).fetchone()
            if not exists:
                raise KnowledgeOrgError("文件夹不存在")
        conn.execute(
            "INSERT INTO kb_canvases(id, title, folder_id, nodes_json, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (canvas_id, clean_title, folder_id, _dumps(clean_nodes), now, now),
        )
        conn.commit()
    finally:
        conn.close()
    return {"id": canvas_id, "title": clean_title, "folder_id": folder_id,
            "nodes": clean_nodes, "created_at": now, "updated_at": now}


def update_canvas(canvas_id: str, *, title: Optional[str] = None,
                  nodes: Any = _UNSET, folder_id: Any = _UNSET) -> Optional[dict]:
    """改标题 / 覆盖卡片 / 换文件夹。画布不存在返回 None。

    ``nodes`` 与 ``folder_id`` 用 ``_UNSET`` 区分「没传」与「显式传 None」：
    传 None 的 folder_id 是「移回顶层」，不是「不修改」。
    """
    fields: list[str] = []
    params: list = []
    if title is not None:
        fields.append("title = ?")
        params.append(_clean_name(title, what="画布标题"))
    if nodes is not _UNSET:
        fields.append("nodes_json = ?")
        params.append(_dumps(_clean_nodes(nodes)))
    if folder_id is not _UNSET:
        fields.append("folder_id = ?")
        params.append(None if folder_id is None else str(folder_id))
    if not fields:
        return get_canvas(canvas_id)
    fields.append("updated_at = ?")
    params.append(_now())
    params.append(str(canvas_id))
    conn = _get_conn()
    try:
        if folder_id is not _UNSET and folder_id is not None:
            exists = conn.execute(
                "SELECT 1 FROM kb_folders WHERE id = ?", (str(folder_id),)
            ).fetchone()
            if not exists:
                raise KnowledgeOrgError("文件夹不存在")
        cur = conn.execute(
            f"UPDATE kb_canvases SET {', '.join(fields)} WHERE id = ?", params
        )
        conn.commit()
        if cur.rowcount == 0:
            return None
    finally:
        conn.close()
    return get_canvas(canvas_id)


def delete_canvas(canvas_id: str) -> bool:
    conn = _get_conn()
    try:
        cur = conn.execute("DELETE FROM kb_canvases WHERE id = ?", (str(canvas_id),))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()
