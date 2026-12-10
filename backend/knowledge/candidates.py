"""知识图谱 Phase 3 前半：确定性候选实体 / 候选关系对抽取。

**纯函数契约**：零 IO、零网络、零模型调用。同输入必得同输出，可重放、可单测、零成本。
与 cKunBot 的确定性事实抽取同源（`backend/bot/memory.py` 开篇：「确定性正则事实抽取，不调模型」）。
LLM 只在下一段做它擅长的归一化与关系判别，本段绝不参与。

管线（每一步都是合取剪枝，顺序只为省算力，不改变输出集合）：

  1. 候选串抽取：运维标识符 + 中文 2-gram / 3-gram
  2. 频次剪枝：`min_freq`，缺省 `max(3, ceil(total_chunks / 500))` 随库规模自适应
  3. 停用字剪枝：候选串含任一停用字即丢
  4. 凝固度剪枝：PMI（按串长归一化）≥ `min_pmi`（默认 2.0）
  5. 边界熵剪枝：`min(左邻字熵, 右邻字熵)` ≥ `min_entropy`（默认 1.0）
  6. 硬上限：`max_entities` / `max_pairs`，超限按频次降序截断并 `logger.warning`
     （不静默丢弃 —— AGENTS.md 的降级纪律）
  7. 共现候选对：同 chunk 内两个候选串距离 ≤ `_COOC_WINDOW` 个候选位，共现 ≥ `min_cooc`

统计语料 = 本次要抽取的切片 + `background`（其它文档已抽取的切片，只参与统计、 不产出
证据）：只拿单篇文档当全部语料时，跨文档各出现一次的真术语永远够不到 `min_freq`，PMI 与
邻字熵也会因为样本太薄而忽高忽低。

依赖方向铁律：`knowledge/*` 不得 import `bot.*` / `agent.tools.*` / `routes.*`。
本模块只取 `agent.memory.text` 的 CJK 字类（与记忆检索同一份口径）；停用字表自己抄一份
（`bot/memory.py` 的 `_QUERY_STOP_CHARS` 是「查询问句」口径，且反向 import `bot.*` 会破坏依赖方向）。
"""
from __future__ import annotations

import logging
import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from agent.memory.text import _CJK_RE

logger = logging.getLogger(__name__)

# ── 抽取口径 ────────────────────────────────────────────────────────────────
# 标识符：刻意比 agent/memory/text.py 的 `_WORD_RE`（`[A-Za-z][A-Za-z0-9_]{1,}`）放宽 `.` 与 `-`，
# 否则 nginx.conf / kube-system / systemd-resolved 这类运维标识会被切成碎片，候选里只剩半截词。
_IDENT_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.\-]{1,}")
# 句末的 `nginx.conf.` / `kube-system-` 只是标点残留，尾部剥掉；剥完不足 2 字的不算候选。
_TRIM_CHARS = "._-"
# 中文串：复用 text.py 的 CJK 字类（口径同源，不另起一份字表），按「连续中文段」取 2-gram + 3-gram。
# 这里不直接调 `text.tokenize`：它去重且丢位置，而频次 / 左右邻字 / 共现距离三样都要位置。
# 2-gram 与 tokenize 同口径（连续两字），3-gram 是本模块新增 —— 2-gram 太碎，捞不出三字术语。
_CJK_RUN_RE = re.compile(_CJK_RE.pattern + "+")
# 边界哨兵：切片边界处没有邻字，用它顶一个符号。多字符，绝不会与单字邻居撞车。
_BOUNDARY = "<B>"
# 共现窗口：同一 chunk 内两个候选串最多隔 5 个候选位就算共现。
_COOC_WINDOW = 5

# 停用字：抄自 `backend/bot/memory.py:_QUERY_STOP_CHARS`（取值同源，两处各留一份）。
# 为什么各留一份而不是共享常量：`bot.*` → `knowledge.*` 是反向依赖（本模块被禁止 import bot.*），
# 复制一份比反向 import 安全。口径要调必须两边同步改 —— 单字虚词集合小，漂移风险可控。
_STOP_CHARS = frozenset(
    "的了在是我你他她它们这那不很也都还要会对把被给从和与啊吧呢吗么呀哦嗯什么怎样怎么哪谁个一二三"
)


@dataclass(frozen=True)
class Cand:
    """一个候选实体。`entropy` 是左右邻字熵的较小值（任一侧单一即视为碎片）。"""

    text: str
    freq: int
    pmi: float
    entropy: float
    chunk_ids: tuple[str, ...]


@dataclass(frozen=True)
class CandPair:
    """一个候选关系对。`a` / `b` 恒按字典序排好，(a,b) 与 (b,a) 合并成同一条。"""

    a: str
    b: str
    cooc: int
    pmi: float
    chunk_ids: tuple[str, ...]


@dataclass(frozen=True)
class CandidateSet:
    entities: tuple[Cand, ...]
    pairs: tuple[CandPair, ...]


def _has_stop_char(cand: str) -> bool:
    """候选串含任一停用字即丢 —— 「的时候」「我们可」这类高频虚词串在这里就被剪掉。"""
    return any(ch in _STOP_CHARS for ch in cand)


def _count_units(low: str, unit_freq: Counter[str]) -> int:
    """累计单字频次并返回本次新增的 token 数。

    口径：切片小写化后逐字符计数，跳过空白；标点也算字（它同样出现在标识符内部，
    例如 `nginx.conf` 里的 `.`）。候选串的每个字符都取自这份文本，所以 PMI 分母不会缺字。
    """
    added = 0
    for ch in low:
        if ch.isspace():
            continue
        unit_freq[ch] += 1
        added += 1
    return added


def _scan_lowered(low: str) -> list[tuple[str, int, int]]:
    """把一个（已小写化的）切片扫成候选串出现序列 `[(候选串, 起, 止)]`，按文本位置升序。

    位置升序是共现距离的唯一依据，所以标识符与中文段两路结果必须合并后再排序。
    """
    occs: list[tuple[str, int, int]] = []
    for m in _IDENT_RE.finditer(low):
        tok = m.group().rstrip(_TRIM_CHARS)
        if len(tok) < 2:
            continue
        occs.append((tok, m.start(), m.start() + len(tok)))
    for m in _CJK_RUN_RE.finditer(low):
        run = m.group()
        base = m.start()
        for n in (2, 3):
            for i in range(len(run) - n + 1):
                occs.append((run[i:i + n], base + i, base + i + n))
    occs.sort(key=lambda o: (o[1], o[2]))
    return occs


def _pmi(cand: str, freq: int, unit_freq: Counter[str], total_units: int) -> float:
    """凝固度 PMI（按串长归一化），剪掉偶然共现的碎片。

    公式：PMI(s) = log2( P(s) / Π P(c_i) )，其中 P(x) = count(x) / N
        => log2( freq(s) * N^(n-1) / Π unit_freq(c_i) )，n 为候选串长度。

    取值口径：
      freq(s)      候选串 s 跨 chunk 聚合后的出现次数
      unit_freq(c) 单字 c 在全语料的出现次数（`_count_units` 口径）
      N            总 token 数 = 单字计数之和

    实现走对数域（log2(freq) + (n-1)·log2(N) − Σlog2(unit_freq)）：长标识符的 N^(n-1)
    直接算会溢出成 inf，对数域既不溢出也不丢精度。

    **按 (n-1) 归一化**：未归一化的 PMI 随串长线性膨胀（17 字的 systemd-resolved 动辄
    70+ bit，而 2 字中文词只有个位数），min_pmi 这个阈值对长串等于形同虚设、对短串才是
    真门槛。归一化后取值是「每个字平均提供多少 bit 的共现信息」，同一阈值对 2-gram、
    3-gram 与长标识符才是同一把尺（2-gram 的 n-1=1，取值与归一化前完全一致）。
    """
    n = len(cand)
    if n < 2 or freq <= 0 or total_units <= 0:
        return 0.0
    acc = math.log2(freq) + (n - 1) * math.log2(total_units)
    for ch in cand:
        f = unit_freq.get(ch, 0)
        if f <= 0:
            return 0.0
        acc -= math.log2(f)
    return acc / (n - 1)


def _entropy(counts: Counter[str]) -> float:
    """香农熵（bit）。按 key 排序后再累加 —— 浮点求和顺序固定，结果逐位可重放。"""
    total = sum(counts.values())
    if total <= 0:
        return 0.0
    acc = 0.0
    for ch in sorted(counts):
        p = counts[ch] / total
        acc -= p * math.log2(p)
    return acc


def _neighbor(low: str, pos: int, step: int) -> str:
    """从 `pos` 沿 `step` 方向找最近的非分隔符字符；撞到切片边界返回 `_BOUNDARY`。

    跳过空白与标点：标识符两侧常是空格，若把空格当邻字，「 nginx.conf 」的左右熵恒为 0，
    所有英文候选会被误剪干净 —— 边界熵要剪的是「更长词的碎片」，不是「被标点包着的词」。
    """
    i = pos
    while 0 <= i < len(low):
        ch = low[i]
        if ch.isalnum():  # CJK 与字母数字都算实义字符
            return ch
        i += step
    return _BOUNDARY


def _boundary_entropy(
    cands: Sequence[str],
    per_chunk: Sequence[tuple[str, str, list[tuple[str, int, int]]]],
) -> dict[str, float]:
    """经典新词发现的边界熵：左右邻字熵取较小值。

    任一侧邻字单一就说明这个串只是更长词的碎片（如「北京大」右侧恒为「学」），
    这类串交给 LLM 只会产出半截实体，在本段就剪掉。
    """
    want = set(cands)
    left: dict[str, Counter[str]] = {c: Counter() for c in cands}
    right: dict[str, Counter[str]] = {c: Counter() for c in cands}
    for _chunk_id, low, occs in per_chunk:
        for cand, start, end in occs:
            if cand not in want:
                continue
            left[cand][_neighbor(low, start - 1, -1)] += 1
            right[cand][_neighbor(low, end, 1)] += 1
    return {c: min(_entropy(left[c]), _entropy(right[c])) for c in cands}


def extract_candidates(
    chunks: Sequence[tuple[str, str]],
    *,
    background: Sequence[tuple[str, str]] = (),
    min_freq: int | None = None,
    min_pmi: float = 2.0,
    min_entropy: float = 1.0,
    min_cooc: int = 2,
    max_entities: int = 200,
    max_pairs: int = 400,
) -> CandidateSet:
    """从 `[(chunk_id, text), ...]` 里抽候选实体与候选关系对。

    `background` 是**只参与统计、不产出证据**的其它文档切片：频次 / 单字频次 / 边界熵
    都在「正文 + 背景」上算，否则一篇小文档自己就是全部语料 —— 一个跨 5 篇各出现 1 次的
    术语永远够不到 min_freq，PMI 与邻字熵也因为样本太薄而忽高忽低。背景切片不进
    `chunk_ids`、不参与共现配对，所以 mention 与关系证据仍然只落在本次要抽取的切片上。

    参数默认值理由：
      min_pmi=2.0     凝固度阈值：低于 2 bit 说明串内共现接近随机，多半是碎片
      min_entropy=1.0 边界熵阈值：至少两个近似等概率的邻字才像一个独立的词
      min_cooc=2      共现至少两次：单次共现无法区分「有关系」与「恰好同段」
      max_entities / max_pairs 硬上限：候选只喂给下一段归一化，量太大成本失控

    输出确定性：实体按 `(-freq, text)`、关系对按 `(-cooc, a, b)` 排序，
    不依赖 dict / set 的迭代顺序。
    """
    freq: Counter[str] = Counter()
    chunk_ids: dict[str, dict[str, None]] = {}  # 保序去重（dict 插入序 = 首次出现序）
    unit_freq: Counter[str] = Counter()
    total_units = 0
    per_chunk: list[tuple[str, str, list[tuple[str, int, int]]]] = []
    stat_chunks: list[tuple[str, str, list[tuple[str, int, int]]]] = []
    seen_ids: set[str] = set()

    for chunk_id, text in chunks:
        low = (text or "").lower()
        if not low.strip():
            continue  # 全空白切片：既不出候选也不参与共现，也不进统计语料
        seen_ids.add(chunk_id)
        total_units += _count_units(low, unit_freq)
        # 停用字剪枝提前到扫描期：与其他剪枝是合取关系，提前剪只省算力，不改变输出集合。
        occs = [o for o in _scan_lowered(low) if not _has_stop_char(o[0])]
        for cand, _start, _end in occs:
            freq[cand] += 1
            chunk_ids.setdefault(cand, {})[chunk_id] = None
        per_chunk.append((chunk_id, low, occs))
        stat_chunks.append((chunk_id, low, occs))

    for chunk_id, text in background:
        if chunk_id in seen_ids:
            continue  # 背景里混进正文切片会把它的出现次数算两遍
        low = (text or "").lower()
        if not low.strip():
            continue
        total_units += _count_units(low, unit_freq)
        occs = [o for o in _scan_lowered(low) if not _has_stop_char(o[0])]
        for cand, _start, _end in occs:
            freq[cand] += 1
        stat_chunks.append((chunk_id, low, occs))

    if not per_chunk:
        return CandidateSet((), ())

    # 缺省 min_freq 随语料规模自适应：切片越多偶然高频串越多，阈值跟着抬，防候选膨胀。
    eff_min_freq = (
        min_freq if min_freq is not None else max(3, math.ceil(len(stat_chunks) / 500))
    )

    # 只在正文里出现过至少一次的串才留下：背景撑起来的候选若在正文里一次都没有，
    # 落库时既没有 mention 可挂也没有证据可给，等于凭空造实体。
    kept = [c for c, f in freq.items() if f >= eff_min_freq and chunk_ids.get(c)]
    pmi_of = {c: _pmi(c, freq[c], unit_freq, total_units) for c in kept}
    kept = [c for c in kept if pmi_of[c] >= min_pmi]
    ent_of = _boundary_entropy(kept, stat_chunks)
    kept = [c for c in kept if ent_of[c] >= min_entropy]

    kept.sort(key=lambda c: (-freq[c], c))
    if len(kept) > max_entities:
        logger.warning(
            "候选实体超上限：命中 %d 个，按 freq 降序截断到 max_entities=%d",
            len(kept), max_entities,
        )
        kept = kept[:max_entities]

    entities = tuple(
        Cand(
            text=c,
            freq=freq[c],
            pmi=pmi_of[c],
            entropy=ent_of[c],
            chunk_ids=tuple(chunk_ids[c]),
        )
        for c in kept
    )

    # ── 共现候选对：只在活下来的实体之间配对 ──
    entity_set = set(kept)
    pair_cooc: Counter[tuple[str, str]] = Counter()
    pair_chunks: dict[tuple[str, str], dict[str, None]] = {}
    for chunk_id, _low, occs in per_chunk:
        slots = [c for c, _start, _end in occs if c in entity_set]
        for i, a in enumerate(slots):
            for b in slots[i + 1 : i + 1 + _COOC_WINDOW]:
                if a == b:
                    continue  # 同一串与自身不算关系
                key = (a, b) if a < b else (b, a)
                pair_cooc[key] += 1
                pair_chunks.setdefault(key, {})[chunk_id] = None

    n_docs = len(per_chunk)
    doc_freq = {c: len(chunk_ids[c]) for c in kept}
    pairs: list[CandPair] = []
    for (a, b), cooc in pair_cooc.items():
        if cooc < min_cooc:
            continue
        chunks_of_pair = pair_chunks[(a, b)]
        # 关系对 PMI 走 chunk 级文档频次：log2( df(a,b)·N / (df(a)·df(b)) )，N 为非空切片数。
        # 注意它与 min_pmi 不是同一量纲（那个是串内字符级凝固度），所以不拿 min_pmi 再剪一遍，
        # 免得重复剪枝把「共现够多但文档分布偏」的候选对误杀 —— 判别留给下一段。
        pair_pmi = math.log2(
            len(chunks_of_pair) * n_docs / (doc_freq[a] * doc_freq[b])
        )
        pairs.append(
            CandPair(a=a, b=b, cooc=cooc, pmi=pair_pmi, chunk_ids=tuple(chunks_of_pair))
        )

    pairs.sort(key=lambda p: (-p.cooc, p.a, p.b))
    if len(pairs) > max_pairs:
        logger.warning(
            "候选关系对超上限：命中 %d 个，按 cooc 降序截断到 max_pairs=%d",
            len(pairs), max_pairs,
        )
        pairs = pairs[:max_pairs]

    return CandidateSet(entities=entities, pairs=tuple(pairs))
