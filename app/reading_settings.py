"""阅读体验：每屏字数（与前端分屏、流程图分页一致）。通过环境变量配置，启动时生效。"""

from __future__ import annotations

import os

_DEFAULT_CHARS = 400
_MIN_CHARS = 300
_MAX_CHARS = 500


def reading_page_chars() -> int:
    """与前端分屏、流程图分页、build_accumulated_story 分页一致。"""
    raw = os.environ.get("READING_PAGE_CHARS", str(_DEFAULT_CHARS))
    try:
        n = int(str(raw).strip())
    except ValueError:
        n = _DEFAULT_CHARS
    return max(_MIN_CHARS, min(_MAX_CHARS, n))
