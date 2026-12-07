"""知识库切片器 —— Markdown 标题感知的确定性切片（纯函数、零 IO）。

为什么按标题切：运维知识（runbook / 故障复盘 / 变更单）的结构天然是「标题 = 主题」。
把标题路径作为 `heading` 一起落库，检索时它是特征、溯源时它是锚点。

三个默认参数不是拍脑袋：
- chunk_chars = 800 ≈ 500 token（agent.cost_tracker.estimate_tokens 口径），与记忆注入
  预算 1500 token 匹配：一次注入 2–3 片不会把上下文撑爆。
- overlap_chars = 120 ≈ 15%：防「实体 / 条件」被切在边界两侧（"必须先停服务" 只剩后半句）。
- max_chunks = 2000：防爆。超出时**返回 truncated=True** 而不是静默丢尾 —— 调用方据此
  在文档上写 error='已截断'，诚实上报。

切分优先级：标题层级 → 段落（空行）→ 滑窗。代码块（``` 围栏）整体保留，只有超过
HARD_CHUNK_CHARS 才二次切 —— 切断一条命令等于知识失真。

硬性不变量（测试钉死）：`text[c.char_start:c.char_end] == c.content`。
确定性：同输入必出同输出 —— 不随机、不依赖 dict 迭代顺序，只按偏移顺序推进。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterator

from agent.cost_tracker import estimate_tokens

DEFAULT_CHUNK_CHARS = 800
DEFAULT_OVERLAP_CHARS = 120
DEFAULT_MAX_CHUNKS = 2000

# 单片硬上限。段落边界优先于长度：为了凑 800 把一个 900 字的完整段落拦腰切断，
# 比留一个 900 字的片更伤知识；只有超过这条线才认定「按标题/段落切这一层失败了」，
# 走二次切（按行/滑窗）。
HARD_CHUNK_CHARS = 1200

# ATX 标题：`#` 后必须跟空白，`#tag` 不算标题。行尾的闭合 `#` 去掉。
_ATX_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
_FENCE_MARKERS = ("```", "~~~")


@dataclass(frozen=True)
class Chunk:
    """一个检索片。char_start/char_end 是在**原文**里的偏移，可直接还原。"""

    ord: int
    heading: str        # 标题路径，如 "安装 > 依赖"；无标题的片为空串
    content: str
    char_start: int
    char_end: int
    token_est: int


@dataclass(frozen=True)
class _Unit:
    """不可再分的文本单元：一个段落，或一个围栏代码块。"""

    start: int
    end: int
    heading: str
    is_code: bool = False


def _iter_lines(text: str) -> Iterator[tuple[int, str]]:
    """逐行产出 (行起始偏移, 含换行符的行)。只按 \\n 切，偏移才能精确还原原文。

    不用 str.splitlines：它会在 \\x0b / \\x0c / \\u2028 等字符上断行，围栏代码块里
    出现这些字符时「行」的语义就与 Markdown 解析器不一致了。
    """
    pos = 0
    n = len(text)
    while pos < n:
        nl = text.find("\n", pos)
        end = n if nl == -1 else nl + 1
        yield pos, text[pos:end]
        pos = end


def _fence_marker(stripped: str) -> str:
    for marker in _FENCE_MARKERS:
        if stripped.startswith(marker):
            return marker
    return ""


def _scan_units(text: str) -> list[_Unit]:
    """把全文扫成「段落 / 代码块」单元序列，并给每个单元打上当时的标题路径。

    标题行本身算进它所开启的那一节（检索时片内自带标题比只有 heading 字段更好用）。
    """
    units: list[_Unit] = []
    stack: list[tuple[int, str]] = []   # (级别, 标题)，栈顶 = 当前最深的标题
    heading = ""
    para_start = -1
    code_start = -1
    fence = ""
    for line_start, line in _iter_lines(text):
        line_end = line_start + len(line)
        body = line.rstrip("\r\n")
        stripped = body.strip()
        if fence:
            # 围栏内一律不认标题；只有同种标记能收尾。未闭合的围栏一路吃到文末。
            if stripped.startswith(fence):
                units.append(_Unit(code_start, line_end, heading, True))
                code_start = -1
                fence = ""
            continue
        marker = _fence_marker(stripped)
        if marker:
            if para_start >= 0:
                units.append(_Unit(para_start, line_start, heading))
                para_start = -1
            fence = marker
            code_start = line_start
            continue
        m = _ATX_HEADING.match(body)
        if m:
            if para_start >= 0:
                units.append(_Unit(para_start, line_start, heading))
                para_start = -1
            level = len(m.group(1))
            title = m.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            heading = " > ".join(t for _, t in stack)
            para_start = line_start
            continue
        if not stripped:
            if para_start >= 0:
                units.append(_Unit(para_start, line_start, heading))
                para_start = -1
            continue
        if para_start < 0:
            para_start = line_start
    if fence and code_start >= 0:
        units.append(_Unit(code_start, len(text), heading, True))
    if para_start >= 0:
        units.append(_Unit(para_start, len(text), heading))
    return units


def _trim(text: str, start: int, end: int) -> tuple[int, int]:
    """把区间两端的空白收掉（只挪偏移，不改内容 —— 不变量靠这个保住）。"""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def _char_windows(text: str, start: int, end: int,
                  chunk_chars: int, overlap_chars: int) -> list[tuple[int, int]]:
    """最后兜底：按字符滑窗（超长单行，连按行切都救不回来时用）。"""
    spans: list[tuple[int, int]] = []
    step = max(1, chunk_chars - overlap_chars)
    pos = start
    while pos < end:
        stop = min(end, pos + chunk_chars)
        spans.append((pos, stop))
        if stop >= end:
            break
        pos += step
    return spans


def _split_span(text: str, start: int, end: int,
                chunk_chars: int, overlap_chars: int) -> list[tuple[int, int]]:
    """超长单元的二次切：优先按行切（一条命令不被拦腰截断），单行仍超长才滑窗。"""
    if end - start <= HARD_CHUNK_CHARS:
        return [(start, end)]
    starts = [start]
    p = text.find("\n", start, end)
    while p != -1:
        starts.append(p + 1)
        p = text.find("\n", p + 1, end)
    if starts[-1] >= end:
        starts.pop()          # 文末换行留下的空行，丢掉否则会产出零长片
    if not starts:
        return [(start, end)]
    m = len(starts)

    def line_end(k: int) -> int:
        return starts[k + 1] if k + 1 < m else end

    spans: list[tuple[int, int]] = []
    i = 0
    while i < m:
        j = i
        while j + 1 < m and (line_end(j + 1) - starts[i]) <= chunk_chars:
            j += 1
        stop = line_end(j)
        spans.append((starts[i], stop))
        if j + 1 >= m:
            break
        # 下一片回退 overlap：按整行回退，保证至少前进一行（不会原地踏步）
        nxt = j + 1
        while nxt - 1 > i and (stop - starts[nxt - 1]) <= overlap_chars:
            nxt -= 1
        i = max(nxt, i + 1)

    out: list[tuple[int, int]] = []
    for a, b in spans:
        if b - a > HARD_CHUNK_CHARS:
            out.extend(_char_windows(text, a, b, chunk_chars, overlap_chars))
        else:
            out.append((a, b))
    return out


def _pack(text: str, units: list[_Unit],
          chunk_chars: int, overlap_chars: int) -> list[tuple[int, int, str]]:
    """按标题分节 → 节内贪心装片 → 超长片二次切，返回 (start, end, heading)。

    重叠以**整单元**为单位回退：这样永远不会把一个代码块或一段话切成两半，
    字符级重叠只发生在二次切（_split_span）内部 —— 那里本来就是在切一个超长单元。
    """
    spans: list[tuple[int, int, str]] = []
    i = 0
    n = len(units)
    carry: int | None = None     # 下一片的起点（可能回退到上一片的尾部单元）
    while i < n:
        head = units[i].heading
        cur_start = carry if carry is not None else units[i].start
        cur_end = units[i].end
        j = i + 1
        while (j < n and units[j].heading == head
               and (units[j].end - cur_start) <= chunk_chars):
            cur_end = units[j].end
            j += 1
        for a, b in _split_span(text, cur_start, cur_end, chunk_chars, overlap_chars):
            spans.append((a, b, head))
        carry = None
        if j >= n:
            break
        if units[j].heading == head:
            nxt = units[j].start
            acc = 0
            k = j - 1
            while k >= i:
                size = units[k].end - units[k].start
                if acc + size > overlap_chars:
                    break
                acc += size
                nxt = units[k].start
                k -= 1
            carry = nxt
        i = j
    return spans


def chunk_document(text: str, *, chunk_chars: int = DEFAULT_CHUNK_CHARS,
                   overlap_chars: int = DEFAULT_OVERLAP_CHARS,
                   max_chunks: int = DEFAULT_MAX_CHUNKS) -> tuple[list[Chunk], bool]:
    """把整篇文本切成检索片，返回 (切片列表, 是否被截断)。

    截断 = 片数超过 max_chunks：只保留前 max_chunks 片并把 truncated 置 True，
    调用方据此在文档上写 error='已截断'，不静默丢尾。
    """
    if not text or not text.strip():
        return [], False
    chunk_chars = max(1, int(chunk_chars))
    # 重叠必须严格小于片长，否则滑窗原地踏步（死循环）；默认 120/800 远在其内
    overlap_chars = max(0, min(int(overlap_chars), chunk_chars // 2))
    max_chunks = max(1, int(max_chunks))

    units = _scan_units(text)
    chunks: list[Chunk] = []
    truncated = False
    for start, end, heading in _pack(text, units, chunk_chars, overlap_chars):
        s, e = _trim(text, start, end)
        if s >= e:
            continue
        if len(chunks) >= max_chunks:
            truncated = True   # 确实还有内容没进片 —— 诚实上报
            break
        content = text[s:e]
        chunks.append(Chunk(
            ord=len(chunks),
            heading=heading,
            content=content,
            char_start=s,
            char_end=e,
            token_est=estimate_tokens(content),
        ))
    return chunks, truncated
