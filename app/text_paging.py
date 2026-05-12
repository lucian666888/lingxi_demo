"""与前端 splitIntoWindows 一致的按句优先分页（用于场次正文）。"""

from __future__ import annotations


def last_sentence_break_pos(slice_s: str) -> int:
    last = -1
    seps = "。！？\n；;"
    for i, ch in enumerate(slice_s):
        if ch in seps:
            last = i + 1
    return last


def page_raw_spans(text: str, max_chars: int = 400) -> list[tuple[int, int]]:
    """
    与 split_text_into_pages 相同的分页边界，但返回每一段在原文中的 [start, end)（半开区间）。
    用于在「连续正文」中精确定位某一屏在原始场次正文里的起止字节。
    """
    t = (text or "").replace("\r\n", "\n")
    if not t:
        return [(0, 0)]
    if len(t) <= max_chars:
        return [(0, len(t))]
    out: list[tuple[int, int]] = []
    start = 0
    n = len(t)
    while start < n:
        end = min(start + max_chars, n)
        if end < n:
            slice_s = t[start:end]
            br = last_sentence_break_pos(slice_s)
            if br > 0:
                end = start + br
            else:
                end = start + max_chars
        if end <= start:
            end = min(start + max_chars, n)
        piece = t[start:end].strip()
        if piece:
            out.append((start, end))
        start = end
        while start < n and t[start].isspace():
            start += 1
    return out if out else [(0, min(max_chars, len(t)))]


def split_text_into_pages(text: str, max_chars: int = 400) -> list[str]:
    spans = page_raw_spans(text, max_chars)
    t = (text or "").replace("\r\n", "\n")
    if not t:
        return [""]
    if len(t) <= max_chars:
        return [t]
    return [t[s:e].strip() for s, e in spans] or [t[:max_chars]]

