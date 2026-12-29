"""删除 AI 历史对话级联删除轨迹（trace_runs / spans / events / 孤儿 blobs / 内存镜像）回归测试。

覆盖两条会话终结路径（DELETE /chat/conversations/{cid} 与保留清理 prune_conversations），
以及删除瞬间采集队列未刷盘 / run 仍在后台继续上报时不把已删轨迹写回复活。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database as db
import db._conn as _conn_mod
from agent_trace import collector as collector_mod
from agent_trace import runtime, service, store
from agent_trace.collector import TraceCollector
from agent_trace.redact import INLINE_MAX_BYTES
from agent_trace.session import TraceRunSession
from routes.agent_traces import router as agent_traces_router
from routes.chat import router as chat_router

BIG_SHARED = "共享大负载-" + "S" * (INLINE_MAX_BYTES + 1024)
BIG_C1_ONLY = "会话一独有-" + "U" * (INLINE_MAX_BYTES + 1024)


@pytest.fixture
def tdb(tmp_workspace, monkeypatch):
    original = _conn_mod._db_path
    path = f"{tmp_workspace}/conv-trace-cascade.db"
    db._close_all_connections()
    db.init_db(path)
    store._reset_memo_for_tests()
    coll = TraceCollector(max_queue=500, auto_start=False, write_compat_tool_calls=False)
    monkeypatch.setattr(collector_mod, "_DEFAULT", coll)
    app = FastAPI()
    app.include_router(chat_router, prefix="/api")
    app.include_router(agent_traces_router, prefix="/api")
    client = TestClient(app)
    try:
        yield coll, client
    finally:
        runtime._sessions.clear()
        db._close_all_connections()
        if original:
            db.init_db(original)
        db._close_all_connections()
        store._reset_memo_for_tests()


def _write_tool_span(sess: TraceRunSession, tc_id: str, args_text: str) -> None:
    sess.observe(SimpleNamespace(
        kind="tool_call_start", iteration=1, source="driver", parent_span_id="",
        payload={"tool": "file_read", "args": {"data": args_text}, "tool_call_id": tc_id},
    ))
    sess.observe(SimpleNamespace(
        kind="tool_call_result", iteration=1, source="driver", parent_span_id="",
        payload={"tool": "file_read", "result": "ok", "success": True, "tool_call_id": tc_id},
    ))


def _make_trace(coll: TraceCollector, cid: str, rid: str, args_texts: list[str]) -> None:
    if cid:
        db.create_agent_run(rid, cid, f"task-{rid}", max_iterations=4, model_used="m")
    sess = TraceRunSession(rid, goal=f"task-{rid}", model="m", conversation_id=cid, collector=coll)
    for i, text in enumerate(args_texts):
        _write_tool_span(sess, f"tc_{rid}_{i}", text)
    sess.finish("completed")


class TestConversationTraceCascade:
    def test_delete_conversation_removes_traces_and_orphan_blobs_only(self, tdb):
        coll, client = tdb
        c1 = db.create_conversation("会话一")["id"]
        c2 = db.create_conversation("会话二")["id"]
        # c1 的 trace 有两个外置 blob：一个与 c2 共享（内容寻址同 hash），一个 c1 独有
        _make_trace(coll, c1, "r_c1", [BIG_SHARED, BIG_C1_ONLY])
        _make_trace(coll, c2, "r_c2", [BIG_SHARED])
        coll.flush_sync()

        c1_hashes = {s["input_blob_hash"] for s in store.get_spans("r_c1", resolve=False)} - {""}
        c2_hashes = {s["input_blob_hash"] for s in store.get_spans("r_c2", resolve=False)} - {""}
        shared_hashes = c1_hashes & c2_hashes
        only_c1_hashes = c1_hashes - c2_hashes
        assert len(shared_hashes) == 1 and len(only_c1_hashes) == 1

        list_before = client.get("/api/traces").json()["items"]
        assert {"r_c1", "r_c2"} <= {t["trace_id"] for t in list_before}

        resp = client.delete(f"/api/chat/conversations/{c1}")
        assert resp.status_code == 200 and resp.json()["deleted"] is True

        # 新表 trace_runs / trace_spans / trace_events 级联清空
        assert store.get_trace("r_c1") is None
        assert store.get_spans("r_c1", resolve=False) == []
        assert store.list_events("r_c1") == []
        # 旧表 agent_runs 由外键 ON DELETE CASCADE 同步删除
        remaining_runs = {r["id"] for r in db.get_agent_runs(limit=100)}
        assert "r_c1" not in remaining_runs
        assert "r_c2" in remaining_runs

        # c1 独有孤儿 blob 已清，仍被 c2 引用的共享 blob 保留且可完整还原
        for h in only_c1_hashes:
            assert store.get_blobs([h]) == {}
        for h in shared_hashes:
            assert store.get_blobs([h])
        c2_spans = store.get_spans("r_c2", resolve=True)
        assert c2_spans and c2_spans[0]["input"] is not None

        # 轨迹列表与详情接口不再返回已删会话的轨迹
        ids_after = {t["trace_id"] for t in client.get("/api/traces").json()["items"]}
        assert "r_c1" not in ids_after and "r_c2" in ids_after
        assert client.get("/api/traces/r_c1").status_code == 404
        assert client.delete(f"/api/chat/conversations/{c1}").status_code == 404

    def test_running_trace_and_pending_queue_never_resurrect(self, tdb):
        coll, client = tdb
        c3 = db.create_conversation("运行中会话")["id"]
        c4 = db.create_conversation("对照会话")["id"]

        # rid_live 仍在 running：已进内存镜像与队列但尚未落盘
        sess = TraceRunSession("rid_live", goal="运行中任务", model="m", conversation_id=c3, collector=coll)
        _write_tool_span(sess, "tc_live", "临时观测参数")
        # 不 finish，保持 trace 为 running 且留在 _live_traces
        assert coll.get_live_trace("rid_live") is not None
        page_before = service.list_traces_page(q="rid_live")
        assert any(t["trace_id"] == "rid_live" for t in page_before["items"])

        resp = client.delete(f"/api/chat/conversations/{c3}")
        assert resp.status_code == 200

        # 内存镜像立即清掉，列表合并来源里也没有它
        assert coll.get_live_trace("rid_live") is None
        page_mid = service.list_traces_page(q="rid_live")
        assert not any(t["trace_id"] == "rid_live" for t in page_mid["items"])

        # 模拟在途队列刷盘 + 运行中的 harness 继续上报 span / 结束 trace
        coll.flush_sync()
        coll.submit_span({
            "span_id": "sp_late", "trace_id": "rid_live", "seq": 99, "span_type": "tool",
            "name": "late", "status": "success", "start_ms": 99999, "end_ms": 100000,
            "duration_ms": 1, "input": {"late": True}, "output": "late",
        })
        sess.finish("completed")
        coll.flush_sync()

        assert store.get_trace("rid_live") is None
        assert store.get_spans("rid_live", resolve=False) == []
        page_after = service.list_traces_page(q="rid_live")
        assert not any(t["trace_id"] == "rid_live" for t in page_after["items"])

        # 对照会话的新轨迹不受墓碑集合影响
        _make_trace(coll, c4, "rid_ok", ["正常参数"])
        coll.flush_sync()
        assert store.get_trace("rid_ok") is not None

    def test_prune_conversations_cascades_traces_and_empty_cid_safe(self, tdb):
        coll, _client = tdb
        c_old = db.create_conversation("旧会话")["id"]
        c_new = db.create_conversation("新会话")["id"]
        db.add_message(c_old, "user", "旧问题")
        db.add_message(c_new, "user", "新问题")
        _make_trace(coll, c_old, "r_old", ["旧轨迹参数"])
        _make_trace(coll, c_new, "r_new", ["新轨迹参数"])
        # 未绑定会话的轨迹（conversation_id=''）绝不因清理被误伤
        _make_trace(coll, "", "r_unbound", ["未绑定会话轨迹"])
        coll.flush_sync()

        # 固定两条消息时间戳先后，消除同秒并列的不确定性
        conn = _conn_mod._get_conn()
        try:
            conn.execute("UPDATE messages SET created_at = ? WHERE conversation_id = ?",
                         ("2020-01-01 00:00:00", c_old))
            conn.execute("UPDATE messages SET created_at = ? WHERE conversation_id = ?",
                         ("2099-01-01 00:00:00", c_new))
            conn.commit()
        finally:
            conn.close()

        assert store.delete_traces_by_conversation("") == []
        assert store.delete_conversation_traces("")["deleted_traces"] == 0
        assert store.get_trace("r_unbound") is not None

        pruned = db.prune_conversations(keep_count=1)
        assert pruned == [c_old]
        assert store.get_trace("r_old") is None
        assert store.get_trace("r_new") is not None
        assert store.get_trace("r_unbound") is not None

    def test_list_page_attaches_conversation_title(self, tdb):
        """同一历史会话的多轮 run 在轨迹列表中带同一个 conversation_title，供左栏按会话聚合。"""
        coll, _client = tdb
        cid = db.create_conversation("杭州天气对话")["id"]
        _make_trace(coll, cid, "r_turn1", ["你好"])
        _make_trace(coll, cid, "r_turn2", ["今天杭州天气"])
        _make_trace(coll, "", "r_no_cid", ["独立运行"])
        coll.flush_sync()

        page = service.list_traces_page(limit=20, offset=0)
        by_id = {it["trace_id"]: it for it in page["items"]}
        assert by_id["r_turn1"]["conversation_title"] == "杭州天气对话"
        assert by_id["r_turn2"]["conversation_title"] == "杭州天气对话"
        assert by_id["r_turn1"]["conversation_id"] == by_id["r_turn2"]["conversation_id"] == cid
        assert by_id["r_no_cid"]["conversation_title"] == ""

        # 会话删除后标题回空（孤儿轨迹即使暂未删也不冒用其它会话标题）
        db.delete_conversation(cid)
        page_after = service.list_traces_page(limit=20, offset=0)
        by_id_after = {it["trace_id"]: it for it in page_after["items"]}
        if "r_turn1" in by_id_after:
            assert by_id_after["r_turn1"]["conversation_title"] == ""
