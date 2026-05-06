from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_NARR_CACHE_VER = 1
_CHAR_CACHE_VER = 1
_SESSION_STATE_VER = 1
_MANIFEST_VER = 1
SCRIPT_TXT = "script.txt"
"""原作模板：仅解析结果与基线进度；对话与分支永不写入此目录（有新故事线后不再改写）。"""
ORIGINAL_STORYLINE_FOLDER = "原故事线"
# Demo：默认不要求「存档时的剧本」与「当前打开的剧本」SHA 一致，改 script.txt 后仍能读回进度/角色/剧情树。
# 若改为 True：指纹不一致则拒绝加载 session / characters / narrative 缓存（减少场次与树结构轻微错位时的怪异表现）。
REQUIRE_UPLOAD_SCRIPT_SHA_MATCH = False
STORYLINES_MANIFEST = "storylines_manifest.json"
_STORYLINE_DIR_RE = re.compile(r"^新(\d+)故事线$")


def _uploads_dir(project_root: Path) -> Path:
    return project_root / "data" / "uploads"


def safe_upload_filename(original: str) -> str:
    base = Path(original).name
    base = re.sub(r"[^\w\u4e00-\u9fff.\-]", "_", base).strip("._") or "script"
    return base[:120]


def safe_work_dir_slug(name: str) -> str:
    raw = (name or "").strip() or "未命名作品"
    s = re.sub(r"[^\w\u4e00-\u9fff.\-]", "_", raw).strip("._-") or "work"
    return s[:64]


def _list_work_slugs(uploads: Path) -> set[str]:
    out: set[str] = set()
    if not uploads.is_dir():
        return out
    for p in uploads.iterdir():
        if p.is_dir() and (p / SCRIPT_TXT).is_file():
            out.add(p.name)
    return out


def persist_uploaded_script(
    project_root: Path,
    session_id: str,
    work_name: str,
    original_filename: str,
    text: str,
) -> str:
    """
    在 data/uploads/<作品目录>/script.txt 保存剧本。
    work_name 为用户命名；若重名则自动加 _2、_3…
    返回相对路径 POSIX，例如 data/uploads/我的故事/script.txt
    """
    uploads = _uploads_dir(project_root)
    uploads.mkdir(parents=True, exist_ok=True)
    existing = _list_work_slugs(uploads)
    base = safe_work_dir_slug(work_name or Path(original_filename or "script").stem)
    slug = base
    n = 2
    while slug in existing:
        slug = f"{base}_{n}"
        n += 1
        if n > 5000:
            slug = f"{base}_{session_id[:8]}"
            break
    work = uploads / slug
    work.mkdir(parents=False, exist_ok=False)
    (work / SCRIPT_TXT).write_text(text, encoding="utf-8")
    return (Path("data") / "uploads" / slug / SCRIPT_TXT).as_posix()


def list_uploaded_scripts(project_root: Path, *, limit: int = 80) -> list[dict[str, str | int]]:
    """
    扫描 data/uploads/：① 子目录（每部作品独立文件夹 + script.txt）；② 根目录遗留的 *.txt。
    """
    folder = _uploads_dir(project_root)
    if not folder.is_dir():
        return []
    rows: list[tuple[float, dict[str, str | int]]] = []

    for sub in folder.iterdir():
        if not sub.is_dir():
            continue
        sp = sub / SCRIPT_TXT
        if not sp.is_file():
            continue
        try:
            st = sp.stat()
        except OSError:
            continue
        slug = sub.name
        rel = (Path("data") / "uploads" / slug / SCRIPT_TXT).as_posix()
        mtime = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        rows.append(
            (
                float(st.st_mtime),
                {
                    "rel_path": rel,
                    "file_name": f"{slug}/{SCRIPT_TXT}",
                    "display_name": slug,
                    "size_bytes": int(st.st_size),
                    "mtime_iso": mtime,
                },
            )
        )

    for path in folder.iterdir():
        if not path.is_file() or path.suffix.lower() != ".txt":
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        fn = path.name
        display_name = fn.split("_", 1)[1] if "_" in fn else fn
        rel = (Path("data") / "uploads" / fn).as_posix()
        mtime = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        rows.append(
            (
                float(st.st_mtime),
                {
                    "rel_path": rel,
                    "file_name": fn,
                    "display_name": display_name,
                    "size_bytes": int(st.st_size),
                    "mtime_iso": mtime,
                },
            )
        )

    rows.sort(key=lambda x: x[0], reverse=True)
    return [r[1] for r in rows[:limit]]


def resolve_stored_upload_path(project_root: Path, rel_posix: str) -> Path:
    rel = (rel_posix or "").strip().replace("\\", "/")
    if not rel or rel.startswith("/"):
        raise ValueError("非法路径")
    if ".." in Path(rel).parts:
        raise ValueError("非法路径")
    if not rel.startswith("data/uploads/"):
        raise ValueError("只能打开 data/uploads/ 目录下的文件")
    path = (project_root / rel).resolve()
    uploads = _uploads_dir(project_root).resolve()
    if not path.is_file():
        raise ValueError("文件不存在")
    try:
        path.relative_to(uploads)
    except ValueError as e:
        raise ValueError("路径必须位于 data/uploads/") from e
    return path


def read_uploaded_script_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8", "utf-8-sig", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _script_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _upload_cache_sha_matches(stored_sha: Any, script_text: str) -> bool:
    if not REQUIRE_UPLOAD_SCRIPT_SHA_MATCH:
        return True
    return str(stored_sha or "") == _script_sha256(script_text)


def _is_work_script_txt(project_root: Path, txt: Path) -> bool:
    uploads_res = _uploads_dir(project_root).resolve()
    try:
        parent_rel = txt.parent.resolve().relative_to(uploads_res)
    except ValueError:
        return False
    return len(parent_rel.parts) >= 1 and txt.name.lower() == SCRIPT_TXT


def work_directory_from_script_rel(project_root: Path, rel_posix: str) -> Path:
    txt = resolve_stored_upload_path(project_root, rel_posix)
    return txt.parent


def ensure_original_storyline_layout(project_root: Path, rel_posix: str) -> Path:
    """
    作品目录下创建「原故事线」，并把根目录遗留的 narrative/characters/session 迁入。
    返回原故事线目录 Path。
    """
    wd = work_directory_from_script_rel(project_root, rel_posix)
    orig = wd / ORIGINAL_STORYLINE_FOLDER
    orig.mkdir(parents=True, exist_ok=True)
    for fname in ("narrative.json", "characters.json", "session_state.json"):
        legacy = wd / fname
        if not legacy.is_file():
            continue
        dest = orig / fname
        if not dest.is_file():
            try:
                shutil.move(str(legacy), str(dest))
            except OSError as e:
                logger.warning("migrate %s -> %s failed: %s", legacy, dest, e)
        else:
            try:
                legacy.unlink()
            except OSError:
                pass
    root_script = wd / SCRIPT_TXT
    orig_script = orig / SCRIPT_TXT
    if root_script.is_file() and not orig_script.is_file():
        try:
            shutil.copy2(root_script, orig_script)
        except OSError as e:
            logger.warning("copy script.txt into 原故事线 failed: %s", e)
    return orig


def storyline_script_path(project_root: Path, rel_posix: str, storyline_folder: str) -> Path:
    wd = work_directory_from_script_rel(project_root, rel_posix)
    return wd / storyline_folder / SCRIPT_TXT


def read_storyline_script_text(project_root: Path, rel_posix: str, storyline_folder: str) -> str | None:
    """读取某故事线目录内的 script.txt（与本线 narrative/session 指纹一致）。"""
    try:
        p = storyline_script_path(project_root, rel_posix, storyline_folder)
    except ValueError:
        return None
    if not p.is_file():
        return None
    try:
        return read_uploaded_script_text(p)
    except OSError:
        return None


def save_storyline_script_copy(
    project_root: Path, rel_posix: str, text: str, storyline_folder: str
) -> bool:
    """将当前会话剧本文本写入指定故事线目录（与原目录及其它线隔离）。"""
    rel = (rel_posix or "").strip()
    if not rel or not isinstance(text, str) or not text.strip():
        return False
    try:
        p = storyline_script_path(project_root, rel, storyline_folder)
    except ValueError:
        return False
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    except OSError as e:
        logger.warning("storyline script write failed %s: %s", p, e)
        return False
    logger.info("storyline script written: %s", p)
    return True


def storylines_manifest_path(work_dir: Path) -> Path:
    return work_dir / STORYLINES_MANIFEST


def load_storylines_manifest(work_dir: Path) -> dict[str, Any] | None:
    p = storylines_manifest_path(work_dir)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if data.get("version") != _MANIFEST_VER:
        return None
    return data if isinstance(data, dict) else None


def save_storylines_manifest(work_dir: Path, lines: list[Any], active_line_id: str | None) -> bool:
    payload = {
        "version": _MANIFEST_VER,
        "lines": copy.deepcopy(lines) if isinstance(lines, list) else [],
        "active_line_id": active_line_id,
    }
    try:
        storylines_manifest_path(work_dir).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
        return True
    except OSError as e:
        logger.warning("manifest write failed: %s", e)
        return False


def next_new_storyline_folder_name(work_dir: Path) -> str:
    mx = 0
    try:
        for p in work_dir.iterdir():
            if not p.is_dir():
                continue
            m = _STORYLINE_DIR_RE.match(p.name)
            if m:
                mx = max(mx, int(m.group(1)))
    except OSError:
        pass
    return f"新{mx + 1}故事线"


def copy_original_storyline_folder_to_new(work_dir: Path, new_folder: str) -> None:
    src = work_dir / ORIGINAL_STORYLINE_FOLDER
    dst = work_dir / new_folder
    if dst.exists():
        raise FileExistsError(new_folder)
    if not src.is_dir():
        raise FileNotFoundError("缺少原故事线目录，请先完成上传与解析")
    shutil.copytree(src, dst)


def copy_storyline_disk_folder_to_new(work_dir: Path, src_folder: str, new_folder: str) -> None:
    """从已有故事线子目录完整复制到新「新N故事线」（用于复制已改稿）。禁止覆盖原故事线目录名。"""
    if new_folder == ORIGINAL_STORYLINE_FOLDER:
        raise ValueError("非法目标目录")
    if src_folder == new_folder:
        raise ValueError("源与目标不能相同")
    src = work_dir / src_folder
    dst = work_dir / new_folder
    if dst.exists():
        raise FileExistsError(new_folder)
    if not src.is_dir():
        raise FileNotFoundError(f"缺少源故事线目录：{src_folder}")
    shutil.copytree(src, dst)


def clear_storyline_folder_session_state_only(work_dir: Path, folder: str) -> None:
    """复制他线成稿后删除 session_state.json，避免新线误载入旧进度。"""
    p = work_dir / folder / "session_state.json"
    try:
        if p.is_file():
            p.unlink()
    except OSError:
        pass


def delete_new_storyline_disk_folder(work_dir: Path, folder: str) -> None:
    if folder == ORIGINAL_STORYLINE_FOLDER:
        raise ValueError("禁止删除原故事线目录")
    if not _STORYLINE_DIR_RE.match(folder):
        raise ValueError("非法故事线目录名")
    path = work_dir / folder
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


def narrative_cache_path(
    project_root: Path, rel_posix: str, *, storyline_folder: str | None = None
) -> Path:
    """作品目录：可指定子文件夹（原故事线 / 新N故事线）；未指定时兼容旧路径。"""
    txt = resolve_stored_upload_path(project_root, rel_posix)
    if _is_work_script_txt(project_root, txt):
        if storyline_folder:
            return txt.parent / storyline_folder / "narrative.json"
        sub = txt.parent / ORIGINAL_STORYLINE_FOLDER / "narrative.json"
        if sub.is_file():
            return sub
        return txt.parent / "narrative.json"
    return txt.with_name(txt.stem + ".narrative.json")


def characters_cache_path(
    project_root: Path, rel_posix: str, *, storyline_folder: str | None = None
) -> Path:
    """对话对象缓存路径。"""
    txt = resolve_stored_upload_path(project_root, rel_posix)
    if _is_work_script_txt(project_root, txt):
        if storyline_folder:
            return txt.parent / storyline_folder / "characters.json"
        sub = txt.parent / ORIGINAL_STORYLINE_FOLDER / "characters.json"
        if sub.is_file():
            return sub
        return txt.parent / "characters.json"
    return txt.with_name(txt.stem + ".characters.json")


def session_state_cache_path(
    project_root: Path, rel_posix: str, *, storyline_folder: str | None = None
) -> Path:
    """游玩进度：场次、聊天记录、信任度、叙事运行时状态等。"""
    txt = resolve_stored_upload_path(project_root, rel_posix)
    if _is_work_script_txt(project_root, txt):
        if storyline_folder:
            return txt.parent / storyline_folder / "session_state.json"
        sub = txt.parent / ORIGINAL_STORYLINE_FOLDER / "session_state.json"
        if sub.is_file():
            return sub
        return txt.parent / "session_state.json"
    return txt.with_name(txt.stem + ".session_state.json")


def save_upload_session_state(
    project_root: Path,
    rel_posix: str,
    script_text: str,
    state: dict[str, Any],
    *,
    storyline_folder: str | None = None,
) -> bool:
    """与 script.txt 指纹绑定；state 为 build_session_state_payload 结果。"""
    rel = (rel_posix or "").strip()
    if not rel or not isinstance(state, dict):
        return False
    try:
        path = session_state_cache_path(project_root, rel, storyline_folder=storyline_folder)
    except ValueError:
        return False
    payload = {
        "version": _SESSION_STATE_VER,
        "script_sha256": _script_sha256(script_text),
        "state": state,
    }
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    except OSError as e:
        logger.warning("session_state write failed %s: %s", path, e)
        return False
    logger.info("session_state written: %s", path)
    return True


def load_upload_session_state(
    project_root: Path,
    rel_posix: str,
    script_text: str,
    *,
    storyline_folder: str | None = None,
) -> dict[str, Any] | None:
    """版本一致则返回 state；仅当 REQUIRE_UPLOAD_SCRIPT_SHA_MATCH 时还要求剧本 SHA 与存档一致。"""
    try:
        path = session_state_cache_path(project_root, rel_posix, storyline_folder=storyline_folder)
    except ValueError:
        return None
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if data.get("version") != _SESSION_STATE_VER:
        return None
    if not _upload_cache_sha_matches(data.get("script_sha256"), script_text):
        return None
    st = data.get("state")
    return st if isinstance(st, dict) else None


def peek_upload_session_state_relaxed(
    project_root: Path,
    rel_posix: str,
    *,
    storyline_folder: str,
) -> dict[str, Any] | None:
    """
    读取 session_state.json 中的 state，不校验 script_sha256。
    用于「剧本正文有改动导致指纹不一致」时仍能从子目录恢复故事线列表与 vault。
    """
    try:
        path = session_state_cache_path(project_root, rel_posix, storyline_folder=storyline_folder)
    except ValueError:
        return None
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if data.get("version") != _SESSION_STATE_VER:
        return None
    st = data.get("state")
    return st if isinstance(st, dict) else None


def iter_storyline_disk_folder_names(work_dir: Path) -> list[str]:
    """作品目录下故事线子目录名：原故事线优先，其余按「新N故事线」数字升序。"""
    names: list[str] = []
    if not work_dir.is_dir():
        return names
    if (work_dir / ORIGINAL_STORYLINE_FOLDER).is_dir():
        names.append(ORIGINAL_STORYLINE_FOLDER)
    extra: list[tuple[int, str]] = []
    for p in work_dir.iterdir():
        if not p.is_dir():
            continue
        m = _STORYLINE_DIR_RE.match(p.name)
        if m:
            extra.append((int(m.group(1)), p.name))
    extra.sort(key=lambda t: (t[0], t[1]))
    names.extend(n for _, n in extra)
    return names


def script_text_for_storyline_fingerprint(
    project_root: Path, rel_posix: str, work_root_script_path: Path, storyline_folder: str
) -> str:
    """与写入 session_state 时一致：子目录有 script.txt 则用其内容算指纹，否则用作品根 script.txt。"""
    t = read_storyline_script_text(project_root, rel_posix, storyline_folder)
    if (t or "").strip():
        return t
    return read_uploaded_script_text(work_root_script_path)


def iter_storyline_session_load_candidates(
    work_dir: Path, *, active_folder: str, manifest: dict[str, Any] | None
) -> list[str]:
    """
    严格加载 session_state 时的尝试顺序：当前活动子目录 → manifest 其它 disk_folder → 原故事线 → 其余子目录。
    避免「活动线在新 N，却用新 N 的剧本去校验原故事线存档」导致永远指纹不符。
    """
    seen: set[str] = set()
    out: list[str] = []

    def add(name: str) -> None:
        n = (name or "").strip()
        if not n or n in seen:
            return
        p = work_dir / n
        if not p.is_dir():
            return
        seen.add(n)
        out.append(n)

    add(active_folder)
    if isinstance(manifest, dict):
        raw_lines = manifest.get("lines")
        if isinstance(raw_lines, list):
            for row in raw_lines:
                if isinstance(row, dict):
                    add(str(row.get("disk_folder") or "").strip())
    add(ORIGINAL_STORYLINE_FOLDER)
    for n in iter_storyline_disk_folder_names(work_dir):
        add(n)
    return out


def load_upload_session_state_first_match(
    project_root: Path,
    rel_posix: str,
    work_root_script_path: Path,
    work_dir: Path,
    *,
    active_folder: str,
    manifest: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """在各候选子目录下，用该目录对应的剧本文本做 SHA256，返回第一份能加载的 session state。"""
    for folder in iter_storyline_session_load_candidates(
        work_dir, active_folder=active_folder, manifest=manifest
    ):
        script_text = script_text_for_storyline_fingerprint(
            project_root, rel_posix, work_root_script_path, folder
        )
        snap = load_upload_session_state(
            project_root, rel_posix, script_text, storyline_folder=folder
        )
        if snap is not None:
            return snap, folder
    return None, None


def save_upload_characters_cache(
    project_root: Path,
    rel_posix: str,
    script_text: str,
    script_characters: list[dict[str, Any]] | None,
    character_inference: dict[str, Any] | None,
    *,
    storyline_folder: str | None = None,
) -> bool:
    rel = (rel_posix or "").strip()
    if not rel or not script_characters:
        return False
    try:
        path = characters_cache_path(project_root, rel, storyline_folder=storyline_folder)
    except ValueError:
        return False
    payload = {
        "version": _CHAR_CACHE_VER,
        "script_sha256": _script_sha256(script_text),
        "script_characters": script_characters,
        "character_inference": character_inference if isinstance(character_inference, dict) else {},
    }
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as e:
        logger.warning("characters cache write failed %s: %s", path, e)
        return False
    logger.info("characters cache written: %s", path)
    return True


def load_upload_characters_cache(
    project_root: Path,
    rel_posix: str,
    script_text: str,
    *,
    storyline_folder: str | None = None,
) -> tuple[list[dict[str, Any]] | None, dict[str, Any] | None]:
    try:
        path = characters_cache_path(project_root, rel_posix, storyline_folder=storyline_folder)
    except ValueError:
        return None, None
    if not path.is_file():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None, None
    if data.get("version") != _CHAR_CACHE_VER:
        return None, None
    if not _upload_cache_sha_matches(data.get("script_sha256"), script_text):
        return None, None
    chars = data.get("script_characters")
    inf = data.get("character_inference")
    if not isinstance(chars, list) or not chars:
        return None, None
    return chars, inf if isinstance(inf, dict) else {}


def find_upload_rel_paths_matching_script(project_root: Path, script_text: str) -> list[str]:
    """与剧本文本 SHA 一致的 script.txt 或根目录 .txt（新文件在前）。"""
    if not (script_text or "").strip():
        return []
    target = _script_sha256(script_text)
    folder = _uploads_dir(project_root)
    if not folder.is_dir():
        return []
    rows: list[tuple[float, str]] = []

    for sub in folder.iterdir():
        if not sub.is_dir():
            continue
        sp = sub / SCRIPT_TXT
        if not sp.is_file():
            continue
        try:
            st = sp.stat()
            t = read_uploaded_script_text(sp)
        except OSError:
            continue
        if _script_sha256(t) != target:
            continue
        rel = (Path("data") / "uploads" / sub.name / SCRIPT_TXT).as_posix()
        rows.append((float(st.st_mtime), rel))

    for path in folder.iterdir():
        if not path.is_file() or path.suffix.lower() != ".txt":
            continue
        try:
            st = path.stat()
            t = read_uploaded_script_text(path)
        except OSError:
            continue
        if _script_sha256(t) != target:
            continue
        rel = (Path("data") / "uploads" / path.name).as_posix()
        rows.append((float(st.st_mtime), rel))

    rows.sort(key=lambda x: x[0], reverse=True)
    return [r[1] for r in rows]


def save_upload_narrative_cache(
    project_root: Path,
    rel_posix: str,
    script_text: str,
    narrative_tree: dict[str, Any] | None,
    narrative_tree_meta: dict[str, Any] | None,
    *,
    storyline_folder: str | None = None,
) -> bool:
    """把当前会话里的剧情树写入本机。成功返回 True。"""
    rel = (rel_posix or "").strip()
    if not rel or not isinstance(narrative_tree, dict):
        return False
    tnode = narrative_tree.get("tree")
    if not isinstance(tnode, dict):
        return False
    try:
        path = narrative_cache_path(project_root, rel, storyline_folder=storyline_folder)
    except ValueError:
        return False
    payload = {
        "version": _NARR_CACHE_VER,
        "script_sha256": _script_sha256(script_text),
        "narrative_tree": narrative_tree,
        "narrative_tree_meta": narrative_tree_meta if isinstance(narrative_tree_meta, dict) else {},
    }
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as e:
        logger.warning("narrative cache write failed %s: %s", path, e)
        return False
    logger.info("narrative cache written: %s", path)
    return True


def delete_uploaded_script(project_root: Path, rel_posix: str) -> str:
    """
    删除作品：若为 data/uploads/<slug>/script.txt 则删除整个 <slug> 目录；
    若为根目录遗留 .txt 则删该文件及同 stem 的 narrative/characters 缓存。
    """
    txt = resolve_stored_upload_path(project_root, rel_posix)
    rel_clean = (rel_posix or "").strip().replace("\\", "/")
    uploads_res = _uploads_dir(project_root).resolve()

    if _is_work_script_txt(project_root, txt):
        try:
            shutil.rmtree(txt.parent, ignore_errors=False)
        except OSError as e:
            raise ValueError(f"无法删除作品目录：{e}") from e
        return rel_clean

    cache_n = txt.with_name(txt.stem + ".narrative.json")
    cache_c = txt.with_name(txt.stem + ".characters.json")
    cache_s = txt.with_name(txt.stem + ".session_state.json")
    try:
        txt.unlink()
    except OSError as e:
        raise ValueError(f"无法删除文件：{e}") from e
    for c in (cache_n, cache_c, cache_s):
        try:
            if c.is_file():
                c.unlink()
        except OSError:
            pass
    return rel_clean


def load_upload_narrative_cache(
    project_root: Path,
    rel_posix: str,
    script_text: str,
    *,
    storyline_folder: str | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """若存在与当前剧本文本一致的缓存，返回 (tree_payload, meta)；否则 (None, None)。"""
    try:
        path = narrative_cache_path(project_root, rel_posix, storyline_folder=storyline_folder)
    except ValueError:
        return None, None
    if not path.is_file():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None, None
    if data.get("version") != _NARR_CACHE_VER:
        return None, None
    if not _upload_cache_sha_matches(data.get("script_sha256"), script_text):
        return None, None
    nt = data.get("narrative_tree")
    meta = data.get("narrative_tree_meta")
    if not isinstance(nt, dict) or not isinstance(nt.get("tree"), dict):
        return None, None
    return nt, meta if isinstance(meta, dict) else {}
