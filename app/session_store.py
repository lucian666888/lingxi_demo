from __future__ import annotations

import copy
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.parser import Beat, parse_script
from app.reading_settings import reading_page_chars
from app.narrative_engine import (
    build_accumulated_story,
    build_channel_runtime_constraint_block,
    build_character_reply,
    character_runtime_mood_for_prompt,
    effective_channel_interaction_mode,
    ensure_runtime_character_row,
    explain_pipeline,
    format_recent_channel_transcript_for_prompt,
    load_characters,
    render_beat_body,
    truncated_established_beat_body,
)
from app.moderation import find_violation
from app.creator_branches import find_branch, list_branch_entry_candidates
from app.dialogue_profile import (
    format_dialogue_posture_block,
    get_dialogue_profile,
    silent_scale_fallback_line,
)
from app.deepseek_settings_store import effective_llm_max_tokens_and_temperature
from app.llm_deepseek import (
    build_system_prompt,
    build_user_prompt,
    call_deepseek_chat_with_creator_constraints,
    call_mature_seed_event_narrative,
    deepseek_configured,
    parse_llm_json,
)
from app.plot_commitments import format_commitments_for_dialogue, plot_meta_for_state_dict
from app.seed_pool import (
    add_seed_to_pool,
    bump_seed_readiness_for_activation,
    ensure_seed_pool,
    ferment_seeds,
    format_seeds_for_prompt,
    get_ready_seeds,
    mark_seeds_harvested,
    normalize_seed_from_llm,
    seeds_for_character,
)
from app.trust_levels import trust_label
from app.trust_narrative_tone import trust_level_from_state
from app.trust_state import (
    apply_trust_level_delta,
    ensure_trust_state,
    infer_rule_trust_level_delta,
    parse_delayed_block,
    parse_llm_trust_level_delta,
    store_delayed_verification,
    sync_audience_trusted_from_selection,
    trust_snapshot,
)
from app.script_inference import heuristic_characters_fallback, infer_characters_from_script


def _infer_advances_plot_rules(reply: str | None) -> bool:
    """本地规则路径：无括号动作且对白极短时视为「未落实行动」。"""
    r = (reply or "").strip()
    if not r:
        return False
    if "（" in r or "(" in r:
        return True
    return len(r) >= 60


from app.narrative_tree_infer import apply_narrative_tree_to_session, heuristic_tree_payload
from app.storylines import (
    chat_gate_message,
    persist_active_storyline_to_vault,
    rehydrate_session_from_active_storyline_vault,
    storylines_meta_for_state_dict,
    storyline_arc_is_open,
    try_auto_select_single_storyline,
)
from app.knowledge_state import (
    build_story_bible_excerpt,
    ensure_character_knowledge,
    format_character_knowledge_for_prompt,
    seed_knowledge_for_script_characters,
    settle_character_knowledge_after_beat,
)


def resync_channel_turn_seq_from_transcript(session: Session) -> None:
    """从已有 transcript 的 turn_id 恢复 channel_turn_seq，避免载入存档后新轮次与旧 id 冲突。"""
    mx = 0
    for t in getattr(session, "transcript", None) or []:
        if not isinstance(t, dict):
            continue
        tid = t.get("turn_id")
        if tid is None:
            continue
        try:
            mx = max(mx, int(tid))
        except (TypeError, ValueError):
            continue
    try:
        cur = int(getattr(session, "channel_turn_seq", 0) or 0)
    except (TypeError, ValueError):
        cur = 0
    session.channel_turn_seq = max(cur, mx)


def get_char_dict(session: Session, cid: str) -> dict[str, Any] | None:
    cid = str(cid).strip()
    if not cid:
        return None
    if session.script_characters:
        for c in session.script_characters:
            if not isinstance(c, dict):
                continue
            if str(c.get("id", "")).strip() == cid:
                return c
    pool = {str(c.get("id", "")).strip(): c for c in load_characters() if c.get("id")}
    return pool.get(cid)


def resolve_char_dict_for_trust(session: Session) -> tuple[str, dict[str, Any]] | None:
    """
    当前接通对象对应的角色卡（用于信任度 UI / trust-set）。
    与 state 里展示的 characters 一致，避免因 id 空白字符等导致匹配失败。
    未显式选择时与会话发消息路径一致：用工单人物列表中的第一位（避免 UI 已默认选中但 trust-set 报「无可用的对话对象」）。
    """
    cid = str(session.selected_character_id or "").strip()
    if cid:
        ch = get_char_dict(session, cid)
        if ch:
            key = str(ch.get("id", "")).strip() or cid
            return key, ch
    if session.script_characters:
        for c in session.script_characters:
            if not isinstance(c, dict):
                continue
            key = str(c.get("id", "")).strip()
            if key:
                return key, c
    return None


def knowledge_state_preview_for_api(session: Session) -> dict[str, Any] | None:
    """当前接通角色的认知桶摘要（供前端/调试；体量控制在会话 JSON 内）。"""
    cid = str(session.selected_character_id or "")
    if not cid:
        return None
    ns = session.narrative_state if isinstance(session.narrative_state, dict) else {}
    kbc = ns.get("knowledge_by_character")
    if not isinstance(kbc, dict):
        return None
    row = kbc.get(cid)
    return copy.deepcopy(row) if isinstance(row, dict) else None


def has_audience_dialogue(session: Session) -> bool:
    """是否已向角色发送过至少一条有内容的观众（信道）消息。"""
    for t in session.transcript:
        if not isinstance(t, dict):
            continue
        if t.get("role") != "audience":
            continue
        if str(t.get("content", "")).strip():
            return True
    return False


def narrative_tree_for_api(session: Session) -> dict[str, Any] | None:
    """API 返回用：无观众对话时只给正文递进单链，不展示分支转折点与对话支线。"""
    nt = session.narrative_tree
    if not isinstance(nt, dict):
        return None
    if has_audience_dialogue(session):
        return copy.deepcopy(nt)
    h = heuristic_tree_payload(session.beats)
    return {"tree": h["tree"], "branch_points": [], "dynamic_branches": []}


def narrative_tree_meta_for_api(session: Session) -> dict[str, Any]:
    m = copy.deepcopy(session.narrative_tree_meta) if isinstance(session.narrative_tree_meta, dict) else {}
    if not has_audience_dialogue(session):
        m["display"] = "main_path_only"
        m["display_hint"] = (
            "尚未通过信道发送过观众消息：剧情树为单向递进；发送后才会合并分支与对话支线。"
        )
    else:
        m["display"] = "full"
        m.pop("display_hint", None)
    return m


@dataclass
class Session:
    id: str
    beats: list[Beat]
    beat_index: int = 0
    audience_trusted: bool | None = None
    selected_character_id: str = "lin_zhou"
    transcript: list[dict[str, Any]] = field(default_factory=list)
    character_ids: list[str] | None = None
    last_engine: str | None = None
    """上传剧本解析出的完整角色卡（含 local_memory）；与 character_ids 互斥使用。"""
    script_characters: list[dict[str, Any]] | None = None
    character_inference: dict[str, Any] | None = None
    """完整剧本文本：供角色推断、剧情树生成（索引与上传均保留）。"""
    script_source_text: str | None = None
    narrative_tree: dict[str, Any] | None = None
    narrative_tree_meta: dict[str, Any] | None = None
    """上传剧本写入 data/uploads/ 的相对路径（仅上传入口）。"""
    upload_saved_rel_path: str | None = None
    upload_save_error: str | None = None
    """按角色 id 存储：信任度档位（1–5）与 history。"""
    trust_by_character: dict[str, Any] = field(default_factory=dict)
    """内心状态、待呈现种子等（由模型或规则写入）。"""
    narrative_state: dict[str, Any] = field(default_factory=dict)
    trust_turn_seq: int = 0
    channel_turn_seq: int = 0
    trust_delayed: dict[str, Any] | None = None
    pending_view_chunk_index: int | None = None  # go-page 后一次性返回 view_chunk_index

    def state_dict(self) -> dict[str, Any]:
        persist_active_storyline_to_vault(self)
        if self.script_characters:
            chars = list(self.script_characters)
        elif self.character_ids is not None:
            chars = load_characters()
            if self.character_ids:
                allow = set(self.character_ids)
                chars = [c for c in chars if c.get("id") in allow]
            else:
                chars = []
        else:
            # character_ids 为 None：仅上传新建会话应如此；未写入 script_characters 时不应展示全库预设（避免误以为解析成功）
            chars = []
        total = len(self.beats)
        ended = self.beat_index >= total
        current = None
        resolved_trust = resolve_char_dict_for_trust(self)
        cid_trust = resolved_trust[0] if resolved_trust else ""
        ch_trust = resolved_trust[1] if resolved_trust else None
        if not ch_trust and chars:
            sid = str(self.selected_character_id or "").strip()
            for c in chars:
                if isinstance(c, dict) and str(c.get("id", "")).strip() == sid:
                    ch_trust = c
                    cid_trust = str(c.get("id", "")).strip() or sid
                    break
        if ch_trust and cid_trust:
            sync_audience_trusted_from_selection(self, cid_trust, ch_trust)
        if not ended:
            b = self.beats[self.beat_index]
            from app.story_expansion import merge_beat_display_with_overlay

            merged_body, overlay_meta = merge_beat_display_with_overlay(self, b)
            current = {
                "index": b.index,
                "title": b.title,
                "body": merged_body,
                "body_raw": b.body,
                "body_overlay": overlay_meta if overlay_meta.get("active") else None,
            }
        out: dict[str, Any] = {
            "session_id": self.id,
            "beat_index": self.beat_index,
            "total_beats": total,
            "ended": ended,
            "current_beat": current,
            "flags": {"audience_trusted": self.audience_trusted},
            "characters": chars,
            "selected_character_id": self.selected_character_id,
            "transcript": list(self.transcript),
            "deepseek_configured": deepseek_configured(),
            "last_engine": self.last_engine,
            "character_inference": self.character_inference,
            "narrative_tree": narrative_tree_for_api(self),
            "narrative_tree_meta": narrative_tree_meta_for_api(self),
            "upload_saved_rel_path": self.upload_saved_rel_path,
            "upload_save_error": self.upload_save_error,
            "trust_state": trust_snapshot(self, cid_trust, ch_trust) if ch_trust and cid_trust else None,
            "narrative_state": dict(self.narrative_state) if isinstance(self.narrative_state, dict) else {},
            "knowledge_state": knowledge_state_preview_for_api(self),
            "reading_page_chars": reading_page_chars(),
        }
        out.update(storylines_meta_for_state_dict(self))
        out.update(plot_meta_for_state_dict(self))
        vc = getattr(self, "pending_view_chunk_index", None)
        if vc is not None:
            try:
                out["view_chunk_index"] = max(0, int(vc))
            except (TypeError, ValueError):
                out["view_chunk_index"] = 0
            self.pending_view_chunk_index = None
        else:
            out["view_chunk_index"] = None
        return out


STORE: dict[str, Session] = {}


def reload_session_script_from_text(session: Session, text: str) -> None:
    """
    从某一故事线目录的 script.txt 内容重建正文分段（beats，通常为一段），用于切换故事线或多套平行剧本副本。
    """
    raw = (text or "").strip()
    if not raw:
        return
    session.script_source_text = raw
    session.beats = parse_script(raw)
    total = len(session.beats)
    try:
        bi = int(getattr(session, "beat_index", 0) or 0)
    except (TypeError, ValueError):
        bi = 0
    if bi > total:
        session.beat_index = total
    elif bi < 0:
        session.beat_index = 0


def new_session_from_text(
    text: str,
    character_ids: list[str] | None = None,
    *,
    skip_narrative_tree: bool = False,
) -> Session:
    beats = parse_script(text)
    sid = uuid.uuid4().hex[:12]
    s = Session(id=sid, beats=beats, character_ids=character_ids, script_source_text=text)
    if character_ids:
        if s.selected_character_id not in character_ids:
            s.selected_character_id = character_ids[0]
    STORE[sid] = s
    if not skip_narrative_tree:
        apply_narrative_tree_to_session(s)
        from app.story_flow_pages import refresh_story_flow_pages

        refresh_story_flow_pages(s, use_llm=False)
        from app.storylines import finalize_storylines_after_script_load

        finalize_storylines_after_script_load(s, had_disk_snapshot=False)
    return s


def apply_script_character_inference(session: Session, *, use_llm: bool = True) -> None:
    """
    上传剧本后：推断可对话角色与人设本地记忆（仅由 upload 路由调用）。
    use_llm=False 时跳过 DeepSeek，仅本地启发式，用于上传接口快速首响。
    """
    text = (session.script_source_text or "").strip()
    if not text and session.beats:
        text = "\n\n---\n\n".join(f"## {b.title}\n\n{b.body}" for b in session.beats)
    chars, meta = infer_characters_from_script(text, session.beats, use_llm=use_llm)
    if not chars:
        chars = heuristic_characters_fallback(text or "\n")
        prev_note = ""
        if isinstance(meta, dict):
            prev_note = str(meta.get("note") or "").strip()
        meta = {
            "source": "heuristic",
            "note": (prev_note + " " if prev_note else "") + "推断结果为空，已强制本地抽取。",
        }
    session.script_characters = chars
    session.character_inference = meta
    dcid = meta.get("default_character_id")
    if isinstance(dcid, str) and any(c.get("id") == dcid for c in chars):
        session.selected_character_id = dcid
    else:
        session.selected_character_id = str(chars[0].get("id") or "u0")

    seed_knowledge_for_script_characters(session)


def refresh_script_characters_bridge_adjudication(
    session: Session, *, trust_disk_bridge_order: bool = False
) -> None:
    """
    从磁盘恢复旧 characters.json 或切换故事线子目录后：
    - 始终按 name 契约过滤（去掉衣柜/固执等误标，无需 DeepSeek）；
    - trust_disk_bridge_order=True（打开已存剧本、切换故事线且人物来自 data 下 JSON）时：
      仅按磁盘 meta 中的 bridge_keep_ids + 剧本 SHA 重排接通顺序，**不调用** DeepSeek；
    - 否则若已配置 DeepSeek，再对过滤后的列表做一次「接通对象」模型裁定（不重跑全文角色推断）。
    """
    from app.llm_deepseek import deepseek_configured
    from app.script_inference import (
        _bridge_targets_order_from_disk_cache,
        _maybe_adjudicate_bridge_targets_with_llm,
        filter_bridge_character_rows,
        heuristic_characters_fallback,
    )

    chars = getattr(session, "script_characters", None) or []
    if not chars:
        return
    text = (getattr(session, "script_source_text", None) or "").strip()
    if not text and session.beats:
        text = "\n\n---\n\n".join(f"## {b.title}\n\n{b.body}" for b in session.beats)
    if not text:
        return

    filtered = filter_bridge_character_rows(chars)
    if not filtered:
        filtered = heuristic_characters_fallback(text)
    session.script_characters = filtered
    chars = filtered

    base_meta = getattr(session, "character_inference", None)
    meta: dict[str, Any] = dict(base_meta) if isinstance(base_meta, dict) else {}

    if len(chars) == 1 and str(chars[0].get("id") or "") == "narrator":
        nid = str(chars[0].get("id") or "narrator")
        meta["default_character_id"] = nid
        session.selected_character_id = nid
        session.character_inference = meta
        return

    if trust_disk_bridge_order:
        disk_order = _bridge_targets_order_from_disk_cache(text, list(chars), meta)
        updated = disk_order if disk_order is not None else list(chars)
        session.script_characters = updated
        n0 = str(meta.get("note") or "").strip()
        if disk_order is not None:
            meta["note"] = (n0 + "；" if n0 else "") + "接通顺序沿用磁盘 bridge_keep_ids（未调用 DeepSeek）。"
        else:
            meta["note"] = (n0 + "；" if n0 else "") + "磁盘无可用 bridge_keep_ids 或与当前剧本 SHA 不一致，按过滤后列表原序（未调用 DeepSeek）。"
        session.character_inference = meta
        dcid = meta.get("default_character_id")
        allowed = {str(c.get("id")) for c in updated if c.get("id")}
        if isinstance(dcid, str) and dcid in allowed:
            session.selected_character_id = dcid
        elif updated:
            session.selected_character_id = str(updated[0].get("id") or "u0")
            if isinstance(dcid, str) and dcid not in allowed:
                meta["default_character_id"] = session.selected_character_id
        return

    if not deepseek_configured():
        dcid = meta.get("default_character_id")
        allowed = {str(c.get("id")) for c in chars if c.get("id")}
        if isinstance(dcid, str) and dcid in allowed:
            session.selected_character_id = dcid
        else:
            session.selected_character_id = str(chars[0].get("id") or "u0")
        if isinstance(dcid, str) and dcid not in allowed:
            meta["default_character_id"] = session.selected_character_id
        session.character_inference = meta
        return

    updated = _maybe_adjudicate_bridge_targets_with_llm(text, list(chars), meta)
    session.script_characters = updated
    session.character_inference = meta
    dcid = meta.get("default_character_id")
    if isinstance(dcid, str) and any(c.get("id") == dcid for c in updated):
        session.selected_character_id = dcid
    elif updated:
        session.selected_character_id = str(updated[0].get("id") or "u0")


def get_session(sid: str) -> Session | None:
    return STORE.get(sid)


def build_session_state_payload(session: Session) -> dict[str, Any]:
    """写入 session_state.json 的可序列化游玩状态（不含剧情树/角色卡本体，二者单独文件）。"""
    td = session.trust_delayed
    return {
        "beat_index": int(session.beat_index),
        "audience_trusted": session.audience_trusted,
        "selected_character_id": str(session.selected_character_id or ""),
        "transcript": copy.deepcopy(list(session.transcript)),
        "trust_by_character": copy.deepcopy(dict(session.trust_by_character)),
        "narrative_state": copy.deepcopy(dict(session.narrative_state))
        if isinstance(session.narrative_state, dict)
        else {},
        "trust_delayed": copy.deepcopy(dict(td)) if isinstance(td, dict) else None,
        "trust_turn_seq": int(session.trust_turn_seq),
        "channel_turn_seq": int(getattr(session, "channel_turn_seq", 0) or 0),
        "last_engine": session.last_engine,
    }


def apply_upload_session_snapshot(session: Session, state: dict[str, Any]) -> None:
    """从历史 session_state.json 恢复到当前内存会话（须已与 script.txt 解析结果对齐）。"""
    total = len(session.beats)
    try:
        bi = int(state.get("beat_index", 0))
    except (TypeError, ValueError):
        bi = 0
    if bi < 0:
        bi = 0
    if bi > total:
        bi = total
    session.beat_index = bi
    at = state.get("audience_trusted")
    session.audience_trusted = at if at is None or isinstance(at, bool) else None

    sid = str(state.get("selected_character_id") or "").strip()
    if session.script_characters:
        allowed = {str(c.get("id")) for c in session.script_characters if c.get("id")}
        if sid and sid in allowed:
            session.selected_character_id = sid
        elif allowed:
            session.selected_character_id = sorted(allowed)[0]
    elif sid:
        session.selected_character_id = sid

    tr = state.get("transcript")
    session.transcript = copy.deepcopy(tr) if isinstance(tr, list) else []

    tb = state.get("trust_by_character")
    session.trust_by_character = copy.deepcopy(tb) if isinstance(tb, dict) else {}

    ns = state.get("narrative_state")
    session.narrative_state = copy.deepcopy(ns) if isinstance(ns, dict) else {}

    td = state.get("trust_delayed")
    session.trust_delayed = copy.deepcopy(td) if isinstance(td, dict) else None

    try:
        session.trust_turn_seq = int(state.get("trust_turn_seq", 0))
    except (TypeError, ValueError):
        session.trust_turn_seq = 0

    try:
        session.channel_turn_seq = max(0, int(state.get("channel_turn_seq", 0)))
    except (TypeError, ValueError):
        session.channel_turn_seq = 0
    resync_channel_turn_seq_from_transcript(session)

    le = state.get("last_engine")
    session.last_engine = str(le) if isinstance(le, str) else (le if le is None else str(le))

    rehydrate_session_from_active_storyline_vault(session)


def sanitize_read_context_anchor(raw: Any) -> dict[str, Any] | None:
    """客户端传来的插入点上下文：裁剪长度；与前端 resolveReadSpotOffsetFromAnchor 使用同一套键。"""
    if not isinstance(raw, dict):
        return None
    before = str(raw.get("before") or "")[:280]
    after = str(raw.get("after") or "")[:280]
    try:
        ofb = max(0, int(raw.get("o_fallback", 0)))
    except (TypeError, ValueError):
        ofb = 0
    vc_raw = raw.get("view_chunk")
    out_vc: int | None = None
    if vc_raw is not None:
        try:
            out_vc = max(0, int(vc_raw))
        except (TypeError, ValueError):
            out_vc = None
    if not before and not after and ofb == 0 and out_vc is None:
        return None
    out: dict[str, Any] = {"before": before, "after": after, "o_fallback": ofb}
    if out_vc is not None:
        out["view_chunk"] = out_vc
    return out


def process_message(
    session: Session,
    text: str,
    viewport_chunk_index: int | None = None,
    viewport_char_offset: int | None = None,
    *,
    read_context_anchor: dict[str, Any] | None = None,
) -> dict[str, Any]:
    try_auto_select_single_storyline(session)
    gate = chat_gate_message(session)
    if gate:
        return {"ok": False, "error": gate}

    hit = find_violation(text)
    if hit:
        return {
            "ok": False,
            "error": f"内容包含系统违禁词「{hit}」，已拦截。请修改后重发。",
            "violation": hit,
            "pipeline": explain_pipeline(text, hit, None),
        }

    if session.script_characters:
        sc = {str(c.get("id")): c for c in session.script_characters if c.get("id")}
        char = sc.get(session.selected_character_id) or (
            session.script_characters[0] if session.script_characters else None
        )
    else:
        chars = {c["id"]: c for c in load_characters()}
        char = chars.get(session.selected_character_id) or chars.get("lin_zhou")
    if not char:
        return {"ok": False, "error": "未找到角色配置。"}

    beat_title = "（正文）"
    if 0 <= session.beat_index < len(session.beats):
        beat_title = session.beats[session.beat_index].title

    cid = str(session.selected_character_id)
    sync_audience_trusted_from_selection(session, cid, char)
    accumulated = build_accumulated_story(
        session,
        session.beats,
        session.beat_index,
        viewport_chunk_index=viewport_chunk_index,
    )
    accumulated = (
        "【已亲历剧情：截至左侧当前阅读段（含）为止；尚未展示在界面上的后续分段不视为角色已读】\n" + accumulated
    )
    commitments_block = format_commitments_for_dialogue(session, cid)
    channel_tail = format_recent_channel_transcript_for_prompt(session, cid)

    raw_current_for_variant = (
        session.beats[session.beat_index].body
        if 0 <= session.beat_index < len(session.beats)
        else ""
    )
    beat_has_variant = "{{VARIANT:" in (raw_current_for_variant or "")
    audience_trusted_before_msg = session.audience_trusted

    trust_adjust: str | None = None
    engine = "rules"
    reply: str | None = None
    trusted: bool | None = None
    d_trust = 0
    reason = ""
    parsed: dict[str, Any] | None = None

    session.trust_turn_seq += 1
    seq = session.trust_turn_seq

    if deepseek_configured():
        engine = "deepseek"
        st0 = ensure_trust_state(session, cid, char)
        ensure_character_knowledge(session, cid)
        tl0 = trust_level_from_state(st0)
        story_bible = build_story_bible_excerpt(session)
        knowledge_fmt = format_character_knowledge_for_prompt(session, cid)
        if not isinstance(session.narrative_state, dict):
            session.narrative_state = {}
        pool0 = ensure_seed_pool(session.narrative_state)
        posture = get_dialogue_profile(tl0)
        seeds_block = format_seeds_for_prompt(pool0, cid)
        runtime_block = build_channel_runtime_constraint_block(char, session, cid)
        system = build_system_prompt(
            char,
            beat_title,
            accumulated,
            trust_status_line="",
            trust_level=tl0,
            dialogue_posture_block=format_dialogue_posture_block(posture),
            active_seeds_formatted=seeds_block,
            story_bible=story_bible,
            character_knowledge_block=knowledge_fmt,
            storyline_arc_open=storyline_arc_is_open(session),
            plot_commitments_block=commitments_block,
            channel_dialogue_excerpt=channel_tail,
            channel_runtime_block=runtime_block,
        )
        user = build_user_prompt(text)
        _te, _mt = effective_llm_max_tokens_and_temperature("dialogue")
        raw = call_deepseek_chat_with_creator_constraints(
            system, user, session, timeout=60.0, max_tokens=_mt, temperature=_te
        )
        parsed = parse_llm_json(raw) if raw else None
        if isinstance(parsed, dict) and parsed.get("reply"):
            reply = str(parsed.get("reply", "")).strip()
            trust_adjust = str(parsed.get("trust_adjust", "neutral")).strip()
            d_trust = parse_llm_trust_level_delta(parsed)
            reason = str(parsed.get("trust_event") or parsed.get("audience_summary") or "").strip()[:220]
            if not reason:
                reason = "模型判定本回合信任变化"
            apply_trust_level_delta(session, cid, char, d_trust, user_input=text, reason=reason, seq=seq)
            store_delayed_verification(session, cid, parse_delayed_block(parsed))
            if not isinstance(session.narrative_state, dict):
                session.narrative_state = {}
            ns = session.narrative_state
            row_rt = ensure_runtime_character_row(session, cid)
            for k in ("character_mood", "character_stance"):
                v = parsed.get(k)
                if isinstance(v, str) and v.strip():
                    row_rt[k] = v.strip()[:200]
            hint = parsed.get("inner_monologue_hint") or parsed.get("trust_narrative_hint")
            if isinstance(hint, str) and hint.strip():
                seeds = ns.setdefault("pending_seeds", [])
                if isinstance(seeds, list):
                    seeds.append({"beat": session.beat_index, "hint": hint.strip()[:180]})
                    ns["pending_seeds"] = seeds[-8:]
            trusted = session.audience_trusted
        else:
            engine = "rules"
            parsed = None

    if reply is None:
        engine = "rules"
        d_trust, reason = infer_rule_trust_level_delta(text, char)
        apply_trust_level_delta(session, cid, char, d_trust, user_input=text, reason=reason, seq=seq)
        raw_t = (text or "").strip()
        if any(
            w in raw_t
            for w in ("危险", "有问题", "别去", "别信", "小心他", "不对劲", "陷阱", "别进去", "别靠近")
        ):
            store_delayed_verification(
                session,
                cid,
                {
                    "delta_if_verified": 10,
                    "delta_if_falsified": -6,
                    "one_line_claim": "观众作出待剧情印证的预警/判断",
                },
            )
        st = ensure_trust_state(session, cid, char)
        trusted = session.audience_trusted
        cc_inline = commitments_block.replace("\n", " ").strip()[:500] if commitments_block else ""
        reply = build_character_reply(
            char, bool(trusted), text, trust_level=int(st["trust_level"]), channel_commitments=cc_inline,
            channel_interaction_mode=effective_channel_interaction_mode(char, session, cid),
        )
        trust_adjust = "increase" if d_trust > 0 else ("decrease" if d_trust < 0 else "neutral")

    advances_plot = True
    if engine == "deepseek" and isinstance(parsed, dict):
        if "advances_plot" in parsed:
            advances_plot = bool(parsed.get("advances_plot"))
        else:
            advances_plot = False
    else:
        advances_plot = _infer_advances_plot_rules(reply)

    # 种子入池 / 发酵 / 支线入口提示 / 成熟种子剧情事件（仅 DeepSeek 且模型返回事件时收割）
    if not isinstance(session.narrative_state, dict):
        session.narrative_state = {}
    ns = session.narrative_state
    pool = ensure_seed_pool(ns)
    scene_text = beat_title
    if 0 <= session.beat_index < len(session.beats):
        bcur = session.beats[session.beat_index]
        snip = truncated_established_beat_body(session, bcur, viewport_chunk_index, max_chars=700)
        scene_text = f"{beat_title}\n{snip}"

    if engine == "deepseek" and isinstance(parsed, dict):
        im = parsed.get("inner_monologue")
        if isinstance(im, str) and im.strip():
            ns["last_inner_monologue"] = im.strip()[:120]
        raw_seed = parsed.get("new_seed")
        if isinstance(raw_seed, dict):
            norm = normalize_seed_from_llm(
                raw_seed,
                character_id=cid,
                beat_index=int(session.beat_index),
                source_input=text.strip(),
            )
            if norm:
                add_seed_to_pool(ns, norm)
        aseed = parsed.get("activated_seed")
        if isinstance(aseed, str) and aseed.strip():
            bump_seed_readiness_for_activation(ns, aseed.strip())

    ferment_seeds(ns, scene_text)
    pool = ensure_seed_pool(ns)
    ready = get_ready_seeds(seeds_for_character(pool, cid))
    if not ready:
        ns.pop("seed_event_sig", None)
    ns["branch_entry_candidates"] = list_branch_entry_candidates(ns, ready)

    st_plot = ensure_trust_state(session, cid, char)
    plot_from_event: bool = False
    if advances_plot and ready and deepseek_configured():
        sig = ",".join(sorted(str(x.get("id")) for x in ready if x.get("id")))
        if sig and ns.get("seed_event_sig") != sig:
            storyline = "主线（默认）"
            ab = ns.get("active_creator_branch_id")
            if ab:
                br = find_branch(ns, str(ab))
                if isinstance(br, dict):
                    storyline = f"活跃支线：{br.get('name', '')} — {str(br.get('direction', ''))[:100]}"
            knowledge_evt = format_character_knowledge_for_prompt(session, cid)
            round_excerpt = (
                "\n[本轮信道]\n观众："
                + (text or "").strip()[:400]
                + "\n角色："
                + (reply or "").strip()[:520]
            )
            seed_channel_excerpt = (channel_tail + round_excerpt).strip()[:2800]
            ev = call_mature_seed_event_narrative(
                char_name=str(char.get("name", "角色")),
                persona=str(char.get("persona", "")),
                ready=ready,
                trust_level=trust_level_from_state(st_plot),
                character_mood=character_runtime_mood_for_prompt(session, cid),
                knowledge_block=knowledge_evt,
                beat_title=beat_title,
                scene_snippet=scene_text,
                storyline=storyline,
                channel_dialogue_excerpt=seed_channel_excerpt,
                session=session,
            )
            if isinstance(ev, dict) and (str(ev.get("narrative") or "").strip() or str(ev.get("event") or "").strip()):
                ns["seed_event_sig"] = sig
                plot_from_event = True
                ns["last_seed_event"] = {
                    "event": str(ev.get("event", ""))[:200],
                    "narrative": str(ev.get("narrative", ""))[:1200],
                    "new_situation": str(ev.get("new_situation", ""))[:200],
                    "invitation_moment": str(ev.get("invitation_moment", ""))[:120],
                }
                panel = str(ev.get("narrative_panel_text") or "").strip()[:260]
                if panel:
                    ns["silent_scale_narrative"] = panel
                harvested = ev.get("harvested_seeds")
                ids: list[str] = []
                if isinstance(harvested, list):
                    ids = [str(x).strip() for x in harvested if str(x).strip()]
                if not ids:
                    ids = [str(x.get("id")) for x in ready if x.get("id")]
                mark_seeds_harvested(ensure_seed_pool(ns), ids)

    if not plot_from_event:
        ns["silent_scale_narrative"] = silent_scale_fallback_line(
            get_dialogue_profile(trust_level_from_state(st_plot))
        )

    try:
        _bi = int(session.beat_index)
    except (TypeError, ValueError):
        _bi = 0
    try:
        _ci = int(viewport_chunk_index) if viewport_chunk_index is not None else 0
    except (TypeError, ValueError):
        _ci = 0
    _ci = max(0, _ci)
    _coff: int | None = None
    if viewport_char_offset is not None:
        try:
            _coff = max(0, int(viewport_char_offset))
        except (TypeError, ValueError):
            _coff = None
    resync_channel_turn_seq_from_transcript(session)
    session.channel_turn_seq = int(getattr(session, "channel_turn_seq", 0) or 0) + 1
    turn_id = int(session.channel_turn_seq)
    aud_entry: dict[str, Any] = {
        "role": "audience",
        "content": text.strip(),
        "beat_index": _bi,
        "chunk_index": _ci,
        "character_id": cid,
        "turn_id": turn_id,
    }
    ch_entry: dict[str, Any] = {
        "role": "character",
        "content": reply,
        "beat_index": _bi,
        "chunk_index": _ci,
        "character_id": cid,
        "turn_id": turn_id,
    }
    if _coff is not None:
        aud_entry["chunk_char_offset"] = _coff
        ch_entry["chunk_char_offset"] = _coff
    anchor_clean = sanitize_read_context_anchor(read_context_anchor)
    if anchor_clean:
        aud_entry["read_context_anchor"] = anchor_clean
        ch_entry["read_context_anchor"] = anchor_clean
    session.transcript.append(aud_entry)
    session.transcript.append(ch_entry)
    session.last_engine = engine

    st_end = ensure_trust_state(session, cid, char)
    tlv = int(st_end["trust_level"])
    trust_detail = f"信任度：{trust_label(tlv)}（档位 {tlv}/5）；本回合 Δ档位 {d_trust:+d}"
    if reason:
        trust_detail += f"；{reason[:100]}"

    variant_branch_switched = beat_has_variant and (
        audience_trusted_before_msg != session.audience_trusted
    )

    if variant_branch_switched and isinstance(session.narrative_tree, dict):
        dyn = session.narrative_tree.setdefault("dynamic_branches", [])
        if isinstance(dyn, list):
            dyn.append(
                {
                    "kind": "variant_switch",
                    "at_beat_index": int(session.beat_index),
                    "label": "观众对话后 VARIANT 走向切换",
                    "from_trusted": audience_trusted_before_msg,
                    "to_trusted": session.audience_trusted,
                    "ts": int(time.time()),
                }
            )

    return {
        "ok": True,
        "flags": {"audience_trusted": session.audience_trusted},
        "reply": reply,
        "beat_has_variant": beat_has_variant,
        "variant_branch_switched": variant_branch_switched,
        "pipeline": explain_pipeline(
            text,
            None,
            session.audience_trusted,
            engine=engine,
            trust_adjust=trust_adjust,
            trust_detail=trust_detail,
        ),
        "engine": engine,
        "trust_deltas": {"trust_level_delta": d_trust},
        "trust_event": reason,
        "trust_delayed_pending": bool(getattr(session, "trust_delayed", None)),
        "seed_plot_triggered": plot_from_event,
        "silent_scale_narrative": str(ns.get("silent_scale_narrative") or "")[:220],
        "advances_plot": advances_plot,
    }


def on_session_beat_advanced(session: Session) -> str | None:
    """阅读位置前进后：信任延迟验证 + 角色认知状态（knowledge_state）结算。"""
    from app.seed_pool import ferment_seeds
    from app.trust_state import resolve_trust_on_beat_advance

    if not session.beats:
        return None
    bi = session.beat_index
    if bi < 0 or bi >= len(session.beats):
        return None
    b = session.beats[bi]
    ch = get_char_dict(session, str(session.selected_character_id))
    if not ch:
        return None
    if isinstance(session.narrative_state, dict):
        ferment_seeds(session.narrative_state, f"{b.title}\n{(b.body or '')[:900]}")
    msg = resolve_trust_on_beat_advance(session, bi, b.body, ch)
    try:
        settle_character_knowledge_after_beat(session, ch)
    except Exception:
        pass
    return msg
