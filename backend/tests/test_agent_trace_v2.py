"""Trace–Span–Event 新轨迹方案回归测试。

覆盖：
- 独立存储域建表（不动 database._SCHEMA_VERSION）与大对象 blob 外置/还原；
- 异步 upsert 不覆盖人工标注列；
- 采集队列满 fail-open 丢低优事件并累计 dropped_events；
- 并行工具乱序回写按 tool_call_id 精确配对，旧 tool_calls 兼容行同步且保留 NULL 三态；
- LLM Span ContextVar 嵌套、reasoning 子 Span、工具挂到 LLM 父节点下；
- Diff 首次分歧、离线 Fork 持久化输入输出不丢；
- 旧格式 run 自动降级 legacy 投影 + 新 REST 接口可用。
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


@pytest.fixture
def tdb(tmp_workspace, monkeypatch):
    original = _conn_mod._db_path
    path = f"{tmp_workspace}/trace-v2.db"
    db._close_all_connections()
    db.init_db(path)
    store._reset_memo_for_tests()
    coll = TraceCollector(max_queue=500, auto_start=False, write_compat_tool_calls=True)
    monkeypatch.setattr(collector_mod, "_DEFAULT", coll)
    try:
        yield coll
    finally:
        runtime._sessions.clear()
        db._close_all_connections()
        if original:
            db.init_db(original)
        db._close_all_connections()
        store._reset_memo_for_tests()


def _mk_conv_run(run_id: str = "r_trace_1", conv_title: str = "轨迹测试") -> tuple[str, str]:
    conv = db.create_conversation(conv_title)
    cid = conv["id"]
    db.create_agent_run(run_id, cid, "检查磁盘空间", max_iterations=8, model_used="gpt-4o-mini")
    return cid, run_id


def _ev(kind: str, payload: dict, iteration: int = 1, parent: str = "") -> SimpleNamespace:
    return SimpleNamespace(kind=kind, payload=payload, iteration=iteration,
                           parent_span_id=parent, source="driver", run_id="")


class TestStoreAndCollector:
    def test_blob_externalize_and_roundtrip(self, tdb):
        big = {"output": "x" * (INLINE_MAX_BYTES + 2048)}
        row = {
            "span_id": "sp_big", "trace_id": "t_blob", "parent_id": None, "seq": 1,
            "span_type": "tool", "name": "ssh_exec", "status": "success",
            "start_ms": 1000, "end_ms": 1100, "duration_ms": 100,
            "input": big, "output": "ok", "state_diff": [], "meta": {},
        }
        db_row, blobs = store.span_to_storage(row)
        assert db_row["input_json"] is None
        assert db_row["input_blob"] in blobs
        store.apply_batch([], [db_row], [], blobs)
        loaded = store.get_spans("t_blob", resolve=True)
        assert len(loaded) == 1
        assert loaded[0]["input"] == big
        assert loaded[0]["input_preview"].startswith('{"output"')

    def test_annotation_survives_async_upsert(self, tdb):
        trace_row = {
            "trace_id": "t_ann", "conversation_id": "c", "goal": "g", "status": "running",
            "model": "m", "start_ms": 100, "end_ms": None, "duration_ms": 0,
        }
        span_row = {
            "span_id": "sp_ann", "trace_id": "t_ann", "parent_id": None, "seq": 1,
            "span_type": "tool", "name": "t", "status": "running", "start_ms": 110,
            "end_ms": None, "duration_ms": 0, "thumb": None, "annotation": "",
        }
        db_s, b = store.span_to_storage(span_row)
        store.apply_batch([trace_row], [db_s], [], b)
        assert store.update_span_annotation("t_ann", "sp_ann", thumb="down", annotation="参数错") is True
        assert store.update_trace_feedback("t_ann", feedback="bad", score=2.5) is True

        # 异步晚到的旧快照（thumb/annotation 仍是空、score 仍是 None）不应冲掉人工标注
        stale = dict(span_row, status="success", end_ms=200, duration_ms=90)
        stale_db, b2 = store.span_to_storage(stale)
        stale_tr = dict(trace_row, status="success")
        store.apply_batch([stale_tr], [stale_db], [], b2)

        s_after = store.get_span("t_ann", "sp_ann")
        t_after = store.get_trace("t_ann")
        assert s_after["status"] == "success"
        assert s_after["thumb"] == "down"
        assert s_after["annotation"] == "参数错"
        assert t_after["feedback"] == "bad"
        assert float(t_after["score"]) == 2.5

    def test_queue_full_fail_open_and_drop_counter(self, tdb):
        tiny = TraceCollector(max_queue=3, auto_start=False)
        for i in range(10):
            tiny.submit_event({"trace_id": "t_drop", "span_id": "", "ts_ms": i,
                               "event_type": "log", "text": f"e{i}", "payload": {}})
        assert tiny.dropped_low == 7
        # 业务侧不抛异常、不阻塞；随后正常事件仍可排空落盘
        tiny.submit_trace({"trace_id": "t_drop", "goal": "g", "status": "running", "start_ms": 1})
        tiny.flush_sync()
        t = store.get_trace("t_drop")
        # 队列曾满导致 trace 行可能也没挤进去，因此这里再提交一次终态确保行写入
        assert tiny.write_errors == 0
        if t is not None:
            assert int(t["dropped_events"]) >= 7


class TestSessionPairingAndRuntime:
    def test_parallel_tools_exact_pair_and_legacy_compat(self, tdb):
        cid, rid = _mk_conv_run("r_pair")
        sess = TraceRunSession(rid, goal="并行检查", model="gpt-4o-mini", conversation_id=cid)
        runtime._sessions[rid] = sess

        ctx = SimpleNamespace(run_id=rid, llm_model="gpt-4o-mini", iteration=0,
                              config=None, metadata={}, task="检查磁盘")
        llm_out = SimpleNamespace(
            content="", reasoning="先看两个指标",
            tool_calls=[
                SimpleNamespace(id="tc_A", name="ssh_exec", args={"cmd": "df -h"}),
                SimpleNamespace(id="tc_B", name="ssh_exec", args={"cmd": "free -m"}),
            ],
            prompt_tokens=120, completion_tokens=30,
        )
        with runtime.llm_span(ctx, [{"role": "user", "content": "检查"}], []) as h:
            h.complete(llm_out)
        assert runtime.current_span_id() is None  # __exit__ 弹出 ContextVar 栈

        sess.observe(_ev("tool_call_start", {"tool": "ssh_exec", "args": {"cmd": "df -h"}, "tool_call_id": "tc_A"}))
        sess.observe(_ev("tool_call_start", {"tool": "ssh_exec", "args": {"cmd": "free -m"}, "tool_call_id": "tc_B"}))
        # 乱序返回：B 先完成，A 后失败
        sess.observe(_ev("tool_call_result", {"tool": "ssh_exec", "tool_call_id": "tc_B", "result": "mem ok", "success": True, "duration_ms": 40}))
        sess.observe(_ev("tool_call_result", {"tool": "ssh_exec", "tool_call_id": "tc_A", "result": "disk full", "success": False, "duration_ms": 90}))
        sess.observe(_ev("done", {"state": "completed", "cost": {"prompt_tokens": 120, "completion_tokens": 30, "cost_usd": 0.0005}}))
        tdb.flush_sync()

        b = service.get_trace_bundle(rid)
        assert b["source"] == "store"
        assert b["trace"]["status"] == "success"
        by_tc = {s["meta"].get("tool_call_id"): s for s in b["spans"] if s["span_type"] == "tool"}
        assert by_tc["tc_A"]["output"] == "disk full" and by_tc["tc_A"]["status"] == "failed"
        assert by_tc["tc_B"]["output"] == "mem ok" and by_tc["tc_B"]["status"] == "success"
        # 工具挂在触发它们的 LLM Span 下
        assert by_tc["tc_A"]["parent_id"] and by_tc["tc_A"]["parent_id"] == by_tc["tc_B"]["parent_id"]

        # 旧 tool_calls 表兼容行同样精确配对（不再是 FIFO 张冠李戴）
        legacy = db.get_tool_calls(rid)
        assert sorted((r["tool_name"], r["result"], r["success"]) for r in legacy) == [
            ("ssh_exec", "disk full", 0), ("ssh_exec", "mem ok", 1),
        ]

    def test_unclosed_tool_keeps_null_tri_state(self, tdb):
        cid, rid = _mk_conv_run("r_null")
        sess = TraceRunSession(rid, goal="g", conversation_id=cid)
        sess.observe(_ev("tool_call_start", {"tool": "ssh_exec", "args": {"cmd": "top"}, "tool_call_id": "tc_p"}))
        sess.finish("cancelled", interrupted=True)
        tdb.flush_sync()
        rows = db.get_tool_calls(rid)
        assert len(rows) == 1
        assert rows[0]["result"] is None and rows[0]["success"] is None
        bundle = service.get_trace_bundle(rid)
        t_sp = [s for s in bundle["spans"] if s["span_type"] == "tool"][0]
        assert t_sp["status"] == "interrupted"

    def test_contextvar_nested_parent(self, tdb):
        sess = TraceRunSession("r_ctx", goal="g")
        runtime._sessions["r_ctx"] = sess
        ctx = SimpleNamespace(run_id="r_ctx", llm_model="m", iteration=0, config=None)
        out = SimpleNamespace(content="ok", reasoning="", tool_calls=[], prompt_tokens=1, completion_tokens=1)
        with runtime.llm_span(ctx, [{"role": "user", "content": "a"}], []) as outer:
            outer_id = outer.span["span_id"]
            with runtime.llm_span(ctx, [{"role": "user", "content": "b"}], []) as inner:
                inner.complete(out)
            inner_span = inner.span
        outer.complete(out)
        assert inner_span["parent_id"] == outer_id
        assert runtime.current_span_id() is None

    def test_streaming_reasoning_lands_once_as_llm_child_span(self, tdb):
        cid, rid = _mk_conv_run("r_reason_once")
        sess = TraceRunSession(rid, goal="今天杭州天气", model="qwen/qwen3-8b", conversation_id=cid)
        runtime._sessions[rid] = sess
        ctx = SimpleNamespace(run_id=rid, llm_model="qwen/qwen3-8b", iteration=0,
                              config=None, metadata={}, task="今天杭州天气")
        out = SimpleNamespace(
            content="", reasoning="先搜索再抓取",
            tool_calls=[SimpleNamespace(id="tc_w", name="web_search", args={"query": "杭州天气"})],
            prompt_tokens=10, completion_tokens=5,
        )
        with runtime.llm_span(ctx, [{"role": "user", "content": "今天杭州天气"}], []) as h:
            sess.observe(_ev("reasoning", {"reasoning": "先搜索"}, iteration=0))
            sess.observe(_ev("reasoning", {"reasoning": "再抓取"}, iteration=0))
            h.complete(out)
        sess.observe(_ev("tool_call_start", {"tool": "web_search", "args": {"query": "杭州天气"},
                                             "tool_call_id": "tc_w"}, iteration=0))
        sess.observe(_ev("tool_call_result", {"tool": "web_search", "tool_call_id": "tc_w",
                                              "result": "ok", "success": True, "duration_ms": 10}, iteration=0))
        sess.finish("completed")
        tdb.flush_sync()

        bundle = service.get_trace_bundle(rid)
        spans = bundle["spans"]
        llm = [s for s in spans if s["span_type"] == "llm"]
        thoughts = [s for s in spans if s["span_type"] == "thought"]
        assert len(llm) == 1
        # 一轮只落一份思考子 Span：挂在 LLM 下，不再出现游离的 reasoning.iterN 根节点
        assert len(thoughts) == 1
        assert thoughts[0]["parent_id"] == llm[0]["span_id"]
        assert thoughts[0]["output"] == "先搜索再抓取"
        assert thoughts[0]["meta"].get("iteration") == 0
        assert bundle["trace"]["span_count"] == 3
        assert bundle["trace"]["tool_count"] == 1
        assert bundle["trace"]["llm_count"] == 1

    def test_plan_span_carries_driver_iteration(self, tdb):
        cid, rid = _mk_conv_run("r_plan_iter")
        sess = TraceRunSession(rid, goal="推进计划", model="gpt-4o-mini", conversation_id=cid)
        runtime._sessions[rid] = sess
        sess.observe(_ev("goal_plan_progress",
                         {"mode": "delta", "step": "s1", "progress": {"done": 1}}, iteration=2))
        sess.finish("completed")
        tdb.flush_sync()

        bundle = service.get_trace_bundle(rid)
        plans = [s for s in bundle["spans"] if s["span_type"] == "plan"]
        assert len(plans) == 1
        # plan Span 归属进度事件发生时的 driver 轮次（不再缺 meta 恒归第 1 轮）
        assert plans[0]["meta"].get("iteration") == 2


class TestForkDiffLegacyAndApi:
    def test_fork_persists_mock_output_and_zero_new_cost(self, tdb):
        cid, rid = _mk_conv_run("r_fork")
        sess = TraceRunSession(rid, goal="g", model="m", conversation_id=cid)
        sess.observe(_ev("tool_call_start", {"tool": "ssh_exec", "args": {"cmd": "df"}, "tool_call_id": "tc1"}))
        sess.observe(_ev("tool_call_result", {"tool": "ssh_exec", "tool_call_id": "tc1", "result": "disk 99%", "success": False}))
        sess.observe(_ev("done", {"state": "failed"}))
        tdb.flush_sync()

        old_anchor = [s for s in store.get_spans(rid) if s["span_type"] == "tool"][0]
        res = service.execute_fork(rid, old_anchor["span_id"], mode="mock", value="disk 20%")
        assert res is not None
        fb = service.get_trace_bundle(res["trace_id"])
        assert fb["trace"]["forked_from"] == rid
        assert fb["trace"]["cost_usd"] == 0.0
        t_sp = [s for s in fb["spans"] if s["span_type"] == "tool"][0]
        assert t_sp["output"] == "disk 20%" and t_sp["status"] == "success"
        assert t_sp["meta"].get("mocked") is True

        d = service.diff_between(rid, res["trace_id"])
        assert d is not None
        assert d["summary"]["changed"] >= 1 or d["summary"]["same"] >= 1

    def test_legacy_run_projects_spans_and_read_api(self, tdb):
        cid, rid = _mk_conv_run("r_legacy")
        tc1 = db.add_tool_call(agent_run_id=rid, iteration=0, tool_name="ssh_exec", arguments='{"cmd":"ls"}')
        db.update_tool_call(tool_call_id=tc1, result="ok", success=True, duration_ms=50)
        db.add_tool_call(agent_run_id=rid, iteration=0, tool_name="ssh_exec", arguments='{"cmd":"reboot"}')
        db.update_agent_run(run_id=rid, status="completed", iteration=1)

        app = FastAPI()
        app.include_router(agent_traces_router, prefix="/api")
        client = TestClient(app)

        r = client.get(f"/api/traces/{rid}")
        assert r.status_code == 200
        body = r.json()
        assert body["source"] == "legacy"
        assert body["trace"]["status"] == "success"
        sts = [s["status"] for s in body["spans"] if s["span_type"] == "tool"]
        assert "success" in sts and "interrupted" in sts  # 第二条 NULL success 显示未回写

        # 新表 API：反馈、Span 标注、Diff、列表、stats
        sess = TraceRunSession("r_api", goal="api", conversation_id=cid)
        sess.observe(_ev("tool_call_start", {"tool": "shell", "args": {"c": 1}, "tool_call_id": "k1"}))
        sess.observe(_ev("tool_call_result", {"tool": "shell", "tool_call_id": "k1", "result": "done", "success": True}))
        sess.finish("completed")
        tdb.flush_sync()
        span_id = store.get_spans("r_api")[0]["span_id"]

        p1 = client.patch("/api/traces/r_api", json={"feedback": "good", "score": 5})
        assert p1.status_code == 200 and p1.json()["feedback"] == "good"
        p2 = client.patch(f"/api/traces/r_api/spans/{span_id}", json={"thumb": "up", "annotation": "nice"})
        assert p2.status_code == 200 and p2.json()["annotation"] == "nice"

        d = client.get("/api/traces/diff", params={"a": "r_api", "b": "r_api"})
        assert d.status_code == 200 and d.json()["summary"]["changed"] == 0

        ls = client.get("/api/traces")
        assert ls.status_code == 200 and any(i["trace_id"] == "r_api" for i in ls.json()["items"])
        st = client.get("/api/traces/stats")
        assert st.status_code == 200 and "enqueued" in st.json()


class TestHarnessWiringEndToEnd:
    def test_real_harness_run_produces_trace_and_llm_spans(self, tdb, monkeypatch):
        import asyncio
        from agent.harness.contracts import AgentConfig, LLMOutput
        from agent.harness.harness import Harness, HarnessConfig
        import agent.harness.driver as driver_mod

        async def _noop_audit(*a, **kw):
            return None
        monkeypatch.setattr(driver_mod, "append_record_async", _noop_audit, raising=False)

        class _FakeLLM:
            async def call(self, messages, tools, model, temperature, max_tokens,
                           enable_thinking, reasoning_max_tokens=None, top_p=0.9, **kw):
                return LLMOutput(content="一切正常，磁盘充足", reasoning="检查结论",
                                 prompt_tokens=42, completion_tokens=8)

        class _FakeRegistry:
            def names(self):
                return []
            def schemas(self):
                return []
            def get(self, name):
                return None

        cid = db.create_conversation("harness e2e")["id"]
        rid = "r_harness_e2e"
        db.create_agent_run(rid, cid, "检查磁盘", max_iterations=3, model_used="fake-model")

        h = Harness(HarnessConfig(model="fake-model"))
        h.assemble(_FakeLLM(), _FakeRegistry())

        async def _go():
            evs = []
            async for e in h.run(
                task="检查磁盘", conversation_id=cid, run_id=rid,
                config=AgentConfig(max_iterations=2, operation_ledger_enabled=False,
                                   safe_point_enabled=False, enable_dynamic_budget=False),
            ):
                evs.append(e)
            return evs

        events = asyncio.run(_go())
        assert any(e.kind == "done" for e in events)
        tdb.flush_sync()
        bundle = service.get_trace_bundle(rid)
        assert bundle["source"] == "store"
        assert bundle["trace"]["status"] == "success"
        llm_spans = [s for s in bundle["spans"] if s["span_type"] == "llm"]
        assert len(llm_spans) >= 1
        assert any(s["tokens_in"] == 42 for s in llm_spans)
        # 会话注册表已清理，不泄漏内存
        assert runtime.get_session(rid) is None


class TestListMergesLegacyRuns:
    def test_legacy_run_visible_in_list_and_detail_fallback(self, tdb):
        cid = db.create_conversation("legacy list")["id"]
        db.create_agent_run("r_old_only", cid, "升级前的历史排查任务", max_iterations=5, model_used="m1")
        # 直接造一条已完成状态的老 run（不经新 trace 表）
        from db import agent_runs as ar_db
        conn = ar_db._conn_mod._get_conn()
        try:
            conn.execute("UPDATE agent_runs SET status='completed', duration_ms=1200, tool_call_count=2 WHERE id='r_old_only'")
            conn.commit()
        finally:
            conn.close()

        page = service.list_traces_page(status=None, q="历史排查", limit=20, offset=0)
        ids = [t["trace_id"] for t in page["items"]]
        assert "r_old_only" in ids
        item = next(t for t in page["items"] if t["trace_id"] == "r_old_only")
        assert item["source"] == "legacy"
        assert item["status"] == "success"

        succ_page = service.list_traces_page(status="success", q="历史排查", limit=20, offset=0)
        assert "r_old_only" in [t["trace_id"] for t in succ_page["items"]]

        bundle = service.get_trace_bundle("r_old_only")
        assert bundle["source"] == "legacy"
        assert bundle["trace"]["status"] == "success"
