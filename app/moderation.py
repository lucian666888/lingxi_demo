from __future__ import annotations

from pathlib import Path


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def load_banned_words(path: Path | None = None) -> list[str]:
    """从固定配置文件加载违禁词；一行一条，忽略空行与 # 注释。"""
    p = path or _project_root() / "config" / "banned_words.txt"
    if not p.is_file():
        return []
    words: list[str] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        words.append(line)
    return words


_BANNED: list[str] | None = None


def banned_words() -> list[str]:
    global _BANNED
    if _BANNED is None:
        _BANNED = load_banned_words()
    return _BANNED


def find_violation(text: str) -> str | None:
    """若命中违禁词，返回命中的词（子串匹配，忽略大小写）。"""
    if not text or not text.strip():
        return None
    blob = text.lower()
    for w in banned_words():
        if not w:
            continue
        if w.lower() in blob:
            return w
    return None
