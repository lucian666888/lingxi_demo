from __future__ import annotations

import json
from typing import Any
import re
from pathlib import Path

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.narrative_tree_infer import apply_narrative_tree_to_session
from app.llm_deepseek import deepseek_configured, write_api_using_bendi
from app.session_store import (
    Session,
    STORE,
    apply_script_character_inference,
    refresh_script_characters_bridge_adjudication,
    apply_upload_session_snapshot,
    build_session_state_payload,
    get_session,
    resolve_char_dict_for_trust,
    new_session_from_text,
    on_session_beat_advanced,
    process_message,
)
from app.story_flow_pages import refresh_story_flow_pages
from app.plot_commitments import (
    add_commitment,
    delete_commitment,
    get_revision_anchor_or_current,
    merge_pending_storyline_transcript_into_script,
    revise_script_after_anchor,
    set_revision_anchor,
    suggest_commitment_text,
    sync_dialogue_to_script_and_tree,
    undo_last_storyline_merge_to_script,
)
from app.creator_branches import create_creator_branch, find_branch, set_active_creator_branch
from app.storylines import (
    close_storyline_arc_for_storyline,
    create_storyline,
    delete_storyline,
    ensure_baseline_storyline_row,
    ensure_catalog_disk_folders,
    set_active_storyline_to_baseline_for_upload_reopen,
    finalize_storylines_after_script_load,
    flush_storyline_session_to_disk_folder,
    get_active_storyline_id,
    has_rewrite_storylines,
    ingest_missing_disk_storyline_folders,
    is_active_storyline_baseline,
    merge_disk_folder_from_manifest,
    persist_active_storyline_to_vault,
    rehydrate_upload_saved_session_active_line_assets,
    resolve_storyline_write_folder,
    select_storyline,
    sync_storylines_manifest_session,
    undo_last_channel_exchange,
    undo_channel_exchange_from_turn,
    undo_channel_exchange_from_turn_ids,
    try_auto_select_single_storyline,
    try_select_baseline_or_first_storyline,
)
from app.trust_state import set_trust_level_absolute
from app.upload_storage import (
    ORIGINAL_STORYLINE_FOLDER,
    delete_uploaded_script,
    ensure_original_storyline_layout,
    find_upload_rel_paths_matching_script,
    list_uploaded_scripts,
    load_storylines_manifest,
    load_upload_characters_cache,
    load_upload_narrative_cache,
    load_upload_session_state_first_match,
    narrative_cache_path,
    persist_uploaded_script,
    read_storyline_script_text,
    read_uploaded_script_text,
    resolve_stored_upload_path,
    save_storyline_script_copy,
    save_upload_characters_cache,
    save_upload_narrative_cache,
    save_upload_session_state,
    work_directory_from_script_rel,
)

ROOT = Path(__file__).resolve().parent.parent
SCRIPT_INDEX_PATH = ROOT / "data" / "script_index.json"


def _pop_storyline_merge_notice(s: Session) -> dict[str, Any] | None:
    r = getattr(s, "storyline_merge_notice", None)
    if r is None:
        return None
    try:
        delattr(s, "storyline_merge_notice")
    except AttributeError:
        pass
    return r if isinstance(r, dict) else None


def _repair_storylines_from_disk_if_needed(s: Session) -> None:
    """刷新页通过 GET 恢复旧会话时补偿：把磁盘上「新N故事线」文件夹并入 catalog（见 ingest_missing_disk_storyline_folders）。"""
    rel = (s.upload_saved_rel_path or "").strip().replace("\\", "/")
    if not rel:
        return
    try:
        wd = work_directory_from_script_rel(ROOT, rel)
    except ValueError:
        return
    from app.storylines import ingest_missing_disk_storyline_folders

    ingest_missing_disk_storyline_folders(s, wd)


def _persist_work_disk_bundle(s: Session) -> None:
    """写入「原故事线」模板目录或当前「新N故事线」目录；有新线后不再改写原目录。"""
    rel = (s.upload_saved_rel_path or "").strip().replace("\\", "/")
    if not rel:
        return
    try:
        ensure_original_storyline_layout(ROOT, rel)
        wd = work_directory_from_script_rel(ROOT, rel)
    except ValueError:
        return
    text = (s.script_source_text or "").strip()
    if not text:
        try:
            text = read_uploaded_script_text(resolve_stored_upload_path(ROOT, rel))
        except (ValueError, OSError):
            text = ""
    if not text:
        return
    folder = resolve_storyline_write_folder(s, wd)
    # 仅当已存在「改写」平行线时，才停止覆盖「原故事线」目录；仅有「原作（对照）」时仍需写入子目录缓存与 manifest
    if has_rewrite_storylines(s) and folder == ORIGINAL_STORYLINE_FOLDER:
        return
    persist_active_storyline_to_vault(s)
    if isinstance(s.narrative_tree, dict) and isinstance((s.narrative_tree or {}).get("tree"), dict):
        save_upload_narrative_cache(
            ROOT, rel, text, s.narrative_tree, s.narrative_tree_meta or {}, storyline_folder=folder
        )
    if s.script_characters:
        save_upload_characters_cache(
            ROOT, rel, text, s.script_characters, s.character_inference or {}, storyline_folder=folder
        )
    payload = build_session_state_payload(s)
    if folder == ORIGINAL_STORYLINE_FOLDER:
        ns = payload.get("narrative_state")
        if isinstance(ns, dict):
            ns["flow_dialogue_branches"] = []
    save_upload_session_state(ROOT, rel, text, payload, storyline_folder=folder)
    save_storyline_script_copy(ROOT, rel, text, folder)
    sync_storylines_manifest_session(s, wd)


def _load_script_index() -> dict:
    if not SCRIPT_INDEX_PATH.is_file():
        return {}
    return json.loads(SCRIPT_INDEX_PATH.read_text(encoding="utf-8"))


app = FastAPI(title="灵犀", version="0.1.0")


_BOOT_SAVED_SCRIPTS_RE = re.compile(
    r'<script\s+type="application/json"\s+id="boot-saved-scripts-json"[^>]*>.*?</script>',
    re.DOTALL | re.IGNORECASE,
)


def _inject_saved_scripts_boot(html: str) -> str:
    """把本机 data/uploads 列表写入首页 JSON，避免仅依赖 /api/saved-scripts（用户环境 404 时仍能看到记录）。"""
    payload = json.dumps({"uploads": list_uploaded_scripts(ROOT)}, ensure_ascii=False)
    tag = f'<script type="application/json" id="boot-saved-scripts-json">{payload}</script>'
    if _BOOT_SAVED_SCRIPTS_RE.search(html):
        return _BOOT_SAVED_SCRIPTS_RE.sub(tag, html, count=1)
    if "<head>" in html:
        return html.replace("<head>", "<head>\n    " + tag + "\n", 1)
    return tag + "\n" + html


def _read_index_html_injected() -> str:
    p = ROOT / "static" / "index.html"
    if not p.is_file():
        return "<p>缺少 static/index.html</p>"
    raw = p.read_text(encoding="utf-8")
    return _inject_saved_scripts_boot(raw)


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return _read_index_html_injected()


@app.get("/static/index.html", response_class=HTMLResponse)
def static_index_injected() -> str:
    """与根路径相同，带已上传剧本内嵌；避免只打开 /static/index.html 时内嵌列表为空。"""
    return _read_index_html_injected()


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


def _saved_scripts_payload() -> dict:
    return {"uploads": list_uploaded_scripts(ROOT)}


@app.get("/api/saved-scripts")
def api_list_saved_scripts() -> dict:
    """本机已保存的上传剧本列表（重启后仍在磁盘；供「打开」重载）。"""
    return _saved_scripts_payload()


@app.get("/api/uploads")
def api_list_uploads_alias() -> dict:
    """兼容旧路径，与 /api/saved-scripts 相同。"""
    return _saved_scripts_payload()


class DeleteSavedScriptBody(BaseModel):
    rel_path: str = ""


def _delete_saved_script_impl(body: DeleteSavedScriptBody) -> dict:
    rel = (body.rel_path or "").strip().replace("\\", "/")
    try:
        deleted = delete_uploaded_script(ROOT, rel)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "deleted": deleted}


@app.post("/api/saved-scripts/delete")
def api_delete_saved_script(body: DeleteSavedScriptBody) -> dict:
    """从本机删除一条已存上传剧本（含剧情树缓存）。"""
    return _delete_saved_script_impl(body)


@app.post("/api/uploads/delete")
def api_delete_upload_alias(body: DeleteSavedScriptBody) -> dict:
    """与 /api/saved-scripts/delete 相同。"""
    return _delete_saved_script_impl(body)


@app.get("/api/config")
def public_config() -> dict:
    from app.llm_deepseek import deepseek_configured
    from app.reading_settings import reading_page_chars

    idx = _load_script_index()
    return {
        "deepseek_configured": deepseek_configured(),
        "scripts": [{"key": k, "file": v.get("file")} for k, v in idx.items()],
        "reading_page_chars": reading_page_chars(),
    }


@app.get("/api/settings/deepseek")
def get_deepseek_settings() -> dict:
    from app.deepseek_settings_store import public_settings_view

    return public_settings_view()


class DeepseekWebSettings(BaseModel):
    """网页保存到 data/runtime_deepseek.json；若系统环境变量已设置对应项，则该项仍以环境为准。"""

    api_key: str | None = None
    clear_api_key: bool = False
    api_base: str | None = None
    model: str | None = None
    llm_clue_flow_temperature: float | None = None
    llm_clue_flow_max_output_hanzi: int | None = None
    llm_dialogue_temperature: float | None = None
    llm_dialogue_max_output_hanzi: int | None = None
    llm_article_gen_temperature: float | None = None
    llm_article_gen_max_output_hanzi: int | None = None
    generation_guard_prompt: str | None = None


@app.post("/api/settings/deepseek")
def save_deepseek_settings(body: DeepseekWebSettings) -> dict:
    from app.deepseek_settings_store import public_settings_view, update_runtime_settings

    new_key = (body.api_key or "").strip() or None
    update_runtime_settings(
        clear_api_key=body.clear_api_key,
        api_key=None if body.clear_api_key else new_key,
        api_base=body.api_base,
        model=body.model,
        llm_clue_flow_temperature=body.llm_clue_flow_temperature,
        llm_clue_flow_max_output_hanzi=body.llm_clue_flow_max_output_hanzi,
        llm_dialogue_temperature=body.llm_dialogue_temperature,
        llm_dialogue_max_output_hanzi=body.llm_dialogue_max_output_hanzi,
        llm_article_gen_temperature=body.llm_article_gen_temperature,
        llm_article_gen_max_output_hanzi=body.llm_article_gen_max_output_hanzi,
        generation_guard_prompt=body.generation_guard_prompt,
    )
    return {"ok": True, "settings": public_settings_view()}


def _session_from_index_key(key: str):
    idx = _load_script_index()
    if key not in idx:
        raise HTTPException(404, f"未知剧本 key：{key}")
    entry = idx[key]
    rel = entry.get("file")
    if not rel:
        raise HTTPException(500, "剧本索引缺少 file 字段")
    path = ROOT / "data" / rel
    if not path.is_file():
        raise HTTPException(404, f"剧本文件不存在：{rel}")
    text = path.read_text(encoding="utf-8")
    cids = entry.get("characters")
    if isinstance(cids, list):
        ids = [str(x) for x in cids]
    else:
        # 索引未写 characters 时避免 character_ids=None（会与「上传会话」同源混淆）
        ids = ["lin_zhou", "lao_chen"]
    return new_session_from_text(text, character_ids=ids)


@app.post("/api/session/load-sample")
def load_sample() -> dict:
    """兼容旧入口：等价于加载索引中的 sample。"""
    s = _session_from_index_key("sample")
    return s.state_dict()


@app.post("/api/session/load-script/{key}")
def load_script(key: str) -> dict:
    s = _session_from_index_key(key.strip().lower())
    return s.state_dict()


class LoadSavedScriptBody(BaseModel):
    """从 data/uploads/ 重新打开已保存的剧本（服务重启后会话丢失，磁盘文件仍在）。"""

    rel_path: str = ""


@app.post("/api/session/load-from-saved")
def load_from_saved_script(body: LoadSavedScriptBody) -> dict:
    """从磁盘重开上传记录：会话重建，剧情树仅用本地规则，不调用 DeepSeek 再推断结构。"""
    rel = (body.rel_path or "").strip().replace("\\", "/")
    try:
        path = resolve_stored_upload_path(ROOT, rel)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    try:
        ensure_original_storyline_layout(ROOT, rel)
        wd = work_directory_from_script_rel(ROOT, rel)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e

    active_folder = ORIGINAL_STORYLINE_FOLDER
    m = load_storylines_manifest(wd)
    if m and isinstance(m.get("lines"), list):
        aid = m.get("active_line_id")
        for row in m["lines"]:
            if isinstance(row, dict) and str(row.get("id")) == str(aid):
                df = str(row.get("disk_folder") or "").strip()
                if df:
                    active_folder = df
                break

    line_script = read_storyline_script_text(ROOT, rel, active_folder)
    if not line_script:
        line_script = read_storyline_script_text(ROOT, rel, ORIGINAL_STORYLINE_FOLDER)
    if not line_script:
        line_script = read_uploaded_script_text(path)

    try:
        s = new_session_from_text(line_script, character_ids=None, skip_narrative_tree=True)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    s.upload_saved_rel_path = rel
    s.upload_save_error = None
    cached_chars, cached_cmeta = load_upload_characters_cache(
        ROOT, rel, line_script, storyline_folder=active_folder
    )
    if not cached_chars:
        cached_chars, cached_cmeta = load_upload_characters_cache(
            ROOT, rel, line_script, storyline_folder=ORIGINAL_STORYLINE_FOLDER
        )
    if cached_chars:
        s.script_characters = cached_chars
        s.character_inference = cached_cmeta or {"source": "disk", "note": "从本机 characters.json 恢复"}
        meta = s.character_inference
        dcid = meta.get("default_character_id") if isinstance(meta, dict) else None
        if isinstance(dcid, str) and any(c.get("id") == dcid for c in cached_chars):
            s.selected_character_id = dcid
        else:
            s.selected_character_id = str(cached_chars[0].get("id") or "u0")
        write_api_using_bendi(
            "disk_read_characters",
            "从本机 load_upload_characters_cache 恢复人物表（SHA 与 script 一致），未调用 DeepSeek。",
            extra={"rel_path": rel, "storyline_folder_try": active_folder, "character_count": len(cached_chars)},
        )
        # 接通对象裁定统一在下方 rehydrate 完成后执行；若子目录已写入 bridge_keep_ids 则不会重复调用 API。
    else:
        apply_script_character_inference(s, use_llm=deepseek_configured())
    cached_tree, cached_meta = load_upload_narrative_cache(
        ROOT, rel, line_script, storyline_folder=active_folder
    )
    if not cached_tree:
        cached_tree, cached_meta = load_upload_narrative_cache(
            ROOT, rel, line_script, storyline_folder=ORIGINAL_STORYLINE_FOLDER
        )
    if cached_tree:
        s.narrative_tree = cached_tree
        s.narrative_tree_meta = cached_meta
        write_api_using_bendi(
            "disk_read_narrative_tree",
            "从本机 load_upload_narrative_cache 恢复剧情树 JSON（SHA 与 script 一致），未调用 DeepSeek。",
            extra={"rel_path": rel, "storyline_folder_try": active_folder},
        )
    else:
        apply_narrative_tree_to_session(s, use_llm=False)

    snap, _snap_src_folder = load_upload_session_state_first_match(
        ROOT, rel, path, wd, active_folder=active_folder, manifest=m
    )
    if snap:
        apply_upload_session_snapshot(s, snap)
    merge_disk_folder_from_manifest(s, wd)
    ensure_catalog_disk_folders(s, wd)
    from app.storylines import (
        ingest_missing_disk_storyline_folders,
        recover_storylines_from_manifest_fallback,
        recover_storylines_from_workdir_if_missing,
    )

    recover_storylines_from_workdir_if_missing(s, wd)
    recover_storylines_from_manifest_fallback(s, wd)
    ensure_catalog_disk_folders(s, wd)
    if not isinstance(s.narrative_state, dict) or not s.narrative_state.get("flow_pages"):
        refresh_story_flow_pages(s, use_llm=False)
    finalize_storylines_after_script_load(s, had_disk_snapshot=snap is not None)
    ensure_baseline_storyline_row(s)
    ingest_missing_disk_storyline_folders(s, wd)
    set_active_storyline_to_baseline_for_upload_reopen(s)
    try_auto_select_single_storyline(s)
    rehydrate_upload_saved_session_active_line_assets(s, ROOT, rel, path)
    # 已存作品：接通对象只信 data 下 characters.json / meta，不重复调用 DeepSeek 裁定。
    refresh_script_characters_bridge_adjudication(s, trust_disk_bridge_order=True)
    refresh_story_flow_pages(s, use_llm=False)
    _persist_work_disk_bundle(s)
    return s.state_dict()


@app.post("/api/session/upload")
async def upload_script(
    file: UploadFile = File(...),
    work_name: str = Form(""),
) -> dict:
    if not file.filename or not file.filename.lower().endswith(".txt"):
        raise HTTPException(400, "请上传 .txt 文件")
    raw = await file.read()
    text = ""
    for enc in ("utf-8", "utf-8-sig", "gbk"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text and raw:
        raise HTTPException(400, "无法解码文件，请使用 UTF-8 或 GBK")
    try:
        s = new_session_from_text(text, character_ids=None, skip_narrative_tree=True)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    try:
        s.upload_saved_rel_path = persist_uploaded_script(
            ROOT, s.id, (work_name or "").strip(), file.filename or "script.txt", text
        )
        s.upload_save_error = None
    except OSError as e:
        s.upload_saved_rel_path = None
        s.upload_save_error = str(e)
    # 已配置 DeepSeek 时直接走模型角色推断（含接通对象裁定）；否则本地启发式，增强仍可由 enrich-ai 补全
    apply_script_character_inference(s, use_llm=deepseek_configured())
    apply_narrative_tree_to_session(s, use_llm=False)
    refresh_story_flow_pages(s, use_llm=False)
    finalize_storylines_after_script_load(s, had_disk_snapshot=False)
    if s.upload_saved_rel_path:
        _persist_work_disk_bundle(s)
        try:
            wd_up = work_directory_from_script_rel(ROOT, s.upload_saved_rel_path.strip().replace("\\", "/"))
            ingest_missing_disk_storyline_folders(s, wd_up)
        except ValueError:
            pass
        if not try_auto_select_single_storyline(s):
            try_select_baseline_or_first_storyline(s)
    return s.state_dict()


@app.post("/api/session/{session_id}/enrich-ai")
def enrich_session_ai(session_id: str) -> dict:
    """在已配置 DeepSeek 时，用模型刷新剧情树与角色推断（可能较慢，勿与上传同线程阻塞）。"""
    s = _session(session_id)
    if not deepseek_configured():
        refresh_story_flow_pages(s, use_llm=False)
        out = s.state_dict()
        out["narrative_disk_saved"] = 0
        out["narrative_cache_paths"] = []
        out["narrative_cache_paths_abs"] = []
        out["narrative_cache_save_note"] = "未检测到 DeepSeek 配置，未调用增强也未写缓存。"
        return out
    apply_script_character_inference(s, use_llm=True)
    refresh_story_flow_pages(s, use_llm=True)
    apply_narrative_tree_to_session(s, use_llm=True)
    text = (s.script_source_text or "").strip()
    # 只写当前会话绑定的 uploads 文件，避免「同剧本上传了两份」时一次增强给所有同内容 .txt 各写一份相同 JSON。
    rels: list[str] = []
    if s.upload_saved_rel_path:
        r0 = s.upload_saved_rel_path.strip().replace("\\", "/")
        if r0:
            rels.append(r0)
    elif text:
        matches = find_upload_rel_paths_matching_script(ROOT, text)
        if matches:
            rels.append(matches[0])
    saved = 0
    saved_paths: list[str] = []
    abs_paths: list[str] = []
    save_note: str | None = None
    tree_ok = isinstance(s.narrative_tree, dict) and isinstance((s.narrative_tree or {}).get("tree"), dict)
    if not tree_ok:
        save_note = "剧情树缺少有效 tree，未写入缓存。"
    elif not text:
        save_note = "会话剧本文本为空，未写入缓存。"
    elif not rels:
        save_note = "本会话未绑定 data/uploads 路径（请用「已存剧本 → 打开」或重新上传），未写入缓存。"
    else:
        _persist_work_disk_bundle(s)
        r0 = rels[0]
        try:
            wd0 = work_directory_from_script_rel(ROOT, r0)
            fold0 = resolve_storyline_write_folder(s, wd0)
        except ValueError:
            fold0 = None
        np = narrative_cache_path(ROOT, r0, storyline_folder=fold0) if fold0 else narrative_cache_path(ROOT, r0)
        if np.is_file():
            saved = 1
            saved_paths.append(np.relative_to(ROOT).as_posix())
            abs_paths.append(str(np.resolve()))
        elif not save_note:
            save_note = "剧情树有效但写入磁盘失败（权限或路径）；请查看终端日志中的 narrative cache 警告。"

    out = s.state_dict()
    out["narrative_disk_saved"] = saved
    out["narrative_cache_paths"] = saved_paths
    out["narrative_cache_paths_abs"] = abs_paths
    if save_note and saved == 0:
        out["narrative_cache_save_note"] = save_note
    return out


@app.get("/api/session/{session_id}")
def get_state(session_id: str) -> dict:
    s = get_session(session_id)
    if not s:
        raise HTTPException(404, "会话不存在或已过期（仅内存存储）")
    _repair_storylines_from_disk_if_needed(s)
    return s.state_dict()


class ScriptGenerationPromptBody(BaseModel):
    text: str = ""


@app.get("/api/session/{session_id}/script-generation-prompt")
def get_script_generation_prompt(session_id: str) -> dict:
    from app.generation_prompts import read_script_generation_prompt_text

    s = _session(session_id)
    rel = getattr(s, "upload_saved_rel_path", None)
    rel_s = rel.strip().replace("\\", "/") if isinstance(rel, str) and rel.strip() else None
    text = read_script_generation_prompt_text(ROOT, rel_s)
    return {"ok": True, "text": text, "upload_saved_rel_path": rel_s}


@app.post("/api/session/{session_id}/script-generation-prompt")
def save_script_generation_prompt(session_id: str, body: ScriptGenerationPromptBody) -> dict:
    from app.generation_prompts import write_script_generation_prompt_text

    s = _session(session_id)
    rel = getattr(s, "upload_saved_rel_path", None)
    rel_s = rel.strip().replace("\\", "/") if isinstance(rel, str) and rel.strip() else None
    ok, err = write_script_generation_prompt_text(ROOT, rel_s, body.text)
    if not ok:
        if err == "no_bound_script":
            raise HTTPException(
                400,
                "当前会话未绑定已保存作品目录；请使用「载入剧本」打开 data/uploads 下的存档后再编辑。",
            )
        raise HTTPException(500, err)
    return {"ok": True}


def _session(session_id: str) -> Session:
    s = get_session(session_id)
    if not s:
        raise HTTPException(404, "会话不存在或已过期（仅内存存储）")
    return s


def _allowed_character_ids(s: Session) -> set[str]:
    if s.script_characters:
        return {str(c["id"]) for c in s.script_characters if c.get("id")}
    from app.narrative_engine import load_characters

    pool = load_characters()
    if s.character_ids:
        allow = set(s.character_ids)
        pool = [c for c in pool if c.get("id") in allow]
    return {str(c["id"]) for c in pool if c.get("id")}


class GoBeatBody(BaseModel):
    beat_index: int = 0


@app.post("/api/session/{session_id}/go-beat")
def go_beat(session_id: str, body: GoBeatBody) -> dict:
    """跳转正文段索引（通常为 0；兼容剧情树内部锚点）。"""
    s = _session(session_id)
    total = len(s.beats)
    if total <= 0:
        raise HTTPException(400, "当前无正文")
    n = int(body.beat_index)
    if n < 0 or n >= total:
        raise HTTPException(400, f"正文段索引须在 0～{total - 1} 之间")
    s.beat_index = n
    s.pending_view_chunk_index = 0
    _persist_work_disk_bundle(s)
    return s.state_dict()


class GoPageBody(BaseModel):
    beat_index: int = Field(0, ge=0)
    chunk_index: int = Field(0, ge=0)


@app.post("/api/session/{session_id}/go-page")
def go_page(session_id: str, body: GoPageBody) -> dict:
    """跳转到指定正文段 + 分屏索引（字数上限见 READING_PAGE_CHARS）。"""
    s = _session(session_id)
    total = len(s.beats)
    if total <= 0:
        raise HTTPException(400, "当前无正文")
    bi = int(body.beat_index)
    if bi < 0 or bi >= total:
        raise HTTPException(400, f"正文段索引须在 0～{total - 1} 之间")
    s.beat_index = bi
    s.pending_view_chunk_index = int(body.chunk_index)
    _persist_work_disk_bundle(s)
    return s.state_dict()


@app.post("/api/session/{session_id}/next")
def next_beat(session_id: str) -> dict:
    s = _session(session_id)
    if s.beat_index >= len(s.beats) - 1:
        if s.beat_index == len(s.beats) - 1:
            s.beat_index = len(s.beats)
        _persist_work_disk_bundle(s)
        return s.state_dict()
    s.beat_index += 1
    on_session_beat_advanced(s)
    _persist_work_disk_bundle(s)
    return s.state_dict()


@app.post("/api/session/{session_id}/prev")
def prev_beat(session_id: str) -> dict:
    """在多段正文结构中回退上一段（单段正文时通常不可用）。"""
    s = _session(session_id)
    total = len(s.beats)
    if total == 0:
        return s.state_dict()
    if s.beat_index >= total:
        s.beat_index = total - 1
        _persist_work_disk_bundle(s)
        return s.state_dict()
    if s.beat_index <= 0:
        raise HTTPException(400, "已在正文开头，无法继续回退。")
    s.beat_index -= 1
    _persist_work_disk_bundle(s)
    return s.state_dict()


class ReadContextAnchorBody(BaseModel):
    """与阅读页 buildReadSpotAnchor 一致：靠前后文在当前屏正文中搜索定位，避免仅依赖易变的数字偏移。"""

    before: str = ""
    after: str = ""
    o_fallback: int = Field(default=0, ge=0)
    view_chunk: int | None = Field(default=None, ge=0)


class MessageBody(BaseModel):
    text: str = ""
    character_id: str | None = None
    viewport_chunk_index: int | None = Field(
        default=None,
        description="当前分屏索引（与左侧第 n/m 屏一致）；对白「已亲历」只含已展示在屏幕上的正文及之前，不含未展示的分页。",
    )
    viewport_char_offset: int | None = Field(
        default=None,
        ge=0,
        description="可选：阅读页正文内插入点字符偏移（与当前屏 #beat-body 内竖标一致）；并稿时界定符优先插在该坐标。",
    )
    read_context_anchor: ReadContextAnchorBody | None = Field(
        default=None,
        description="可选：插入点前后原文上下文，用于日后在阅读页内搜索定位（优先于纯数字偏移）。",
    )


class ChannelUndoFromTurnBody(BaseModel):
    """从指定轮次截断信道：二选一；均省略时与「仅撤最后一轮」不同，须明确参数。"""

    turn_id: str | None = None
    from_round_1based: int | None = Field(default=None, ge=1)


class ChannelUndoFromTurnsBody(BaseModel):
    """勾选多轮后：服务端取最早出现的观众行下标，截断至末尾。"""

    turn_ids: list[str] = Field(default_factory=list, max_length=64)


class CharacterBody(BaseModel):
    character_id: str = ""


@app.post("/api/session/{session_id}/characters/reanalyze-bridge")
def characters_reanalyze_bridge_endpoint(session_id: str) -> dict:
    """丢弃已缓存的接通对象裁定结果并重新调用 DeepSeek（剧本或角色表变更后使用）。人物扩展功能可由此强制刷新。"""
    s = _session(session_id)
    m = dict(s.character_inference or {})
    m.pop("bridge_keep_ids", None)
    m.pop("bridge_adj_script_sha256", None)
    s.character_inference = m
    refresh_script_characters_bridge_adjudication(s)
    _persist_work_disk_bundle(s)
    return s.state_dict()


class TrustSetBody(BaseModel):
    """信任度五档：1=完全不信任 … 5=完全信任。"""

    trust_level: int = Field(default=3, ge=1, le=5)


class CreatorBranchBody(BaseModel):
    name: str = Field(default="", max_length=120)
    premise: str = ""
    conflict: str = ""
    direction: str = ""
    required_seed_directions: list[str] = Field(default_factory=list)
    entry_point_beat: int | None = None


class StorylineCreateBody(BaseModel):
    name: str = Field(default="", max_length=80)
    allow_parallel: bool = Field(
        default=False,
        description="已有改写故事线时须为 true 才允许再建一条平行周目（原作对照线不计入）",
    )
    copy_script_from_active: bool = Field(
        default=False,
        description="为 true 时从当前活动线子目录复制成稿（含已改 script 与缓存）；否则从「原故事线」模板复制",
    )


class StorylineSelectBody(BaseModel):
    storyline_id: str = Field(default="", description="故事线 id（见 state.storylines）")


class StorylineCloseBody(BaseModel):
    """对单条故事线定稿：写该线长篇终稿并刷新该线的调查笔记与线索流程；不影响其他平行线。"""

    storyline_id: str = Field(
        default="",
        description="目标故事线 id；留空则对当前活动线定稿",
    )


class PlotCommitmentBody(BaseModel):
    text: str = Field(default="", max_length=2000)
    character_id: str = Field(default="", description="空则使用当前接通角色")


class RevisionAnchorBody(BaseModel):
    """clear=true：取消显式锚点。否则若提供 beat_index 则固定到该段；若均不提供则把当前阅读位置写入为显式锚点。"""

    clear: bool = False
    beat_index: int | None = None


class PlotReviseAftBody(BaseModel):
    """anchor_beat_index：该段及以前锁定；不传则用 revision_anchor_effective（见 state）。"""

    anchor_beat_index: int | None = None


def _require_active_storyline_for_plot(s: Session) -> None:
    if not get_active_storyline_id(s):
        raise HTTPException(400, "请先新建并选中一条故事线。")


@app.post("/api/session/{session_id}/storylines")
def storylines_create_endpoint(session_id: str, body: StorylineCreateBody) -> dict:
    """新建一条故事线并切换为当前线（从正文起点开始，清空本线对话与信任等）。"""
    s = _session(session_id)
    try:
        create_storyline(
            s,
            body.name or "",
            allow_parallel=bool(body.allow_parallel),
            copy_script_from_active=bool(body.copy_script_from_active),
        )
    except (TypeError, ValueError) as e:
        raise HTTPException(400, str(e)) from e
    notice = _pop_storyline_merge_notice(s)
    _persist_work_disk_bundle(s)
    out = s.state_dict()
    if notice:
        out["storyline_merge_on_select"] = notice
    return out


@app.post("/api/session/{session_id}/storylines/select")
def storylines_select_endpoint(session_id: str, body: StorylineSelectBody) -> dict:
    s = _session(session_id)
    lid = (body.storyline_id or "").strip()
    if not lid:
        raise HTTPException(400, "缺少 storyline_id")
    try:
        select_storyline(s, lid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    notice = _pop_storyline_merge_notice(s)
    _persist_work_disk_bundle(s)
    out = s.state_dict()
    if notice:
        out["storyline_merge_on_select"] = notice
    return out


@app.post("/api/session/{session_id}/storylines/merge-dialogue")
def storylines_merge_dialogue_endpoint(session_id: str) -> dict:
    """将本线未并稿信道一次性写入左侧成稿（从观众首次开口处起改，不必先点「定稿」）。"""
    s = _session(session_id)
    if not get_active_storyline_id(s):
        raise HTTPException(400, "请先新建并选中一条故事线")
    if is_active_storyline_baseline(s):
        raise HTTPException(400, "「原作（对照）」不可并稿改写，请切换到改写故事线。")
    r = merge_pending_storyline_transcript_into_script(s)
    if r.get("ok") and not r.get("skipped"):
        cur = get_active_storyline_id(s)
        if cur:
            flush_storyline_session_to_disk_folder(s, cur)
    _persist_work_disk_bundle(s)
    return {**s.state_dict(), "storyline_merge_dialogue": r}


@app.post("/api/session/{session_id}/storylines/undo-merge-dialogue")
def storylines_undo_merge_dialogue_endpoint(session_id: str) -> dict:
    """撤销上一次成功的「信道并稿」：恢复该线成稿、并入游标与未落笔约定等快照（不删除信道记录）。"""
    s = _session(session_id)
    if not get_active_storyline_id(s):
        raise HTTPException(400, "请先新建并选中一条故事线")
    if is_active_storyline_baseline(s):
        raise HTTPException(400, "「原作（对照）」无并稿撤销。")
    r = undo_last_storyline_merge_to_script(s)
    if not r.get("ok"):
        raise HTTPException(400, str(r.get("error") or "撤销失败"))
    cur = get_active_storyline_id(s)
    if cur:
        flush_storyline_session_to_disk_folder(s, cur)
    _persist_work_disk_bundle(s)
    return {**s.state_dict(), "storyline_merge_undo": r}


@app.post("/api/session/{session_id}/channel/undo-last-turn")
def channel_undo_last_turn_endpoint(session_id: str) -> dict:
    """撤回信道最后一轮观众发言与角色回复（未删左侧成稿）。"""
    s = _session(session_id)
    if not get_active_storyline_id(s):
        raise HTTPException(400, "请先新建并选中一条故事线")
    if is_active_storyline_baseline(s):
        raise HTTPException(400, "「原作（对照）」不可撤回信道。")
    r = undo_last_channel_exchange(s)
    if not r.get("ok"):
        raise HTTPException(400, str(r.get("error") or "撤回失败"))
    cur = get_active_storyline_id(s)
    if cur:
        flush_storyline_session_to_disk_folder(s, cur)
    _persist_work_disk_bundle(s)
    return {**s.state_dict(), "channel_undo_last_turn": r}


@app.post("/api/session/{session_id}/channel/undo-from-turn")
def channel_undo_from_turn_endpoint(session_id: str, body: ChannelUndoFromTurnBody = Body(default_factory=ChannelUndoFromTurnBody)) -> dict:
    """从某条观众消息（turn_id）或从第 N 轮（1 起算）起截断信道，移除该处及之后的记录（左侧成稿不自动回退）。"""
    s = _session(session_id)
    if not get_active_storyline_id(s):
        raise HTTPException(400, "请先新建并选中一条故事线")
    if is_active_storyline_baseline(s):
        raise HTTPException(400, "「原作（对照）」不可撤回信道。")
    tid = (body.turn_id or "").strip() or None
    rnum = body.from_round_1based
    if not tid and rnum is None:
        raise HTTPException(400, "请在请求体中提供 turn_id 或 from_round_1based。")
    r = undo_channel_exchange_from_turn(s, turn_id=tid, from_round_1based=rnum)
    if not r.get("ok"):
        raise HTTPException(400, str(r.get("error") or "撤回失败"))
    cur = get_active_storyline_id(s)
    if cur:
        flush_storyline_session_to_disk_folder(s, cur)
    _persist_work_disk_bundle(s)
    return {**s.state_dict(), "channel_undo_from_turn": r}


@app.post("/api/session/{session_id}/channel/undo-from-turns")
def channel_undo_from_turns_endpoint(
    session_id: str, body: ChannelUndoFromTurnsBody = Body(default_factory=ChannelUndoFromTurnsBody)
) -> dict:
    """按多枚 turn_id 批量撤回：从勾选轮次中最早的一条起删至 transcript 末尾（左侧成稿不自动回退）。"""
    s = _session(session_id)
    if not get_active_storyline_id(s):
        raise HTTPException(400, "请先新建并选中一条故事线")
    if is_active_storyline_baseline(s):
        raise HTTPException(400, "「原作（对照）」不可撤回信道。")
    ids = [str(x).strip() for x in (body.turn_ids or []) if str(x).strip()]
    if not ids:
        raise HTTPException(400, "turn_ids 不能为空。")
    if len(ids) > 64:
        raise HTTPException(400, "单次最多 64 个 turn_id。")
    r = undo_channel_exchange_from_turn_ids(s, ids)
    if not r.get("ok"):
        raise HTTPException(400, str(r.get("error") or "撤回失败"))
    cur = get_active_storyline_id(s)
    if cur:
        flush_storyline_session_to_disk_folder(s, cur)
    _persist_work_disk_bundle(s)
    return {**s.state_dict(), "channel_undo_from_turns": r}


@app.post("/api/session/{session_id}/storylines/close-arc")
def storylines_close_arc_endpoint(
    session_id: str, body: StorylineCloseBody = Body(default_factory=StorylineCloseBody)
) -> dict:
    """对指定的一条故事线定稿收束：可选 DeepSeek 生成长篇终稿、写入该线目录与左侧展示，并刷新该线调查笔记与线索流程。"""
    s = _session(session_id)
    lid = (body.storyline_id or "").strip()
    if not get_active_storyline_id(s) and not lid:
        raise HTTPException(400, "请先在列表中选中一条故事线，或在请求体中指定 storyline_id")
    result = close_storyline_arc_for_storyline(s, lid if lid else None)
    if not result.get("ok"):
        raise HTTPException(400, str(result.get("error") or "定稿失败"))
    _persist_work_disk_bundle(s)
    return {**s.state_dict(), "storyline_close": result}


@app.delete("/api/session/{session_id}/storylines/{line_id}")
def storylines_delete_endpoint(session_id: str, line_id: str) -> dict:
    """删除一条故事线及其存档数据；若删的是当前线则自动切到另一条或清空。"""
    s = _session(session_id)
    lid = (line_id or "").strip()
    if not lid:
        raise HTTPException(400, "缺少故事线 id")
    try:
        delete_storyline(s, lid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    _persist_work_disk_bundle(s)
    return s.state_dict()


@app.post("/api/session/{session_id}/plot-commitments")
def plot_commitment_add_endpoint(session_id: str, body: PlotCommitmentBody) -> dict:
    """记入一条「未落笔约定」，供后续对白与锚点后修订使用。"""
    s = _session(session_id)
    _require_active_storyline_for_plot(s)
    cid = (body.character_id or "").strip() or None
    try:
        row = add_commitment(s, body.text or "", cid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    _persist_work_disk_bundle(s)
    return {**s.state_dict(), "plot_commitment_added": row}


@app.post("/api/session/{session_id}/plot-commitments/suggest")
def plot_commitment_suggest_endpoint(session_id: str) -> dict:
    """由最近对话摘要一条可保存的约定（需 DeepSeek）。"""
    s = _session(session_id)
    _require_active_storyline_for_plot(s)
    r = suggest_commitment_text(s)
    return {**s.state_dict(), "plot_commitment_suggest": r}


@app.delete("/api/session/{session_id}/plot-commitments/{pc_id}")
def plot_commitment_delete_endpoint(session_id: str, pc_id: str) -> dict:
    s = _session(session_id)
    _require_active_storyline_for_plot(s)
    pid = (pc_id or "").strip()
    if not delete_commitment(s, pid):
        raise HTTPException(404, "约定不存在")
    _persist_work_disk_bundle(s)
    return s.state_dict()


@app.post("/api/session/{session_id}/revision-anchor")
def revision_anchor_set_endpoint(
    session_id: str, body: RevisionAnchorBody = Body(default_factory=RevisionAnchorBody)
) -> dict:
    """设置或清除「修订锚点」：锚点及以前锁定，锚点之后为可重写成稿区。"""
    s = _session(session_id)
    _require_active_storyline_for_plot(s)
    b = body or RevisionAnchorBody()
    try:
        if b.clear:
            set_revision_anchor(s, None)
        elif b.beat_index is not None:
            set_revision_anchor(s, int(b.beat_index))
        else:
            set_revision_anchor(s, int(s.beat_index))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    _persist_work_disk_bundle(s)
    return {**s.state_dict(), "revision_anchor_effective": get_revision_anchor_or_current(s)}


@app.post("/api/session/{session_id}/plot-revise-aft")
def plot_revise_aft_endpoint(
    session_id: str, body: PlotReviseAftBody = Body(default_factory=PlotReviseAftBody)
) -> dict:
    """按锚点用 DeepSeek 重写后文，并标记未落笔约定为已落实。"""
    s = _session(session_id)
    _require_active_storyline_for_plot(s)
    b = body or PlotReviseAftBody()
    anchor = b.anchor_beat_index
    result = revise_script_after_anchor(s, anchor)
    if not result.get("ok"):
        raise HTTPException(400, str(result.get("error") or "修订失败"))
    _persist_work_disk_bundle(s)
    return {**s.state_dict(), "plot_revise_aft": result}


@app.post("/api/session/{session_id}/dialogue-sync-script-tree")
def dialogue_sync_script_tree_endpoint(
    session_id: str, body: PlotReviseAftBody = Body(default_factory=PlotReviseAftBody)
) -> dict:
    """在锚点后修订流程中额外注入本线信道对话摘录，使成稿与对话一致，并重算剧情树。"""
    s = _session(session_id)
    _require_active_storyline_for_plot(s)
    b = body or PlotReviseAftBody()
    result = sync_dialogue_to_script_and_tree(s, b.anchor_beat_index)
    if not result.get("ok"):
        raise HTTPException(400, str(result.get("error") or "同步失败"))
    _persist_work_disk_bundle(s)
    return {**s.state_dict(), "dialogue_sync_script_tree": result}


@app.post("/api/session/{session_id}/trust-set")
def trust_set_manual(session_id: str, body: TrustSetBody) -> dict:
    """本地演示：将当前对话对象的信任度设为指定档位（1–5）。"""
    s = _session(session_id)
    resolved = resolve_char_dict_for_trust(s)
    if not resolved:
        raise HTTPException(400, "当前无可用的对话对象")
    cid_key, ch = resolved
    s.selected_character_id = cid_key
    lv = int(body.trust_level)
    s.trust_turn_seq += 1
    set_trust_level_absolute(
        s,
        cid_key,
        ch,
        lv,
        reason="演示：用户手动设定信任度档位",
        seq=s.trust_turn_seq,
    )
    _persist_work_disk_bundle(s)
    return s.state_dict()


@app.post("/api/session/{session_id}/message")
def send_message(session_id: str, body: MessageBody) -> dict:
    s = _session(session_id)
    text = body.text or ""
    if body.character_id:
        cid = str(body.character_id)
        allowed = _allowed_character_ids(s)
        if cid not in allowed:
            raise HTTPException(400, "无效的对话对象")
        s.selected_character_id = cid
    anchor_payload = body.read_context_anchor.model_dump(exclude_none=True) if body.read_context_anchor else None
    result = process_message(
        s,
        str(text),
        body.viewport_chunk_index,
        body.viewport_char_offset,
        read_context_anchor=anchor_payload,
    )
    if not result.get("ok"):
        return {**s.state_dict(), "last_send": result}
    _persist_work_disk_bundle(s)
    return {**s.state_dict(), "last_send": result}


@app.post("/api/session/{session_id}/character")
def set_character(session_id: str, body: CharacterBody) -> dict:
    s = _session(session_id)
    if body.character_id:
        cid = str(body.character_id)
        allowed = _allowed_character_ids(s)
        if cid not in allowed:
            raise HTTPException(400, "无效的对话对象")
        s.selected_character_id = cid
    _persist_work_disk_bundle(s)
    return s.state_dict()


@app.post("/api/session/{session_id}/creator-branches")
def creator_branch_create(session_id: str, body: CreatorBranchBody) -> dict:
    """创作者新增支线（默认未激活）；不与 AI 自动开线混用。"""
    s = _session(session_id)
    if not isinstance(s.narrative_state, dict):
        s.narrative_state = {}
    row = create_creator_branch(
        s.narrative_state,
        name=body.name or "未命名支线",
        premise=body.premise,
        conflict=body.conflict,
        direction=body.direction,
        required_seed_directions=body.required_seed_directions,
        entry_point_beat=body.entry_point_beat,
    )
    _persist_work_disk_bundle(s)
    return {**s.state_dict(), "creator_branch_created": row}


@app.post("/api/session/{session_id}/creator-branches/{branch_id}/activate")
def creator_branch_activate(session_id: str, branch_id: str) -> dict:
    """将一条支线标为当前活跃线（其余置为 inactive）。"""
    s = _session(session_id)
    if not isinstance(s.narrative_state, dict):
        s.narrative_state = {}
    br = find_branch(s.narrative_state, branch_id)
    if not br:
        raise HTTPException(404, "支线不存在")
    set_active_creator_branch(s.narrative_state, branch_id)
    _persist_work_disk_bundle(s)
    return s.state_dict()


# 便于调试：列出会话数量
@app.get("/api/debug/sessions")
def debug_sessions() -> dict:
    return {"count": len(STORE), "ids": list(STORE.keys())}


# 静态资源最后挂载，避免与 /api 路由冲突（约定）
static_dir = ROOT / "static"
if static_dir.is_dir():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
