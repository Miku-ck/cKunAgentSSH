"""Windows 命令补充风险判定 — 补齐 POSIX 导向 classify_command 的盲区。

典型盲区：POSIX 下 ``rmdir`` 只能删空目录所以判 safe，但在 Windows cmd / PowerShell 中
``rmdir /s /q <dir>`` 等价于递归强制删除（Remove-Item -Recurse -Force）。本模块只做
「把风险等级往上抬」的保守修正，绝不把任何非 safe 命令降级为 safe。
"""
from __future__ import annotations

import re

_SEVERITY = {"safe": 0, "dangerous": 1, "hardline": 2}
# rmdir / rd 后跟 /s（可与 /q 合并为 /sq）或 PowerShell -Recurse 形态
_RMDIR_SEG_RE = re.compile(
    r"(?:^|[\s(])((?:rmdir|rd)(?:\.exe)?)(?=\s|$)([^\n;&|]*)", re.IGNORECASE,
)
_RECURSE_FLAG_RE = re.compile(r"(?:^|\s)(?:/(?=[sq]*s)[sq]+|-r\w*)", re.IGNORECASE)
# 盘符根目录（C:\ 或 C:/ 后紧跟空白/结尾）、Windows 根环境变量、用户主目录整体
_DRIVE_ROOT_RE = re.compile(r"(?:^|\s)[a-zA-Z]:[\\/]?(?:\*+)?(?=\s|$)")
_SYS_ROOT_ENV_RE = re.compile(r"%(?:systemdrive|systemroot|windir)%", re.IGNORECASE)


def assess_windows_rmdir(
    command: str,
    level: str,
    reason: str | None,
) -> tuple[str, str | None]:
    """若命令含 Windows rmdir/rd 递归删除，提升风险等级（hardline 或至少 dangerous）。"""
    for m in _RMDIR_SEG_RE.finditer(command or ""):
        tail = m.group(2) or ""
        if not _RECURSE_FLAG_RE.search(tail):
            continue
        if _DRIVE_ROOT_RE.search(tail) or _SYS_ROOT_ENV_RE.search(tail):
            cand = ("hardline", "windows recursive rmdir on drive/system root")
        elif _SEVERITY.get(level, 1) < _SEVERITY["dangerous"]:
            cand = ("dangerous", "windows recursive rmdir (/s) requires approval")
        else:
            continue
        if _SEVERITY[cand[0]] > _SEVERITY.get(level, 1):
            level, reason = cand
    return level, reason
