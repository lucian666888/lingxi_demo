from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class Beat:
    index: int
    title: str
    body: str


def parse_script(text: str) -> list[Beat]:
    """
    按 --- 独占一行分场；每场若首行以 ## 开头则作为标题，余下为正文。
    """
    raw = text.replace("\r\n", "\n").strip()
    if not raw:
        raise ValueError("剧本文本为空")

    chunks = re.split(r"(?m)^---\s*$", raw)
    beats: list[Beat] = []
    for chunk in chunks:
        chunk = chunk.strip()
        if not chunk:
            continue
        lines = chunk.split("\n")
        title = f"第 {len(beats) + 1} 场"
        body_lines = lines
        if lines and lines[0].strip().startswith("##"):
            title = lines[0].strip().lstrip("#").strip() or title
            body_lines = lines[1:]
        body = "\n".join(body_lines).strip()
        if not body:
            body = "（本场无正文）"
        beats.append(Beat(index=len(beats), title=title, body=body))
    return beats
