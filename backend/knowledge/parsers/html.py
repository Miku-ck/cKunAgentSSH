"""HTML 正文抽取 —— trafilatura 优先，缺失即降级到内置 _strip_html。

手法照 agent/tools/builtin/web_tools.py 自己抄一份（**不 import 它**：依赖方向是
agent.tools → knowledge，反向 import 会成环）。降级一律留日志：静默降级等于把
「正文抽取质量变了」这件事藏起来，日后排查召回质量时无从下手。
"""
from __future__ import annotations

import html as html_module
import logging
import re

from . import ParseError

logger = logging.getLogger(__name__)

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def parse_html(data: bytes, filename: str = "") -> str:
    """bytes → 正文纯文本。抽不到任何正文时抛 ParseError（不静默入库空文档）。"""
    page = data.decode("utf-8", errors="replace")
    try:
        import trafilatura  # noqa: PLC0415 — 惰性导入：可选依赖，缺失走降级
    except ImportError:
        logger.debug("trafilatura 未安装，HTML 正文抽取降级到内置 _strip_html")
        text = _strip_html(page)
    else:
        try:
            extracted = trafilatura.extract(page)
        except Exception as e:  # noqa: BLE001 — 抽取器对畸形 HTML 偶发抛错，降级并留痕
            logger.warning("trafilatura 抽取失败，降级到内置 _strip_html: %s", e)
            extracted = ""
        if not extracted:
            logger.debug("trafilatura 未抽取到正文，降级到内置 _strip_html")
            text = _strip_html(page)
        else:
            text = extracted
    if not text.strip():
        raise ParseError("HTML 未提取到任何正文")
    return text


def _find_tag_start(low: str, tag: str, start: int) -> int:
    """找 `<script` / `<style`，要求后面是空白、`>` 或 `/` —— `<scripting>` 不算。"""
    pos = start
    while True:
        p = low.find(tag, pos)
        if p == -1:
            return -1
        nxt = low[p + len(tag): p + len(tag) + 1]
        if nxt in ("", " ", "\t", "\n", "\r", ">", "/"):
            return p
        pos = p + 1


def _skip_script_style(page: str) -> str:
    """线性扫掉 `<script>` / `<style>` 段，替代 `.*?</\\1>` 的 DOTALL 回溯。

    非贪婪 DOTALL 遇到「有开标签、没有闭标签」时会把 `.*?` 一路扩到文末才发现匹配
    失败，代价是每个未闭合标签一次 O(len)；标签个数由被上传的文档说了算。
    未闭合时按 HTML 自己的语义办：开标签之后的内容全在这个标签里，整段丢弃。
    """
    low = page.lower()
    n = len(page)
    out: list[str] = []
    i = 0
    while i < n:
        script_at = _find_tag_start(low, "<script", i)
        style_at = _find_tag_start(low, "<style", i)
        hits = [p for p in (script_at, style_at) if p != -1]
        if not hits:
            out.append(page[i:])
            break
        j = min(hits)
        tag = "script" if j == script_at else "style"
        open_end = low.find(">", j)
        if open_end == -1:
            out.append(page[i:j])
            break
        close = low.find(f"</{tag}", open_end)
        if close == -1:
            out.append(page[i:j])
            break
        gt = low.find(">", close)
        out.append(page[i:j])
        i = n if gt == -1 else gt + 1
    return "".join(out)


def _strip_html(page: str) -> str:
    """简易 HTML 标签去除（无 trafilatura 时的降级方案）。"""
    text = _skip_script_style(page)
    text = _TAG_RE.sub("", text)
    text = html_module.unescape(text)      # &amp; &lt; &nbsp; &#39; …
    return _WS_RE.sub(" ", text).strip()
