from __future__ import annotations

import re
from dataclasses import dataclass

# 独立一行的 --- 为历史分场标记：不再作为叙事结构，整篇合并为连续正文（仅按字数分屏）
_SCENE_BREAK_LINE = re.compile(r"^\s*---\s*$", re.MULTILINE)


@dataclass
class Beat:
    index: int
    title: str
    body: str


def parse_script(text: str) -> list[Beat]:
    """
    将整部剧本解析为**单条**连续正文（适合约 2 万字内单文件修改的体量）。

    - 不再按 ``---`` 拆成多段；独立一行的 ``---`` 会视作段落分隔（替换为空行）。
    - 若首行以 ``##`` 开头，则作为标题，其余为正文。
    """
    raw = text.replace("\r\n", "\n").strip()
    if not raw:
        raise ValueError("剧本文本为空")

    merged = _SCENE_BREAK_LINE.sub("\n\n", raw).strip()
    lines = merged.split("\n")
    title = "正文"
    body_lines = lines
    if lines and lines[0].strip().startswith("##"):
        title = lines[0].strip().lstrip("#").strip() or title
        body_lines = lines[1:]
    body = "\n".join(body_lines).strip()
    if not body:
        body = "（正文为空）"
    return [Beat(index=0, title=title, body=body)]
