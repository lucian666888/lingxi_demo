# -*- coding: utf-8 -*-
"""检查并规范化长篇剧本文件（宫廷 / 归档馆）。

正文以 ``data/script_court.txt``、``data/script_archive.txt`` 为唯一来源；
若需增删场次或字数，请直接编辑上述 txt 后运行本脚本：会统一换行并打印字数统计。

对白/叙述字数统计口径：跳过 ``##`` 标题行、``---`` 分隔行、``{{...}}`` 标记行后，合并剩余行的非空白字符量（粗略，用于自检篇幅）。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def dialogue_chars(s: str) -> int:
    lines: list[str] = []
    for line in s.splitlines():
        t = line.strip()
        if t.startswith("##") or t.startswith("---") or t.startswith("{{"):
            continue
        lines.append(line)
    blob = "\n".join(lines)
    return len(blob.replace(" ", "").replace("\n", ""))


def main() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    for fname in ("script_court.txt", "script_archive.txt"):
        p = DATA / fname
        if not p.is_file():
            print(f"skip (missing): {p}")
            continue
        text = p.read_text(encoding="utf-8")
        p.write_text(text.strip() + "\n", encoding="utf-8")
        print(f"{fname} dialogue-ish chars: {dialogue_chars(text)}")


if __name__ == "__main__":
    main()
