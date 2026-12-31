"""头less 专家接线守卫：schedule 去硬编码 / runbook 解析运维身份 / slug fail-closed。

证伪：把 SSH_MODE_PROMPT 硬编码注回 schedule 构建器 → 红。
"""
import pytest

from agent.schedule_engine import _build_schedule_system_prompt
from prompts import BASE_IDENTITY_PROMPT, SSH_MODE_PROMPT


def test_schedule_prompt_no_hardcoded_ops_identity():
    prompt = _build_schedule_system_prompt({"name": "s", "target_host": "h"})
    assert SSH_MODE_PROMPT not in prompt
    assert "智能运维助手" not in prompt
    assert BASE_IDENTITY_PROMPT in prompt


def test_schedule_prompt_keeps_no_host_guard_and_report_format():
    prompt = _build_schedule_system_prompt({"name": "s", "target_host": ""})
    assert "未指定目标主机" in prompt
    assert "定时任务" in prompt


def test_schedule_prompt_inserts_identity_section():
    section = "专家角色设定（运维专家）：\n运维身份测试段"
    prompt = _build_schedule_system_prompt({"name": "s", "target_host": "h"}, section)
    assert section in prompt
    assert prompt.index(BASE_IDENTITY_PROMPT) < prompt.index(section)


def test_schedule_prompt_empty_identity_adds_no_bytes():
    a = _build_schedule_system_prompt({"name": "s", "target_host": "h"}, "")
    b = _build_schedule_system_prompt({"name": "s", "target_host": "h"})
    assert a == b


_MODEL_CFG = {
    "base_url": "http://x", "api_key": "k", "model_id": "m", "max_tokens": 8000,
}


async def _fake_resolution(*a, **k):
    from agent.environment_policy import EnvironmentResolution
    return EnvironmentResolution(effective="test", requested="test", source="none", host="")


def _stub_assembly(monkeypatch, hr, captured):
    """run_headless_once 装配链全量打桩，只留专家解析走真实 base_db。

    create_registry 在函数体内 `from agent.tools import create_registry`，故桩
    必须打到 agent.tools 模块缝上（与 test_runbook_engine_headless_shared 同口径）。
    """
    class _FakeHarness:
        def __init__(self, *a, **k):
            pass

        def assemble(self, *a, **k):
            pass

        async def run(self, **kw):
            captured["system_prompt"] = kw.get("system_prompt", "")
            captured["history"] = kw.get("history", [])
            captured["route_decision"] = kw.get("route_decision")
            captured["host_session_map"] = kw.get("host_session_map")
            yield type("Ev", (), {
                "kind": "done",
                "payload": {"content": "ok", "state": "completed", "iterations": 4,
                            "cost": {"total_tokens": 9, "cost_usd": 0.2}},
            })()

    monkeypatch.setattr(hr, "Harness", _FakeHarness)
    monkeypatch.setattr(hr, "resolve_model", lambda: dict(_MODEL_CFG))
    monkeypatch.setattr(hr, "StreamLLMClient", lambda **k: None)
    monkeypatch.setattr(hr, "CostTracker", lambda **k: None)
    monkeypatch.setattr("agent.tools.create_registry", lambda: None)
    monkeypatch.setattr(hr, "resolve_run_environment", _fake_resolution)


@pytest.mark.asyncio
async def test_runbook_resolves_ops_identity(base_db, monkeypatch):
    """runbook 无头 run 传 general_ops → system_prompt 含运维身份段。"""
    import agent.headless_run as hr

    captured = {}
    _stub_assembly(monkeypatch, hr, captured)
    await hr.run_headless_once(
        "步骤任务", run_id="r1", conversation_id="runbook-x",
        ssh_session_id="", expert_slug="general_ops",
    )
    assert "智能运维助手" in captured["system_prompt"]
    assert "远程运维方法" in captured["system_prompt"]


@pytest.mark.asyncio
async def test_headless_unknown_slug_fail_closed(base_db, monkeypatch):
    import agent.headless_run as hr

    monkeypatch.setattr(hr, "resolve_model", lambda: dict(_MODEL_CFG))
    with pytest.raises(ValueError):
        await hr.run_headless_once(
            "t", run_id="r2", conversation_id="c", expert_slug="no-such-expert",
        )


@pytest.mark.asyncio
async def test_headless_preserves_done_iterations_and_cost(base_db, monkeypatch):
    import agent.headless_run as hr
    _stub_assembly(monkeypatch, hr, {})
    result = await hr.run_headless_once("t", run_id="r-cost", conversation_id="c")
    assert result.iterations == 4
    assert result.cost == {"total_tokens": 9, "cost_usd": 0.2}


@pytest.mark.asyncio
async def test_headless_multi_host_readonly_enables_fanout_with_session_map(base_db, monkeypatch):
    """T5：无人值守多机只读 → parallel_fanout + 在线会话映射；变更类任务保持原无头拓扑。"""
    import agent.headless_run as hr
    import agent.host_sessions as host_sessions

    captured: dict = {}
    _stub_assembly(monkeypatch, hr, captured)
    map_calls: list[tuple] = []

    async def _fake_map(task_text, ssh_session_id="", *, enable_intention_guide=True, bridge=None):
        map_calls.append((task_text, ssh_session_id, enable_intention_guide))
        return {"10.0.0.1": "sess-a", "10.0.0.2": "sess-b"}

    monkeypatch.setattr(host_sessions, "collect_host_session_map", _fake_map)

    await hr.run_headless_once(
        "巡检 10.0.0.1、10.0.0.2、10.0.0.3 三台服务器的负载、内存和磁盘",
        run_id="r-fanout", conversation_id="c-fanout", ssh_session_id="ssh-cur",
    )
    assert captured["route_decision"]["strategy"] == "parallel_fanout"
    assert captured["host_session_map"] == {"10.0.0.1": "sess-a", "10.0.0.2": "sess-b"}
    assert map_calls and map_calls[0][1] == "ssh-cur"

    captured.clear()
    await hr.run_headless_once(
        "在 10.0.0.1 10.0.0.2 10.0.0.3 三台服务器上部署并重启 nginx",
        run_id="r-change", conversation_id="c-change", ssh_session_id="ssh-cur",
    )
    assert captured["route_decision"] is None, "变更类任务不得进入无人值守计划/扇出策略"
    assert captured["host_session_map"] is None


@pytest.mark.asyncio
async def test_headless_leaves_safe_point_cleanup_to_caller(base_db, monkeypatch):
    import agent.headless_run as hr
    from db import run_safe_points
    _stub_assembly(monkeypatch, hr, {})
    run_safe_points.save_safe_point(
        "r-owned", expected_version=0, phase="iteration",
        payload={"run_id": "r-owned", "schema_version": 1, "state": "running"},
    )
    await hr.run_headless_once("t", run_id="r-owned", conversation_id="c")
    assert run_safe_points.load_safe_point("r-owned") is not None


@pytest.mark.asyncio
async def test_runbook_call_sites_pin_general_ops(monkeypatch):
    """runbook_engine 两处调用点（步骤 run / 诊断 run）都必须显式绑 general_ops（spec §6.2）。

    共享装配测试（test_runbook_engine_headless_shared）直调 run_headless_once 走
    缺省 slug，钉不住剧本调用点；这里把 run_headless_once 打桩捕获 kwargs，驱动
    真实执行体走「步骤缺标记 → fail-closed 判失败 → 自动诊断」路径，两处都验。
    证伪：把任一调用点的 expert_slug 改回缺省 general → 红。
    """
    import agent.audit as audit_mod
    import agent.headless_run as hr
    import runbook_engine as rb_engine
    import runbook_store as rstore

    captured: list[dict] = []

    async def fake_run(task, **kwargs):
        captured.append(kwargs)
        # 无标记行 → 步骤 fail-closed 判失败 → 触发诊断 run（第二处调用点）
        return hr.HeadlessRunResult(content="ok", state="completed")

    async def fake_audit(**kwargs):
        return None

    monkeypatch.setattr(hr, "run_headless_once", fake_run)
    monkeypatch.setattr(rstore, "update_runbook_run", lambda *a, **k: None)
    monkeypatch.setattr(rstore, "finish_runbook_run", lambda *a, **k: None)
    monkeypatch.setattr(audit_mod, "append_record_async", fake_audit)

    engine = rb_engine.RunbookEngine()
    runbook = {"id": "rb-1", "name": "剧本", "target_host": "",
               "steps": [{"command": "echo ok", "assertCommand": "", "note": ""}]}
    await engine._run_task_inner(runbook, "rrb-1")

    assert len(captured) == 2, "应各跑一次步骤 run 与诊断 run"
    assert [kw["expert_slug"] for kw in captured] == ["general_ops", "general_ops"]
