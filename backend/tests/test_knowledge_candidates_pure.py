"""知识图谱候选抽取的纯函数契约：零 IO / 零网络 / 零模型调用 / 可重放 / 阈值与上限。

只测 `backend/knowledge/candidates.py` 本身（确定性候选实体与候选关系对）。
下一段（LLM 归一化与关系判别）不在本文件范围。
"""
from __future__ import annotations

import ast
import builtins
import importlib.util
import logging
import math
import socket
import sys
from collections import Counter
from pathlib import Path
from unittest import mock

import pytest

from agent.memory.text import tokenize

_MOD_PATH = Path(__file__).resolve().parents[1] / "knowledge" / "candidates.py"


def _load_by_path():
    spec = importlib.util.spec_from_file_location("knowledge_candidates_under_test", _MOD_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


try:
    from knowledge import candidates
except ImportError:
    # knowledge/__init__.py 与 store / kvec 等由同一批改动里的其他模块负责，
    # 包导入可能半成品；本文件只依赖 candidates.py 自身，按文件路径加载即可。
    candidates = _load_by_path()


# ── 语料构造 ────────────────────────────────────────────────────────────────
# 两侧邻字各不相同的填充词：候选串要活下来必须左右邻字都多样（边界熵口径）。
_FILLERS = ["巡检", "扩容", "回滚", "压测", "灰度", "演练"]
_FILLERS2 = ["基线", "预案", "监控", "告警", "审计", "复核"]
# 英文填充词：首字母与末字母两两不同，保证邻字熵够高。
_PREFIX = ["probe", "trail", "audit", "fetch"]
_LEFT = ["reload", "backup", "deploy", "trace"]
_RIGHT = ["verify", "apply", "check", "mount"]


def _texts(result) -> set[str]:
    return {e.text for e in result.entities}


def _ops_corpus(n: int = 30) -> list[tuple[str, str]]:
    """运维语料：三个标识符各出现三次，且左右邻字都多样。"""
    out = []
    for i in range(n):
        a = _FILLERS[i % 6]
        b = _FILLERS2[i % 6]
        c = _FILLERS[(i + 2) % 6]
        out.append((
            f"c{i}",
            f"{a} nginx.conf 与 systemd-resolved 后 {b} kube-system 都要 reload；"
            f"{c} systemd-resolved 依赖 kube-system 生效，{a} nginx.conf 同步 systemd-resolved，"
            f"{b} kube-system 完成，{c} nginx.conf 复查",
        ))
    return out


def _cjk_corpus(n: int = 30) -> list[tuple[str, str]]:
    """「备份」两侧邻字都多样（活下来）；「北京大学」右侧恒为「学」（碎片，被边界熵剪）。"""
    return [
        (
            f"k{i}",
            f"{_FILLERS[i % 6]}备份{_FILLERS2[i % 6]}，"
            f"{_FILLERS[(i + 3) % 6]}北京大学时，{_FILLERS2[i % 6]}备份{_FILLERS[(i + 3) % 6]}",
        )
        for i in range(n)
    ]


def _pmi_corpus(n: int = 30) -> list[tuple[str, str]]:
    """「数量」「根据」把「数」「据」两个字的单字频次撑高，而「数据」只出现 3 次 → 凝固度不够。"""
    out = [
        (
            f"p{i}",
            f"{_FILLERS[i % 6]}数量{_FILLERS2[i % 6]}，"
            f"{_FILLERS2[i % 6]}根据{_FILLERS[i % 6]}，{_FILLERS[i % 6]}备份{_FILLERS2[i % 6]}",
        )
        for i in range(n)
    ]
    out.append(("x1", "数量根据数据备份"))
    out.append(("x2", "根据数量备份数据"))
    out.append(("x3", "备份数据根据数量"))
    return out


def _stopword_corpus(n: int = 30) -> list[tuple[str, str]]:
    """「的时候」「我们可」高频出现，但含停用字。"""
    return [
        (f"s{i}", f"{_FILLERS[i % 6]}的时候{_FILLERS2[i % 6]}，我们可{_FILLERS[i % 6]}以调整")
        for i in range(n)
    ]


def _many_corpus(ent: int = 260, reps: int = 8) -> list[tuple[str, str]]:
    """大量候选：260 个 svc 标识 + 4 个高频词 → 实体与关系对都超硬上限。"""
    out = []
    for r in range(reps):
        for i in range(ent):
            p = _PREFIX[(i + 2 * r) % 4]
            left = _LEFT[(i + r) % 4]
            right = _RIGHT[(i + 2 * r) % 4]
            svc = f"svc{i}.conf"
            # 轮换候选串的前后次序，避免某个串的邻字恒定（那样会被边界熵剪掉）
            text = f"{p} {left} {svc} {right}" if (r // 4) % 2 == 0 else f"{p} {svc} {left} {right}"
            out.append((f"c{r}-{i}", text))
    return out


# ── 纯函数契约 ──────────────────────────────────────────────────────────────
def test_extract_candidates_does_no_file_or_socket_io(monkeypatch):
    """零 IO：连开文件 / 建 socket 都被打桩成抛异常，函数照样正常返回。"""
    corpus = _ops_corpus()

    def _boom(*_args, **_kwargs):
        raise AssertionError("候选抽取必须是纯函数：不许开文件 / 建 socket")

    with monkeypatch.context() as patcher:
        patcher.setattr(builtins, "open", _boom)
        patcher.setattr(socket, "socket", _boom)
        result = candidates.extract_candidates(corpus)

    assert result.entities
    assert result.pairs


def test_module_imports_no_llm_or_network_dependency():
    """静态口径：模块不得 import 模型客户端 / 网络库 / 反向依赖的 bot.* routes.*。"""
    tree = ast.parse(_MOD_PATH.read_text(encoding="utf-8"))
    forbidden_roots = {
        "openai", "httpx", "requests", "aiohttp", "urllib", "socket",
        "llm_adapter", "bot", "routes",
    }
    seen: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        for name in names:
            seen.append(name)
            assert name.split(".")[0] not in forbidden_roots, f"禁用的依赖：{name}"
            assert not name.startswith("agent.tools"), f"禁用的依赖：{name}"
    assert seen, "模块应当有 import（至少 dataclasses / re / math）"


def test_extract_candidates_does_not_touch_llm_clients():
    """运行期口径：调用前后不得新引入模型 / 网络模块，且 httpx.Client 被打桩成炸弹。"""
    corpus = _ops_corpus()
    before = set(sys.modules)
    result = candidates.extract_candidates(corpus)
    added = {name.split(".")[0] for name in set(sys.modules) - before}
    assert not (added & {"openai", "httpx", "requests", "aiohttp", "llm_adapter"})
    assert result.entities

    httpx = pytest.importorskip("httpx")
    with mock.patch.object(httpx, "Client", side_effect=AssertionError("不许调模型")):
        again = candidates.extract_candidates(corpus)
    assert again == result


def test_same_input_gives_identical_result():
    """确定性：同输入两次调用结果完全相等，且排序不依赖 dict / set 的迭代顺序。"""
    corpus = _ops_corpus()
    first = candidates.extract_candidates(corpus)
    second = candidates.extract_candidates(list(corpus))
    assert first == second
    assert first.entities == second.entities
    assert first.pairs == second.pairs

    entity_keys = [(-e.freq, e.text) for e in first.entities]
    assert entity_keys == sorted(entity_keys)
    pair_keys = [(-p.cooc, p.a, p.b) for p in first.pairs]
    assert pair_keys == sorted(pair_keys)


# ── 阈值行为 ────────────────────────────────────────────────────────────────
def test_min_freq_threshold_drops_low_freq_candidates():
    corpus = [
        ("c1", "reload nginx.conf now"),
        ("c2", "restart redis.conf today"),
        ("c3", "check nginx.conf again"),
        ("c4", "apply nginx.conf once"),
    ]
    default = _texts(candidates.extract_candidates(corpus))
    assert "nginx.conf" in default
    assert "redis.conf" not in default  # 只出现 1 次 < 缺省 min_freq=3

    loose = _texts(candidates.extract_candidates(corpus, min_freq=1, min_entropy=0.0))
    assert "redis.conf" in loose

    tight = candidates.extract_candidates(corpus, min_freq=99)
    assert tight.entities == ()
    assert tight.pairs == ()


def test_default_min_freq_scales_with_corpus_size():
    """缺省 min_freq = max(3, ceil(total_chunks / 500))：库大了阈值跟着抬，防候选膨胀。"""
    # 三个填充词的下标必须互不相关，否则某个候选串的邻字恒定，会被边界熵剪掉
    corpus = [
        (
            f"s{i}",
            f"{_PREFIX[i % 4]} {_LEFT[(i // 4) % 4]} {_RIGHT[(i // 16) % 4]} svc{i}.conf",
        )
        for i in range(2500)
    ]
    corpus += [(f"rare{j}", f"{_PREFIX[j]} {_LEFT[j]} rare-token.conf {_RIGHT[j]}") for j in range(4)]

    assert len(corpus) > 2500  # ceil(2504 / 500) = 6 > 4
    adaptive = _texts(candidates.extract_candidates(corpus))
    explicit = _texts(candidates.extract_candidates(corpus, min_freq=3))
    assert "rare-token.conf" not in adaptive  # 4 次 < 自适应阈值 6
    assert "rare-token.conf" in explicit
    assert "reload" in adaptive and "reload" in explicit  # 高频候选两边都活着


def test_pmi_prunes_chance_collocations():
    """凝固度：「数据」两个字单字频次很高但串本身只出现 3 次 → PMI 掉到阈值下。"""
    corpus = _pmi_corpus()
    loose = _texts(candidates.extract_candidates(corpus, min_pmi=-100.0, min_entropy=0.0))
    pmi_only = _texts(candidates.extract_candidates(corpus, min_entropy=0.0))

    assert "数据" in loose
    assert "数据" not in pmi_only  # 默认 min_pmi=2.0 单独就能剪掉它
    assert "备份" in pmi_only  # 真术语不受影响


def test_boundary_entropy_prunes_fragments_of_longer_terms():
    """边界熵：「北京大」右侧恒为「学」→ 右邻字熵 0 → 剪掉。"""
    corpus = _cjk_corpus()
    loose = _texts(candidates.extract_candidates(corpus, min_entropy=0.0))
    strict = _texts(candidates.extract_candidates(corpus))

    for fragment in ("北京大", "京大学", "北京", "大学"):
        assert fragment in loose, fragment
        assert fragment not in strict, fragment
    assert "备份" in strict


def test_stop_chars_are_pruned():
    """停用字：即使把 PMI / 边界熵 / 频次全部放开，含停用字的串也回不来。"""
    corpus = _stopword_corpus()
    loose = _texts(
        candidates.extract_candidates(corpus, min_freq=1, min_pmi=-100.0, min_entropy=0.0)
    )
    assert "的时候" not in loose
    assert "我们可" not in loose
    assert "备份" in _texts(candidates.extract_candidates(_cjk_corpus()))


def test_ops_identifiers_are_kept_whole():
    """标识符口径：放宽 `.` / `-` 后运维标识整串进候选，不被切成半截。"""
    corpus = _ops_corpus()
    loose = _texts(candidates.extract_candidates(corpus, min_pmi=-100.0, min_entropy=0.0))
    for ident in ("nginx.conf", "kube-system", "systemd-resolved"):
        assert ident in loose, ident
    assert "nginx" not in loose and "conf" not in loose

    strict = _texts(candidates.extract_candidates(corpus))
    assert "nginx.conf" in strict


def test_cjk_bigrams_match_memory_tokenizer():
    """口径同源：纯中文文本下本模块的 2-gram 与 agent.memory.text.tokenize 完全一致。"""
    text = "备份策略要调整"
    grams = {cand for cand, _start, _end in candidates._scan_lowered(text) if len(cand) == 2}
    assert grams == set(tokenize(text))
    assert any(len(cand) == 3 for cand, _s, _e in candidates._scan_lowered(text))


# ── 上限与边界 ──────────────────────────────────────────────────────────────
def test_hard_caps_truncate_and_warn(caplog):
    """硬上限：超限截断且必须 logger.warning（不静默丢弃）。"""
    corpus = _many_corpus()
    with caplog.at_level(logging.WARNING):
        result = candidates.extract_candidates(corpus, min_freq=3)

    assert 0 < len(result.entities) <= 200
    assert 0 < len(result.pairs) <= 400
    messages = [record.getMessage() for record in caplog.records]
    assert any("候选实体超上限" in m for m in messages)
    assert any("候选关系对超上限" in m for m in messages)

    small = candidates.extract_candidates(corpus, min_freq=3, max_entities=5, max_pairs=3)
    assert len(small.entities) == 5
    assert len(small.pairs) == 3


def test_empty_and_blank_chunks_return_empty_set():
    assert candidates.extract_candidates([]) == candidates.CandidateSet((), ())
    blank = candidates.extract_candidates([("c1", ""), ("c2", "   \n\t "), ("c3", None)])
    assert blank == candidates.CandidateSet((), ())


def test_chunk_ids_point_back_to_source_chunks():
    corpus = [
        ("k1", "调整 nginx.conf 后 reload"),
        ("k2", "检查 redis.conf 配置"),
        ("k3", "备份 nginx.conf 文件"),
    ]
    result = candidates.extract_candidates(corpus, min_freq=1, min_entropy=0.0)
    by_text = {e.text: e for e in result.entities}

    assert by_text["nginx.conf"].freq == 2
    assert by_text["nginx.conf"].chunk_ids == ("k1", "k3")
    assert by_text["redis.conf"].chunk_ids == ("k2",)

    known = {chunk_id for chunk_id, _text in corpus}
    for entity in result.entities:
        assert set(entity.chunk_ids) <= known
    for pair in result.pairs:
        assert set(pair.chunk_ids) <= known


# ── 串长归一化 ──────────────────────────────────────────────────────────────
def test_pmi_is_normalized_by_candidate_length():
    """未归一化的 PMI 随串长线性膨胀，长标识符等于免检；归一化后同一把尺。"""
    unit_freq = Counter({"a": 100, "b": 100, "c": 10})
    total = sum(unit_freq.values())

    two = candidates._pmi("ab", 10, unit_freq, total)
    three = candidates._pmi("abc", 10, unit_freq, total)

    raw_two = math.log2(10) + math.log2(total) - 2 * math.log2(100)
    raw_three = math.log2(10) + 2 * math.log2(total) - 2 * math.log2(100) - math.log2(10)
    assert two == pytest.approx(raw_two)          # 2-gram：n-1 = 1，取值与归一化前一致
    assert three == pytest.approx(raw_three / 2)
    assert three < raw_three


# ── 统计背景 ────────────────────────────────────────────────────────────────
def test_background_feeds_statistics_but_not_evidence():
    """跨文档各出现一次的术语：只拿单篇当语料永远够不到 min_freq。"""
    primary = [("d1", "巡检")]
    background = [("b1", "巡检"), ("b2", "巡检")]

    alone = candidates.extract_candidates(primary, min_pmi=-100.0, min_entropy=0.0)
    assert "巡检" not in _texts(alone)

    with_bg = candidates.extract_candidates(
        primary, background=background, min_pmi=-100.0, min_entropy=0.0
    )
    by_text = {e.text: e for e in with_bg.entities}
    assert by_text["巡检"].freq == 3                 # 频次算上背景
    assert by_text["巡检"].chunk_ids == ("d1",)      # 证据只落在正文切片
    assert all(set(p.chunk_ids) <= {"d1"} for p in with_bg.pairs)


def test_candidates_only_present_in_background_are_dropped():
    """背景撑起来的候选在正文里一次都没出现：落库既无 mention 也无证据，不该造出来。"""
    primary = [("d1", "巡检 巡检 巡检")]
    background = [("b1", "扩容"), ("b2", "扩容"), ("b3", "扩容")]

    result = candidates.extract_candidates(
        primary, background=background, min_pmi=-100.0, min_entropy=0.0
    )
    assert "扩容" not in _texts(result)
    assert "巡检" in _texts(result)


def test_background_does_not_double_count_primary_chunks():
    """背景里混进正文切片：它的出现次数只该算一遍。"""
    primary = [("d1", "巡检")]
    result = candidates.extract_candidates(
        primary, background=[("d1", "巡检")],
        min_freq=1, min_pmi=-100.0, min_entropy=0.0,
    )
    by_text = {e.text: e for e in result.entities}
    assert by_text["巡检"].freq == 1
