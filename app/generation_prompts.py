"""全局（工作台）与作品目录级（script_generation_prompt.txt）的创作约束，拼入 DeepSeek system。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.upload_storage import resolve_stored_upload_path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_GENERATION_PROMPT_FILE = "script_generation_prompt.txt"
_MAX_GUARD_CHARS = 12_000
_MAX_SCRIPT_PROMPT_CHARS = 12_000


def _clamp(s: str, max_chars: int) -> str:
    t = (s or "").strip()
    if len(t) > max_chars:
        return t[:max_chars].rstrip()
    return t


def script_generation_prompt_path(project_root: Path, upload_saved_rel_path: str | None) -> Path | None:
    rel = (upload_saved_rel_path or "").strip().replace("\\", "/")
    if not rel:
        return None
    try:
        script_path = resolve_stored_upload_path(project_root, rel)
    except ValueError:
        return None
    return script_path.parent / SCRIPT_GENERATION_PROMPT_FILE


def read_script_generation_prompt_text(project_root: Path, upload_saved_rel_path: str | None) -> str:
    p = script_generation_prompt_path(project_root, upload_saved_rel_path)
    if p is None or not p.is_file():
        return ""
    try:
        return _clamp(p.read_text(encoding="utf-8"), _MAX_SCRIPT_PROMPT_CHARS)
    except OSError:
        return ""


def write_script_generation_prompt_text(
    project_root: Path, upload_saved_rel_path: str | None, text: str
) -> tuple[bool, str]:
    rel = (upload_saved_rel_path or "").strip().replace("\\", "/")
    if not rel:
        return False, "no_bound_script"
    try:
        resolve_stored_upload_path(project_root, rel)
    except ValueError:
        return False, "no_bound_script"
    p = script_generation_prompt_path(project_root, rel)
    if p is None:
        return False, "no_bound_script"
    body = _clamp(text, _MAX_SCRIPT_PROMPT_CHARS)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body + ("\n" if body and not body.endswith("\n") else ""), encoding="utf-8")
    except OSError as e:
        return False, str(e)
    return True, ""


def merge_system_with_creator_prompts(system: str, session: Any | None) -> str:
    from app.deepseek_settings_store import get_generation_guard_prompt

    g = _clamp(get_generation_guard_prompt(), _MAX_GUARD_CHARS)
    sp = ""
    if session is not None:
        rel = getattr(session, "upload_saved_rel_path", None)
        sp = read_script_generation_prompt_text(_PROJECT_ROOT, rel if isinstance(rel, str) else None)
    parts: list[str] = []
    if g:
        parts.append("## 【创作者·全局约束（工作台）】\n" + g)
    if sp:
        parts.append("## 【创作者·本作品约束（当前剧本）】\n" + sp)
    if not parts:
        return system or ""
    block = "\n\n".join(parts)
    tail = (
        "\n\n以上约束优先于泛泛指令：与下文任务规则冲突时，以不编造已否定的事实、不毁人设、符合体裁为前提尽量兼顾；"
        "无法兼顾时宁可省略拓展也不要引入矛盾。"
    )
    return (system or "").rstrip() + "\n\n" + block + tail
