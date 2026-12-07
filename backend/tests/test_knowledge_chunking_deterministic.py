"""知识库切片的确定性与不变量 —— 切片层是纯函数，必须可重放、可溯源。

钉住五件事：
1. 确定性：同输入两次调用产出**完全相同**的切片（不随机、不依赖 dict 迭代顺序）；
2. 硬性不变量：`text[c.char_start:c.char_end] == c.content` —— 溯源/高亮全靠它；
3. 代码块不被切断（< 1200 字符的 ``` 围栏整体落在同一片里）；
4. max_chunks 超出时返回 truncated=True（诚实上报，不静默丢尾）；
5. 空串 / 纯空白输入不崩。
"""
import pytest

from knowledge.chunker import (
    DEFAULT_MAX_CHUNKS,
    HARD_CHUNK_CHARS,
    Chunk,
    chunk_document,
)

DOC = """# 安装

先装依赖，再启服务。

## 依赖

需要 python 3.11 与 pypdf。

```bash
pip install -r requirements.txt
systemctl restart ckun-agent
```

## 回滚

```bash
systemctl stop ckun-agent
tar xf backup.tar
```
"""


def _assert_invariant(text: str, chunks: list[Chunk]) -> None:
    """溯源锚的硬性不变量：偏移必须能还原原文。"""
    for c in chunks:
        assert text[c.char_start:c.char_end] == c.content, (
            f"第 {c.ord} 片偏移还原失败: {c.char_start}:{c.char_end}")
        assert c.char_end > c.char_start
        assert c.token_est >= 0


# ── 1. 确定性 ────────────────────────────────────────────────────────────────

def test_same_input_yields_identical_chunks():
    """同输入 → 同输出。切片结果会落库并被检索复用，重跑不一致等于凭空多出知识。"""
    first, t1 = chunk_document(DOC)
    second, t2 = chunk_document(DOC)
    assert first == second
    assert t1 is t2 is False
    assert [c.ord for c in first] == list(range(len(first)))


def test_repeated_runs_on_long_document_are_stable():
    text = "\n\n".join(f"## 第 {i} 节\n\n" + ("运维步骤 " * 60) for i in range(12))
    a, _ = chunk_document(text)
    b, _ = chunk_document(text)
    assert a == b
    assert a, "长文档不该切出空结果"


# ── 2. 偏移可还原 ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    DOC,
    "无标题的纯文本段落。\n\n第二段。\n",
    "# 只有标题\n",
    "```\n未闭合的围栏\n一直吃到文末",
    "\n\n\n   \n# 前导空白后的标题\n\n正文\n\n\n",
    "x" * 5000,
    "# A\n\n" + "段落\n" * 400,
])
def test_offsets_reproduce_original_text(text):
    chunks, _ = chunk_document(text)
    _assert_invariant(text, chunks)


def test_no_chunk_exceeds_hard_cap_on_ordinary_docs():
    text = "\n\n".join("段落 " * 300 for _ in range(10))
    chunks, _ = chunk_document(text)
    assert chunks
    for c in chunks:
        assert len(c.content) <= HARD_CHUNK_CHARS, c.char_start


# ── 3. 标题路径 ──────────────────────────────────────────────────────────────

def test_heading_path_is_joined_with_arrow():
    chunks, _ = chunk_document(DOC)
    headings = {c.heading for c in chunks}
    assert "安装" in headings
    assert "安装 > 依赖" in headings
    assert "安装 > 回滚" in headings


def test_text_before_any_heading_has_empty_heading_path():
    chunks, _ = chunk_document("前言段落。\n\n# 之后\n\n正文。\n")
    assert chunks[0].heading == ""
    assert chunks[0].content == "前言段落。"


def test_code_fence_content_is_not_mistaken_for_heading():
    chunks, _ = chunk_document("# 脚本\n\n```sh\n# 这是注释不是标题\nls -l\n```\n")
    assert all(c.heading == "脚本" for c in chunks)


# ── 4. 代码块整体保留 ────────────────────────────────────────────────────────

def test_code_block_under_hard_cap_is_never_split():
    """切断一条命令 = 知识失真。< 1200 字符的围栏必须整块落在同一片里。"""
    fence = "```bash\n" + "\n".join(f"systemctl restart svc-{i}" for i in range(40)) + "\n```"
    assert 600 < len(fence) < HARD_CHUNK_CHARS
    text = f"# 变更\n\n{'前置说明 ' * 200}\n\n{fence}\n\n{'收尾说明 ' * 200}\n"
    chunks, _ = chunk_document(text)
    _assert_invariant(text, chunks)
    holders = [c for c in chunks if fence in c.content]
    assert len(holders) == 1, [c.char_start for c in chunks]


def test_oversized_code_block_is_split_but_stays_reconstructible():
    """超长代码块允许二次切（否则单片撑爆预算），但每片仍必须能还原原文。"""
    fence = "```sh\n" + "\n".join(f"echo line-{i}" for i in range(400)) + "\n```"
    assert len(fence) > HARD_CHUNK_CHARS
    text = f"# 大脚本\n\n{fence}\n"
    chunks, _ = chunk_document(text)
    _assert_invariant(text, chunks)
    assert len(chunks) > 1
    for c in chunks:
        assert len(c.content) <= HARD_CHUNK_CHARS


# ── 5. 重叠 ──────────────────────────────────────────────────────────────────

def test_adjacent_chunks_in_one_section_overlap():
    """重叠是为了防实体/条件被切在边界两侧 —— 相邻片必须真的有交集。"""
    para = "巡检步骤：先看负载，再看磁盘。\n\n"
    text = "# 巡检\n\n" + para * 200
    chunks, _ = chunk_document(text)
    _assert_invariant(text, chunks)
    assert len(chunks) > 2
    for prev, cur in zip(chunks, chunks[1:]):
        assert cur.char_start < prev.char_end, (prev.char_end, cur.char_start)


# ── 6. max_chunks 与截断上报 ─────────────────────────────────────────────────

def test_over_max_chunks_reports_truncated_instead_of_silently_dropping():
    text = "\n\n".join(f"第 {i} 段 " + "细节 " * 80 for i in range(40))
    chunks, truncated = chunk_document(text, max_chunks=5)
    assert truncated is True, "超限必须诚实上报，调用方据此写 error='已截断'"
    assert len(chunks) == 5
    _assert_invariant(text, chunks)


def test_under_max_chunks_is_not_truncated():
    chunks, truncated = chunk_document(DOC)
    assert truncated is False
    assert chunks


def test_exactly_max_chunks_is_not_truncated():
    text = "\n\n".join(f"第 {i} 段 " + "细节 " * 80 for i in range(40))
    full, _ = chunk_document(text)
    chunks, truncated = chunk_document(text, max_chunks=len(full))
    assert truncated is False
    assert len(chunks) == len(full)


# ── 7. 空输入不崩 ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", ["", "   ", "\n\n\n", "\t \r\n \n"])
def test_blank_input_returns_empty_without_raising(text):
    assert chunk_document(text) == ([], False)


def test_degenerate_params_do_not_hang():
    """重叠 ≥ 片长会让滑窗原地踏步；参数必须被钳到能收敛的区间。"""
    text = "段落 " * 4000
    chunks, _ = chunk_document(text, chunk_chars=10, overlap_chars=500)
    _assert_invariant(text, chunks)
    assert len(chunks) > 1


# ── 8. 默认上限 2000 片 ──────────────────────────────────────────────────────

def test_default_max_chunks_is_2000():
    assert DEFAULT_MAX_CHUNKS == 2000


def test_default_cap_truncates_and_reports_honestly():
    """每节一个标题 ⇒ 一节一片，超过默认上限时必须 truncated=True 而不是静默丢尾。"""
    text = "".join(
        f"# 小节 {i}\n\n第 {i} 节的正文。\n\n" for i in range(DEFAULT_MAX_CHUNKS + 200)
    )
    chunks, truncated = chunk_document(text)
    assert truncated is True
    assert len(chunks) == DEFAULT_MAX_CHUNKS
    _assert_invariant(text, chunks)
