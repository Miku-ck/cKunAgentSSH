"""消息流投影、上下文增量、大对象懒加载与采集底座修复回归测试。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import database as db
import db._conn as _conn_mod
from agent.harness.stirrups import Stirrups
from agent_trace import collector as collector_mod
from agent_trace import runtime, service, store
from agent_trace.collector import TraceCollector
from agent_trace.redact import INLINE_MAX_BYTES
from agent_trace.session import TraceRunSession
from agent_trace.stream import collect_tool_schemas, project_trace_stream
from routes.agent_traces import router as agent_traces_router


@pytest.fixture
def tdb(tmp_workspace, monkeypatch):
    original = _conn_mod._db_path
    path = f"{tmp_workspace}/trace-stream.db"
    db._close_all_connections()
    db.init_db(path)
    store._reset_memo_for_tests()
    coll = TraceCollector(max_queue=500, auto_start=False, write_compat_tool_calls=False)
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


def _llm_span(sid: str, seq: int, msgs: list[dict], out_content: str = "",
              meta: dict | None = None, tools: list[dict] | None = None) -> dict:
    return {
        "span_id": sid, "trace_id": "t1", "parent_id": None, "seq": seq,
        "span_type": "llm", "name": "llm.m", "status": "success",
        "start_ms": 1000 + seq * 10, "end_ms": 1100 + seq * 10, "duration_ms": 100,
        "model": "m", "tokens_in": 10, "tokens_out": 5, "cost_usd": 0.001,
        "input": {"messages": msgs, "tools": tools or []},
        "output": {"content": out_content, "tool_calls": []},
        "input_preview": "", "output_preview": "", "error": "", "state_diff": [],
        "meta": meta or {"iteration": seq - 1}, "thumb": None, "annotation": "",
    }


def _tool_span(sid: str, parent: str, seq: int, name: str = "ssh_exec", ok: bool = True) -> dict:
    return {
        "span_id": sid, "trace_id": "t1", "parent_id": parent, "seq": seq,
        "span_type": "tool", "name": name, "status": "success" if ok else "failed",
        "start_ms": 1000 + seq * 10, "end_ms": 1050 + seq * 10, "duration_ms": 50,
        "model": "", "tokens_in": 0, "tokens_out": 0, "cost_usd": 0,
        "input": {"cmd": "df -h"}, "output": "Filesystem ok",
        "input_preview": '{"cmd":"df -h"}', "output_preview": "Filesystem ok",
        "error": "" if ok else "boom", "state_diff": [], "meta": {"tool_call_id": sid, "iteration": seq},
        "thumb": None, "annotation": "",
    }


class TestStreamProjection:
    def test_five_kinds_dedup_trim_and_ctx_id_linkage(self):
        tools_schema = [{
            "type": "function",
            "function": {"name": "ssh_exec", "description": "执行命令",
                         "parameters": {"type": "object", "properties": {"cmd": {"type": "string", "description": "命令"}},
                                        "required": ["cmd"]}},
        }]
        sys1 = "你是 cKun 运维智能体。\n\n[环境信息] cwd=/home\n\n[相关记忆]\n- web-01 日志目录在 /var/log"
        m1 = [{"role": "system", "content": sys1}, {"role": "user", "content": "排查磁盘"}]
        sys2 = sys1 + "\n\n[系统策略提醒] 高危命令复核开启"
        m2 = [
            {"role": "system", "content": sys2},
            {"role": "user", "content": "排查磁盘"},
            {"role": "user", "content": "[上下文摘要]\n早期已检查 /var"},
            {"role": "tool", "tool_call_id": "tc_old", "content": "[工具结果已归档: 原 800 字符]"},
            {"role": "user", "content": "[系统拦截] 禁止 rm -rf 通配删除"},
        ]
        sys3 = sys2  # 策略提醒与护栏文本在第 3 轮重复注入 → context_dup
        m3 = [
            {"role": "system", "content": sys3},
            {"role": "user", "content": "[系统拦截] 禁止 rm -rf 通配删除"},
        ]
        spans = [
            _llm_span("l1", 1, m1, "先只读查看", tools=tools_schema),
            _tool_span("t1", "l1", 2),
            _llm_span("l2", 3, m2, "改用安全方案", meta={"iteration": 1, "compression_applied": True}),
            _tool_span("t2", "l2", 4, ok=False),
            _llm_span("l3", 5, m3, ""),
        ]

        stream, ctx_deltas = project_trace_stream(spans)

        kinds = {it["kind"] for it in stream}
        assert {"user", "context", "assistant", "tool", "trim", "context_dup"} <= kinds
        # 初始化系统提示词合并为消息流第一行（iter=0，位于第 1 轮之前），不重复刷屏
        assert stream[0]["kind"] == "context" and stream[0]["iter"] == 0
        assert stream[0]["why"] == "初始化系统提示词"
        assert stream[0]["text"] == "你是 cKun 运维智能体。"
        assert sum(1 for it in stream if it.get("why") == "初始化系统提示词") == 1
        # 裁剪事件两类齐全
        trim_types = {it["trim_type"] for it in stream if it["kind"] == "trim"}
        assert {"context_compress", "stale_tool_clean"} <= trim_types
        # 护栏注入高亮标记
        guard_ctx = [it for it in stream if it["kind"] == "context" and it.get("highlight")]
        assert any("禁止 rm -rf" in it["text"] for it in guard_ctx)
        # 重复上下文折叠行（第 3 轮重复的护栏注入进入 context_dup）
        dups = [it for it in stream if it["kind"] == "context_dup"]
        assert dups and any(it["iter"] == 3 and it["prev_iter"] == 2 for it in dups)
        # ctx_id 精确索引到该 LLM 的 delta 卡片，且上下文内容来自原文
        for it in stream:
            if it["kind"] in ("context", "trim") and "ctx_id" in it:
                cards = ctx_deltas[it["span_id"]]["items"]
                card = cards[it["ctx_id"]]
                if it["kind"] == "context":
                    assert it["text"][:8] in card["text"] or card["text"][:10] in it["text"]
        # 工具行归属触发它的 LLM 轮次
        t2_row = next(it for it in stream if it["kind"] == "tool" and it["span_id"] == "t2")
        assert t2_row["iter"] == 2

        schemas = collect_tool_schemas(spans)
        assert schemas["ssh_exec"]["parameters"]["required"] == ["cmd"]

    def test_legacy_tool_only_stream_has_tool_rows(self):
        spans = [_tool_span("t1", None, 1), _tool_span("t2", None, 2)]
        stream, deltas = project_trace_stream(spans)
        assert [s["kind"] for s in stream] == ["tool", "tool"]
        assert deltas == {}

    def test_followup_trace_keeps_history_users_out_of_round_one(self):
        """继续对话开启的新 run：首轮 input 带 history 提问，不能与本次提问一起挤进第 1 轮。"""
        m1 = [
            {"role": "system", "content": "你是 cKun 运维智能体。\n\n[环境信息] cwd=/root"},
            {"role": "user", "content": "查一下磁盘"},
            {"role": "assistant", "content": "磁盘使用率 40%。"},
            {"role": "user", "content": "继续看下内存"},
        ]
        # 补一条工具结果与第二次 LLM 请求，验证历史 user 不会在后续轮再冒出来
        m2 = m1 + [
            {"role": "assistant", "content": "", "tool_calls": [{"id": "tc1", "type": "function", "function": {"name": "ssh_exec", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "tc1", "content": "MemFree ok"},
        ]
        spans = [
            _llm_span("l1", 1, m1, ""),
            _llm_span("l2", 3, m2, "内存正常"),
        ]
        for goal in ("继续看下内存", ""):
            stream, deltas = project_trace_stream(spans, task_goal=goal)
            assert stream[0]["iter"] == 0 and stream[0]["why"] == "初始化系统提示词"
            users = [it for it in stream if it["kind"] == "user"]
            assert [(u["text"], u["iter"]) for u in users] == [("继续看下内存", 1)]
            assert stream[0]["text"] in deltas["l1"]["items"][stream[0]["ctx_id"]]["text"]

    def test_same_text_goal_in_history_and_repeated_user_input(self):
        """历史提问与本次提问同文本时只显示本次一条；后续轮同文本新输入不被误吞。"""
        m1 = [
            {"role": "system", "content": "基础提示词"},
            {"role": "user", "content": "继续"},
            {"role": "assistant", "content": "上次已继续"},
            {"role": "user", "content": "继续"},
        ]
        m2 = m1 + [
            {"role": "assistant", "content": "中间回复"},
            {"role": "user", "content": "继续"},
        ]
        spans = [_llm_span("l1", 1, m1, "第一次"), _llm_span("l2", 3, m2, "第二次")]
        stream, _ = project_trace_stream(spans, task_goal="继续")
        users = [(it["text"], it["iter"]) for it in stream if it["kind"] == "user"]
        assert users == [("继续", 1), ("继续", 2)]


class TestCollectorIsolationAndLazyIO:
    def test_submit_span_deep_copy_isolation(self, tdb):
        msgs = [{"role": "user", "content": "第一条"}]
        row = {
            "span_id": "sp_iso", "trace_id": "t_iso", "parent_id": None, "seq": 1,
            "span_type": "llm", "name": "llm.m", "status": "running",
            "start_ms": 100, "end_ms": None, "duration_ms": 0, "model": "m",
            "tokens_in": 0, "tokens_out": 0, "tokens_reasoning": 0, "cost_usd": 0.0,
            "input": {"messages": msgs}, "output": None, "state_diff": [], "meta": {"tags": ["a"]},
        }
        tdb.submit_span(row)
        # 提交后调用方原地修改嵌套列表与 meta，不得污染 live 镜像与落库数据
        msgs.append({"role": "user", "content": "事后追加"})
        msgs[0]["content"] = "被改写"
        row["meta"]["tags"].append("b")
        live_rows = tdb.overlay_spans("t_iso", [])
        assert len(live_rows[0]["input"]["messages"]) == 1
        assert live_rows[0]["input"]["messages"][0]["content"] == "第一条"
        assert live_rows[0]["meta"]["tags"] == ["a"]

        # session.begin_llm_span 同样不共享外部 messages 引用
        sess = TraceRunSession("t_sess_iso", collector=tdb)
        ext_msgs = [{"role": "user", "content": "原样"}]
        sp = sess.begin_llm_span("m", ext_msgs, [], {})
        ext_msgs.append({"role": "user", "content": "追加"})
        ext_msgs[0]["content"] = "改"
        assert sp["input"]["messages"] == [{"role": "user", "content": "原样"}]

    def test_bundle_lazy_io_and_single_span_endpoint(self, tdb):
        cid = db.create_conversation("lazy")["id"]
        rid = "r_lazy_io"
        db.create_agent_run(rid, cid, "懒加载测试", max_iterations=4, model_used="m")
        sess = TraceRunSession(rid, goal="懒加载测试", model="m", conversation_id=cid)
        runtime._sessions[rid] = sess
        big_text = "日志开头" + ("长文本负载" * (INLINE_MAX_BYTES // 3))  # >32KB → 外置 blob
        tools = [{"type": "function", "function": {"name": "file_write", "description": "写文件",
                                                   "parameters": {"type": "object", "properties": {}}}}]
        with runtime.llm_span(
            SimpleNamespace(run_id=rid, llm_model="m", iteration=0, config=None, metadata={}),
            [{"role": "system", "content": "[环境信息] big"}, {"role": "user", "content": "写入脚本 " + big_text}],
            tools,
        ) as h:
            h.complete(SimpleNamespace(
                content="准备写入", reasoning="", tool_calls=[],
                prompt_tokens=100, completion_tokens=10,
            ))
        sess.observe(SimpleNamespace(
            kind="tool_call_start", iteration=1, source="driver", parent_span_id="",
            payload={"tool": "file_write", "args": {"content": big_text}, "tool_call_id": "tc_big"},
        ))
        sess.observe(SimpleNamespace(
            kind="tool_call_result", iteration=1, source="driver", parent_span_id="",
            payload={"tool": "file_write", "result": big_text, "success": True, "tool_call_id": "tc_big"},
        ))
        sess.finish("completed")
        tdb.flush_sync()

        b = service.get_trace_bundle(rid)
        assert b is not None
        by_type = {}
        for s in b["spans"]:
            by_type.setdefault(s["span_type"], []).append(s)
        llm_row = by_type["llm"][0]
        tool_row = by_type["tool"][0]
        # 外置大对象在 bundle 列表里不展开原文，但带 hash 供按需加载
        assert llm_row["input"] is None and llm_row["input_blob_hash"]
        assert tool_row["output"] is None and tool_row["output_blob_hash"]
        # 后端投影仍拿到了完整 LLM 消息与 tools
        assert any(it["kind"] == "user" and big_text[:10] in it["text"] for it in b["stream"])
        assert "file_write" in b["tool_schemas"]
        assert llm_row["ctx_delta"]["total_msgs"] == 2

        # 单 Span 懒加载接口只解析该 Span 的 blob 并返回全文
        app = FastAPI()
        app.include_router(agent_traces_router, prefix="/api")
        client = TestClient(app)
        r1 = client.get(f"/api/traces/{rid}/spans/{tool_row['span_id']}")
        assert r1.status_code == 200 and r1.json()["output"] == big_text
        r2 = client.get(f"/api/traces/{rid}/spans/{llm_row['span_id']}")
        assert r2.status_code == 200 and r2.json()["input"]["messages"][1]["content"].endswith("长文本负载" * 20)
        r404 = client.get(f"/api/traces/{rid}/spans/sp_missing")
        assert r404.status_code == 404


class TestCompressionRetrySync:
    def test_stirrups_rebuild_updates_open_llm_span_input(self, tdb):
        rid = "r_comp_retry"
        sess = TraceRunSession(rid, goal="g")
        runtime._sessions[rid] = sess

        rebuilt = [{"role": "system", "content": "sys"}, {"role": "user", "content": "[上下文摘要]\n压缩后"}]
        calls = []

        class _LLM:
            async def call(self, messages, **kw):
                calls.append(list(messages))
                if len(calls) == 1:
                    raise RuntimeError("maximum context length exceeded")
                return SimpleNamespace(content="ok", reasoning="", tool_calls=[],
                                       prompt_tokens=10, completion_tokens=2)

        async def _compress(ctx, force):
            return None

        async def _rebuild(ctx):
            return rebuilt

        st = Stirrups(llm_client=_LLM())
        st.set_compress_callback(_compress)
        st.set_messages_rebuilder(_rebuild)
        ctx = SimpleNamespace(
            run_id=rid, llm_model="m", iteration=2, metadata={},
            config=SimpleNamespace(
                llm_max_retries=2, enable_thinking=False, max_reasoning_tokens=None,
                temperature=0.3, top_p=0.9, max_tokens=512,
            ),
        )
        out = asyncio.run(st.call_llm(ctx, [{"role": "user", "content": "很长很长的原始上下文"}], []))
        assert out.content == "ok" and len(calls) == 2

        sp = list(sess.spans.values())[0]
        # 关键断言：Span 输入已替换为重建后的 messages，而非首次失败的旧快照
        assert sp["input"]["messages"] == rebuilt
        assert sp["meta"]["compression_applied"] is True
        assert sp["output"]["content"] == "ok"
        # JSON 可序列化（live 镜像与持久化一致）
        json.dumps(sp)


class TestLlmSpanPerfMeta:
    """TTFT / 缓存命中：实测到才落 meta，缺失保持缺省（统计页显示「—」）。"""

    def test_llm_span_records_ttft_and_cache_meta(self, tdb):
        rid = "r_llm_perf"
        sess = TraceRunSession(rid, goal="g")
        runtime._sessions[rid] = sess
        with runtime.llm_span(
            SimpleNamespace(run_id=rid, llm_model="m", iteration=0, config=None, metadata={}),
            [{"role": "user", "content": "hi"}], [],
        ) as h:
            h.complete(SimpleNamespace(
                content="ok", reasoning="", tool_calls=[],
                prompt_tokens=10, completion_tokens=2,
                ttft_ms=123, cache_tokens=8,
            ))
        sess.finish("completed")
        tdb.flush_sync()
        llm = next(s for s in sess.spans.values() if s["span_type"] == "llm")
        assert llm["meta"]["ttft_ms"] == 123
        assert llm["meta"]["cache_tokens"] == 8

    def test_llm_span_without_perf_fields_leaves_meta_clean(self, tdb):
        rid = "r_llm_perf_missing"
        sess = TraceRunSession(rid, goal="g")
        runtime._sessions[rid] = sess
        with runtime.llm_span(
            SimpleNamespace(run_id=rid, llm_model="m", iteration=0, config=None, metadata={}),
            [{"role": "user", "content": "hi"}], [],
        ) as h:
            h.complete(SimpleNamespace(
                content="ok", reasoning="", tool_calls=[],
                prompt_tokens=10, completion_tokens=2,
            ))
        sess.finish("completed")
        tdb.flush_sync()
        llm = next(s for s in sess.spans.values() if s["span_type"] == "llm")
        assert "ttft_ms" not in llm["meta"]
        assert "cache_tokens" not in llm["meta"]
