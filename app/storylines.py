"""
多条「故事线」：同一份上传剧本下并行多周目；每条线独立 transcript / 进度 / 信任 / 流程图支线等。
共享：flow_pages、flow_pages_meta、剧情树静态部分。
"""

from __future__ import annotations

import copy
import re
import time
import uuid
from pathlib import Path
from typing import Any

from app.deepseek_settings_store import effective_llm_max_tokens_and_temperature

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
DISK_FOLDER_KEY = "disk_folder"

# 写入 narrative_state 的 fork 子树（与分页/全局元数据分离）
FORK_NS_KEYS: tuple[str, ...] = (
    "beat_story_overlays",
    "flow_dialogue_branches",
    "knowledge_by_character",
    "runtime_by_character",
    "creator_branches",
    "active_creator_branch_id",
    "character_mood",
    "character_stance",
    "pending_seeds",
    "seed_pool",
    "plot_commitments",
    "revision_anchor_beat",
)

STORYLINE_VAULT_KEY = "storyline_data"
STORYLINE_CATALOG_KEY = "storylines_catalog"
ACTIVE_STORYLINE_KEY = "active_storyline_id"
STORYLINE_SYS_FLAG = "storyline_system_v1"
BASELINE_ROW_FLAG = "is_baseline"


def _ensure_ns(session: Any) -> dict[str, Any]:
    if not isinstance(getattr(session, "narrative_state", None), dict):
        session.narrative_state = {}
    return session.narrative_state


def _new_line_id() -> str:
    return "sl_" + uuid.uuid4().hex[:10]


def is_baseline_storyline_row(row: Any) -> bool:
    """原作对照线：绑定「原故事线」目录，禁止删改定稿（整部作品删除除外）。"""
    from app.upload_storage import ORIGINAL_STORYLINE_FOLDER

    if not isinstance(row, dict):
        return False
    if row.get(BASELINE_ROW_FLAG):
        return True
    return str(row.get(DISK_FOLDER_KEY) or "").strip() == ORIGINAL_STORYLINE_FOLDER


def is_active_storyline_baseline(session: Any) -> bool:
    aid = get_active_storyline_id(session)
    if not aid:
        return False
    return is_baseline_storyline_row(_catalog_row(_ensure_ns(session), aid))


def _non_baseline_catalog_rows(ns: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        r
        for r in _catalog(ns)
        if isinstance(r, dict) and str(r.get("id") or "").strip() and not is_baseline_storyline_row(r)
    ]


def has_rewrite_storylines(session: Any) -> bool:
    """是否存在任意「改写」故事线（非原作对照）。有则不应再向「原故事线」目录覆盖写入。"""
    return bool(_non_baseline_catalog_rows(_ensure_ns(session)))


def _promote_baseline_row_to_catalog_front(ns: dict[str, Any]) -> bool:
    """把原作对照行移到列表最前，便于用户第一眼看到「打开原作」入口。"""
    cat = _catalog(ns)
    idx: int | None = None
    for i, r in enumerate(cat):
        if isinstance(r, dict) and is_baseline_storyline_row(r):
            idx = i
            break
    if idx is None or idx == 0:
        return False
    cat.insert(0, cat.pop(idx))
    return True


def ensure_baseline_storyline_row(session: Any) -> None:
    """已绑定上传作品时，保证目录中有一条「原作（对照）」线，指向原故事线文件夹。"""
    from app.upload_storage import (
        ORIGINAL_STORYLINE_FOLDER,
        ensure_original_storyline_layout,
        work_directory_from_script_rel,
    )

    ns = _ensure_ns(session)
    if not ns.get(STORYLINE_SYS_FLAG):
        return
    rel_s = str(getattr(session, "upload_saved_rel_path", None) or "").strip().replace("\\", "/")
    if not rel_s:
        return
    try:
        wd = work_directory_from_script_rel(_PROJECT_ROOT, rel_s)
    except ValueError:
        return
    orig = wd / ORIGINAL_STORYLINE_FOLDER
    if not orig.is_dir():
        try:
            ensure_original_storyline_layout(_PROJECT_ROOT, rel_s)
        except (OSError, ValueError):
            pass
    if not orig.is_dir():
        return
    for r in _catalog(ns):
        if isinstance(r, dict) and is_baseline_storyline_row(r):
            if not r.get(BASELINE_ROW_FLAG):
                r[BASELINE_ROW_FLAG] = True
            if str(r.get(DISK_FOLDER_KEY) or "").strip() != ORIGINAL_STORYLINE_FOLDER:
                r[DISK_FOLDER_KEY] = ORIGINAL_STORYLINE_FOLDER
            if _promote_baseline_row_to_catalog_front(ns):
                sync_storylines_manifest_session(session, wd)
            return
    bid = _new_line_id()
    row: dict[str, Any] = {
        "id": bid,
        "name": "原作（对照）",
        "created_ts": int(time.time()),
        DISK_FOLDER_KEY: ORIGINAL_STORYLINE_FOLDER,
        BASELINE_ROW_FLAG: True,
    }
    _catalog(ns).insert(0, row)
    _vault(ns)[bid] = _fresh_template_blob(session)
    sync_storylines_manifest_session(session, wd)


def set_active_storyline_to_baseline_for_upload_reopen(session: Any) -> bool:
    """
    从本机「打开已上传作品」时：默认切到「原作（对照）」并载入原故事线目录下的 script.txt，
    避免一打开就落在上次改写的线上，用户误以为没有初稿可看。
    """
    ns = _ensure_ns(session)
    if not ns.get(STORYLINE_SYS_FLAG):
        return False
    if not str(getattr(session, "upload_saved_rel_path", None) or "").strip():
        return False
    for r in _catalog(ns):
        if isinstance(r, dict) and is_baseline_storyline_row(r):
            lid = str(r.get("id") or "").strip()
            if lid:
                ns[ACTIVE_STORYLINE_KEY] = lid
                return True
    return False


def _default_fork_ns() -> dict[str, Any]:
    return {
        "beat_story_overlays": {},
        "flow_dialogue_branches": [],
        "knowledge_by_character": {},
        "creator_branches": [],
        "active_creator_branch_id": None,
        "character_mood": None,
        "character_stance": None,
        "seed_pool": [],
        "pending_seeds": [],
        "plot_commitments": [],
        "revision_anchor_beat": None,
    }


def _catalog(ns: dict[str, Any]) -> list[dict[str, Any]]:
    c = ns.setdefault(STORYLINE_CATALOG_KEY, [])
    if not isinstance(c, list):
        c = []
        ns[STORYLINE_CATALOG_KEY] = c
    return c


def _vault(ns: dict[str, Any]) -> dict[str, Any]:
    v = ns.setdefault(STORYLINE_VAULT_KEY, {})
    if not isinstance(v, dict):
        v = {}
        ns[STORYLINE_VAULT_KEY] = v
    return v


def _default_story_arc_meta() -> dict[str, Any]:
    return {"arc_open": True, "closures": []}


def get_story_arc_meta(session: Any) -> dict[str, Any]:
    ns = _ensure_ns(session)
    m = ns.get("_story_arc_meta")
    if not isinstance(m, dict):
        m = _default_story_arc_meta()
        ns["_story_arc_meta"] = m
    if "arc_open" not in m:
        m["arc_open"] = True
    if not isinstance(m.get("closures"), list):
        m["closures"] = []
    return m


def storyline_arc_is_open(session: Any) -> bool:
    return bool(get_story_arc_meta(session).get("arc_open", True))


def get_active_storyline_id(session: Any) -> str | None:
    ns = getattr(session, "narrative_state", None)
    if not isinstance(ns, dict):
        return None
    aid = ns.get(ACTIVE_STORYLINE_KEY)
    return str(aid).strip() if aid else None


def catalog_line_count(session: Any) -> int:
    cat = _catalog(_ensure_ns(session))
    return len([r for r in cat if isinstance(r, dict)])


def get_active_storyline_disk_folder(session: Any) -> str | None:
    aid = get_active_storyline_id(session)
    if not aid:
        return None
    row = _catalog_row(_ensure_ns(session), aid)
    if not row:
        return None
    df = str(row.get(DISK_FOLDER_KEY) or "").strip()
    return df or None


def sync_storylines_manifest_session(session: Any, work_dir: Path) -> None:
    from app.upload_storage import save_storylines_manifest

    cat = _catalog(_ensure_ns(session))
    lines_out: list[dict[str, Any]] = []
    for row in cat:
        if not isinstance(row, dict):
            continue
        lines_out.append(
            {
                "id": row.get("id"),
                "name": row.get("name"),
                DISK_FOLDER_KEY: row.get(DISK_FOLDER_KEY),
                "created_ts": row.get("created_ts"),
            }
        )
    save_storylines_manifest(work_dir, lines_out, get_active_storyline_id(session))


def resolve_storyline_write_folder(session: Any, work_dir: Path) -> str:
    from app.upload_storage import ORIGINAL_STORYLINE_FOLDER, load_storylines_manifest

    if catalog_line_count(session) == 0:
        return ORIGINAL_STORYLINE_FOLDER
    df = get_active_storyline_disk_folder(session)
    if df:
        return df
    m = load_storylines_manifest(work_dir)
    lines = m.get("lines") if isinstance(m, dict) else None
    aid = get_active_storyline_id(session)
    if isinstance(lines, list) and aid:
        for row in lines:
            if isinstance(row, dict) and str(row.get("id")) == str(aid):
                x = str(row.get(DISK_FOLDER_KEY) or "").strip()
                if x:
                    return x
    if isinstance(lines, list):
        for row in lines:
            if isinstance(row, dict):
                x = str(row.get(DISK_FOLDER_KEY) or "").strip()
                if x:
                    return x
    return ORIGINAL_STORYLINE_FOLDER


def flush_vault_line_to_disk(session: Any, line_id: str, folder: str) -> None:
    """将 vault 中指定线的内存态写入对应子目录（不改变会话最终活动线）。"""
    from app.session_store import build_session_state_payload, reload_session_script_from_text
    from app.upload_storage import (
        ORIGINAL_STORYLINE_FOLDER,
        read_storyline_script_text,
        save_storyline_script_copy,
        save_upload_characters_cache,
        save_upload_narrative_cache,
        save_upload_session_state,
    )

    if folder == ORIGINAL_STORYLINE_FOLDER:
        return
    rel_s = str(getattr(session, "upload_saved_rel_path", None) or "").strip().replace("\\", "/")
    if not rel_s:
        return
    ns = _ensure_ns(session)
    blob = _vault(ns).get(line_id)
    if not isinstance(blob, dict):
        return
    persist_active_storyline_to_vault(session)
    folder_script = read_storyline_script_text(_PROJECT_ROOT, rel_s, folder)
    if folder_script:
        reload_session_script_from_text(session, folder_script)
    prev_active = get_active_storyline_id(session)
    ns[ACTIVE_STORYLINE_KEY] = line_id
    _apply_blob(session, blob)
    text = (getattr(session, "script_source_text", None) or "").strip()
    if not text:
        from app.upload_storage import read_uploaded_script_text, resolve_stored_upload_path

        try:
            text = read_uploaded_script_text(resolve_stored_upload_path(_PROJECT_ROOT, rel_s))
        except (ValueError, OSError):
            text = ""
    if not text:
        text = folder_script or ""
    if not text.strip():
        ns[ACTIVE_STORYLINE_KEY] = prev_active
        pb = _vault(ns).get(prev_active) if prev_active else None
        if isinstance(pb, dict):
            _apply_blob(session, pb)
        elif prev_active is None:
            _reset_session_to_blank_line(session)
        return
    payload = build_session_state_payload(session)
    save_upload_session_state(_PROJECT_ROOT, rel_s, text, payload, storyline_folder=folder)
    if isinstance(session.narrative_tree, dict) and isinstance((session.narrative_tree or {}).get("tree"), dict):
        save_upload_narrative_cache(
            _PROJECT_ROOT,
            rel_s,
            text,
            session.narrative_tree,
            session.narrative_tree_meta or {},
            storyline_folder=folder,
        )
    if session.script_characters:
        save_upload_characters_cache(
            _PROJECT_ROOT,
            rel_s,
            text,
            session.script_characters,
            session.character_inference or {},
            storyline_folder=folder,
        )
    save_storyline_script_copy(_PROJECT_ROOT, rel_s, text, folder)
    if prev_active:
        ns[ACTIVE_STORYLINE_KEY] = prev_active
        pb = _vault(ns).get(prev_active)
        if isinstance(pb, dict):
            _apply_blob(session, pb)
    else:
        ns[ACTIVE_STORYLINE_KEY] = None
        _reset_session_to_blank_line(session)


def ensure_catalog_disk_folders(session: Any, work_dir: Path) -> None:
    """为 catalog 中缺少 disk_folder 的条目分配「新N故事线」目录（从原故事线复制），并把 vault 写入磁盘。"""
    from app.upload_storage import (
        copy_original_storyline_folder_to_new,
        next_new_storyline_folder_name,
        ORIGINAL_STORYLINE_FOLDER,
    )

    ns = _ensure_ns(session)
    if not ns.get(STORYLINE_SYS_FLAG):
        return
    rel_s = str(getattr(session, "upload_saved_rel_path", None) or "").strip().replace("\\", "/")
    if not rel_s:
        return
    if not (work_dir / ORIGINAL_STORYLINE_FOLDER).is_dir():
        return
    changed = False
    for row in _catalog(ns):
        if not isinstance(row, dict):
            continue
        if row.get(DISK_FOLDER_KEY):
            continue
        lid = str(row.get("id") or "").strip()
        if not lid or lid not in _vault(ns):
            continue
        folder = next_new_storyline_folder_name(work_dir)
        try:
            copy_original_storyline_folder_to_new(work_dir, folder)
        except OSError:
            continue
        row[DISK_FOLDER_KEY] = folder
        flush_vault_line_to_disk(session, lid, folder)
        changed = True
    if changed:
        sync_storylines_manifest_session(session, work_dir)


def merge_disk_folder_from_manifest(session: Any, work_dir: Path) -> None:
    from app.upload_storage import load_storylines_manifest

    m = load_storylines_manifest(work_dir)
    if not m:
        return
    lines = m.get("lines")
    if not isinstance(lines, list):
        return
    by_id = {str(r.get("id")): r for r in lines if isinstance(r, dict) and r.get("id")}
    ns = _ensure_ns(session)
    for row in _catalog(ns):
        if not isinstance(row, dict):
            continue
        bid = str(row.get("id") or "")
        if row.get(DISK_FOLDER_KEY):
            continue
        src = by_id.get(bid)
        if src and src.get(DISK_FOLDER_KEY):
            row[DISK_FOLDER_KEY] = str(src[DISK_FOLDER_KEY])


def _score_storyline_snapshot(nsub: dict[str, Any]) -> int:
    cat = nsub.get(STORYLINE_CATALOG_KEY)
    vault = nsub.get(STORYLINE_VAULT_KEY)
    if not isinstance(cat, list) or not cat:
        return 0
    if not isinstance(vault, dict) or not vault:
        return 0
    ids = [str(r.get("id")) for r in cat if isinstance(r, dict) and r.get("id")]
    if not ids:
        return 0
    hits = sum(1 for lid in ids if isinstance(vault.get(lid), dict))
    if hits == 0:
        return 0
    return len(ids) * 10_000 + hits * 100 + len(vault)


def recover_storylines_from_workdir_if_missing(session: Any, work_dir: Path) -> bool:
    """
    当严格指纹的 session_state 未加载时，扫描各故事线子目录，从其中 narrative_state 恢复
    storylines_catalog / storyline_data / active_storyline_id，并回写 manifest。
    """
    from app.upload_storage import iter_storyline_disk_folder_names, peek_upload_session_state_relaxed

    rel_s = str(getattr(session, "upload_saved_rel_path", None) or "").strip().replace("\\", "/")
    if not rel_s:
        return False
    ns = _ensure_ns(session)
    if any(isinstance(r, dict) and str(r.get("id") or "").strip() for r in _catalog(ns)):
        return False
    best: tuple[int, dict[str, Any]] | None = None
    for folder in iter_storyline_disk_folder_names(work_dir):
        st = peek_upload_session_state_relaxed(_PROJECT_ROOT, rel_s, storyline_folder=folder)
        if not st:
            continue
        nsrc = st.get("narrative_state")
        if not isinstance(nsrc, dict):
            continue
        sc = _score_storyline_snapshot(nsrc)
        if sc <= 0:
            continue
        if best is None or sc > best[0]:
            best = (sc, nsrc)
    if best is None:
        return False
    nsrc = best[1]
    for k in (STORYLINE_CATALOG_KEY, STORYLINE_VAULT_KEY, ACTIVE_STORYLINE_KEY):
        if k in nsrc:
            ns[k] = copy.deepcopy(nsrc[k])
    ns[STORYLINE_SYS_FLAG] = True
    sync_storylines_manifest_session(session, work_dir)
    rehydrate_session_from_active_storyline_vault(session)
    return True


def _empty_line_blob_from_session(session: Any) -> dict[str, Any]:
    """新建 vault 条目用的空线快照：不修改当前 session 顶层字段。"""
    fork = copy.deepcopy(_default_fork_ns())
    sid0 = ""
    if getattr(session, "script_characters", None):
        sc = session.script_characters
        if isinstance(sc, list) and sc:
            sid0 = str(sc[0].get("id") or "")
    if not sid0:
        sid0 = str(getattr(session, "selected_character_id", "") or "")
    return {
        "v": 2,
        "merge_transcript_upto": 0,
        "transcript": [],
        "beat_index": 0,
        "audience_trusted": None,
        "selected_character_id": sid0,
        "trust_by_character": {},
        "trust_turn_seq": 0,
        "trust_delayed": None,
        "last_engine": None,
        "narrative_tree_dynamic": [],
        "fork_ns": fork,
        "story_arc_meta": copy.deepcopy(_default_story_arc_meta()),
    }


def ingest_missing_disk_storyline_folders(session: Any, work_dir: Path) -> bool:
    """
    扫描作品目录下「新N故事线」物理文件夹：凡磁盘存在但 catalog 里没有对应 disk_folder 的，
    补登记一条故事线（优先从该目录 session_state.json 宽松读出 catalog/vault；否则空模板）。

    解决：manifest 或旧 snapshot 不完整时「文件夹都在，列表却缺线」。
    """
    from app.upload_storage import (
        ORIGINAL_STORYLINE_FOLDER,
        iter_storyline_disk_folder_names,
        peek_upload_session_state_relaxed,
    )

    ns = _ensure_ns(session)
    if not ns.get(STORYLINE_SYS_FLAG):
        return False
    rel_s = str(getattr(session, "upload_saved_rel_path", None) or "").strip().replace("\\", "/")
    if not rel_s or not work_dir.is_dir():
        return False

    known_folders: set[str] = set()
    for row in _catalog(ns):
        if isinstance(row, dict):
            df = str(row.get(DISK_FOLDER_KEY) or "").strip()
            if df:
                known_folders.add(df)

    changed = False
    vault = _vault(ns)

    for folder in iter_storyline_disk_folder_names(work_dir):
        if folder == ORIGINAL_STORYLINE_FOLDER:
            continue
        if folder in known_folders:
            continue
        if not (work_dir / folder).is_dir():
            continue

        blob: dict[str, Any] | None = None
        lid: str | None = None
        display_name = folder

        st = peek_upload_session_state_relaxed(_PROJECT_ROOT, rel_s, storyline_folder=folder)
        if isinstance(st, dict):
            nsrc = st.get("narrative_state")
            if isinstance(nsrc, dict):
                cat_src = nsrc.get(STORYLINE_CATALOG_KEY)
                vault_src = nsrc.get(STORYLINE_VAULT_KEY)
                if isinstance(cat_src, list) and isinstance(vault_src, dict):
                    for r in cat_src:
                        if not isinstance(r, dict):
                            continue
                        if str(r.get(DISK_FOLDER_KEY) or "").strip() != folder:
                            continue
                        cand = str(r.get("id") or "").strip()
                        if cand and isinstance(vault_src.get(cand), dict):
                            lid = cand
                            display_name = str(r.get("name") or folder).strip()[:80] or folder
                            blob = copy.deepcopy(vault_src[cand])
                            break
                    if blob is None:
                        aid = str(nsrc.get(ACTIVE_STORYLINE_KEY) or "").strip()
                        if aid:
                            for r in cat_src:
                                if not isinstance(r, dict):
                                    continue
                                if str(r.get("id") or "").strip() != aid:
                                    continue
                                if str(r.get(DISK_FOLDER_KEY) or "").strip() == folder:
                                    if isinstance(vault_src.get(aid), dict):
                                        lid = aid
                                        display_name = str(r.get("name") or folder).strip()[:80] or folder
                                        blob = copy.deepcopy(vault_src[aid])
                                    break

        if blob is None:
            lid = _new_line_id()
            blob = _empty_line_blob_from_session(session)
            display_name = folder
        else:
            if not lid:
                lid = _new_line_id()
                blob = _empty_line_blob_from_session(session)
                display_name = folder
            else:
                existing_row = _catalog_row(ns, lid)
                if existing_row is not None:
                    ex_folder = str(existing_row.get(DISK_FOLDER_KEY) or "").strip()
                    if ex_folder == folder:
                        known_folders.add(folder)
                        continue
                    lid = _new_line_id()
                    blob = copy.deepcopy(blob)

        new_row: dict[str, Any] = {
            "id": lid,
            "name": display_name,
            "created_ts": int(time.time()),
            DISK_FOLDER_KEY: folder,
        }
        _catalog(ns).append(new_row)
        vault[lid] = blob
        known_folders.add(folder)
        changed = True

    if changed:
        sync_storylines_manifest_session(session, work_dir)
    return changed


def recover_storylines_from_manifest_fallback(session: Any, work_dir: Path) -> bool:
    """
    storylines_manifest.json 里仍有各线 id / disk_folder，但内存 catalog 为空时：
    用 manifest 重建目录行，并从各子目录 session_state（宽松读）里按 id 捞回 vault 条目。
    """
    from app.upload_storage import (
        iter_storyline_disk_folder_names,
        load_storylines_manifest,
        peek_upload_session_state_relaxed,
    )

    rel_s = str(getattr(session, "upload_saved_rel_path", None) or "").strip().replace("\\", "/")
    if not rel_s:
        return False
    ns = _ensure_ns(session)
    if any(isinstance(r, dict) and str(r.get("id") or "").strip() for r in _catalog(ns)):
        return False
    m = load_storylines_manifest(work_dir)
    if not m:
        return False
    raw_lines = m.get("lines")
    if not isinstance(raw_lines, list) or not raw_lines:
        return False
    folder_order = iter_storyline_disk_folder_names(work_dir)
    new_cat: list[dict[str, Any]] = []
    new_vault: dict[str, Any] = {}
    for row in raw_lines:
        if not isinstance(row, dict):
            continue
        lid = str(row.get("id") or "").strip()
        if not lid:
            continue
        folder = str(row.get(DISK_FOLDER_KEY) or "").strip()
        entry: dict[str, Any] = {
            "id": lid,
            "name": row.get("name") or "故事线",
            "created_ts": row.get("created_ts")
            if row.get("created_ts") is not None
            else int(time.time()),
        }
        if folder:
            entry[DISK_FOLDER_KEY] = folder
        new_cat.append(entry)
        blob: dict[str, Any] | None = None
        folders_scan: list[str] = []
        if folder:
            folders_scan.append(folder)
        for fn in folder_order:
            if fn not in folders_scan:
                folders_scan.append(fn)
        for fn in folders_scan:
            st = peek_upload_session_state_relaxed(_PROJECT_ROOT, rel_s, storyline_folder=fn)
            if not st:
                continue
            nsub = st.get("narrative_state")
            if not isinstance(nsub, dict):
                continue
            v = nsub.get(STORYLINE_VAULT_KEY)
            if isinstance(v, dict):
                b = v.get(lid)
                if isinstance(b, dict):
                    blob = copy.deepcopy(b)
                    break
        if blob is not None:
            new_vault[lid] = blob
    if not new_cat:
        return False
    ns[STORYLINE_CATALOG_KEY] = new_cat
    ns[STORYLINE_VAULT_KEY] = new_vault
    aid_raw = m.get("active_line_id")
    aid = str(aid_raw).strip() if aid_raw else None
    ns[ACTIVE_STORYLINE_KEY] = aid if aid else None
    if ns[ACTIVE_STORYLINE_KEY] and not _catalog_row(ns, ns[ACTIVE_STORYLINE_KEY]):
        ns[ACTIVE_STORYLINE_KEY] = str(new_cat[0].get("id") or "").strip() or None
    ns[STORYLINE_SYS_FLAG] = True
    sync_storylines_manifest_session(session, work_dir)
    rehydrate_session_from_active_storyline_vault(session)
    return True


def apply_storyline_folder_narrative_chars(
    session: Any, project_root: Path, rel_posix: str, script_text: str, folder: str
) -> None:
    from app.upload_storage import load_upload_characters_cache, load_upload_narrative_cache

    nt, meta = load_upload_narrative_cache(
        project_root, rel_posix, script_text, storyline_folder=folder
    )
    if nt:
        session.narrative_tree = nt
        session.narrative_tree_meta = meta if isinstance(meta, dict) else {}
    ch, cm = load_upload_characters_cache(
        project_root, rel_posix, script_text, storyline_folder=folder
    )
    if ch:
        session.script_characters = ch
        session.character_inference = cm if isinstance(cm, dict) else {}
        from app.session_store import refresh_script_characters_bridge_adjudication

        refresh_script_characters_bridge_adjudication(session, trust_disk_bridge_order=True)


def apply_storyline_folder_snapshot_to_session(
    session: Any,
    project_root: Path,
    rel_posix: str,
    fallback_script_text: str,
    folder: str,
    *,
    force_active_storyline_id: str | None = None,
) -> None:
    """
    先载入该目录下的 script.txt（与同目录 narrative/session 指纹一致），重建正文结构；
    再载入 session_state.json、narrative.json、characters.json。
    fallback_script_text：目录内尚无 script.txt 时用作品根 script.txt 兜底。

    子目录里存的 session_state 往往早于「后来新建的其他平行线」：若整份合并 narrative_state，
    会把内存里的故事线目录/vault 覆盖成旧快照，导致列表少线但磁盘仍有多余文件夹。
    因此在多线模式下从内存保留全局 storylines_catalog / storyline_data（及系统标记），
    必要时再强制当前活动线 id。
    """
    from app.session_store import apply_upload_session_snapshot, reload_session_script_from_text
    from app.upload_storage import load_upload_session_state, read_storyline_script_text

    prev_ns = session.narrative_state if isinstance(session.narrative_state, dict) else {}
    preserve_registry = bool(prev_ns.get(STORYLINE_SYS_FLAG))
    preserved_cat = copy.deepcopy(prev_ns.get(STORYLINE_CATALOG_KEY)) if preserve_registry else None
    preserved_vault = copy.deepcopy(prev_ns.get(STORYLINE_VAULT_KEY)) if preserve_registry else None
    preserved_sys = prev_ns.get(STORYLINE_SYS_FLAG) if preserve_registry else None

    line_script = read_storyline_script_text(project_root, rel_posix, folder)
    fb = (fallback_script_text or "").strip()
    script_for_session = (line_script or fb).strip()
    if script_for_session:
        reload_session_script_from_text(session, script_for_session)

    snap = load_upload_session_state(
        project_root, rel_posix, script_for_session, storyline_folder=folder
    )
    if snap:
        apply_upload_session_snapshot(session, snap)

    if preserve_registry:
        ns = _ensure_ns(session)
        if isinstance(preserved_cat, list):
            ns[STORYLINE_CATALOG_KEY] = preserved_cat
        if isinstance(preserved_vault, dict):
            ns[STORYLINE_VAULT_KEY] = preserved_vault
        if preserved_sys is not None:
            ns[STORYLINE_SYS_FLAG] = bool(preserved_sys)
        fid = (force_active_storyline_id or "").strip()
        if fid:
            ns[ACTIVE_STORYLINE_KEY] = fid
        rehydrate_session_from_active_storyline_vault(session)

    apply_storyline_folder_narrative_chars(
        session, project_root, rel_posix, script_for_session, folder
    )


def flush_storyline_session_to_disk_folder(session: Any, line_id: str) -> None:
    """
    将当前 session 中的正文与快照写入指定故事线目录。
    在「信道已并入成稿」之后、切换活动线之前调用，避免 load 旧 script.txt 覆盖内存中的新稿。
    """
    from app.session_store import build_session_state_payload
    from app.upload_storage import (
        ORIGINAL_STORYLINE_FOLDER,
        read_uploaded_script_text,
        resolve_stored_upload_path,
        save_storyline_script_copy,
        save_upload_characters_cache,
        save_upload_narrative_cache,
        save_upload_session_state,
    )

    lid = str(line_id or "").strip()
    if not lid:
        return
    rel_s = str(getattr(session, "upload_saved_rel_path", None) or "").strip().replace("\\", "/")
    if not rel_s:
        return
    row = _catalog_row(_ensure_ns(session), lid)
    if not row:
        return
    folder = str(row.get(DISK_FOLDER_KEY) or "").strip()
    if not folder or folder == ORIGINAL_STORYLINE_FOLDER:
        return
    text = (getattr(session, "script_source_text", None) or "").strip()
    if not text:
        try:
            text = read_uploaded_script_text(resolve_stored_upload_path(_PROJECT_ROOT, rel_s))
        except (ValueError, OSError):
            text = ""
    if not text:
        return
    nt = getattr(session, "narrative_tree", None)
    if isinstance(nt, dict) and isinstance((nt or {}).get("tree"), dict):
        save_upload_narrative_cache(
            _PROJECT_ROOT,
            rel_s,
            text,
            nt,
            getattr(session, "narrative_tree_meta", None) or {},
            storyline_folder=folder,
        )
    sc = getattr(session, "script_characters", None)
    if sc:
        save_upload_characters_cache(
            _PROJECT_ROOT,
            rel_s,
            text,
            sc,
            getattr(session, "character_inference", None) or {},
            storyline_folder=folder,
        )
    payload = build_session_state_payload(session)
    save_upload_session_state(_PROJECT_ROOT, rel_s, text, payload, storyline_folder=folder)
    save_storyline_script_copy(_PROJECT_ROOT, rel_s, text, folder)


def try_auto_select_single_storyline(session: Any) -> bool:
    """
    目录里只有一条故事线且当前未选中时，自动选中该线。
    避免用户未点「选中」却反复点「新建」导致多条平行线。
    """
    ns = _ensure_ns(session)
    if not ns.get(STORYLINE_SYS_FLAG) or get_active_storyline_id(session):
        return False
    cat = [r for r in _catalog(ns) if isinstance(r, dict) and str(r.get("id") or "").strip()]
    if len(cat) != 1:
        return False
    lid = str(cat[0].get("id") or "").strip()
    if not lid:
        return False
    try:
        select_storyline(session, lid)
    except ValueError:
        return False
    return bool(get_active_storyline_id(session))


def try_select_baseline_or_first_storyline(session: Any) -> bool:
    """
    尚未选中活动线时：优先选中「原作（对照）」并从「原故事线/」子目录载入快照；
    否则选中目录中的第一条（按原作优先、创建时间排序）。
    用于上传后已扫入多条磁盘线、仅有一条线时由 try_auto_select_single_storyline 处理。
    """
    ns = _ensure_ns(session)
    if not ns.get(STORYLINE_SYS_FLAG) or get_active_storyline_id(session):
        return False
    cat = [r for r in _catalog(ns) if isinstance(r, dict) and str(r.get("id") or "").strip()]
    if not cat:
        return False
    cat.sort(key=lambda r: (0 if is_baseline_storyline_row(r) else 1, int(r.get("created_ts") or 0)))
    for row in cat:
        lid = str(row.get("id") or "").strip()
        if not lid:
            continue
        try:
            select_storyline(session, lid)
        except ValueError:
            continue
        return bool(get_active_storyline_id(session))
    return False


def ensure_active_storyline_pick_default(session: Any) -> None:
    """已启用多线但当前未选中时，默认选中目录第一条，便于重开作品后对齐磁盘稿。"""
    ns = _ensure_ns(session)
    if not ns.get(STORYLINE_SYS_FLAG):
        return
    cat = [r for r in _catalog(ns) if isinstance(r, dict) and str(r.get("id") or "").strip()]
    if not cat:
        return
    cur = get_active_storyline_id(session)
    if cur and _catalog_row(ns, cur):
        return
    ns[ACTIVE_STORYLINE_KEY] = str(cat[0].get("id") or "").strip()


def rehydrate_upload_saved_session_active_line_assets(
    session: Any, project_root: Path, rel_posix: str, root_script_path: Path
) -> None:
    """
    load-from-saved 在恢复 catalog/vault 之后：用当前活动线子目录的 script.txt 与 narrative/characters
    重建正文解析与树，再用 vault 铺回对话与进度。避免「只恢复了列表却仍显示打开时的根/原稿」。
    """
    from app.session_store import reload_session_script_from_text
    from app.upload_storage import read_storyline_script_text, read_uploaded_script_text

    rel_s = str(rel_posix or "").strip().replace("\\", "/")
    if not rel_s:
        return
    if not _ensure_ns(session).get(STORYLINE_SYS_FLAG):
        return
    ensure_active_storyline_pick_default(session)
    folder = get_active_storyline_disk_folder(session)
    if not folder:
        return
    try:
        root_text = read_uploaded_script_text(root_script_path)
    except (OSError, ValueError):
        root_text = ""
    line_script = (read_storyline_script_text(project_root, rel_s, folder) or root_text or "").strip()
    if not line_script:
        return
    reload_session_script_from_text(session, line_script)
    apply_storyline_folder_narrative_chars(session, project_root, rel_s, line_script, folder)
    rehydrate_session_from_active_storyline_vault(session)


def chat_gate_message(session: Any) -> str | None:
    """若不可聊天则返回错误文案。"""
    ns = _ensure_ns(session)
    if not ns.get(STORYLINE_SYS_FLAG):
        return None
    if is_active_storyline_baseline(session):
        return "当前为「原作（对照）」：仅供与上传初稿对照阅览，不在此线写入信道。请选中一条改写故事线后再对话。"
    if get_active_storyline_id(session):
        return None
    if not _catalog(ns):
        return "请先「新建故事线」并选中：之后你与角色的每一句对话都会作为**促变行动**记入该线，并在阅读进程中累积成这条平行故事的脉络与记录。"
    return "请选择一条故事线后再对话；同一条线里跨章节的对话都会写入该线。"


def _capture_blob(session: Any) -> dict[str, Any]:
    ns = _ensure_ns(session)
    fork = _default_fork_ns()
    for k in FORK_NS_KEYS:
        v = ns.get(k)
        if v is None:
            continue
        fork[k] = copy.deepcopy(v)
    nt = getattr(session, "narrative_tree", None)
    dyn: list[Any] = []
    if isinstance(nt, dict):
        d0 = nt.get("dynamic_branches")
        if isinstance(d0, list):
            dyn = copy.deepcopy(d0)
    sam = get_story_arc_meta(session)
    try:
        mtu = max(0, int(_ensure_ns(session).get("storyline_merge_transcript_upto", 0) or 0))
    except (TypeError, ValueError):
        mtu = 0
    return {
        "v": 2,
        "merge_transcript_upto": mtu,
        "transcript": copy.deepcopy(list(getattr(session, "transcript", []) or [])),
        "beat_index": int(getattr(session, "beat_index", 0) or 0),
        "audience_trusted": getattr(session, "audience_trusted", None),
        "selected_character_id": str(getattr(session, "selected_character_id", "") or ""),
        "trust_by_character": copy.deepcopy(dict(getattr(session, "trust_by_character", {}) or {})),
        "trust_turn_seq": int(getattr(session, "trust_turn_seq", 0) or 0),
        "channel_turn_seq": int(getattr(session, "channel_turn_seq", 0) or 0),
        "trust_delayed": copy.deepcopy(getattr(session, "trust_delayed", None))
        if isinstance(getattr(session, "trust_delayed", None), dict)
        else None,
        "last_engine": getattr(session, "last_engine", None),
        "narrative_tree_dynamic": dyn,
        "fork_ns": fork,
        "story_arc_meta": copy.deepcopy(sam),
    }


def _apply_blob(session: Any, blob: dict[str, Any]) -> None:
    ns = _ensure_ns(session)
    for k in FORK_NS_KEYS:
        ns.pop(k, None)
    fork = blob.get("fork_ns") if isinstance(blob.get("fork_ns"), dict) else {}
    base = _default_fork_ns()
    base.update(fork)
    for k, v in base.items():
        ns[k] = copy.deepcopy(v)

    tr = blob.get("transcript")
    session.transcript = copy.deepcopy(tr) if isinstance(tr, list) else []
    try:
        session.beat_index = max(0, int(blob.get("beat_index", 0)))
    except (TypeError, ValueError):
        session.beat_index = 0
    at = blob.get("audience_trusted")
    session.audience_trusted = at if at is None or isinstance(at, bool) else None
    session.selected_character_id = str(blob.get("selected_character_id") or "").strip() or getattr(
        session, "selected_character_id", ""
    )
    tb = blob.get("trust_by_character")
    session.trust_by_character = copy.deepcopy(tb) if isinstance(tb, dict) else {}
    try:
        session.trust_turn_seq = int(blob.get("trust_turn_seq", 0))
    except (TypeError, ValueError):
        session.trust_turn_seq = 0
    try:
        session.channel_turn_seq = max(0, int(blob.get("channel_turn_seq", 0)))
    except (TypeError, ValueError):
        session.channel_turn_seq = 0
    td = blob.get("trust_delayed")
    session.trust_delayed = copy.deepcopy(td) if isinstance(td, dict) else None
    session.last_engine = blob.get("last_engine")

    from app.session_store import resync_channel_turn_seq_from_transcript

    resync_channel_turn_seq_from_transcript(session)

    nt = getattr(session, "narrative_tree", None)
    if not isinstance(nt, dict):
        nt = {}
        session.narrative_tree = nt
    dyn = blob.get("narrative_tree_dynamic")
    if not isinstance(dyn, list):
        dyn = []
    nt["dynamic_branches"] = copy.deepcopy(dyn)

    sam = blob.get("story_arc_meta")
    if isinstance(sam, dict):
        ns["_story_arc_meta"] = copy.deepcopy(sam)
    else:
        ns["_story_arc_meta"] = _default_story_arc_meta()

    if "merge_transcript_upto" in blob:
        try:
            ns["storyline_merge_transcript_upto"] = max(0, int(blob.get("merge_transcript_upto") or 0))
        except (TypeError, ValueError):
            ns["storyline_merge_transcript_upto"] = 0
    else:
        # 旧档无并入游标：须按「尚未并入」处理。误用 len(transcript) 会把整条信道判为已并稿，
        # 导致 start_index < mtu 恒成立、信道撤回全部失败。
        ns["storyline_merge_transcript_upto"] = 0

    tr_len = len(getattr(session, "transcript", []) or [])
    try:
        _mtu = max(0, int(ns.get("storyline_merge_transcript_upto", 0) or 0))
    except (TypeError, ValueError):
        _mtu = 0
    if _mtu > tr_len:
        ns["storyline_merge_transcript_upto"] = tr_len

    total = len(getattr(session, "beats", []) or [])
    if session.beat_index > total:
        session.beat_index = total


def persist_active_storyline_to_vault(session: Any) -> None:
    """把当前内存态写入活动故事线档（在序列化到磁盘前调用）。"""
    aid = get_active_storyline_id(session)
    if not aid:
        return
    ns = _ensure_ns(session)
    _vault(ns)[aid] = _capture_blob(session)


def finalize_storylines_after_script_load(session: Any, *, had_disk_snapshot: bool) -> None:
    """
    had_disk_snapshot=True：从旧 session_state 恢复后可能需迁移出一条默认线。
    False：新会话/新上传，初始化故事线目录；「原作（对照）」在已绑定作品路径时由 ensure_baseline_storyline_row
    补全（必要时先创建「原故事线」子目录）。
    """
    ns = _ensure_ns(session)
    if ns.get(STORYLINE_SYS_FLAG):
        return
    if had_disk_snapshot:
        nid = _new_line_id()
        folder = ""
        rel = getattr(session, "upload_saved_rel_path", None)
        rel_s = str(rel or "").strip().replace("\\", "/")
        if rel_s:
            from app.upload_storage import (
                copy_original_storyline_folder_to_new,
                ensure_original_storyline_layout,
                next_new_storyline_folder_name,
                work_directory_from_script_rel,
            )

            ensure_original_storyline_layout(_PROJECT_ROOT, rel_s)
            wd = work_directory_from_script_rel(_PROJECT_ROOT, rel_s)
            folder = next_new_storyline_folder_name(wd)
            try:
                copy_original_storyline_folder_to_new(wd, folder)
            except OSError:
                folder = ""
        row = {
            "id": nid,
            "name": "默认故事线（自旧存档迁移）",
            "created_ts": int(time.time()),
        }
        if folder:
            row[DISK_FOLDER_KEY] = folder
        _catalog(ns).append(row)
        _vault(ns)[nid] = _capture_blob(session)
        ns[ACTIVE_STORYLINE_KEY] = nid
        if folder and rel_s:
            wd = work_directory_from_script_rel(_PROJECT_ROOT, rel_s)
            sync_storylines_manifest_session(session, wd)
    else:
        ns[STORYLINE_CATALOG_KEY] = []
        ns[STORYLINE_VAULT_KEY] = {}
        ns[ACTIVE_STORYLINE_KEY] = None
    ns[STORYLINE_SYS_FLAG] = True
    ensure_baseline_storyline_row(session)


def _catalog_row(ns: dict[str, Any], line_id: str) -> dict[str, Any] | None:
    for row in _catalog(ns):
        if isinstance(row, dict) and str(row.get("id")) == line_id:
            return row
    return None


def _fresh_template_blob(session: Any) -> dict[str, Any]:
    """新线：同剧本起点，清空对话与信任等。"""
    ns = _ensure_ns(session)
    for k in FORK_NS_KEYS:
        ns.pop(k, None)
    d = _default_fork_ns()
    for k, v in d.items():
        ns[k] = copy.deepcopy(v)
    sid0 = ""
    if getattr(session, "script_characters", None):
        sc = session.script_characters
        if isinstance(sc, list) and sc:
            sid0 = str(sc[0].get("id") or "")
    if not sid0:
        sid0 = str(getattr(session, "selected_character_id", "") or "")
    session.transcript = []
    session.beat_index = 0
    session.audience_trusted = None
    session.selected_character_id = sid0
    session.trust_by_character = {}
    session.trust_turn_seq = 0
    session.trust_delayed = None
    session.last_engine = None
    nt = getattr(session, "narrative_tree", None)
    if isinstance(nt, dict):
        nt["dynamic_branches"] = []
    ns["_story_arc_meta"] = _default_story_arc_meta()
    ns["storyline_merge_transcript_upto"] = 0
    return _capture_blob(session)


def create_storyline(
    session: Any,
    name: str,
    *,
    allow_parallel: bool = False,
    copy_script_from_active: bool = False,
) -> dict[str, Any]:
    ns = _ensure_ns(session)
    if not ns.get(STORYLINE_SYS_FLAG):
        finalize_storylines_after_script_load(session, had_disk_snapshot=False)
    ensure_baseline_storyline_row(session)
    existing_work = _non_baseline_catalog_rows(ns)
    if existing_work and not allow_parallel:
        raise ValueError(
            "当前作品已有改写故事线：若确需再建一条平行周目，请勾选「允许再建一条平行故事线」后重试。（「原作（对照）」不算改写线。）"
        )
    if get_active_storyline_id(session):
        from app.plot_commitments import merge_pending_storyline_transcript_into_script

        merge_res = merge_pending_storyline_transcript_into_script(session)
        try:
            setattr(session, "storyline_merge_notice", dict(merge_res))
        except (TypeError, ValueError):
            setattr(session, "storyline_merge_notice", {"ok": False, "error": "merge_notice"})
        if merge_res.get("ok") and not merge_res.get("skipped"):
            cur = get_active_storyline_id(session)
            if cur:
                flush_storyline_session_to_disk_folder(session, cur)
    persist_active_storyline_to_vault(session)
    rel = getattr(session, "upload_saved_rel_path", None)
    rel_s = str(rel or "").strip().replace("\\", "/")
    if not rel_s:
        raise ValueError("未绑定已保存剧本路径，无法创建故事线目录")
    from app.upload_storage import (
        ORIGINAL_STORYLINE_FOLDER,
        clear_storyline_folder_session_state_only,
        copy_original_storyline_folder_to_new,
        copy_storyline_disk_folder_to_new,
        ensure_original_storyline_layout,
        next_new_storyline_folder_name,
        work_directory_from_script_rel,
    )

    ensure_original_storyline_layout(_PROJECT_ROOT, rel_s)
    wd = work_directory_from_script_rel(_PROJECT_ROOT, rel_s)
    nid = _new_line_id()
    label = (name or "").strip()[:80] or "未命名故事线"
    folder = next_new_storyline_folder_name(wd)
    if copy_script_from_active:
        src_folder = get_active_storyline_disk_folder(session)
        if src_folder and src_folder != ORIGINAL_STORYLINE_FOLDER:
            try:
                copy_storyline_disk_folder_to_new(wd, src_folder, folder)
                clear_storyline_folder_session_state_only(wd, folder)
            except OSError:
                copy_original_storyline_folder_to_new(wd, folder)
        else:
            copy_original_storyline_folder_to_new(wd, folder)
    else:
        copy_original_storyline_folder_to_new(wd, folder)
    _catalog(ns).append({"id": nid, "name": label, "created_ts": int(time.time()), DISK_FOLDER_KEY: folder})
    _vault(ns)[nid] = _fresh_template_blob(session)
    ns[ACTIVE_STORYLINE_KEY] = nid
    _apply_blob(session, _vault(ns)[nid])
    text = (getattr(session, "script_source_text", None) or "").strip()
    if not text:
        from app.upload_storage import read_uploaded_script_text, resolve_stored_upload_path

        try:
            text = read_uploaded_script_text(resolve_stored_upload_path(_PROJECT_ROOT, rel_s))
        except (ValueError, OSError):
            text = ""
    from app.session_store import reload_session_script_from_text
    from app.upload_storage import read_storyline_script_text

    line_script = read_storyline_script_text(_PROJECT_ROOT, rel_s, folder)
    script_for = (line_script or text or "").strip()
    if script_for:
        reload_session_script_from_text(session, script_for)
    apply_storyline_folder_narrative_chars(session, _PROJECT_ROOT, rel_s, script_for, folder)
    sync_storylines_manifest_session(session, wd)
    return {"id": nid, "name": label, DISK_FOLDER_KEY: folder}


def select_storyline(session: Any, line_id: str) -> None:
    ns = _ensure_ns(session)
    lid = str(line_id).strip()
    if not lid or not _catalog_row(ns, lid):
        raise ValueError("故事线不存在")
    if get_active_storyline_id(session):
        from app.plot_commitments import merge_pending_storyline_transcript_into_script

        merge_res = merge_pending_storyline_transcript_into_script(session)
        try:
            setattr(session, "storyline_merge_notice", dict(merge_res))
        except (TypeError, ValueError):
            setattr(session, "storyline_merge_notice", {"ok": False, "error": "merge_notice"})
        if merge_res.get("ok") and not merge_res.get("skipped"):
            cur = get_active_storyline_id(session)
            if cur:
                flush_storyline_session_to_disk_folder(session, cur)
    persist_active_storyline_to_vault(session)
    row = _catalog_row(ns, lid)
    if not row:
        raise ValueError("故事线数据损坏")
    folder = str(row.get(DISK_FOLDER_KEY) or "").strip()
    rel_s = str(getattr(session, "upload_saved_rel_path", None) or "").strip().replace("\\", "/")
    text = (getattr(session, "script_source_text", None) or "").strip()
    if rel_s and not text:
        from app.upload_storage import read_uploaded_script_text, resolve_stored_upload_path

        try:
            text = read_uploaded_script_text(resolve_stored_upload_path(_PROJECT_ROOT, rel_s))
        except (ValueError, OSError):
            text = ""
    ns[ACTIVE_STORYLINE_KEY] = lid
    if folder and rel_s and text:
        apply_storyline_folder_snapshot_to_session(
            session, _PROJECT_ROOT, rel_s, text, folder, force_active_storyline_id=lid
        )
    else:
        blob = _vault(ns).get(lid)
        if not isinstance(blob, dict):
            raise ValueError("故事线数据损坏")
        _apply_blob(session, blob)
    # 再次选中已收束的线：重新打开叙事节拍，便于继续对话改故事与结局
    meta = get_story_arc_meta(session)
    meta["arc_open"] = True
    ns["_story_arc_meta"] = meta
    persist_active_storyline_to_vault(session)
    if rel_s:
        from app.upload_storage import work_directory_from_script_rel

        sync_storylines_manifest_session(session, work_directory_from_script_rel(_PROJECT_ROOT, rel_s))


def delete_storyline(session: Any, line_id: str) -> str | None:
    """删除故事线；返回新的 active_id（可能为 None）。"""
    ns = _ensure_ns(session)
    lid = str(line_id).strip()
    cat = _catalog(ns)
    vault = _vault(ns)
    if not lid or not any(isinstance(r, dict) and str(r.get("id")) == lid for r in cat):
        raise ValueError("故事线不存在")
    row_del = _catalog_row(ns, lid)
    if is_baseline_storyline_row(row_del):
        raise ValueError("「原作（对照）」故事线不可删除；请删除整部作品或只删除改写线。")
    folder_del = str(row_del.get(DISK_FOLDER_KEY) or "").strip() if row_del else ""
    rel_s = str(getattr(session, "upload_saved_rel_path", None) or "").strip().replace("\\", "/")
    cat[:] = [r for r in cat if isinstance(r, dict) and str(r.get("id")) != lid]
    vault.pop(lid, None)
    if folder_del and rel_s:
        from app.upload_storage import delete_new_storyline_disk_folder, work_directory_from_script_rel

        try:
            delete_new_storyline_disk_folder(work_directory_from_script_rel(_PROJECT_ROOT, rel_s), folder_del)
        except ValueError:
            pass
    new_active: str | None = None
    text = (getattr(session, "script_source_text", None) or "").strip()
    if rel_s and not text:
        from app.upload_storage import read_uploaded_script_text, resolve_stored_upload_path

        try:
            text = read_uploaded_script_text(resolve_stored_upload_path(_PROJECT_ROOT, rel_s))
        except (ValueError, OSError):
            text = ""
    if cat:
        picked: str | None = None
        for row in cat:
            if not isinstance(row, dict):
                continue
            rid = str(row.get("id") or "").strip()
            if rid and rid in vault:
                picked = rid
                break
        if picked:
            new_active = picked
            ns[ACTIVE_STORYLINE_KEY] = picked
            prow = _catalog_row(ns, picked)
            pf = str(prow.get(DISK_FOLDER_KEY) or "").strip() if prow else ""
            if pf and rel_s and text:
                apply_storyline_folder_snapshot_to_session(
                    session, _PROJECT_ROOT, rel_s, text, pf, force_active_storyline_id=picked
                )
            else:
                _apply_blob(session, vault[picked])
        else:
            ns[ACTIVE_STORYLINE_KEY] = None
            _reset_session_to_blank_line(session)
    else:
        ns[ACTIVE_STORYLINE_KEY] = None
        _reset_session_to_blank_line(session)
    if rel_s:
        from app.upload_storage import work_directory_from_script_rel

        sync_storylines_manifest_session(session, work_directory_from_script_rel(_PROJECT_ROOT, rel_s))
    return new_active


def _reset_session_to_blank_line(session: Any) -> None:
    ns = _ensure_ns(session)
    for k in FORK_NS_KEYS:
        ns.pop(k, None)
    d = _default_fork_ns()
    for k, v in d.items():
        ns[k] = copy.deepcopy(v)
    session.transcript = []
    session.beat_index = 0
    session.audience_trusted = None
    session.trust_by_character = {}
    session.trust_turn_seq = 0
    session.trust_delayed = None
    session.last_engine = None
    if isinstance(getattr(session, "narrative_tree", None), dict):
        session.narrative_tree["dynamic_branches"] = []
    sid0 = ""
    if getattr(session, "script_characters", None):
        sc = session.script_characters
        if isinstance(sc, list) and sc:
            sid0 = str(sc[0].get("id") or "")
    if sid0:
        session.selected_character_id = sid0
    ns["_story_arc_meta"] = _default_story_arc_meta()
    ns["storyline_merge_transcript_upto"] = 0


def close_storyline_arc_for_storyline(session: Any, storyline_id: str | None) -> dict[str, Any]:
    """
    对**指定的一条**故事线执行定稿收束（若与当前活动线不同，会先切换过去）。
    切换时会先对原活动线执行信道并稿（与 select_storyline 行为一致）。
    """
    ns = _ensure_ns(session)
    target = (storyline_id or "").strip()
    if not target:
        target = get_active_storyline_id(session) or ""
    if not target or not _catalog_row(ns, target):
        return {"ok": False, "error": "故事线不存在或未指定"}
    if is_baseline_storyline_row(_catalog_row(ns, target)):
        return {"ok": False, "error": "「原作（对照）」不可定稿改写。"}
    if get_active_storyline_id(session) != target:
        select_storyline(session, target)
    out = close_storyline_arc(session)
    if isinstance(out, dict):
        out["closed_storyline_id"] = target
    return out


def close_storyline_arc(session: Any) -> dict[str, Any]:
    """
    对**当前活动**故事线定稿收束：生成长篇终稿（体量≈原作）、梗概元数据；将**本线** script 替换为新稿并重建解析；
    清空对话支线节点后按新正文重算**本线**调查笔记与分页流程（flow_pages），再生成**剧情树**（均在长篇终稿落盘之后）。
    仅存本线 vault / 本线目录；不影响其他平行故事线。
    """
    from app.llm_deepseek import call_deepseek_chat_with_creator_constraints, deepseek_configured, parse_llm_json
    from app.narrative_tree_infer import apply_narrative_tree_to_session
    from app.parser import parse_script
    from app.plot_commitments import merge_pending_storyline_transcript_into_script
    from app.session_store import reload_session_script_from_text
    from app.story_flow_pages import refresh_story_flow_pages

    aid = get_active_storyline_id(session)
    if not aid:
        return {"ok": False, "error": "无活动故事线"}
    prow = _catalog_row(_ensure_ns(session), aid)
    if is_baseline_storyline_row(prow):
        return {"ok": False, "error": "「原作（对照）」不可定稿改写；请切换到改写故事线后再操作。"}
    mr = merge_pending_storyline_transcript_into_script(session)
    if mr.get("ok") and not mr.get("skipped"):
        flush_storyline_session_to_disk_folder(session, aid)
    ns = _ensure_ns(session)
    meta = get_story_arc_meta(session)
    beats = getattr(session, "beats", []) or []
    beat_titles = []
    for b in beats[:40]:
        if hasattr(b, "title"):
            beat_titles.append(str(getattr(b, "title", "") or ""))
    tr = getattr(session, "transcript", []) or []
    tr_lines: list[str] = []
    for t in tr[-80:]:
        if not isinstance(t, dict):
            continue
        role = "观众" if t.get("role") == "audience" else "角色"
        c = str(t.get("content") or "").strip()
        if c:
            tr_lines.append(f"{role}：{c[:400]}")
    digest = "\n".join(tr_lines) if tr_lines else "（尚无对话）"
    outline = "\n".join(f"- {x}" for x in beat_titles[:24] if x.strip()) or "（标题目录略）"

    orig_text = (getattr(session, "script_source_text", None) or "").strip()
    orig_len = len(orig_text)
    target_lo = max(1500, int(orig_len * 0.82)) if orig_len else 6000
    target_hi = min(130000, max(target_lo + 800, int(orig_len * 1.20))) if orig_len else 9000

    full_story = ""
    summary = ""
    outline_text = ""
    tone = ""

    def _strip_fence(s: str) -> str:
        t = (s or "").strip()
        if t.startswith("```"):
            t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
            t = re.sub(r"\s*```\s*$", "", t).strip()
        return t

    if deepseek_configured():
        sys_long = (
            "你是长篇叙事作家。你只处理**当前这一条**平行故事线（周目）：根据「本线故事骨架」「**仅本线**观众与角色的信道对话」，"
            "写出**本线收束后的完整新故事正文**（作为该线终局定稿，将写入**本线**目录并替换当前左侧展示稿）。"
            "不要假设或合并其他平行周目的对话或结局。\n"
            "硬性要求：\n"
            "1. 用中文；段落之间可用单独一行的 --- 分隔；标题可用行首 ## 。\n"
            f"2. 全篇篇幅尽量落在约 {target_lo}～{target_hi} 字（汉字与标点合计可近似理解），与原作整体体量相当。\n"
            "3. 情节须承接对话所促成的人物抉择与关系变化，结局可与原作不同但须自洽。\n"
            "4. 禁止前言、后记、JSON、Markdown 代码块；正文从开篇写起。"
        )
        excerpt_orig = orig_text[:7000] + ("…（下文略）" if len(orig_text) > 7000 else "")
        user_long = (
            f"【原作长度参考】约 {orig_len} 字；目标新稿约 {target_lo}～{target_hi} 字。\n\n"
            f"【标题与片段目录】\n{outline}\n\n"
            f"【本线对话摘录】\n{digest[:16000]}\n\n"
            f"【原作正文节选（人物地名一致，勿全文照抄）】\n{excerpt_orig}\n"
        )
        mt_budget = min(16384, max(8192, (target_hi // 2) + 4096))
        _te, mt = effective_llm_max_tokens_and_temperature(
            "article_gen", budget_max_tokens=mt_budget
        )
        raw_long = call_deepseek_chat_with_creator_constraints(
            sys_long, user_long, session, timeout=240.0, max_tokens=mt, temperature=_te
        )
        if raw_long:
            full_story = _strip_fence(raw_long)
        if full_story:
            try:
                parse_script(full_story)
            except ValueError:
                full_story = ""

        if full_story:
            sys_meta = (
                "你是编辑。只输出一行 JSON（不要 Markdown）："
                '{"summary":"梗概约120字内","outline":"分点梗概约500字内","tone":"一句话气质"}'
            )
            user_meta = (
                f"【新故事正文前 4000 字】\n{full_story[:4000]}\n\n"
                f"【本线对话摘录】\n{digest[:8000]}\n"
            )
            _te_m, _mt_m = effective_llm_max_tokens_and_temperature(
                "article_gen", budget_max_tokens=1200
            )
            raw_meta = call_deepseek_chat_with_creator_constraints(
                sys_meta, user_meta, session, timeout=90.0, max_tokens=_mt_m, temperature=_te_m
            )
            pm = parse_llm_json(raw_meta) if raw_meta else None
            if isinstance(pm, dict):
                summary = str(pm.get("summary") or "").strip()[:500]
                outline_text = str(pm.get("outline") or "").strip()[:2500]
                tone = str(pm.get("tone") or "").strip()[:160]

    if not summary:
        if full_story:
            one = full_story.replace("\n", " ").strip()
            summary = (one[:118] + "…") if len(one) > 120 else (one or "本故事线已收束。")
        elif deepseek_configured():
            summary = "（模型未返回可用长篇稿）本故事线已标记收束；可稍后再次尝试。"
        else:
            summary = "（未配置 DeepSeek）本故事线已收束。配置 API 后可生成长篇终稿并刷新调查笔记。"

    investigation_refreshed = False
    if full_story:
        session.script_source_text = full_story
        reload_session_script_from_text(session, full_story)
        ns = _ensure_ns(session)
        ns["flow_dialogue_branches"] = []
        # 旧扩写层写入的 beat_story_overlays 按下标挂钩；全文替换后若不清理，
        # merge_beat_display_with_overlay 仍会用旧层的 replace/append 盖住新正文，界面看似未变。
        ns["beat_story_overlays"] = {}
        refresh_story_flow_pages(session, use_llm=deepseek_configured())
        apply_narrative_tree_to_session(session, use_llm=deepseek_configured())
        investigation_refreshed = True

    preview_head = ""
    if full_story:
        preview_head = full_story[:500] + ("…" if len(full_story) > 500 else "")
    closure = {
        "ts": int(time.time()),
        "summary": summary,
        "outline": outline_text,
        "tone": tone,
        "beat_index": int(getattr(session, "beat_index", 0) or 0),
        "preview_head": preview_head,
        "full_story_chars": len(full_story) if full_story else 0,
        "target_chars_range": [target_lo, target_hi],
        "investigation_notes_refreshed": investigation_refreshed,
    }
    cl = meta.setdefault("closures", [])
    if isinstance(cl, list):
        cl.append(closure)
    meta["arc_open"] = False
    ns["_story_arc_meta"] = meta
    persist_active_storyline_to_vault(session)
    out_closure = {
        **closure,
        "full_story_applied": bool(full_story),
    }
    return {"ok": True, "closure": out_closure}


def _stable_turn_id_from_aud_line(line: dict[str, Any], pair_index: int) -> str:
    t = line.get("turn_id")
    if t is not None and str(t).strip() != "":
        return str(t).strip()
    return f"legacy-{pair_index}"


def _find_truncate_line_index_by_turn_id(tr: list[Any], turn_id: str) -> int | None:
    want = str(turn_id or "").strip()
    if not want:
        return None
    pair_index = 0
    i = 0
    while i < len(tr):
        line = tr[i]
        if not isinstance(line, dict):
            i += 1
            continue
        if line.get("role") == "audience":
            tid = _stable_turn_id_from_aud_line(line, pair_index)
            pair_index += 1
            if tid == want:
                return i
            nxt = tr[i + 1] if i + 1 < len(tr) else None
            if isinstance(nxt, dict) and nxt.get("role") == "character":
                i += 2
            else:
                i += 1
        else:
            i += 1
    return None


def _find_truncate_line_index_by_round_1based(tr: list[Any], r: int) -> int | None:
    """第 1 轮 = 首条 audience；从第 r 轮撤回即截断到该 audience 行（含）之前。"""
    if r < 1:
        return None
    if r == 1:
        return 0
    pair_index = 0
    i = 0
    aud_turn = 0
    while i < len(tr):
        line = tr[i]
        if not isinstance(line, dict):
            i += 1
            continue
        if line.get("role") == "audience":
            aud_turn += 1
            _ = _stable_turn_id_from_aud_line(line, pair_index)
            pair_index += 1
            if aud_turn == r:
                return i
            nxt = tr[i + 1] if i + 1 < len(tr) else None
            if isinstance(nxt, dict) and nxt.get("role") == "character":
                i += 2
            else:
                i += 1
        else:
            i += 1
    return None


def _count_audience_rounds(tr: list[Any]) -> int:
    n = 0
    i = 0
    while i < len(tr):
        line = tr[i]
        if not isinstance(line, dict):
            i += 1
            continue
        if line.get("role") == "audience":
            n += 1
            nxt = tr[i + 1] if i + 1 < len(tr) else None
            if isinstance(nxt, dict) and nxt.get("role") == "character":
                i += 2
            else:
                i += 1
        else:
            i += 1
    return n


def truncate_channel_transcript_from_line(session: Any, start_index: int) -> dict[str, Any]:
    """
    删除 transcript[start_index:]（含），保留前缀。
    start_index 须为某条 audience 行的下标，或 0 表示清空全部。
    不得截到 storyline_merge_transcript_upto 之前，以免与已并入成稿范围不一致。
    """
    if not get_active_storyline_id(session):
        return {"ok": False, "error": "请先新建并选中一条故事线"}
    if is_active_storyline_baseline(session):
        return {"ok": False, "error": "对照线不可撤回信道。"}
    raw = getattr(session, "transcript", None)
    if not isinstance(raw, list):
        session.transcript = []
        return {"ok": False, "error": "没有可撤回的信道对话。"}
    tr = raw
    n = len(tr)
    if start_index < 0 or start_index > n:
        return {"ok": False, "error": "撤回位置无效。"}
    if start_index == n:
        return {"ok": True, "transcript_length": n}
    ns = _ensure_ns(session)
    try:
        mtu = max(0, int(ns.get("storyline_merge_transcript_upto", 0) or 0))
    except (TypeError, ValueError):
        mtu = 0
    if mtu > n:
        mtu = n
        ns["storyline_merge_transcript_upto"] = mtu
    if start_index < mtu:
        return {
            "ok": False,
            "error": (
                "不能撤回到该位置：此前若干行已计入「并入成稿」范围。"
                "请先在故事线处尝试「撤销上次并稿」，或选择更晚的一条消息撤回。"
            ),
        }
    if start_index > 0:
        line0 = tr[start_index]
        if not (isinstance(line0, dict) and line0.get("role") == "audience"):
            return {"ok": False, "error": "只能从完整轮次的观众消息处截断信道记录。"}
    del tr[start_index:]
    new_len = len(tr)
    if mtu > new_len:
        ns["storyline_merge_transcript_upto"] = new_len
    from app.session_store import resync_channel_turn_seq_from_transcript

    resync_channel_turn_seq_from_transcript(session)
    persist_active_storyline_to_vault(session)
    return {"ok": True, "transcript_length": new_len, "from_line": start_index}


def undo_channel_exchange_from_turn(
    session: Any,
    *,
    turn_id: str | None = None,
    from_round_1based: int | None = None,
) -> dict[str, Any]:
    """从指定 turn_id 或「第 N 轮（1 起算）」起截断信道（含该轮及之后）。"""
    raw = getattr(session, "transcript", None)
    if not isinstance(raw, list):
        session.transcript = []
        return {"ok": False, "error": "没有可撤回的信道对话。"}
    tr = raw
    tid = str(turn_id or "").strip()
    start: int | None = None
    if tid:
        start = _find_truncate_line_index_by_turn_id(tr, tid)
        if start is None:
            return {"ok": False, "error": "未找到对应轮次的信道记录（turn_id 无效或已不在当前列表）。"}
    elif from_round_1based is not None:
        try:
            r = int(from_round_1based)
        except (TypeError, ValueError):
            return {"ok": False, "error": "序号须为正整数。"}
        if r < 1:
            return {"ok": False, "error": "序号须从 1 开始。"}
        max_r = _count_audience_rounds(tr)
        if max_r < 1:
            return {"ok": False, "error": "没有可撤回的信道对话。"}
        if r > max_r:
            return {"ok": False, "error": f"当前仅有 {max_r} 轮观众消息，序号 {r} 超出范围。"}
        start = _find_truncate_line_index_by_round_1based(tr, r)
        if start is None:
            return {"ok": False, "error": "无法解析该序号对应的截断位置。"}
    else:
        return {"ok": False, "error": "请提供 turn_id 或 from_round_1based。"}
    return truncate_channel_transcript_from_line(session, start)


def undo_channel_exchange_from_turn_ids(session: Any, turn_ids: list[Any]) -> dict[str, Any]:
    """
    批量撤回：对多枚 turn_id 解析为观众行下标，取最早下标起截断到 transcript 末尾（含该轮及之后）。
    任一 id 未命中则整笔失败（避免半选状态）。
    """
    raw = getattr(session, "transcript", None)
    if not isinstance(raw, list):
        session.transcript = []
        return {"ok": False, "error": "没有可撤回的信道对话。"}
    tr = raw
    seen: set[str] = set()
    ids: list[str] = []
    for x in turn_ids or []:
        s = str(x or "").strip()
        if not s or s in seen:
            continue
        seen.add(s)
        ids.append(s)
    if not ids:
        return {"ok": False, "error": "请至少提供一个 turn_id。"}
    if len(ids) > 64:
        return {"ok": False, "error": "单次最多勾选 64 轮。"}
    starts: list[int] = []
    missing: list[str] = []
    for tid in ids:
        idx = _find_truncate_line_index_by_turn_id(tr, tid)
        if idx is None:
            missing.append(tid)
        else:
            starts.append(idx)
    if missing:
        tail = "、".join(missing[:8])
        if len(missing) > 8:
            tail += "…"
        return {"ok": False, "error": f"以下 turn_id 未在记录中找到：{tail}"}
    if not starts:
        return {"ok": False, "error": "未找到任一有效 turn_id。"}
    start = min(starts)
    out = truncate_channel_transcript_from_line(session, start)
    if isinstance(out, dict) and out.get("ok"):
        out["batch_turn_ids"] = ids
        out["truncate_from_line"] = start
        out["batch_count"] = len(ids)
    return out


def undo_last_channel_exchange(session: Any) -> dict[str, Any]:
    """撤回当前活动线下信道记录的最后一轮（观众一句 + 角色一句）。校正并入游标不超过 transcript 长度。"""
    raw = getattr(session, "transcript", None)
    if not isinstance(raw, list):
        session.transcript = []
        return {"ok": False, "error": "没有可撤回的信道对话。"}
    tr = raw
    n = len(tr)
    if n < 1:
        return {"ok": False, "error": "没有可撤回的信道对话。"}
    last = tr[-1]
    prev = tr[-2] if n >= 2 else None
    if (
        isinstance(last, dict)
        and isinstance(prev, dict)
        and last.get("role") == "character"
        and prev.get("role") == "audience"
    ):
        return truncate_channel_transcript_from_line(session, n - 2)
    if isinstance(last, dict) and last.get("role") == "audience":
        return truncate_channel_transcript_from_line(session, n - 1)
    return {"ok": False, "error": "信道记录末端格式异常，无法撤回。"}


def storylines_meta_for_state_dict(session: Any) -> dict[str, Any]:
    ns = _ensure_ns(session)
    cat = _catalog(ns)
    aid = get_active_storyline_id(session)
    name = ""
    if aid:
        row = _catalog_row(ns, aid)
        if row:
            name = str(row.get("name") or "")
    meta = get_story_arc_meta(session)
    try:
        mtu = max(0, int(ns.get("storyline_merge_transcript_upto", 0) or 0))
    except (TypeError, ValueError):
        mtu = 0
    trn = len(getattr(session, "transcript", []) or [])
    vault = _vault(ns)
    lines_out: list[dict[str, Any]] = []
    for row in cat:
        if not isinstance(row, dict):
            continue
        r = copy.deepcopy(row)
        rid = str(r.get("id") or "").strip()
        blob = vault.get(rid) if rid else None
        sam = blob.get("story_arc_meta") if isinstance(blob, dict) else None
        row_arc_open = True
        row_lc_sum = None
        if isinstance(sam, dict):
            row_arc_open = bool(sam.get("arc_open", True))
            cls = sam.get("closures")
            if isinstance(cls, list) and cls:
                last_c = cls[-1]
                if isinstance(last_c, dict):
                    row_lc_sum = str(last_c.get("summary") or "").strip()[:220] or None
        r["arc_open"] = row_arc_open
        r["last_closure_summary"] = row_lc_sum
        r["is_baseline"] = bool(is_baseline_storyline_row(row))
        lines_out.append(r)
    lines_out.sort(key=lambda x: (0 if x.get("is_baseline") else 1, str(x.get("created_ts") or 0)))
    active_baseline = bool(aid and is_baseline_storyline_row(_catalog_row(ns, aid)))
    return {
        "storylines": lines_out,
        "active_storyline_id": aid,
        "active_storyline_name": name,
        "active_storyline_is_baseline": active_baseline,
        "storyline_dual_flow": False,
        "storyline_linear_flow_only": True,
        "storyline_fork_branches": [],
        "storyline_chat_blocked": bool(ns.get(STORYLINE_SYS_FLAG)) and (not aid or active_baseline),
        "storyline_arc_open": bool(meta.get("arc_open", True)),
        "storyline_merge_transcript_upto": mtu,
        "storyline_merge_pending_turns": max(0, trn - mtu),
    }


def rehydrate_session_from_active_storyline_vault(session: Any) -> None:
    """从磁盘恢复 session_state 后：若有活动故事线档，用 vault 覆盖顶层游玩字段，与 storyline_data 一致。"""
    ns = getattr(session, "narrative_state", None)
    if not isinstance(ns, dict) or not ns.get(STORYLINE_SYS_FLAG):
        return
    aid = get_active_storyline_id(session)
    if not aid:
        return
    blob = _vault(ns).get(aid)
    if isinstance(blob, dict):
        _apply_blob(session, blob)
