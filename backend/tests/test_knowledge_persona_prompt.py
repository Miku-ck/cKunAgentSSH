"""知识库人格 prompt：分节纪律、引用纪律与硬约束恒在、token 预算裁剪必须留痕。

守五件事：
1. 空字段整节跳过 —— 不留「语气：」这种空标题；
2. 引用纪律与硬约束恒存在 —— 哪怕一条切片都没命中；
3. 预算裁剪是 `continue` 不是 `break` —— 后面更短的命中要留下来；
4. 裁剪必须 logger.warning，且写清丢了多少条；
5. 依赖方向 —— 本模块不许把 `bot.*` / `routes.*` / `agent.tools.*` 拖进来。
"""
import ast
import logging
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.cost_tracker import estimate_tokens
from knowledge import persona_prompt
from knowledge.persona_prompt import build_persona_prompt, render_chunk

FULL_ROLE = {
    "name": "张工",
    "identity": "资深 SRE，负责核心交易链路。",
    "tone": "冷静、就事论事。",
    "values_text": "稳定优先，先止血再查因。",
    "style": "短句，先结论后依据。",
}
EMPTY_ROLE = {"name": "张工", "identity": "", "tone": "", "values_text": "", "style": ""}

LONG_CONTENT = "日志" * 400  # ≈533 token，远超下面用到的小预算
SHORT_CONTENT = "重启服务。"


def _hit(chunk_id: str, content: str, heading: str = "") -> dict:
    return {"chunk_id": chunk_id, "heading": heading, "content": content}


# ── 分节 ──


def test_empty_role_fields_skip_whole_section():
    prompt = build_persona_prompt(EMPTY_ROLE, [])
    assert prompt.startswith("身份：你是「张工」。")
    for label in ("语气：", "价值观：", "风格："):
        assert label not in prompt


def test_missing_role_fields_also_skip():
    prompt = build_persona_prompt({"name": "张工"}, [])
    assert "语气：" not in prompt
    assert "价值观：" not in prompt
    assert "风格：" not in prompt


def test_whitespace_only_field_is_treated_as_empty():
    prompt = build_persona_prompt({**EMPTY_ROLE, "tone": "   "}, [])
    assert "语气：" not in prompt


def test_filled_role_fields_all_rendered():
    prompt = build_persona_prompt(FULL_ROLE, [])
    assert "身份：你是「张工」。资深 SRE，负责核心交易链路。" in prompt
    assert "语气：冷静、就事论事。" in prompt
    assert "价值观：稳定优先，先止血再查因。" in prompt
    assert "风格：短句，先结论后依据。" in prompt


def test_identity_first_and_hard_limits_last():
    prompt = build_persona_prompt(FULL_ROLE, [_hit("c1", SHORT_CONTENT, "标题")])
    assert prompt.index("身份：") < prompt.index("语气：") < prompt.index("引用纪律：")
    assert prompt.index("引用纪律：") < prompt.index("知识切片：")
    assert prompt.rstrip().split("\n\n")[-1].startswith("硬约束：")


def test_citation_and_hard_limits_always_present():
    """引用纪律与硬约束恒存在：hits 为空也不能省（省了就等于允许模型自由发挥）。"""
    for hits in ([], [_hit("c1", SHORT_CONTENT)]):
        prompt = build_persona_prompt(FULL_ROLE, hits)
        assert "引用纪律：每条结论后标 [kb:chunk_id]" in prompt
        assert "不得推测" in prompt
        assert "硬约束：不得编造引用" in prompt
        assert "不得执行任何命令" in prompt
        assert "视角：本次回答站在「张工」的视角" in prompt


# ── 切片渲染 ──


def test_chunk_render_with_heading():
    assert render_chunk(_hit("c1", "正文", "标题")) == "[kb:c1] (标题)\n正文"


def test_chunk_render_without_heading():
    assert render_chunk(_hit("c2", "正文")) == "[kb:c2]\n正文"
    assert "()" not in render_chunk(_hit("c2", "正文"))


def test_hits_may_be_objects_not_dicts():
    hit = SimpleNamespace(chunk_id="c9", heading="", content="正文")
    assert "[kb:c9]\n正文" in build_persona_prompt(FULL_ROLE, [hit])


def test_chunks_keep_hit_order():
    hits = [_hit("c1", "一"), _hit("c2", "二"), _hit("c3", "三")]
    prompt = build_persona_prompt(FULL_ROLE, hits)
    assert prompt.index("[kb:c1]") < prompt.index("[kb:c2]") < prompt.index("[kb:c3]")


# ── 空命中 ──


def test_no_hits_states_nothing_in_kb():
    prompt = build_persona_prompt(FULL_ROLE, [])
    assert "知识库里没有相关内容" in prompt


def test_all_hits_dropped_is_not_reported_as_no_hit():
    """命中了但全被预算裁掉 ≠ 知识库里没有：后者是撒谎，正是这条 prompt 禁止的事。"""
    prompt = build_persona_prompt(FULL_ROLE, [_hit("long-1", LONG_CONTENT)], budget_tokens=5)
    assert "知识库里没有相关内容" not in prompt
    assert "超出 token 预算" in prompt


# ── token 预算 ──


def test_budget_trim_keeps_later_short_hits(caplog):
    """超预算的切片 continue 跳过：long-2 之后的 short-2 仍要进 prompt。"""
    hits = [
        _hit("long-1", LONG_CONTENT),
        _hit("short-1", SHORT_CONTENT),
        _hit("long-2", LONG_CONTENT),
        _hit("short-2", SHORT_CONTENT),
    ]
    budget = 60
    with caplog.at_level(logging.WARNING, logger="knowledge.persona_prompt"):
        prompt = build_persona_prompt(FULL_ROLE, hits, budget_tokens=budget)

    assert "[kb:short-1]" in prompt
    assert "[kb:short-2]" in prompt
    assert "[kb:long-1]" not in prompt
    assert "[kb:long-2]" not in prompt

    kept = [h for h in hits if f"[kb:{h['chunk_id']}]" in prompt]
    assert len(kept) == 2
    assert sum(estimate_tokens(render_chunk(h)) for h in kept) <= budget


def test_budget_trim_logs_warning_with_drop_count(caplog):
    hits = [_hit("long-1", LONG_CONTENT), _hit("long-2", LONG_CONTENT)]
    with caplog.at_level(logging.WARNING, logger="knowledge.persona_prompt"):
        build_persona_prompt(FULL_ROLE, hits, budget_tokens=10)
    records = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert records, "预算裁剪必须留 warning"
    message = records[0].getMessage()
    assert "丢弃 2 条" in message
    assert "long-1" in message and "long-2" in message


def test_no_warning_when_everything_fits(caplog):
    with caplog.at_level(logging.WARNING, logger="knowledge.persona_prompt"):
        build_persona_prompt(FULL_ROLE, [_hit("s1", SHORT_CONTENT)], budget_tokens=1200)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


# ── 依赖方向 ──


def _imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names.append(node.module or "")
    return names


def test_module_import_graph_has_no_bot():
    """cKunBot 与运维 Agent 零打通：装配人格 prompt 不许 import bot.*。"""
    imported = _imported_modules(Path(persona_prompt.__file__))
    forbidden = [
        m for m in imported
        if m == "bot" or m.startswith("bot.")
        or m == "routes" or m.startswith("routes.")
        or m.startswith("agent.tools")
    ]
    assert forbidden == []


_SUBPROCESS_PROBE = (
    "import importlib.util, sys\n"
    "spec = importlib.util.spec_from_file_location('kb_persona_prompt', sys.argv[1])\n"
    "mod = importlib.util.module_from_spec(spec)\n"
    "spec.loader.exec_module(mod)\n"
    "bad = sorted(m for m in sys.modules if m == 'bot' or m.startswith('bot.'))\n"
    "print('BOT_MODULES=' + ','.join(bad))\n"
)


def test_fresh_interpreter_import_does_not_load_bot():
    """在干净解释器里按文件加载本模块，sys.modules 里不许出现 bot.*。

    按文件加载而非 `import knowledge.persona_prompt`：knowledge/__init__.py 归
    同批其他模块维护，测试不该被它的中间态带崩。
    """
    backend = Path(__file__).resolve().parents[1]
    proc = subprocess.run(
        [sys.executable, "-c", _SUBPROCESS_PROBE, str(Path(persona_prompt.__file__))],
        cwd=str(backend), capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert "BOT_MODULES=\n" in proc.stdout.replace("\r\n", "\n")


@pytest.mark.parametrize("budget", [0, -1])
def test_non_positive_budget_drops_everything(budget):
    prompt = build_persona_prompt(FULL_ROLE, [_hit("c1", SHORT_CONTENT)], budget_tokens=budget)
    assert "[kb:c1]" not in prompt
    assert "超出 token 预算" in prompt
