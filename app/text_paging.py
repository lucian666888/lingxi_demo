"""与前端 splitIntoWindows 一致的按句优先分页（用于场次正文）。"""

from __future__ import annotations


def last_sentence_break_pos(slice_s: str) -> int:
    last = -1
    seps = "。！？\n；;"
    for i, ch in enumerate(slice_s):
        if ch in seps:
            last = i + 1
    return last


def split_text_into_pages(text: str, max_chars: int = 400) -> list[str]:
    t = (text or "").replace("\r\n", "\n")
    if not t:
        return [""]
    if len(t) <= max_chars:
        return [t]
    out: list[str] = []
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
            out.append(piece)
        start = end
        while start < n and t[start].isspace():
            start += 1
    return out if out else [t[:max_chars]]

