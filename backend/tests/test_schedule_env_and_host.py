"""定时任务的环境与目标主机 —— 不能绕过环境判定，也不能漏掉主机限域。

背景：`_run_agent_once` 原先 `environment="prod"` 硬编码、且没传 `target_host`。

- 环境：test 主机上的巡检被当成生产强化（危险命令必须预登记），审计环境列
  也记成 prod —— 「审计页的 test 视图里看不到这次运行」。
- 主机：prod 主机上预登记的 `@prod-db|...` 条目在定时任务里永远不命中，
  主机限域授权对这条路径等于失效。

运行: python -m pytest backend/tests/test_schedule_env_and_host.py -v
"""
import asyncio
from types import SimpleNamespace

import pytest

import database as db
import db._conn as conn_mod
import agent.schedule_engine as se
import agent.tools as tools_mod
from agent.environment_policy import EnvironmentResolution
from agent.schedule_engine import ScheduleEngine, _schedule_environment
from db import run_safe_points

SCHED = {"id": "s-1", "name": "每日巡检", "target_host": "conn-1",
         "task_prompt": "检查磁盘"}


# ── 环境判定：主机配置说了算，查不到按 prod 保守 ────────────────────────────

def test_环境以主机连接配置为准():
    assert _schedule_environment(EnvironmentResolution(
        effective="test", requested="test",
        source="connection", host="test-box")) == "test"
    assert _schedule_environment(EnvironmentResolution(
        effective="prod", requested="test",
        source="connection", host="prod-db", tightening=True)) == "prod"


def test_多机只读定时巡检开启只读扇出且变更任务保持原拓扑(monkeypatch):
    """T5：定时多机只读巡检走 parallel_fanout + 在线会话映射；变更类永不进等待批准。"""
    import agent.host_sessions as host_sessions
    calls: list[tuple] = []

    async def _fake_map(task_text, ssh_session_id="", *, enable_intention_guide=True, bridge=None):
        calls.append((task_text, ssh_session_id))
        return {"10.0.0.1": "ssh-a", "10.0.0.2": "ssh-b"}

    monkeypatch.setattr(host_sessions, "collect_host_session_map", _fake_map)
    res = EnvironmentResolution(effective="test", requested="test", source="connection", host="10.0.0.1")
    sched_read = {"id": "s-fanout", "name": "多机巡检", "target_host": "conn-1",
                  "task_prompt": "巡检 10.0.0.1、10.0.0.2、10.0.0.3 三台服务器的负载、内存和磁盘"}
    seen = dict(_run_once(monkeypatch, res, sched=sched_read))
    assert seen["route_decision"]["strategy"] == "parallel_fanout"
    assert seen["host_session_map"] == {"10.0.0.1": "ssh-a", "10.0.0.2": "ssh-b"}
    assert calls and calls[0][1] == "ssh-9"

    sched_change = {"id": "s-change", "name": "批量变更", "target_host": "conn-1",
                    "task_prompt": "在 10.0.0.1 10.0.0.2 10.0.0.3 三台服务器上部署并重启 nginx"}
    seen2 = dict(_run_once(monkeypatch, res, sched=sched_change))
    assert seen2["route_decision"] is None and seen2["host_session_map"] is None


@pytest.mark.parametrize("source", [
    "bridge_unavailable", "connection_unknown", "client",
])
def test_查不到主机配置时按_prod_保守(source):
    """定时任务无人值守：没有「用户在场兜底」，客户端声明的 test 不可信。

    这条兜底与原先硬编码 prod 同姿态 —— 收紧方向，不会放宽任何判定。
    """
    assert _schedule_environment(EnvironmentResolution(
        effective="test", requested="test", source=source)) == "prod"


# ── 接线：harness.run 必须收到这两个参数 ──────────────────────────────────

# 模块级而非类属性：类属性写成可变默认值会触发 RUF012，本文件也只关心"最近一次调用"
_SEEN: dict = {}
_WRITE_SAFE_POINT = False


class _FakeHarness:
    """只记录 run(...) 收到了什么，不跑真实驱动。"""

    def __init__(self, _cfg):
        pass

    def assemble(self, **_kw):
        return None

    async def run(self, **kwargs):
        _SEEN.clear()
        _SEEN.update(kwargs)
        if _WRITE_SAFE_POINT:
            run_safe_points.save_safe_point(
                kwargs["run_id"], expected_version=0, phase="iteration",
                payload={"schema_version": 1, "run_id": kwargs["run_id"], "messages": []},
            )
        yield SimpleNamespace(
            kind="done", payload={"content": "ok", "state": "completed"})


class _FakeBridge:
    def is_available(self):
        return True

    async def probe(self):
        return None

    async def connect_ssh(self, connection_id):
        assert connection_id == "conn-1", "sched.target_host 是连接 ID，不是主机名"
        return {"sessionId": "ssh-9"}

    async def disconnect_ssh(self, _session_id):
        return None


def _run_once(monkeypatch, resolution: EnvironmentResolution, sched: dict | None = None):
    engine = ScheduleEngine()
    monkeypatch.setattr(engine, "_resolve_model", lambda: {
        "id": "m1", "model_id": "m1", "base_url": "http://x",
        "api_key": "k", "max_tokens": 8192,
    })
    # 先前测试可能已把真实 Harness 缓存到包属性；patch 底层模块会让
    # `from agent.harness import Harness` 绕过这里的桩。
    monkeypatch.setattr("agent.harness.Harness", _FakeHarness)
    monkeypatch.setattr("agent.harness.llm_client.StreamLLMClient", lambda **_kw: object())
    monkeypatch.setattr("agent.cost_tracker.CostTracker", lambda **_kw: object())
    monkeypatch.setattr(se, "ElectronBridge", _FakeBridge)
    monkeypatch.setattr(se, "_build_schedule_system_prompt", lambda _s, _identity="": "sp")
    monkeypatch.setattr(tools_mod, "create_registry", lambda: object())
    # 专家接线：_run_agent_once 现按 slug 查专家（本测试无 base_db），桩返回空身份通用行
    monkeypatch.setattr(se.db, "get_expert_by_slug", lambda slug: {"slug": slug, "name": "通用"})

    async def _resolve(_requested, _session_id=""):
        return resolution

    monkeypatch.setattr(se, "resolve_run_environment", _resolve)
    _SEEN.clear()
    content, error, state, host = asyncio.run(engine._run_agent_once(sched or SCHED, "run-1"))
    assert (content, error, state) == ("ok", "", "completed")
    assert host == resolution.host
    return _SEEN


def test_test_主机的定时任务不再按生产强化跑(monkeypatch):
    seen = _run_once(monkeypatch, EnvironmentResolution(
        effective="test", requested="test",
        source="connection", host="test-box"))
    assert seen["environment"] == "test"
    assert seen["target_host"] == "test-box", (
        "主机限域授权按连接配置的 host 匹配，传连接 ID 会永不命中")


def test_prod_主机的定时任务能命中主机限域预登记(monkeypatch):
    seen = _run_once(monkeypatch, EnvironmentResolution(
        effective="prod", requested="test",
        source="connection", host="prod-db"))
    assert seen["environment"] == "prod"
    assert seen["target_host"] == "prod-db"


def test_环境未核实时报_prod(monkeypatch):
    seen = _run_once(monkeypatch, EnvironmentResolution(
        effective="test", requested="test", source="bridge_unavailable"))
    assert seen["environment"] == "prod", "查不到主机配置不得按客户端声明放宽"


# ── 巡检沉淀：标题里的主机名得是人能认、能检索的那个 ─────────────────────

def test_定时任务完成后清理安全点(monkeypatch, tmp_path):
    global _WRITE_SAFE_POINT
    original = conn_mod._db_path
    db._close_all_connections()
    db.init_db(str(tmp_path / "schedule.db"))
    _WRITE_SAFE_POINT = True
    try:
        seen = _run_once(monkeypatch, EnvironmentResolution(
            effective="test", requested="test",
            source="connection", host="test-box"))
        assert run_safe_points.load_safe_point(seen["run_id"]) is None
    finally:
        _WRITE_SAFE_POINT = False
        db._close_all_connections()
        if original:
            db.init_db(original)
        db._close_all_connections()


def test_巡检报告标题用真实主机名(monkeypatch):
    """sched['target_host'] 存的是连接 ID（用户在下拉里选的是连接）。

    直接拿它当主机名写进长期记忆，标题就是「巡检异常 conn-3f2a」—— 除了
    那个人谁都看不懂，按主机名检索也搜不到。
    """
    from agent.memory import mstore as mstore_mod

    captured: dict = {}
    monkeypatch.setattr(mstore_mod, "add_memory", lambda **kw: captured.update(kw))
    monkeypatch.setattr(se.db, "set_schedule_last_abnormal", lambda *_a, **_k: None)

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(se, "_notify_webhook", _noop)

    sched = {"id": "s-1", "name": "每日巡检", "target_host": "conn-3f2a"}
    asyncio.run(ScheduleEngine._handle_inspection_verdict(
        sched, "报告\n[巡检结论] 异常: 磁盘 92%", "prod-db"))

    assert "prod-db" in captured["title"]
    assert "conn-3f2a" not in captured["title"]
    assert "[主机] prod-db" in captured["content"]
