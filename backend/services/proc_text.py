"""子进程输出的稳妥解码。

为什么需要它：Python 3.12 在这台机器上是 UTF-8 模式（``sys.flags.utf8_mode == 1``），
``subprocess.run(..., text=True)`` 默认按 UTF-8 解码；而 Windows 自带工具
（schtasks、wmic、部分 PowerShell 组件）在中文系统上吐的是 GBK，
解码失败会在 reader 线程里抛 ``UnicodeDecodeError`` —— 请求本身不失败，
但 stderr 里会留下一段没人处理的 traceback，输出也被吞掉。
"""
from __future__ import annotations

import os


def decode_console(raw: bytes | None) -> str:
    """先按 UTF-8 解，失败再按 Windows 本地代码页（mbcs）解，最后兜底替换。"""
    if not raw:
        return ""
    encodings = ["utf-8"]
    if os.name == "nt":
        encodings.append("mbcs")
    for enc in encodings:
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", "replace")
